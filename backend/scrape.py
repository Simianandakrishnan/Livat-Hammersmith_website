
import json
import logging
import re
from pathlib import Path
from urllib.parse import urljoin, urldefrag, urlparse

import pandas as pd
import requests
from bs4 import BeautifulSoup

import config

logger = logging.getLogger(__name__)


# --------------------------------------------------
# CONFIGURATION
# --------------------------------------------------

# The website to scrape. It comes from config.py (default: the pre-production
# site) and can be switched with the LIVAT_SITE_URL environment variable.
BASE_URL = config.SITE_URL
BASE_DOMAIN = config.SITE_DOMAIN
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

TIMEOUT = config.HTTP_TIMEOUT_SECONDS
MIN_CONTENT_LENGTH = 50

session = requests.Session()
session.headers.update(HEADERS)


def install_retries(session=None):
    """Mount urllib3 retries for transient HTTP errors on the shared session.

    Used by the refresh pipeline and by ``main()``, so a standalone crawl gets
    the same resilience as a scheduled pipeline run. ``session`` defaults to
    the module-level ``session``.
    """
    from requests.adapters import HTTPAdapter
    from urllib3.util.retry import Retry

    target = session if session is not None else globals()["session"]
    retry = Retry(
        total=config.HTTP_RETRIES,
        backoff_factor=config.HTTP_BACKOFF_SECONDS,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("GET",),
    )
    adapter = HTTPAdapter(max_retries=retry)
    target.mount("https://", adapter)
    target.mount("http://", adapter)


# --------------------------------------------------
# CRAWL REPORT
# --------------------------------------------------

class CrawlReport:
    """What happened during one crawl: discovered, downloaded and failed pages.

    The refresh pipeline reads this to decide whether the crawl was COMPLETE.
    Only a complete crawl may remove pages from the published data.

    * failed         temporary or unknown problems (timeouts, connection
                     errors, HTTP 5xx / 429 / 403 ...). The crawl is incomplete.
    * gone           the server answered 404/410: the page does not exist.
    * listing_failed a listing page (home, restaurants, shops) could not be
                     read, so we cannot know which pages exist. Incomplete.
    """

    def __init__(self):
        self.reset()

    def reset(self):
        self.discovered = {}      # url -> "main" | "restaurants" | "shops"
        self.ok = set()
        self.failed = {}          # url -> reason
        self.gone = {}            # url -> HTTP status (404 / 410)
        self.skipped = set()      # answered, but not an HTML page
        self.listing_failed = {}  # listing url -> reason
        self.rendered = []        # listing urls read with the browser renderer

    def note_ok(self, url):
        self.ok.add(url)
        self.failed.pop(url, None)
        self.gone.pop(url, None)

    def note_failed(self, url, reason):
        self.failed[url] = str(reason)
        self.ok.discard(url)

    def note_gone(self, url, status):
        self.gone[url] = status
        self.ok.discard(url)

    def pages_in(self, section):
        return [url for url, name in self.discovered.items() if name == section]

    @property
    def is_complete(self):
        return not self.failed and not self.listing_failed

    def summary(self):
        scraped_ok = [url for url in self.discovered if url in self.ok]
        return {
            "is_complete": self.is_complete,
            "discovered": len(self.discovered),
            "downloaded_ok": len(scraped_ok),
            "failed": dict(self.failed),
            "gone": dict(self.gone),
            "listing_failed": dict(self.listing_failed),
            "rendered_listings": list(self.rendered),
            "by_section": {
                name: len(self.pages_in(name))
                for name in ("main", "restaurants", "shops")
            },
        }


# One report per process; main() clears it at the start of every crawl.
REPORT = CrawlReport()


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
    return url.startswith(BASE_URL + "/" + config.RESTAURANTS_SECTION + "/")


def is_shop_url(url):
    path = urlparse(url).path.rstrip("/").lower()
    shops_path = (
        urlparse(BASE_URL).path.rstrip("/").lower()
        + "/" + config.SHOPS_SECTION
    )

    # Do not mistake the main Shops listing for an individual shop.
    if path == shops_path:
        return False

    return path.startswith(shops_path + "/")


# --------------------------------------------------
# DOWNLOAD HTML
# --------------------------------------------------

def download_page(url):
    """Download one page. Returns the HTML, or None if it could not be used.

    Every outcome is recorded in REPORT so the pipeline can tell a complete
    crawl from one hit by temporary network problems.
    """
    try:
        response = session.get(url, timeout=TIMEOUT)
        response.raise_for_status()

    except requests.HTTPError as error:
        status = getattr(error.response, "status_code", None)

        if status in config.GONE_STATUS_CODES:
            REPORT.note_gone(url, status)
        else:
            REPORT.note_failed(url, error)

        logger.warning("Failed to download %s: %s", url, error)
        print(f"Failed to download {url}: {error}")
        return None

    except requests.RequestException as error:
        REPORT.note_failed(url, error)
        logger.warning("Failed to download %s: %s", url, error)
        print(f"Failed to download {url}: {error}")
        return None

    if "html" not in response.headers.get(
        "Content-Type", ""
    ).lower():
        REPORT.skipped.add(url)
        logger.debug("Skipped non-HTML page: %s", url)
        print(f"Skipped non-HTML page: {url}")
        return None

    REPORT.note_ok(url)
    return response.text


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

def _site_origin():
    parsed = urlparse(BASE_URL)
    return f"{parsed.scheme}://{parsed.netloc}"


def extract_section_links(html, section):
    """Find <site>/<section>/<slug> URLs anywhere in the raw HTML.

    Besides normal <a href> links this also finds URLs inside embedded JSON
    (for example the data blob a JavaScript framework puts in the page),
    including JSON-escaped ones such as \\/section\\/slug.
    """
    text = html.replace("\\/", "/")
    prefix = re.escape(
        urlparse(BASE_URL).path.rstrip("/") + "/" + section + "/"
    )
    found = set()

    for match in re.finditer(prefix + r"[a-zA-Z0-9][a-zA-Z0-9/_-]*", text):
        normalized = normalize_url(urljoin(_site_origin(), match.group(0)))

        if normalized:
            found.add(normalized)

    return found


def extract_links(html, page_url):
    """All usable page links in one HTML document (anchors + embedded JSON)."""
    soup = BeautifulSoup(html, "html.parser")
    links = set()

    for tag in soup.find_all("a", href=True):
        normalized = normalize_url(urljoin(page_url, tag["href"]))

        if normalized:
            links.add(normalized)

    links |= extract_section_links(html, config.SHOPS_SECTION)
    links |= extract_section_links(html, config.RESTAURANTS_SECTION)

    return links


def fetch_listing(url):
    """Download a listing page. If it fails, record that discovery is blind."""
    html = download_page(url)

    if html is None:
        if url in REPORT.failed:
            reason = REPORT.failed[url]
        elif url in REPORT.gone:
            reason = f"HTTP {REPORT.gone[url]}"
        else:
            reason = "not an HTML page"

        REPORT.listing_failed[url] = reason

    return html


def rendered_links(renderer, url):
    """Links found in a JavaScript-rendered copy of a listing page.

    ``renderer`` is optional (see scrape_with_browser.BrowserRenderer). Any
    problem returns an empty set: the browser is an extra, never a requirement.
    """
    if renderer is None:
        return set()

    try:
        html = renderer.render(url)
    except Exception as error:
        print(f"Browser rendering failed for {url}: {error}")
        return set()

    if not html:
        return set()

    REPORT.rendered.append(url)
    return extract_links(html, url)


# --------------------------------------------------
# DISCOVER MAIN PAGES
# --------------------------------------------------

def discover_main_links():
    print("\nSTEP 1: DISCOVERING MAIN WEBSITE PAGES")

    html = fetch_listing(BASE_URL)
    links = extract_links(html, BASE_URL) if html else set()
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

def discover_restaurant_links(renderer=None):
    print("\nSTEP 2: DISCOVERING RESTAURANT PAGES")

    eat_url = BASE_URL + "/" + config.RESTAURANTS_SECTION

    html = fetch_listing(eat_url)
    links = extract_links(html, eat_url) if html else set()
    links |= rendered_links(renderer, eat_url)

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

def discover_shop_links(renderer=None):
    print("\nSTEP 3: DISCOVERING INDIVIDUAL SHOP PAGES")

    shops_url = BASE_URL + "/" + config.SHOPS_SECTION

    # One download gives both the <a> links and the URLs hidden in embedded
    # JSON (extract_links reads both).
    html = fetch_listing(shops_url)
    links = extract_links(html, shops_url) if html else set()
    links |= rendered_links(renderer, shops_url)

    shops = {
        url for url in links
        if is_shop_url(url)
    }

    shops_url_normalized = normalize_url(shops_url)
    if shops_url_normalized:
        shops.discard(shops_url_normalized)

    print(f"Individual shop URLs discovered: {len(shops)}")

    for url in sorted(shops):
        print(" ", url)

    if not shops:
        print(
            "No individual shop URLs were found. "
            "The shop listing may be rendered by JavaScript (the optional "
            "Playwright renderer can read it), or its individual shop URLs "
            "may use a different route."
        )

    return sorted(shops)


# --------------------------------------------------
# SCRAPE A COLLECTION
# --------------------------------------------------

def _file_matches_df(dataframe, path):
    """True when ``path`` already holds exactly the CSV ``dataframe`` would write."""
    path = Path(path)
    if not path.exists():
        return False
    try:
        existing = pd.read_csv(path).fillna("").astype(str)
        new = dataframe.fillna("").astype(str)
    except Exception:  # damaged/unreadable file: rewrite it like before
        return False
    return list(existing.columns) == list(new.columns) and existing.equals(new)


def scrape_pages(urls, output_file, section_name, section="main"):
    print(f"\n{section_name}")

    records = []

    for url in urls:
        REPORT.discovered[url] = section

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

    # Safety: an empty result (for example during a network outage) must
    # never overwrite a CSV that already holds data.
    if dataframe.empty and Path(output_file).exists():
        print(
            "No pages were scraped; keeping the existing file: "
            f"{output_file}"
        )
        return dataframe

    # Avoid churn: do not rewrite the file when the content is identical.
    if _file_matches_df(dataframe, output_file):
        print(f"No changes: {Path(output_file).name} is already up to date.")
        return dataframe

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

def print_crawl_summary():
    summary = REPORT.summary()

    print("\nCRAWL SUMMARY")
    print(f"Pages discovered:      {summary['discovered']}")
    print(f"Downloaded OK:         {summary['downloaded_ok']}")
    print(f"Failed downloads:      {len(summary['failed'])}")
    print(f"Gone (HTTP 404/410):   {len(summary['gone'])}")
    print(f"Listing pages failed:  {len(summary['listing_failed'])}")
    print(f"Crawl complete:        {summary['is_complete']}")

    for url, reason in summary["failed"].items():
        print(f"  FAILED {url}: {reason}")

    for url, reason in summary["listing_failed"].items():
        print(f"  LISTING FAILED {url}: {reason}")


def main(renderer=None):
    """Run the full crawl and return REPORT.summary().

    renderer: optional object with ``render(url) -> html`` used to read
    JavaScript-rendered restaurant / shop listing pages (see
    scrape_with_browser.BrowserRenderer). Without it, only the static HTML
    is read, exactly as before.
    """
    install_retries()
    REPORT.reset()

    print("=" * 60)
    print("LIVAT HAMMERSMITH PUBLIC WEBSITE SCRAPER")
    print("=" * 60)
    print("Website:", BASE_URL)

    main_links = discover_main_links()
    main_df = scrape_pages(
        main_links,
        MAIN_OUTPUT,
        "SCRAPING MAIN WEBSITE PAGES",
        section="main",
    )

    restaurant_links = discover_restaurant_links(renderer)
    restaurant_df = scrape_pages(
        restaurant_links,
        RESTAURANT_OUTPUT,
        "SCRAPING RESTAURANTS",
        section="restaurants",
    )

    shop_links = discover_shop_links(renderer)
    shop_df = scrape_pages(
        shop_links,
        SHOP_OUTPUT,
        "SCRAPING INDIVIDUAL SHOPS",
        section="shops",
    )

    report_content_quality(
        main_df,
        restaurant_df,
        shop_df,
    )

    print_crawl_summary()

    print("\nScraping completed.")
    print("Main pages:", MAIN_OUTPUT)
    print("Restaurant pages:", RESTAURANT_OUTPUT)
    print("Shop pages:", SHOP_OUTPUT)
    print(
        "\nNext, we will combine the three CSV files "
        "without losing your existing data."
    )

    return REPORT.summary()


if __name__ == "__main__":
    main()
