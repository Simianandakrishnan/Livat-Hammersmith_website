"""Find each shop's OWN logo / picture from its Livat page.

Why this exists
---------------
The search cards used to show stock photos picked by category, so many shops
(for example O2 and Three) showed the very same picture. This module reads the
shop's own page on the Livat site, takes the picture that belongs to that page
(logo and storefront images) and saves them separately in ``shop_logos.json``
(path: ``config.LOGO_FILE``).

Rules that keep the pictures honest
-----------------------------------
* A picture that shows up on two or more DIFFERENT shops is a site-wide
  picture (header logo, default share image...), so it is never used.
* ``lidl-1`` style pages that have no picture of their own borrow the picture
  of the base page (``lidl``).
* Only pages on the configured Livat site are downloaded (host allow-list), and
  only https picture links are kept.
* Nothing here guesses a URL: a page with no picture simply gets no image entry.

Run it by hand to see exactly what was found::

    python shop_logos.py            # rebuild shop_logos.json
    python shop_logos.py --dry-run  # show results, write nothing

The scheduled backend refresh rebuilds this file alongside the CSV data.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import logging
import os
import re
import socket
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import pandas as pd
import requests
from bs4 import BeautifulSoup

import config

logger = logging.getLogger("livat.logos")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    )
}

MAX_PAGE_BYTES = 2_000_000          # never read more than this from one page
MAX_CANDIDATES_PER_PAGE = 12
WORKERS = 6
STALE_AFTER_SECONDS = 7 * 24 * 3600  # rebuild the file when older than a week
RETRY_AFTER_SECONDS = 10 * 60        # after a failed background build
MAX_IMAGE_URL_LENGTH = 600

# Page folders that hold one shop / restaurant per page.
SHOP_PATHS = ("/shops/", "/eat-and-drink/", "/restaurants/", "/food-and-drink/")
PHOTO_OVERRIDES = {
    "https://preprod.livli.com/hammersmith/en/shops/lidl-1": (
        "https://images.ctfassets.net/vy8x7x5kxmef/1Cdriy4p3zFkBeEAiZhLiU/"
        "4a94ac500b88d0a5c64a30db870d7a4d/lidl_product_image_1500x1000.jpg?fm=webp&q=50"
    ),
    "https://preprod.livli.com/hammersmith/en/shops/sainsburys": (
        "https://images.ctfassets.net/vy8x7x5kxmef/4eFtgyLxO2eBPxKGZldEsP/"
        "6d57df526c35820a3fbd44e72fa401d8/sainsburys_product_image_1500x1000.jpg?fm=webp&q=50"
    ),
}

# Picture links that are never a shop logo.
_BAD_PARTS = (
    "favicon", "sprite", "pixel", "placeholder", "blank.", "spacer",
    "facebook", "instagram", "twitter", "linkedin", "youtube", "tiktok",
    "whatsapp", "pinterest", "/livat.svg", "apple-touch", "googleplay",
    "app-store", "appstore",
)
_BAD_EXTENSIONS = (".ico", ".cur")


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def page_key(url: str) -> str:
    """Stable lookup key for a page URL (no query, no trailing slash)."""
    parsed = urlparse(str(url).strip())
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip("/").lower()


def slug_of(url: str) -> str:
    return urlparse(str(url)).path.rstrip("/").split("/")[-1].lower()


def base_slug(url: str) -> str:
    """``lidl-1`` -> ``lidl``: numbered duplicates share one base shop."""
    return re.sub(r"-\d+$", "", slug_of(url))


def is_shop_page(url: str) -> bool:
    path = urlparse(str(url)).path.lower()
    return any(part in path + "/" for part in SHOP_PATHS)


def is_allowed_page(url: str) -> bool:
    """Only pages of the configured Livat site may be downloaded."""
    try:
        parsed = urlparse(str(url).strip())
    except ValueError:
        return False
    return (
        parsed.scheme in ("http", "https")
        and parsed.netloc.lower() == config.SITE_DOMAIN.lower()
    )


def clean_image_url(value: str, page_url: str) -> Optional[str]:
    """Return an absolute https picture URL, or None if it is unusable."""
    value = str(value or "").strip()
    if not value or value.lower().startswith(("data:", "javascript:", "blob:")):
        return None
    if "," in value and " " in value:          # srcset: take the first entry
        value = value.split(",")[0].strip().split(" ")[0]
    absolute = urljoin(page_url, value)
    parsed = urlparse(absolute)

    # Next.js style optimiser links wrap the real picture in ?url=...
    if parsed.path.endswith("/_next/image"):
        inner = parse_qs(parsed.query).get("url", [""])[0]
        if inner:
            absolute = urljoin(page_url, unquote(inner))
            parsed = urlparse(absolute)

    if parsed.scheme != "https" or not parsed.netloc:
        return None
    if len(absolute) > MAX_IMAGE_URL_LENGTH or any(c in absolute for c in " \"'<>\\"):
        return None
    lowered = absolute.lower()
    if parsed.path.lower().endswith(_BAD_EXTENSIONS):
        return None
    if any(part in lowered for part in _BAD_PARTS):
        return None
    return absolute


def _json_ld_images(node, found: List[str], depth: int = 0) -> None:
    """Collect logo/image values from a parsed JSON-LD structure."""
    if depth > 8:
        return
    if isinstance(node, dict):
        for key in ("logo", "image", "thumbnailUrl", "contentUrl", "url"):
            value = node.get(key)
            if key == "url" and not str(node.get("@type", "")).lower().endswith("imageobject"):
                continue
            if isinstance(value, str):
                found.append(value)
            elif isinstance(value, (dict, list)):
                _json_ld_images(value, found, depth + 1)
        for value in node.values():
            if isinstance(value, (dict, list)):
                _json_ld_images(value, found, depth + 1)
    elif isinstance(node, list):
        for item in node:
            _json_ld_images(item, found, depth + 1)


# ---------------------------------------------------------------------------
# Extraction from one page (pure function, easy to test)
# ---------------------------------------------------------------------------
def extract_image_candidates(html_text: str, page_url: str) -> List[str]:
    """Ordered picture URLs that may belong to the shop on this page.

    Most specific first. Site-wide pictures are removed later, when all pages
    can be compared (see :func:`build_logo_map`).
    """
    soup = BeautifulSoup(html_text or "", "html.parser")
    slug_letters = re.sub(r"[^a-z0-9]", "", base_slug(page_url))
    ordered: List[str] = []

    def add(raw) -> None:
        url = clean_image_url(raw, page_url)
        if url and url not in ordered:
            ordered.append(url)

    json_logos: List[str] = []
    json_images: List[str] = []
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            data = json.loads(script.string or script.get_text() or "")
        except (ValueError, TypeError):
            continue
        logos, images = [], []
        _json_ld_images(data, images)
        # logo keys are re-read separately so they can be ranked first
        stack = [data]
        while stack:
            item = stack.pop()
            if isinstance(item, dict):
                if isinstance(item.get("logo"), str):
                    logos.append(item["logo"])
                elif isinstance(item.get("logo"), dict):
                    inner = item["logo"].get("url") or item["logo"].get("contentUrl")
                    if isinstance(inner, str):
                        logos.append(inner)
                stack.extend(v for v in item.values() if isinstance(v, (dict, list)))
            elif isinstance(item, list):
                stack.extend(item)
        json_logos.extend(logos)
        json_images.extend(images)

    for raw in json_logos:
        add(raw)

    for attrs in (
        {"property": "og:image"}, {"property": "og:image:secure_url"},
        {"name": "twitter:image"}, {"name": "twitter:image:src"},
        {"itemprop": "image"},
    ):
        for tag in soup.find_all("meta", attrs=attrs):
            add(tag.get("content"))
    for tag in soup.find_all("link", rel=lambda v: v and "image_src" in v):
        add(tag.get("href"))

    images = []
    for tag in soup.find_all("img"):
        raw = tag.get("src") or tag.get("data-src") or tag.get("data-lazy-src") or tag.get("srcset")
        if not raw:
            continue
        hint = " ".join(
            [str(tag.get("alt", "")), str(tag.get("class", "")), str(tag.get("id", "")), str(raw)]
        ).lower()
        images.append((raw, hint))

    for raw, hint in images:                       # <img> that says "logo"
        if "logo" in hint:
            add(raw)
    for raw in json_images:
        add(raw)
    for raw, hint in images:                       # <img> that names this shop
        if slug_letters and slug_letters in re.sub(r"[^a-z0-9]", "", hint):
            add(raw)

    return ordered[:MAX_CANDIDATES_PER_PAGE]


# ---------------------------------------------------------------------------
# Downloading
# ---------------------------------------------------------------------------
def fetch_html(url: str, session: Optional[requests.Session] = None) -> Optional[str]:
    """Download one allowed page (size-capped). None on any problem."""
    if not is_allowed_page(url):
        return None
    getter = session or requests
    try:
        response = getter.get(
            url, headers=HEADERS, timeout=min(config.HTTP_TIMEOUT_SECONDS, 15), stream=True
        )
        try:
            if response.status_code != 200 or not is_allowed_page(response.url):
                return None
            if "html" not in response.headers.get("Content-Type", "").lower():
                return None
            body = b""
            for chunk in response.iter_content(65536):
                body += chunk
                if len(body) > MAX_PAGE_BYTES:
                    break
            return body.decode(response.encoding or "utf-8", errors="replace")
        finally:
            response.close()
    except requests.RequestException as error:
        logger.warning("Logo page download failed for %s: %s", url, type(error).__name__)
        return None


MAX_IMAGE_BYTES = 5_000_000


def _is_public_host(host: str) -> bool:
    """False for localhost / private / link-local addresses (SSRF guard)."""
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError):
        return False
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if (address.is_private or address.is_loopback or address.is_link_local
                or address.is_reserved or address.is_multicast or address.is_unspecified):
            return False
    return bool(infos)


def check_image(url: str, session: Optional[requests.Session] = None) -> bool:
    """True when the picture link really serves an image (checked once, here).

    Up to three redirects are followed by hand so every hop can be checked:
    https only, and never a private/local address.
    """
    getter = session or requests
    current = url
    for _hop in range(4):
        parsed = urlparse(current)
        if parsed.scheme != "https" or not parsed.hostname or not _is_public_host(parsed.hostname):
            return False
        try:
            response = getter.get(
                current, headers=HEADERS, timeout=10, stream=True, allow_redirects=False
            )
            try:
                if response.status_code in (301, 302, 303, 307, 308):
                    location = response.headers.get("Location", "")
                    current = urljoin(current, location)
                    continue
                if response.status_code != 200:
                    return False
                kind = response.headers.get("Content-Type", "").lower()
                if not kind.startswith("image/"):
                    return False
                length = response.headers.get("Content-Length", "")
                return not (length.isdigit() and int(length) > MAX_IMAGE_BYTES)
            finally:
                response.close()
        except requests.RequestException:
            return False
    return False


# ---------------------------------------------------------------------------
# Building the map
# ---------------------------------------------------------------------------
def build_logo_map(
    urls: Iterable[str],
    fetch: Callable[[str], Optional[str]] = fetch_html,
    workers: int = WORKERS,
    verify: Optional[Callable[[str], bool]] = None,
) -> Dict[str, str]:
    """Return ``{page_key: picture_url}`` for the shop pages in ``urls``.

    ``verify`` (optional) is called with a picture URL and must return True
    when the picture really loads; a page whose first choice fails moves on
    to its next candidate.
    """
    pages, seen = [], set()
    for url in urls:
        url = str(url).strip()
        key = page_key(url)
        if key in seen or not is_shop_page(url) or not is_allowed_page(url):
            continue
        seen.add(key)
        pages.append(url)

    def work(url: str):
        try:
            html_text = fetch(url)
        except Exception:                                   # one bad page never stops the rest
            logger.exception("Logo extraction failed for %s", url)
            html_text = None
        return url, (extract_image_candidates(html_text, url) if html_text else [])

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        candidates = dict(pool.map(work, pages))

    # A picture used by 2+ different shops is a site-wide picture: drop it.
    owners: Dict[str, set] = {}
    for url, found in candidates.items():
        for image in found:
            owners.setdefault(image, set()).add(base_slug(url))
    generic = {image for image, who in owners.items() if len(who) > 1}

    usable = {
        url: [image for image in found if image not in generic]
        for url, found in candidates.items()
    }
    chosen: Dict[str, str] = {}
    if verify is None:
        for url, options in usable.items():
            if options:
                chosen[page_key(url)] = options[0]
    else:
        verdicts: Dict[str, bool] = {}
        pending = {url: 0 for url, options in usable.items() if options}
        while pending:
            todo = {usable[url][i] for url, i in pending.items()} - set(verdicts)
            with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
                for image, ok in zip(sorted(todo), pool.map(verify, sorted(todo))):
                    verdicts[image] = bool(ok)
            for url in list(pending):
                image = usable[url][pending[url]]
                if verdicts[image]:
                    chosen[page_key(url)] = image
                    del pending[url]
                elif pending[url] + 1 < len(usable[url]):
                    pending[url] += 1
                else:
                    del pending[url]

    # lidl-1 with no picture of its own borrows the one of lidl.
    by_slug = {slug_of(u): chosen.get(page_key(u)) for u in pages}
    for url in pages:
        key = page_key(url)
        if key not in chosen and base_slug(url) != slug_of(url):
            borrowed = by_slug.get(base_slug(url))
            if borrowed:
                chosen[key] = borrowed
    return chosen



def build_photo_map(
    urls: Iterable[str], fetch: Callable[[str], Optional[str]] = fetch_html,
    workers: int = WORKERS,
) -> Dict[str, str]:
    """Find each shop page's own editorial/storefront image, not its logo."""
    pages, seen = [], set()
    for raw in urls:
        url = str(raw).strip(); key = page_key(url)
        if key not in seen and is_shop_page(url) and is_allowed_page(url):
            seen.add(key); pages.append(url)

    def work(url):
        try: body = fetch(url)
        except Exception:
            logger.exception("Shop photo extraction failed for %s", url); body = None
        if not body: return url, []
        soup = BeautifulSoup(body, "html.parser")
        found = []
        def add(raw):
            value = clean_image_url(raw, url)
            # Never mistake a brand mark for the large storefront/editorial photo.
            filename = unquote(urlparse(value).path).lower() if value else ""
            if value and not any(token in filename for token in ("logo", "icon", "favicon", "avatar")) and value not in found:
                found.append(value)
        # OG/Twitter images are normally the page's wide editorial/store image.
        for attrs in ({"property":"og:image"}, {"property":"og:image:secure_url"},
                      {"name":"twitter:image"}, {"itemprop":"image"}):
            for tag in soup.find_all("meta", attrs=attrs): add(tag.get("content"))
        for tag in soup.find_all("img"):
            hint = " ".join([str(tag.get("alt", "")), str(tag.get("class", "")),
                             str(tag.get("id", "")), str(tag.get("src", ""))]).lower()
            if any(word in hint for word in ("logo", "icon", "avatar", "flag")): continue
            add(tag.get("src") or tag.get("data-src") or tag.get("data-lazy-src"))
        return url, found[:MAX_CANDIDATES_PER_PAGE]

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        candidates = dict(pool.map(work, pages))
    owners = {}
    for url, values in candidates.items():
        for value in values: owners.setdefault(value, set()).add(base_slug(url))
    generic = {value for value, who in owners.items() if len(who) > 1}
    result = {}
    for url, values in candidates.items():
        for value in values:
            if value not in generic:
                result[page_key(url)] = value; break
    # Numbered duplicate listings should retain distinct photos when present;
    # only borrow the base page photo if their own page has no unique image.
    by_slug = {slug_of(url): result.get(page_key(url)) for url in pages}
    for url in pages:
        if page_key(url) not in result and base_slug(url) != slug_of(url):
            borrowed = by_slug.get(base_slug(url))
            if borrowed: result[page_key(url)] = borrowed
    for url in pages:
        key = page_key(url)
        if key in PHOTO_OVERRIDES:
            result[key] = PHOTO_OVERRIDES[key]
    return result

# ---------------------------------------------------------------------------
# File storage (atomic write; the app never sees a half-written file)
# ---------------------------------------------------------------------------
def save_logo_map(mapping: Dict[str, str], path: Optional[Path] = None, photos: Optional[Dict[str, str]] = None) -> None:
    path = Path(path or config.LOGO_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"built_at": int(time.time()), "site": config.SITE_URL, "logos": mapping, "photos": photos or {}}
    handle, temp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2, sort_keys=True)
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


def read_logo_file(path: Optional[Path] = None) -> Dict[str, str]:
    """Read the saved map. Anything wrong with the file gives an empty map."""
    path = Path(path or config.LOGO_FILE)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        logos = data.get("logos", {})
    except (OSError, ValueError, AttributeError):
        return {}
    if not isinstance(logos, dict):
        return {}
    safe = {}
    for key, value in logos.items():
        if isinstance(key, str) and isinstance(value, str) and clean_image_url(value, value) == value:
            safe[key] = value
    return safe


def read_photo_file(path: Optional[Path] = None) -> Dict[str, str]:
    path = Path(path or config.LOGO_FILE)
    try: data = json.loads(path.read_text(encoding="utf-8")); photos = data.get("photos", {})
    except (OSError, ValueError, AttributeError): return {}
    if not isinstance(photos, dict): return {}
    return {k:v for k,v in photos.items() if isinstance(k,str) and isinstance(v,str) and clean_image_url(v,v)==v}

def file_is_stale(path: Optional[Path] = None, now: Optional[float] = None) -> bool:
    path = Path(path or config.LOGO_FILE)
    try:
        age = (now or time.time()) - path.stat().st_mtime
    except OSError:
        return True
    return age > STALE_AFTER_SECONDS


# ---------------------------------------------------------------------------
# Optional background refresh for API deployments
# ---------------------------------------------------------------------------
_state = {"running": False, "last_attempt": 0.0}
_state_lock = threading.Lock()


def enabled() -> bool:
    return os.getenv("LIVAT_LOGOS", "1").strip().lower() not in ("0", "false", "off", "no", "")


def refresh_in_background(urls: Iterable[str], force: bool = False) -> bool:
    """Start one background rebuild if the file is missing/old. True if started."""
    if not enabled():
        return False
    url_list = [str(u) for u in urls]
    with _state_lock:
        if _state["running"]:
            return False
        # A valid logo cache can still be missing the new storefront-photo map.
        # Trigger one background rebuild in that case instead of waiting a week.
        if not force and not file_is_stale() and read_photo_file():
            return False
        if time.time() - _state["last_attempt"] < RETRY_AFTER_SECONDS:
            return False
        _state["running"] = True
        _state["last_attempt"] = time.time()

    def worker():
        try:
            with requests.Session() as session:
                fetch = lambda u: fetch_html(u, session)
                mapping = build_logo_map(url_list, fetch=fetch, verify=lambda u: check_image(u, session))
                photos = build_photo_map(url_list, fetch=fetch)
            if mapping or photos:           # never replace a good file with an empty one
                save_logo_map(mapping, photos=photos)
        except Exception:
            logger.exception("Background logo refresh failed")
        finally:
            with _state_lock:
                _state["running"] = False

    threading.Thread(target=worker, name="livat-logo-refresh", daemon=True).start()
    return True


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------
def _shop_urls_from_data() -> List[str]:
    frame = pd.read_csv(config.DATA_FILE).fillna("")
    return [u for u in frame["url"].astype(str) if is_shop_page(u)]


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description="Find each shop's own logo from its Livat page.")
    parser.add_argument("--dry-run", action="store_true", help="show results, do not write the file")
    args = parser.parse_args(argv)

    urls = _shop_urls_from_data()
    print(f"Reading {len(urls)} shop/restaurant pages from {config.SITE_URL} ...")
    with requests.Session() as session:
        fetch = lambda url: fetch_html(url, session)
        mapping = build_logo_map(
            urls, fetch=fetch, verify=lambda url: check_image(url, session),
        )
        photos = build_photo_map(urls, fetch=fetch)

    for url in sorted(urls, key=slug_of):
        image = mapping.get(page_key(url))
        print(f"  {'OK     ' if image else 'MISSING'}  {slug_of(url):<28} {image or '(no image available)'}")
    print(f"\n{len(mapping)} of {len(urls)} pages have their own picture.")
    print(f"{len(photos)} pages have a storefront photo.")

    if not mapping and not photos:
        print("Nothing found, so the existing file was left untouched.")
        return 1
    if args.dry_run:
        print("Dry run: nothing written.")
        return 0
    save_logo_map(mapping, photos=photos)
    print(f"Saved to {config.LOGO_FILE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
