
import re
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

import pandas as pd
from playwright.sync_api import sync_playwright

import config


BASE_URL = config.SITE_URL
OUTPUT_FILE = Path(__file__).parent / "livli_restaurant_pages_browser.csv"

# Used only when this script is run by itself. The refresh pipeline replaces
# this list with the restaurant pages it DISCOVERED on the website, so new
# restaurants are picked up automatically.
RESTAURANTS = {
    "Chamber 9": f"{BASE_URL}/{config.RESTAURANTS_SECTION}/chamber9",
    "Costa Coffee": f"{BASE_URL}/{config.RESTAURANTS_SECTION}/costa-coffee",
    "IKEA Restaurant": f"{BASE_URL}/{config.RESTAURANTS_SECTION}/swedish-deli",
    "Wasabi": f"{BASE_URL}/{config.RESTAURANTS_SECTION}/wasabi",
}

# Stop starting new pages once this many seconds have passed.
MAX_SECONDS = config.BROWSER_TIME_BUDGET_SECONDS

LOAD_MORE_BUTTON = re.compile(r"load more|show more|see more|view more", re.IGNORECASE)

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


def expand_listing(page, rounds=4):
    """Reveal items a listing loads lazily: click "Load more", scroll down.

    Stops early once the page stops growing and nothing was clicked.
    """
    last_height = -1

    for _ in range(rounds):
        clicked = False

        try:
            button = page.get_by_role("button", name=LOAD_MORE_BUTTON)

            if button.count() > 0 and button.first.is_visible():
                button.first.click(timeout=3000)
                clicked = True
        except Exception:
            pass

        try:
            page.mouse.wheel(0, 20000)
            page.wait_for_timeout(1000)
            height = page.evaluate("document.body.scrollHeight")
        except Exception:
            break

        if not clicked and height == last_height:
            break

        last_height = height


class BrowserRenderer:
    """One headless browser that returns the fully rendered HTML of a page.

    Used by scrape.py to read restaurant / shop listing pages that are built
    by JavaScript. ``render`` returns None on any problem (never raises), and
    stops working after ``max_seconds`` so a slow site cannot stall a refresh.

        with BrowserRenderer() as renderer:
            html = renderer.render(url)
    """

    def __init__(self, max_seconds=None, rounds=4):
        self.max_seconds = MAX_SECONDS if max_seconds is None else max_seconds
        self.rounds = rounds
        self._playwright = None
        self._browser = None
        self._page = None
        self._started = None

    def __enter__(self):
        self._playwright = sync_playwright().start()
        try:
            self._browser = self._playwright.chromium.launch(headless=True)
            self._page = self._browser.new_page()
        except Exception:
            self.__exit__()
            raise
        self._started = time.monotonic()
        return self

    def __exit__(self, *exc_info):
        for closer in (
            getattr(self._browser, "close", None),
            getattr(self._playwright, "stop", None),
        ):
            try:
                if closer:
                    closer()
            except Exception:
                pass
        self._browser = self._playwright = self._page = None

    def render(self, url):
        if self._page is None:
            return None

        if time.monotonic() - self._started > self.max_seconds:
            print(f"Browser time budget used up; not rendering {url}")
            return None

        try:
            self._page.goto(url, wait_until="domcontentloaded", timeout=60000)
            self._page.wait_for_timeout(5000)   # let client-side code render
            expand_listing(self._page, self.rounds)
            return self._page.content()
        except Exception as error:
            print(f"Could not render {url}: {error}")
            return None


def main():
    records = []
    started = time.monotonic()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()

        for name, url in RESTAURANTS.items():
            if time.monotonic() - started > MAX_SECONDS:
                print(f"\nTime budget used up; skipping {name} and the rest.")
                break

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

            except Exception as error:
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
