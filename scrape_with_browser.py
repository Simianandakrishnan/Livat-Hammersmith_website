
import re
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

import pandas as pd
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError


BASE_URL = "https://preprod.livli.com/hammersmith/en"
OUTPUT_FILE = Path(__file__).parent / "livli_restaurant_pages_browser.csv"

RESTAURANTS = {
    "Chamber 9": f"{BASE_URL}/eat-and-drink/chamber9",
    "Costa Coffee": f"{BASE_URL}/eat-and-drink/costa-coffee",
    "IKEA Restaurant": f"{BASE_URL}/eat-and-drink/swedish-deli",
    "Wasabi": f"{BASE_URL}/eat-and-drink/wasabi",
}

# Text that belongs to shared navigation, cookies, or the site footer.
EXCLUDED_EXACT = {
    "Livat Hammersmith",
    "Home",
    "Eat & Drink",
    "Read more",
    "View on map",
    "See all opening hours",
    "We'd love to hear your feedback",
    "Lets go",
    "Who we are",
    "Contact us",
    "Privacy Policy",
    "Terms of Use",
    "WiFi Privacy notice",
    "WiFi Terms and Conditions",
    "Cookie Notice",
    "Partner Portal",
    "Newsletter subscription",
    "Cookies Settings",
    "Accept All Cookies",
    "Reject All",
    "Cookies Settings",
}


def clean_line(text):
    """Normalize whitespace and remove empty text."""
    return re.sub(r"\s+", " ", text or "").strip()


def extract_restaurant_content(page, restaurant_name):
    """Extract useful text from the rendered restaurant page."""
    # Prefer the page's main content rather than navigation and footer.
    main = page.locator("main")

    if main.count() > 0:
        raw_text = main.first.inner_text(timeout=15000)
    else:
        raw_text = page.locator("body").inner_text(timeout=15000)

    lines = [clean_line(line) for line in raw_text.splitlines()]
    lines = [line for line in lines if line]

    cleaned = []
    seen = set()

    for line in lines:
        if line in EXCLUDED_EXACT:
            continue

        lower = line.lower()

        # Ignore cookie-banner text.
        if any(term in lower for term in [
            "you are in control of your cookies",
            "on our website we use strictly necessary",
            "if you select “accept all”",
            "if you choose “reject all”",
            "for more information, visit our cookie policy",
        ]):
            continue

        # Remove duplicate lines without changing their original order.
        key = line.casefold()
        if key not in seen:
            seen.add(key)
            cleaned.append(line)

    # Avoid adding the centre-wide address/contact and opening hours.
    # Keep the restaurant-specific information above this section.
    stop_markers = [
        "We'd love to hear your feedback",
        "Who we are",
        "Privacy Policy",
    ]

    final_lines = []
    for line in cleaned:
        if line in stop_markers:
            break
        final_lines.append(line)

    return " ".join(final_lines)


def main():
    records = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()

        for name, url in RESTAURANTS.items():
            print(f"\nScraping: {name}")
            print(f"URL: {url}")

            try:
                response = page.goto(
                    url,
                    wait_until="domcontentloaded",
                    timeout=60000,
                )

                # Wait for the client-side content to render.
                page.wait_for_timeout(5000)

                status = response.status if response else None
                page_title = clean_line(page.title())
                content = extract_restaurant_content(page, name)

                # Do not save a site error page as restaurant content.
                if "page you're looking for is gone" in content.lower():
                    print("Skipped: error page detected.")
                    continue

                # A successful HTTP response alone does not guarantee
                # that the requested restaurant content exists.
                if name == "Costa Coffee":
                    if not any(term in content.lower() for term in [
                        "costa coffee",
                        "costa",
                    ]):
                        print(
                            "Warning: Costa Coffee details are not present "
                            "in the rendered page."
                        )

                records.append({
                    "title": name,
                    "url": url,
                    "page_title": page_title,
                    "status_code": status,
                    "content": content,
                })

                print("HTTP status:", status)
                print("Page title:", page_title)
                print("Content length:", len(content))
                print("Content preview:", content[:400])

            except (PlaywrightTimeoutError, Exception) as error:
                print(f"Could not scrape {name}: {error}")

            time.sleep(1)

        browser.close()

    if records:
        df = pd.DataFrame(records)
        df.to_csv(OUTPUT_FILE, index=False, encoding="utf-8-sig")

        print("\nScraping completed.")
        print("Pages saved:", len(df))
        print("Output file:", OUTPUT_FILE)
        print("\nSaved content lengths:")
        print(df[["title", "status_code", "content"]].assign(
            content_length=df["content"].str.len()
        )[["title", "status_code", "content_length"]].to_string(index=False))
    else:
        print("No pages were saved.")


if __name__ == "__main__":
    main()
