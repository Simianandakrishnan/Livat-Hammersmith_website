"""Scrape every Livat shop page with a real browser (Playwright).

Why: the shop pages load their phone number, website, opening hours, floor,
category chips, social icons and the full description with JavaScript, so the
plain Requests scraper only saw a cut-off blurb. This script renders each page,
clicks "Read more", and saves everything into its own column.

Usage (from the project folder, next to livli_shop_pages.csv):

    pip install playwright pandas
    playwright install chromium
    python scrape_shop_pages_browser.py

Output: livli_shop_pages_browser.csv  (the app picks it up automatically)

Columns: title, url, page_title, status_code, content, business_phone,
business_website, business_opening_hours, business_floor, business_tags,
business_full_description (paragraphs kept, separated by blank lines),
business_image_url, business_logo_url, business_facebook, business_x,
business_instagram, business_pinterest, business_youtube.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from urllib.parse import urlparse

import pandas as pd

PROJECT_DIR = Path(__file__).parent
INPUT_FILES = [PROJECT_DIR / "livli_shop_pages.csv", PROJECT_DIR / "livli_pages.csv"]
OUTPUT_FILE = PROJECT_DIR / "livli_shop_pages_browser.csv"

SHOP_URL_PART = "/shops/"
SITE_HOSTS = ("livat.com", "livli.com")
SOCIAL_HOSTS = {
    "business_facebook": ("facebook.com", "fb.com"),
    "business_x": ("twitter.com", "x.com"),
    "business_instagram": ("instagram.com",),
    "business_pinterest": ("pinterest.com", "pinterest.co.uk"),
    "business_youtube": ("youtube.com", "youtu.be"),
}

DAY = r"(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)"
CLOCK = r"(?:\d{1,2}[:.]\d{2}\s*(?:[AP]\.?M\.?)?|closed)"
HOURS_RE = re.compile(
    rf"^{DAY}(?:\s*(?:-|–|to)\s*{DAY})?\s*:?\s*{CLOCK}\s*(?:-|–|to)\s*{CLOCK}$",
    re.IGNORECASE,
)
PHONE_RE = re.compile(r"^(?:\+44[\s()0-9-]{9,}|0[\s()0-9-]{9,})$")
FLOOR_RE = re.compile(r"^(?:Floor|Level)\s*[:#-]?\s*(-?\d+(?:\s*,\s*-?\d+)*|ground)$", re.I)
WEBSITE_RE = re.compile(r"^(?:https?://|www\d?\.)\S+$|^[\w.-]+\.(?:com|co\.uk|uk|org|net)(?:/\S*)?$", re.I)
NOISE = {
    "home", "shops", "eat & drink", "read more", "read less", "view on map",
    "view details", "share", "opening hours",
}


def _is_noise(line: str) -> bool:
    return line.strip().casefold() in NOISE


def parse_page_lines(title: str, text: str) -> dict:
    """Pull the shop fields out of the rendered page text (one line per block).

    Page order (see the live shop pages): breadcrumb, category chips, phone,
    website, opening hours, then the shop name again, the description
    paragraphs, "Read more/less", the name once more, and "Floor N".
    """
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in text.splitlines()]
    lines = [ln for ln in lines if ln]

    phone = website = floor = ""
    hours: list[str] = []
    hours_idx: list[int] = []
    phone_idx = website_idx = None

    for i, ln in enumerate(lines):
        if not phone and PHONE_RE.match(ln):
            phone, phone_idx = ln, i
        elif not website and WEBSITE_RE.match(ln) and "@" not in ln:
            website, website_idx = ln, i
        elif HOURS_RE.match(ln):
            hours.append(ln)
            hours_idx.append(i)
        elif not floor:
            m = FLOOR_RE.match(ln)
            if m:
                value = m.group(1).strip()
                floor = "Floor 0" if value.lower() == "ground" else "Floor " + re.sub(r"\s*,\s*", ", ", value)

    # Category chips: short lines between the breadcrumb/title and the phone.
    first_fact = min(
        [i for i in (phone_idx, website_idx, *(hours_idx[:1])) if i is not None],
        default=None,
    )
    tags: list[str] = []
    if first_fact is not None:
        for ln in lines[:first_fact]:
            if _is_noise(ln) or ln.casefold() == title.casefold():
                continue
            if len(ln) <= 40:
                tags.append(ln)

    # Description: everything after the last fact line, up to the footer / floor.
    last_fact = max([i for i in (phone_idx, website_idx, *hours_idx) if i is not None], default=-1)
    paragraphs: list[str] = []
    for ln in lines[last_fact + 1:]:
        low = ln.casefold()
        if FLOOR_RE.match(ln) or low == "view on map":
            break
        if low.startswith("livat hammersmith") or "@livat.com" in low:
            break
        if _is_noise(ln) or low == title.casefold():
            continue
        paragraphs.append(ln)

    return {
        "business_phone": phone,
        "business_website": website,
        "business_opening_hours": "\n".join(hours),
        "business_floor": floor,
        "business_tags": ", ".join(dict.fromkeys(tags)),
        "business_full_description": "\n\n".join(paragraphs),
    }


# Runs inside the browser: links and images the text cannot give us.
EXTRACT_JS = """
() => {
  const root = document.querySelector('main') || document.body;
  const abs = (u) => { try { return new URL(u, location.href).href; } catch (e) { return ''; } };
  const links = [...root.querySelectorAll('a[href]')].map(a => abs(a.getAttribute('href')));
  const tel = [...root.querySelectorAll('a[href^="tel:"]')].map(a => a.textContent.trim());
  const imgs = [...root.querySelectorAll('img')].map(i => ({
    src: abs(i.currentSrc || i.src), alt: (i.alt || '').toLowerCase(),
    w: i.naturalWidth || i.width || 0, h: i.naturalHeight || i.height || 0,
  })).filter(i => i.src && !i.src.startsWith('data:'));
  const og = document.querySelector('meta[property="og:image"]');
  return {
    text: root.innerText, title: document.title, links, tel, imgs,
    og: og ? abs(og.content) : '',
  };
}
"""


def _host(url: str) -> str:
    return urlparse(url).netloc.lower()


def _matches(host: str, domains) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


def build_record(title: str, url: str, status: int, data: dict) -> dict:
    fields = parse_page_lines(title, data["text"])

    # Prefer real DOM links over text guesses.
    if data["tel"]:
        fields["business_phone"] = data["tel"][0]
    socials = {key: "" for key in SOCIAL_HOSTS}
    website = ""
    for link in data["links"]:
        if not link.startswith(("http://", "https://")):
            continue
        host = _host(link)
        placed = False
        for key, domains in SOCIAL_HOSTS.items():
            if _matches(host, domains):
                socials[key] = socials[key] or link
                placed = True
        if not placed and not _matches(host, SITE_HOSTS) and not website:
            website = link
    if website:
        fields["business_website"] = website

    logo = image = ""
    for img in data["imgs"]:
        if not logo and "logo" in img["alt"]:
            logo = img["src"]
    for img in sorted(data["imgs"], key=lambda i: i["w"] * i["h"], reverse=True):
        if img["src"] != logo:
            image = img["src"]
            break
    image = image or data["og"]

    return {
        "title": title,
        "url": url,
        "page_title": data["title"],
        "status_code": status,
        "content": re.sub(r"\s+", " ", data["text"]).strip(),
        **fields,
        "business_image_url": image,
        "business_logo_url": logo,
        **socials,
    }


def shop_urls() -> pd.DataFrame:
    frames = []
    for path in INPUT_FILES:
        if path.exists():
            df = pd.read_csv(path).fillna("")
            frames.append(df[["title", "url"]])
    if not frames:
        sys.exit("Put livli_shop_pages.csv next to this script.")
    df = pd.concat(frames, ignore_index=True)
    df["url"] = df["url"].astype(str).str.strip()
    df = df[df["url"].str.contains(SHOP_URL_PART) & ~df["url"].str.endswith("/shops")]
    return df.drop_duplicates("url").reset_index(drop=True)


def main() -> None:
    from playwright.sync_api import sync_playwright

    pages = shop_urls()
    records = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 1000})
        for _, row in pages.iterrows():
            title, url = str(row["title"]).strip(), row["url"]
            try:
                response = page.goto(url, wait_until="networkidle", timeout=60000)
                status = response.status if response else 0
                # Open the full description if the page collapses it.
                for label in ("Read more", "Show more"):
                    for button in page.get_by_text(label, exact=True).all():
                        try:
                            button.click(timeout=1500)
                        except Exception:
                            pass
                page.wait_for_timeout(800)
                records.append(build_record(title, url, status, page.evaluate(EXTRACT_JS)))
            except Exception as exc:  # keep going; report at the end
                print(f"FAILED {title}: {exc}")
                records.append({"title": title, "url": url, "status_code": 0, "content": ""})
        browser.close()

    out = pd.DataFrame(records).fillna("")
    out.to_csv(OUTPUT_FILE, index=False, encoding="utf-8-sig")
    print(f"Saved {len(out)} shops to {OUTPUT_FILE}\n")
    checks = ["business_phone", "business_website", "business_opening_hours",
              "business_floor", "business_tags", "business_full_description"]
    for col in checks:
        have = int((out.get(col, "") != "").sum())
        print(f"{col:28} {have}/{len(out)} shops have it")
    print("\nShops missing phone/hours/floor (the live page may genuinely lack them):")
    for _, r in out.iterrows():
        gaps = [c.replace("business_", "") for c in checks[:4] if not r.get(c)]
        if gaps:
            print(f"  {r['title']:24} {', '.join(gaps)}")


if __name__ == "__main__":
    main()
