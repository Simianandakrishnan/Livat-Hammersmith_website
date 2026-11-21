
import json
import re
from pathlib import Path
from urllib.parse import urljoin, urldefrag, urlparse

import pandas as pd
import requests
from bs4 import BeautifulSoup


# --------------------------------------------------
# CONFIGURATION
# --------------------------------------------------

BASE_URL = "https://preprod.livli.com/hammersmith/en"
BASE_DOMAIN = "preprod.livli.com"
OUTPUT_DIR = Path(__file__).parent

MAIN_OUTPUT = OUTPUT_DIR / "livli_pages.csv"
RESTAURANT_OUTPUT = OUTPUT_DIR / "livli_restaurant_pages.csv"
SHOP_OUTPUT = OUTPUT_DIR / "livli_shop_pages.csv"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    )
}

TIMEOUT = 20
MIN_CONTENT_LENGTH = 50

session = requests.Session()
session.headers.update(HEADERS)


# --------------------------------------------------
# URL HELPERS
# --------------------------------------------------

def normalize_url(url):
    if not url:
        return None

    url, _ = urldefrag(url)
    parsed = urlparse(url)
    base = urlparse(BASE_URL)

    if parsed.scheme not in {"http", "https"}:
        return None

    if parsed.netloc.lower() != base.netloc.lower():
        return None

    # Ignore search filters, tracking parameters and query URLs.
    if parsed.query:
        return None

    normalized = url.rstrip("/")

    if normalized == BASE_URL.rstrip("/"):
        return BASE_URL

    return normalized


def is_restaurant_url(url):
    return url.startswith(BASE_URL + "/eat-and-drink/")


def is_shop_url(url):
    path = urlparse(url).path.rstrip("/").lower()
    shops_path = urlparse(BASE_URL).path.rstrip("/").lower() + "/shops"

    # Do not mistake the main Shops listing for an individual shop.
    if path == shops_path:
        return False

    return path.startswith(shops_path + "/")


# --------------------------------------------------
# DOWNLOAD HTML
# --------------------------------------------------

def download_page(url):
    try:
        response = session.get(url, timeout=TIMEOUT)
        response.raise_for_status()

        if "html" not in response.headers.get(
            "Content-Type", ""
        ).lower():
            print(f"Skipped non-HTML page: {url}")
            return None

        return response.text

    except requests.RequestException as error:
        print(f"Failed to download {url}: {error}")
        return None


# --------------------------------------------------
# TEXT HELPERS
# --------------------------------------------------

def normalize_text(value):
    value = str(value or "")
    value = value.replace("\u00a0", " ")
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def clean_title(title):
    title = normalize_text(title)

    title = re.sub(
        r"\s*[|–—-]\s*Livat(?:\s*-\s*Make Today Different)?\s*$",
        "",
        title,
        flags=re.IGNORECASE,
    )

    return title.strip()


def extract_title(soup, url):
    selectors = [
        "main h1",
        "article h1",
        "h1",
        'meta[property="og:title"]',
        'meta[name="twitter:title"]',
        'meta[name="search_title"]',
        "title",
    ]

    for selector in selectors:
        element = soup.select_one(selector)

        if not element:
            continue

        if element.name == "meta":
            value = element.get("content", "")
        else:
            value = element.get_text(" ", strip=True)

        value = clean_title(value)

        if value and value.lower() not in {
            "livat",
            "livat hammersmith",
            "make today different",
        }:
            return value

    slug = url.rstrip("/").split("/")[-1]
    return slug.replace("-", " ").title() or "Livat Hammersmith"


def unique_text(values):
    output = []
    seen = set()

    for value in values:
        value = normalize_text(value)
        key = value.casefold()

        if len(value) >= 3 and key not in seen:
            seen.add(key)
            output.append(value)

    return output


# --------------------------------------------------
# STRUCTURED DATA
# --------------------------------------------------

def walk_json(value, results):
    if isinstance(value, dict):
        item_type = value.get("@type", "")
        if isinstance(item_type, list):
            item_type = " ".join(map(str, item_type))

        allowed_fields = {
            "name",
            "description",
            "servesCuisine",
            "telephone",
            "email",
            "openingHours",
            "openingHoursSpecification",
            "address",
            "streetAddress",
            "addressLocality",
            "postalCode",
            "category",
            "keywords",
            "priceRange",
        }

        relevant_object = any(
            term in str(item_type).lower()
            for term in [
                "restaurant",
                "foodestablishment",
                "localbusiness",
                "store",
                "webpage",
                "cafe",
            ]
        )

        for key, item in value.items():
            if key == "@type":
                continue

            if isinstance(item, (dict, list)):
                walk_json(item, results)
                continue

            if (
                relevant_object
                and key in allowed_fields
                and isinstance(item, (str, int, float))
            ):
                text = normalize_text(item)

                if text:
                    results.append(text)

    elif isinstance(value, list):
        for item in value:
            walk_json(item, results)


def extract_structured_content(soup):
    results = []

    for script in soup.find_all(
        "script",
        type="application/ld+json",
    ):
        raw = script.string or script.get_text()

        if not raw:
            continue

        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            continue

        walk_json(data, results)

    return unique_text(results)


# --------------------------------------------------
# VISIBLE CONTENT
# --------------------------------------------------

def extract_visible_content(html):
    soup = BeautifulSoup(html, "html.parser")

    for element in soup.find_all([
        "script",
        "style",
        "noscript",
        "svg",
        "iframe",
        "canvas",
        "header",
        "footer",
        "nav",
        "form",
        "button",
        "input",
        "select",
        "textarea",
    ]):
        element.decompose()

    unwanted_selectors = [
        "[role='navigation']",
        "[role='dialog']",
        "[aria-modal='true']",
        "[class*='cookie-banner']",
        "[id*='cookie-banner']",
        "[class*='cookie-consent']",
        "[id*='cookie-consent']",
        "[class*='newsletter-popup']",
        "[class*='modal-backdrop']",
    ]

    for selector in unwanted_selectors:
        for element in soup.select(selector):
            element.decompose()

    main = (
        soup.find("main")
        or soup.find("article")
        or soup.find(attrs={"role": "main"})
        or soup.body
        or soup
    )

    blocks = main.find_all([
        "h1", "h2", "h3", "h4",
        "p", "li", "address", "dt", "dd"
    ])

    values = []

    for block in blocks:
        text = normalize_text(block.get_text(" ", strip=True))
        if text:
            values.append(text)

    if not values:
        text = normalize_text(main.get_text(" ", strip=True))
        if text:
            values.append(text)

    return unique_text(values)


GENERIC_PHRASES = [
    "visit livat hammersmith",
    "ingka centres holding",
    "https://schema.org",
    "postaladdress",
    "geocoordinates",
    "openinghoursspecification",
    "contactpoint",
    "customer service",
    "webpage",
    "breadcrumblist",
    "listitem",
    "self.__next_f",
    "webpack",
    "/_next/static/",
]


def is_relevant_text(value):
    value = normalize_text(value)

    if len(value) < 3:
        return False

    lowered = value.lower()

    if any(phrase in lowered for phrase in GENERIC_PHRASES):
        return False

    if lowered.startswith(("http://", "https://", "/_next/")):
        return False

    if re.fullmatch(r"[\d\s:.,/-]+", value):
        return False

    return True


# --------------------------------------------------
# SCRAPE ONE PAGE
# --------------------------------------------------

def scrape_page(url):
    html = download_page(url)

    if html is None:
        return None

    soup = BeautifulSoup(html, "html.parser")
    title = extract_title(soup, url)

    visible_values = extract_visible_content(html)
    structured_values = extract_structured_content(soup)

    combined_values = unique_text(
        visible_values + structured_values
    )

    combined_values = [
        value for value in combined_values
        if is_relevant_text(value)
    ]

    content = normalize_text(" ".join(combined_values))

    if title:
        content = re.sub(
            re.escape(title),
            " ",
            content,
            count=1,
            flags=re.IGNORECASE,
        )
        content = normalize_text(content)

    if len(content) < MIN_CONTENT_LENGTH:
        print(
            f"Warning: Limited extracted content "
            f"({len(content)} characters): {url}"
        )

    return {
        "title": title,
        "url": url,
        "content": content,
    }


# --------------------------------------------------
# DISCOVER LINKS FROM A PAGE
# --------------------------------------------------

def discover_links_from_page(page_url):
    html = download_page(page_url)

    if html is None:
        return set()

    soup = BeautifulSoup(html, "html.parser")
    links = set()

    for tag in soup.find_all("a", href=True):
        normalized = normalize_url(
            urljoin(page_url, tag["href"])
        )

        if normalized:
            links.add(normalized)

    return links


# --------------------------------------------------
# DISCOVER MAIN PAGES
# --------------------------------------------------

def discover_main_links():
    print("\nSTEP 1: DISCOVERING MAIN WEBSITE PAGES")

    links = discover_links_from_page(BASE_URL)
    links.add(BASE_URL)

    links = {
        url for url in links
        if not is_restaurant_url(url)
        and not is_shop_url(url)
    }

    print(f"Main pages discovered: {len(links)}")
    return sorted(links)


# --------------------------------------------------
# DISCOVER RESTAURANTS
# --------------------------------------------------

def discover_restaurant_links():
    print("\nSTEP 2: DISCOVERING RESTAURANT PAGES")

    eat_url = BASE_URL + "/eat-and-drink"
    links = discover_links_from_page(eat_url)

    restaurants = {
        url for url in links
        if is_restaurant_url(url)
    }

    restaurants.discard(eat_url)

    print(f"Restaurant pages discovered: {len(restaurants)}")

    for url in sorted(restaurants):
        print(" ", url)

    return sorted(restaurants)


# --------------------------------------------------
# DISCOVER INDIVIDUAL SHOPS
# --------------------------------------------------

def discover_shop_links():
    print("\nSTEP 3: DISCOVERING INDIVIDUAL SHOP PAGES")

    shops_url = BASE_URL + "/shops"
    links = discover_links_from_page(shops_url)

    shops = {
        url for url in links
        if is_shop_url(url)
    }

    # Try common internal shop link patterns found in HTML.
    html = download_page(shops_url)

    if html:
        patterns = [
            r"/hammersmith/en/shops/[a-zA-Z0-9/_-]+",
            r"/hammersmith/en/shop/[a-zA-Z0-9/_-]+",
        ]

        for pattern in patterns:
            for match in re.finditer(pattern, html):
                candidate = urljoin(
                    "https://" + BASE_DOMAIN,
                    match.group(0),
                )

                normalized = normalize_url(candidate)

                if normalized and is_shop_url(normalized):
                    shops.add(normalized)

    shops_url_normalized = normalize_url(shops_url)
    if shops_url_normalized:
        shops.discard(shops_url_normalized)

    print(f"Individual shop URLs discovered: {len(shops)}")

    for url in sorted(shops):
        print(" ", url)

    if not shops:
        print(
            "No individual shop URLs were found in the static HTML. "
            "The shop listing may be rendered by JavaScript, or its "
            "individual shop URLs may use a different route."
        )

    return sorted(shops)


# --------------------------------------------------
# SCRAPE A COLLECTION
# --------------------------------------------------

def scrape_pages(urls, output_file, section_name):
    print(f"\n{section_name}")

    records = []

    for index, url in enumerate(urls, start=1):
        print(f"[{index}/{len(urls)}] {url}")

        record = scrape_page(url)

        if record:
            records.append(record)
            print(
                f"  Title: {record['title']}"
                f" | Content: {len(record['content'])} characters"
            )

    dataframe = pd.DataFrame(
        records,
        columns=["title", "url", "content"],
    )

    if not dataframe.empty:
        dataframe = dataframe.drop_duplicates(
            subset="url"
        ).reset_index(drop=True)

    dataframe.to_csv(
        output_file,
        index=False,
        encoding="utf-8-sig",
    )

    print(f"Pages saved: {len(dataframe)}")
    print(f"File: {output_file}")

    return dataframe


# --------------------------------------------------
# QUALITY REPORT
# --------------------------------------------------

def report_content_quality(*dataframes):
    print("\nSTEP 4: CONTENT QUALITY REPORT")

    combined = pd.concat(
        dataframes,
        ignore_index=True,
    ).drop_duplicates(subset="url")

    print(f"Unique pages: {len(combined)}")

    short_pages = combined[
        combined["content"].fillna("").str.len()
        < MIN_CONTENT_LENGTH
    ]

    print(f"Pages with short content: {len(short_pages)}")

    for _, row in short_pages.iterrows():
        print(
            f"- {row['title']}: "
            f"{len(row['content'])} characters"
        )
        print(f"  {row['url']}")

    print(
        "\nNote: Requests only retrieves server-delivered HTML. "
        "Pages rendered entirely by browser-side JavaScript may "
        "need the existing Playwright browser-scraping approach."
    )


# --------------------------------------------------
# MAIN
# --------------------------------------------------

def main():
    print("=" * 60)
    print("LIVAT HAMMERSMITH PUBLIC WEBSITE SCRAPER")
    print("=" * 60)
    print("Website:", BASE_URL)

    main_links = discover_main_links()
    main_df = scrape_pages(
        main_links,
        MAIN_OUTPUT,
        "SCRAPING MAIN WEBSITE PAGES",
    )

    restaurant_links = discover_restaurant_links()
    restaurant_df = scrape_pages(
        restaurant_links,
        RESTAURANT_OUTPUT,
        "SCRAPING RESTAURANTS",
    )

    shop_links = discover_shop_links()
    shop_df = scrape_pages(
        shop_links,
        SHOP_OUTPUT,
        "SCRAPING INDIVIDUAL SHOPS",
    )

    report_content_quality(
        main_df,
        restaurant_df,
        shop_df,
    )

    print("\nScraping completed.")
    print("Main pages:", MAIN_OUTPUT)
    print("Restaurant pages:", RESTAURANT_OUTPUT)
    print("Shop pages:", SHOP_OUTPUT)
    print(
        "\nNext, we will combine the three CSV files "
        "without losing your existing data."
    )


if __name__ == "__main__":
    main()
