import os
import re
import html
import urllib.parse
import base64
from pathlib import Path
import json
import hashlib
import math
import threading
import time
import textwrap
from collections import Counter
from datetime import datetime
from difflib import SequenceMatcher, get_close_matches
from urllib.parse import quote, urljoin, urlparse
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

import cache_manager
import config
import governance
import logging
import merge_browser_data
import redis_cache

logger = logging.getLogger(__name__)


# ------------------------------------------------------------
# PAGE CONFIGURATION
# ------------------------------------------------------------
st.set_page_config(
    page_title="Livat Hammersmith Search",
    page_icon="🛍️",
    layout="wide",
    initial_sidebar_state="collapsed",
)

# The website this app links to (pre-production by default; configurable
# with the LIVAT_SITE_URL environment variable, see config.py).
SITE_URL = config.SITE_URL

LIVAT_LOGO_URL = (
    "https://images.ctfassets.net/vy8x7x5kxmef/"
    "27fmsyCnbniUE3l4KAgNIG/"
    "bf2879e358e7757d7f50fd8eef8f0705/livat.svg"
)

DATA_FILE = config.DATA_FILE


# ------------------------------------------------------------
# SEARCH SUGGESTIONS: CONFIG (feature flag, thresholds, limits)
# ------------------------------------------------------------
def _env_flag(name, default=True):
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() not in ("0", "false", "off", "no")


def _env_number(name, default, cast=int, low=None, high=None):
    """Read a numeric setting; fall back to the default if it is missing or invalid."""
    try:
        value = cast(os.getenv(name, default))
    except (TypeError, ValueError):
        return default
    if low is not None:
        value = max(low, value)
    if high is not None:
        value = min(high, value)
    return value


SUGGESTIONS_CONFIG = {
    # Feature flag. Turn off with:  LIVAT_SUGGESTIONS=0
    "enabled": _env_flag("LIVAT_SUGGESTIONS", True),
    # Stop once this many suggestions are found.
    "limit": _env_number("LIVAT_SUGGESTION_LIMIT", 5, int, 1, 10),
    # Trigger when primary search has fewer results than this ...
    "min_results": _env_number("LIVAT_MIN_RESULTS", 1, int, 0),
    # ... or when its best score is below this (see search_data scoring).
    "min_top_score": _env_number("LIVAT_MIN_TOP_SCORE", 20, int, 0),
    # Tier 1: minimum spelling similarity (0-1) to suggest a name.
    "fuzzy_min": 0.75,
    # Offer "Did you mean ...?" only when the best similarity is this high.
    "corrected_min": 0.80,
    # Pages with these content_status values are not suggested.
    "inactive_statuses": {
        "error", "failed", "not_found", "404", "empty", "inactive", "closed",
    },
    # Only these categories are suggested (shops and restaurants).
    "categories": ("Shops", "Food & Drink"),
    # False (default): nearby / popular / featured pages are the LAST fallback
    # and are used only when nothing relevant was found. True: also use them
    # to fill leftover slots after relevant suggestions.
    "pad_with_popular": False,
    # Optional visitor coordinates. Set these only from an approved location source.
    "user_lat": os.getenv("LIVAT_USER_LAT", "").strip(),
    "user_lon": os.getenv("LIVAT_USER_LON", "").strip(),
    # Maximum distance for the nearby tier.
    "nearby_radius_km": _env_number("LIVAT_NEARBY_RADIUS_KM", 10.0, float, 0.1),
}

LOG_FILE = str(config.EVENTS_LOG)


def log_event(event, **fields):
    """Append one analytics event (JSON line). Never breaks the app."""
    try:
        os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
        record = {"ts": round(time.time(), 3), "event": event, **fields}
        with open(LOG_FILE, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception as exc:
        logger.debug("log_event failed for %s: %s", event, exc)


def click_counts():
    """How often each URL was clicked from suggestions (used for POPULAR).

    Cached in Redis for a minute (CLICK_COUNTS_TTL_SECONDS).
    """
    cache = redis_cache.get_cache()
    cached = cache.get_json("clicks")
    if isinstance(cached, dict):
        return Counter(cached)

    counts = Counter()
    try:
        with open(LOG_FILE, encoding="utf-8") as handle:
            for line in handle:
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if item.get("event") == "suggestion_click" and item.get("url"):
                    counts[item["url"]] += 1
    except OSError:
        pass

    cache.set_json("clicks", dict(counts), config.CLICK_COUNTS_TTL_SECONDS)
    return counts


# Click-through: suggestion links go through ?go=<url> so the click is
# logged, then the visitor is sent on to the real page.
_go_raw = governance.sanitize_query_param(st.query_params.get("go", ""), max_len=512)
if _go_raw:
    _allowed = urlparse(SITE_URL).netloc
    _go_url = governance.validate_redirect_url(_go_raw, _allowed)
    if _go_url:
        log_event(
            "suggestion_click",
            url=_go_url,
            query=governance.sanitize_query_param(st.query_params.get("sq", "")),
            reason=governance.sanitize_query_param(st.query_params.get("r", ""), max_len=64),
            tier=governance.sanitize_query_param(st.query_params.get("t", ""), max_len=64),
        )
        _target = json.dumps(_go_url)
        _safe_go = html.escape(_go_url, quote=True)
        components.html(
            f'<meta http-equiv="refresh" content="0; url={_safe_go}">'
            f"<script>try{{window.top.location.replace({_target});}}"
            f"catch(e){{window.location.replace({_target});}}</script>",
            height=0,
        )
        st.markdown(
            f'<meta http-equiv="refresh" content="0; url={_safe_go}">'
            f'Opening the page... <a href="{_safe_go}" target="_top" rel="noopener noreferrer">Continue</a>',
            unsafe_allow_html=True,
        )
    else:
        st.error("That link is not allowed.")
    st.stop()


def _img(photo_id, width=700):
    return (
        f"https://images.unsplash.com/{photo_id}"
        f"?auto=format&fit=crop&w={width}&q=85"
    )


# ------------------------------------------------------------
# HOMEPAGE IMAGES
# ------------------------------------------------------------
MAIN_IMAGES = {
    "Shops": _img("photo-1441986300917-64674bd600d8", 900),
    "Food & Drink": _img("photo-1517248135467-4c7edcad34c4", 900),
    "Services": _img("photo-1497366754035-f200968a6e72", 900),
    "Offers & Events": _img("photo-1492684223066-81342ee5ff30", 900),
}

SHOP_CATEGORY_IMAGES = {
    "Fashion": _img("photo-1483985988355-763728e1935b"),
    "Womenswear": _img("photo-1485230895905-ec40ba36b9bc"),
    "Menswear": _img("photo-1516257984-b1b4d707412e"),
    "Childrenswear": _img("photo-1519238263530-99bdd11df2ea"),
    "Footwear": _img("photo-1543163521-1bf539c55dd2"),
    "Accessories & Watches": _img("photo-1523170335258-f5ed11844a49"),
    "Electronic & Media": _img("photo-1511707171634-5f897ff02aa9"),
    "Grocery": _img("photo-1542838132-92c53300491e"),
    "Bank": _img("photo-1444653614773-995cb1ef9efa"),
    "Home & Decor": _img("photo-1555041469-a586c61ea9bc"),
    "Health & Wellness": _img("photo-1534438327276-14e5300c3a48"),
    "Pharmacy & Optometry": _img("photo-1511499767150-a48a237f0083"),
    "Perfumery": _img("photo-1541643600914-78b084683601"),
    "Sport": _img("photo-1461896836934-ffe607ba8211"),
    "Other": _img("photo-1497366811353-6870744d04b2"),
}

FOOD_IMAGES = {
    "Coffee": _img("photo-1495474472287-4d71bcdd2085"),
    "Tea": _img("photo-1544787219-7f47ccb76574"),
    "Juice": _img("photo-1600271886742-f049cd451bba"),
    "Food": _img("photo-1504674900247-0877df9cc836"),
}

SERVICE_IMAGES = {
    "Banking": _img("photo-1450101499163-c8848c66ca85"),
    "Mobile & Technology": _img("photo-1519389950473-47ba0277781c"),
    "Health & Optical": _img("photo-1576091160399-112ba8d25d1d"),
    "Community & Other Services": _img("photo-1521737711867-e3b97375f902"),
}

EVENT_IMAGES = {
    "Offers": _img("photo-1607083206968-13611e3d76db"),
    "Events": _img("photo-1506157786151-b8491531f063"),
    "What's On": _img("photo-1514525253161-7a46d19cd819"),
}

SHOP_IMAGES = {
    "Atelier100": "https://images.ctfassets.net/vy8x7x5kxmef/7qM47pZhL3YDOEcdV8tE77/f08dc66ed30831c5964878fb6cbd0fa1/Hammersmith_a100.jpg?q=85",
    "Bluebird - 1": "https://images.ctfassets.net/vy8x7x5kxmef/8DiRZqczcT3As0IFbXzSE/f332370452cd4eef8881b8f3d62c21fe/MSM_Bluebird_1500x1000.jpg?q=85",
    "Clarks": "https://images.ctfassets.net/vy8x7x5kxmef/6cx6azQMqqJKNIxWdzwO1H/4a0a9cd10af957455f2e4eca75e61453/clarks_product_image_1500x1000.jpg?q=85",
    "EE": "https://images.ctfassets.net/vy8x7x5kxmef/6A3d339pJz00hlrFHX3a3a/03f6c02b09925361950c10ae68a5254c/ee_product_image_1500x1000.jpg?q=85",
    "Foot Locker": "https://images.ctfassets.net/vy8x7x5kxmef/3vPpN7B97BBNleWviDqudR/deede34a70027098f223ab2f91ad7712/footlocker_product_image_1500x1000.jpg?q=85",
    "Frame": "https://images.ctfassets.net/vy8x7x5kxmef/4bSvHjfjJ0Kz3dHIuoU6JZ/76a09e6fe6c2266658be8d15d1292256/frame_product_image_1500x1000.jpg?q=85",
    "H&M": "https://images.ctfassets.net/vy8x7x5kxmef/3HTeGLYYyikVCbtmVjOzPT/91d5fc03a2ab31d0312ec69b923ea230/hm_product_image_1500x1000.jpg?q=85",
    "IKEA": "https://images.ctfassets.net/vy8x7x5kxmef/4HUUjMRJA0RKKjADhksAur/53d724728e891ad0c4e43e6fb9b8812a/ikea_product_image_1500x1000.jpg?q=85",
    "Library of Things": "https://images.ctfassets.net/vy8x7x5kxmef/6gc70me9fK8msdB0zWJW6f/9b779ac6a73dbd1e74ea1661b683d856/Library_of_Things.jpg?q=85",
    "Lidl": "https://images.ctfassets.net/vy8x7x5kxmef/1Cdriy4p3zFkBeEAiZhLiU/4a94ac500b88d0a5c64a30db870d7a4d/lidl_product_image_1500x1000.jpg?q=85",
    "Lidl-1": "https://images.ctfassets.net/vy8x7x5kxmef/3FikSLd129fbDS5O1Qcdwf/393caf9d4a78a073f99731ff1e28e83b/animalix_product_image_1500x1000.png?q=85",
    "Metro Bank": "https://images.ctfassets.net/vy8x7x5kxmef/5urZDuNgqqFTZuVUQoySmf/a5448bf36e0e0c7e13fbc67162b85582/metro_bank_product_image_1500x1000.jpg?q=85",
    "NatWest Bank": "https://images.ctfassets.net/vy8x7x5kxmef/7dl8IBITKH6k1uQxROys4W/40c9f45b47e97b046682eaa3d9cadc67/natwest_product_image_1500x1000.jpg?q=85",
    "O2": "https://images.ctfassets.net/vy8x7x5kxmef/70PWX1pHIP2fvHDPHeQhTg/de19efd1be67d95b3794551cc40d7489/o2_product_image_1500x1000.jpg?q=85",
    "Primark": "https://images.ctfassets.net/vy8x7x5kxmef/1sAfkGAAnCvmeSc4SBfsPB/892906a95fbdf97f722b1ab8250fb350/Primark.jpg?q=85",
    "Sainsbury’s": "https://images.ctfassets.net/vy8x7x5kxmef/4eFtgyLxO2eBPxKGZldEsP/6d57df526c35820a3fbd44e72fa401d8/sainsburys_product_image_1500x1000.jpg?q=85",
    "Santander": "https://images.ctfassets.net/vy8x7x5kxmef/5xPYajepyXWpxoh2E0VlTN/40eeb51af31ca2bc406a77591243f405/santander_product_image_1500x1000.jpg?q=85",
    "Sook": "https://images.ctfassets.net/vy8x7x5kxmef/3sViXp9cmUA3HFeJNceMzt/c82adac111b4e5cf3c32b43bc2c4e905/sook_product_image_1500x1000.jpg?q=85",
    "Specsavers": "https://images.ctfassets.net/vy8x7x5kxmef/4eBNyukLcud712u12HiBNq/7a8d7cf6745751a93edb52821f0a87f6/specsavers_product_image_1500x1000.jpg?q=85",
    "The Fragrance Shop": "https://images.ctfassets.net/vy8x7x5kxmef/349CTaxCCGB5aBYcbUqymW/519e6c094edaa726067f0529bcf95d6c/hero-image-tfs.jpg?q=85",
    "Three": "https://images.ctfassets.net/vy8x7x5kxmef/7oZUqI19mXX6DWo3iI74tZ/4323fc4a3ee06bebe28849eef2daf747/Global_Brand_Three3_cover.jpg?q=85",
    "Three333": "https://images.ctfassets.net/vy8x7x5kxmef/7oZUqI19mXX6DWo3iI74tZ/4323fc4a3ee06bebe28849eef2daf747/Global_Brand_Three3_cover.jpg?q=85",
    "JD Sports": "data:image/jpeg;base64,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",
    "Chamber 9": "https://images.ctfassets.net/vy8x7x5kxmef/33AbxpjaB45KivLUVRubSy/66406efedaeaffb40d35995151ea1b87/chamber-9-drinks.jpg?q=85",
    "Costa Coffee": FOOD_IMAGES["Coffee"],
    "IKEA Restaurant": "https://images.ctfassets.net/vy8x7x5kxmef/5UgGFB6occslXt76YjUV7M/0848fe663443465a85ea79184284c3d3/swedish_deli_product_image_1500x1000.jpg?q=85",
    "Wasabi": "https://images.ctfassets.net/vy8x7x5kxmef/7u7RGgndq0hdK7VeLsfE6p/1ee8808e763d52b52a6349eeebc4b765/wasabi_product_image_1500x1000.jpg?q=85",
}


KNOWN_SHOP_CATEGORIES = {
    "Atelier100": [
        "Accessories & Watches", "Womenswear", "Menswear",
        "Home & Decor", "Other",
    ],
    "Bluebird - 1": ["Fashion", "Accessories & Watches"],
    "Clarks": ["Footwear"],
    "EE": ["Electronic & Media"],
    "Foot Locker": ["Footwear", "Menswear"],
    "Frame": ["Health & Wellness"],
    "H&M": ["Fashion", "Womenswear", "Menswear", "Childrenswear"],
    "IKEA": ["Home & Decor"],
    "JD Sports": ["Sport"],
    "Library of Things": ["Other"],
    "Lidl": ["Grocery"],
    "Lidl-1": ["Fashion", "Menswear", "Womenswear", "Grocery"],
    "Metro Bank": ["Bank"],
    "NatWest Bank": ["Bank"],
    "O2": ["Electronic & Media"],
    "Primark": ["Womenswear", "Menswear", "Childrenswear", "Home & Decor"],
    "Sainsbury’s": ["Grocery"],
    "Santander": ["Bank"],
    "Sook": ["Other"],
    "Specsavers": ["Pharmacy & Optometry", "Accessories & Watches"],
    "The Fragrance Shop": ["Perfumery"],
    "Three": ["Electronic & Media"],
    "Three333": ["Electronic & Media"],
}

NON_DIRECTORY_TERMS = [
    "cookie notice", "privacy policy", "terms and conditions",
    "contact us", "accessibility", "christmas at livat",
    "site map", "sitemap", "legal notice",
]


# ------------------------------------------------------------
# HOMEPAGE SLIDESHOW (5 editorial category slides, every 3s)
# ------------------------------------------------------------
def _slide_asset_uri(filename):
    path = Path(__file__).resolve().parent / "shop_images" / filename
    try:
        raw = path.read_bytes()
        mime = "image/png" if raw.startswith(b"\x89PNG\r\n\x1a\n") else "image/jpeg"
        return f"data:{mime};base64," + base64.b64encode(raw).decode("ascii")
    except OSError:
        return ""


HERO_SLIDE_SECONDS = 3
HERO_UNIFORM_FONT = "'Plus Jakarta Sans', 'Segoe UI', Arial, sans-serif"
HERO_SLIDES = [
    {
        "id": "fashion",
        "label": "Fashion",
        "headline": "Style for Every Season",
        "sub": "Discover contemporary everyday fashion across two floors.",
        "href": "?cat=fashion",
        "accent": "#12182d",
        "badge_bg": "#ffdf00",
        "badge_fg": "#12182d",
        "layout": "single-hero",
        "panels": [
            {
                "src": "https://images.unsplash.com/photo-1760337741510-1a4661e036fa?auto=format&fit=crop&w=3840&h=2700&q=90",
                "pos": "center center",
                "alt": "Four fashion models posing together in contemporary outfits",
            },
        ],
    },
    {
        "id": "electronics",
        "label": "Electronics & Media",
        "headline": "Modern Tech & Media",
        "sub": "Explore the latest connected devices and digital experiences.",
        "href": "?cat=electronics",
        "accent": "#0c1c2e",
        "badge_bg": "#38bdf8",
        "badge_fg": "#091526",
        "layout": "spotlight-single",
        "panels": [
            {
                "src": "https://images.unsplash.com/photo-1588058365815-c96ac30ee30f?auto=format&fit=crop&w=3840&q=90",
                "pos": "center center",
                "alt": "A woman working at a desk with a laptop and smartphone",
            },
        ],
    },
    {
        "id": "sports",
        "label": "Sports",
        "headline": "Built For Active Living",
        "sub": "Everything to keep you moving at every pace.",
        "href": "?cat=sports",
        "accent": "#0c2224",
        "badge_bg": "#34d399",
        "badge_fg": "#081c1e",
        "layout": "mosaic-4",
        "panels": [
            {"src": _img("photo-1461896836934-ffe607ba8211", 1200), "pos": "center 35%"},
            {"src": _img("photo-1534438327276-14e5300c3a48", 1200), "pos": "center center"},
            {"src": _img("photo-1546519638-68e109498ffc", 1200), "pos": "center center"},
            {"src": _img("photo-1517649763962-0c623066013b", 1200), "pos": "center center"},
        ],
    },
    {
        "id": "footwear",
        "label": "Footwear",
        "headline": "Footwear For Everyone",
        "sub": "Step into comfort and style for every occasion.",
        "href": "?cat=footwear",
        "accent": "#1d182b",
        "badge_bg": "#fb923c",
        "badge_fg": "#1e120a",
        "layout": "showcase-single",
        "panels": [
            {
                "src": _slide_asset_uri("slide-footwear-all.jpg") or _img("photo-1608256246200-53e635b5b65f", 1600),
                "pos": "center center",
            },
        ],
    },
    {
        "id": "food",
        "label": "Food & Grocery",
        "headline": "Fresh Flavours & Daily Market",
        "sub": "Great places to meet, dine and pick up daily essentials.",
        "href": "?cat=food",
        "accent": "#231715",
        "badge_bg": "#f472b6",
        "badge_fg": "#240a18",
        "layout": "featured-3",
        "panels": [
            {"src": _img("photo-1495474472287-4d71bcdd2085", 1200), "pos": "center center"},
            {"src": _img("photo-1517248135467-4c7edcad34c4", 1200), "pos": "center center"},
            {"src": _img("photo-1542838132-92c53300491e", 1200), "pos": "center center"},
        ],
    },
]


def build_hero_slideshow():
    """Editorial 5-slide category stage with image-only panels and 3s rotation."""
    slides_html = []
    nav_html = []
    total = len(HERO_SLIDES)
    for index, slide in enumerate(HERO_SLIDES):
        active_cls = " active" if index == 0 else ""
        cat_id = html.escape(slide["id"], quote=True)
        label = html.escape(slide["label"])
        headline = html.escape(slide["headline"])
        sub = html.escape(slide.get("sub", ""))
        badge_bg = html.escape(slide.get("badge_bg", "#ffdf00"), quote=True)
        badge_fg = html.escape(slide.get("badge_fg", "#12182d"), quote=True)
        layout_cls = html.escape(slide.get("layout", "mosaic-4"), quote=True)

        panels_html = []
        for p_idx, panel in enumerate(slide["panels"]):
            src_url = html.escape(panel["src"], quote=True)
            pos = html.escape(panel.get("pos", "center center"), quote=True)
            alt = html.escape(panel.get("alt", label), quote=True)
            panels_html.append(
                f'<div class="ed-tile tile-{p_idx + 1}">'
                f'<img src="{src_url}" alt="{alt}" style="object-position:{pos}" loading="eager" decoding="async">'
                f'</div>'
            )

        slides_html.append(
            f'<div class="ed-slide{active_cls}" data-idx="{index}" data-cat="{cat_id}" style="--slide-accent:{slide["accent"]};--badge-bg:{badge_bg};--badge-fg:{badge_fg}">'
            f'  <div class="ed-left">'
            f'    <div class="ed-left-top">'
            f'      <span class="ed-count">{index + 1:02d} / {total:02d}</span>'
            f'      <span class="ed-badge">{label}</span>'
            f'    </div>'
            f'    <h2 class="ed-title">{headline}</h2>'
            f'    <p class="ed-sub">{sub}</p>'
            f'    <div class="ed-actions">'
            f'      <button class="ed-cta" type="button" data-cat="{cat_id}">Explore {label} <span aria-hidden="true">&#8594;</span></button>'
            f'    </div>'
            f'  </div>'
            f'  <div class="ed-right">'
            f'    <div class="ed-mosaic {layout_cls}">' + "".join(panels_html) + '</div>'
            f'  </div>'
            f'</div>'
        )
        nav_html.append(
            f'<button class="ed-tab{active_cls}" type="button" data-idx="{index}" aria-label="Slide {index + 1}: {label}">'
            f'  <span class="ed-tab-num">{index + 1:02d}</span>'
            f'  <span class="ed-tab-label">{label}</span>'
            f'  <span class="ed-tab-bar"><i></i></span>'
            f'</button>'
        )

    return (
        '<div id="ed-stage" role="region" aria-roledescription="carousel" aria-label="Livat Hammersmith categories">'
        '  <div class="ed-slides">' + "".join(slides_html) + '</div>'
        '  <div class="ed-arrows">'
        '    <button class="ed-arrow" id="ed-prev" type="button" aria-label="Previous slide">&#8592;</button>'
        '    <button class="ed-arrow" id="ed-next" type="button" aria-label="Next slide">&#8594;</button>'
        '  </div>'
        '  <div class="ed-rail">'
        '    <div class="ed-tabs" role="tablist" aria-label="5 category slides">' + "".join(nav_html) + '</div>'
        '  </div>'
        '</div>'
    )


def _get_hero_slideshow_html():
    memo = cache_manager.process_state().setdefault("_runtime_memo", {})
    if "slideshow_html" not in memo:
        memo["slideshow_html"] = build_hero_slideshow()
    return memo["slideshow_html"]


HERO_SLIDESHOW_HTML = ""


# ------------------------------------------------------------
# CSS / DESIGN
# ------------------------------------------------------------
# Geometry shared by the header band, search bar and dropdown.
# Change these in one place to move the whole search area.
st.markdown(
    """
<style>
:root {
    color-scheme: light;
    --band-bg: #f7f3ef;
    --band-line: #e3d8cf;
    --search-left: clamp(170px, 20vw, 300px);
    --search-right: clamp(1rem, 10vw, 180px);
    --search-top: 28px;
    --search-h: 48px;
    --band-h: 88px;
}

html, body, .stApp,
[data-testid="stAppViewContainer"],
[data-testid="stMain"] {
    background-color: #f4f1ea !important;
    background-image:
        radial-gradient(circle at 14% 14%, rgba(255, 223, 0, .14), transparent 36%),
        radial-gradient(circle at 86% 24%, rgba(15, 23, 42, .05), transparent 40%),
        linear-gradient(160deg, #f7f5ef 0%, #efebe2 52%, #f4f2ec 100%) !important;
    background-size: 100% 100%, 100% 100%, 100% 100% !important;
    background-attachment: fixed !important;
}
[data-testid="stMain"],
html,
body,
.stApp,
[data-testid="stAppViewContainer"] {
    scrollbar-width: auto !important;
    scrollbar-color: auto !important;
}
[data-testid="stMain"] {
    overflow-y: scroll !important;
    overflow-x: hidden !important;
}
html::-webkit-scrollbar,
body::-webkit-scrollbar,
.stApp::-webkit-scrollbar,
[data-testid="stAppViewContainer"]::-webkit-scrollbar,
[data-testid="stMain"]::-webkit-scrollbar {
    width: 14px !important;
    height: 14px !important;
    display: block !important;
}
html::-webkit-scrollbar-track,
body::-webkit-scrollbar-track,
.stApp::-webkit-scrollbar-track,
[data-testid="stAppViewContainer"]::-webkit-scrollbar-track,
[data-testid="stMain"]::-webkit-scrollbar-track {
    background: #e2e8f0 !important;
    border-left: 1px solid #cbd5e1 !important;
}
html::-webkit-scrollbar-thumb,
body::-webkit-scrollbar-thumb,
.stApp::-webkit-scrollbar-thumb,
[data-testid="stAppViewContainer"]::-webkit-scrollbar-thumb,
[data-testid="stMain"]::-webkit-scrollbar-thumb {
    background: #1e293b !important;
    border-radius: 999px !important;
    border: 3px solid #e2e8f0 !important;
    min-height: 48px !important;
}
html::-webkit-scrollbar-thumb:hover,
[data-testid="stAppViewContainer"]::-webkit-scrollbar-thumb:hover,
[data-testid="stMain"]::-webkit-scrollbar-thumb:hover {
    background: #0f172a !important;
}

/* Hide Streamlit's own header so our beige band is the header */
[data-testid="stHeader"] {
    display: none !important;
    height: 0 !important;
    min-height: 0 !important;
    overflow: hidden !important;
    pointer-events: none !important;
}

.stApp::before,
.stApp::after {
    content: "";
    position: fixed;
    z-index: 0;
    pointer-events: none;
}
.stApp::before {
    width: clamp(300px, 34vw, 520px);
    height: clamp(300px, 34vw, 520px);
    left: clamp(-220px, -12vw, -120px);
    bottom: clamp(-200px, -11vw, -100px);
    border-radius: 42% 58% 60% 40% / 44% 40% 60% 56%;
    border: 24px solid rgba(13, 148, 136, .16);
    transform: rotate(-18deg);
}
.stApp::after {
    width: clamp(280px, 30vw, 460px);
    height: clamp(280px, 30vw, 460px);
    right: clamp(-190px, -10vw, -90px);
    bottom: clamp(-160px, -9vw, -80px);
    border-radius: 36px;
    border: 18px dashed rgba(16, 42, 56, .12);
    transform: rotate(24deg);
}

[data-testid="stAppViewContainer"] > .main,
[data-testid="stMainBlockContainer"],
.block-container {
    position: relative;
    z-index: 1;
}

.block-container {
    width: 100% !important;
    max-width: 1600px !important;
    min-height: calc(100vh - 1rem);
    padding: calc(var(--band-h) + 1rem) clamp(1.25rem,3.5vw,3.5rem) 2.5rem !important;
}

.section-title {
    font-size: 23px;
    font-weight: 750;
    margin: 28px 0 16px;
    color: #ffffff;
    letter-spacing: -.25px;
}

.result-card {
    border: 1px solid #eee1d8;
    border-radius: 17px;
    overflow: hidden;
    background: #f7f3ef;
    margin-bottom: 8px;
    box-shadow: 0 1px 1px rgba(30,20,10,.02);
}
.result-card { background: #ffffff; height: 100%; }
.result-card img {
    width: 100%;
    height: clamp(145px,13vw,180px);
    object-fit: cover;
    display: block;
}
.result-body { padding: 13px; }
.result-name {
    font-size: 16px; font-weight: 750; margin-bottom: 5px; color: #171717;
}
.result-description {
    font-size: 13px; color: #555; line-height: 1.5; min-height: 38px;
}

.stButton > button, .stLinkButton > a {
    border-radius: 24px !important;
    border: 1px solid #e3d2c5 !important;
    min-height: 42px;
    background: #ffffff !important;
    color: #171717 !important;
}
.stButton > button:hover, .stLinkButton > a:hover {
    border-color: #b79a84 !important;
    background: #faf7f4 !important;
}

/* ---------- Misc ---------- */

@media (max-width: 700px) {
    :root { --band-h: 80px; }
    .block-container { padding-left: 1rem !important; padding-right: 1rem !important; }
    .stApp::before, .stApp::after { opacity: .75; }
}
</style>
""",
    unsafe_allow_html=True,
)


st.markdown(
    """
<style>
/* ---------- New look: soft cards, dark hero, navy + yellow ---------- */
[data-testid="stToolbar"], [data-testid="stDeployButton"], [data-testid="stDecoration"], [data-testid="stStatusWidget"], [data-testid="manage-app-button"], #MainMenu, footer, .viewerBadge_container__r5tak, [class*="viewerBadge"], ._container_gzau3_1, ._profileContainer_gzau3_53, a[href*="streamlit.io"] {
    display: none !important;
    visibility: hidden !important;
    opacity: 0 !important;
    pointer-events: none !important;
}
.stApp::before, .stApp::after { opacity: .12; }

.section-title {
    font-size: 26px; font-weight: 800; color: #102a38; letter-spacing: -.4px; margin: 30px 0 18px;
}
.result-card {
    border: 0; border-radius: 20px; background: #ffffff; overflow: hidden;
    box-shadow: 0 6px 22px rgba(27,27,58,.08); margin-bottom: 10px;
    transition: transform .18s ease, box-shadow .18s ease;
}
.result-card:hover { transform: translateY(-4px); box-shadow: 0 16px 36px rgba(27,27,58,.16); }
.result-card img { height: 170px; }

/* ---------- Original Livat look: photo + logo badge + categories ---------- */
.result-card .card-media { position: relative; line-height: 0; overflow: hidden; }
.result-card .card-image-link { display: block; text-decoration: none; color: inherit; cursor: pointer; }
.result-card .card-media .shop-photo { transition: transform .25s ease; }
.result-card:hover .card-media .shop-photo { transform: scale(1.04); }
.result-card .card-media .shop-photo { height: 170px; }
.result-card:has(.card-media[data-shop]) { background: #f7f3ef; border-radius: 18px; box-shadow: none; }
.result-card:has(.card-media[data-shop]) .result-body { padding: 16px 18px 22px; min-height: 96px; }
.result-card:has(.card-media[data-shop]) .result-name { font-size: 15px; font-weight: 800; margin-bottom: 7px; }
.result-card:has(.card-media[data-shop]) .result-description {
    font-size: 11.5px; color: #171717; font-weight: 600; line-height: 1.5;
}
.result-card .shop-logo-badge {
    position: absolute; top: 12px; left: 12px; width: 52px; height: 52px;
    background: #fff; border-radius: 11px; box-shadow: 0 1px 6px rgba(0,0,0,.18);
    display: flex; align-items: center; justify-content: center; overflow: hidden;
}
.result-card .shop-logo-badge .shop-logo { width: 100%; height: 100%; object-fit: contain; padding: 3px; }
.result-card .shop-wordmark {
    font: 800 11px/1.1 Arial, Helvetica, sans-serif; text-align: center; letter-spacing: -.2px; padding: 4px;
}
.result-body { padding: 16px 16px 14px; }
.result-name { font-size: 17px; font-weight: 700; color: #1b1b3a; margin-bottom: 8px; }
.result-description { font-size: 13px; color: #5c5c6e; line-height: 1.55; }

.stLinkButton > a {
    background: #1b1b3a !important; color: #ffffff !important; border: 0 !important;
    border-radius: 999px !important; font-weight: 600;
}
.stLinkButton > a:hover { background: #ffdf00 !important; color: #1b1b3a !important; }
.stButton > button { border-radius: 999px !important; }

/* ---------- Shopping discovery layout (below the unchanged search widget) ---------- */
.home-shell {
    position: relative; isolation: isolate; margin-top: -64px; padding: 12px 0 42px; overflow: hidden;
    background-image: radial-gradient(rgba(40,36,95,.13) 1px, transparent 1.2px);
    background-size: 18px 18px;
    border-radius: 28px;
}
.home-shell::before, .home-shell::after { content: ""; position: absolute; z-index: -1; pointer-events: none; }
.home-shell::before { left: -112px; top: 190px; width: 230px; height: 360px; border: 28px solid rgba(255,223,0,.35); border-radius: 120px; transform: rotate(26deg); }
.home-shell::after { right: -115px; top: 145px; width: 260px; height: 260px; border: 20px dashed rgba(40,36,95,.17); border-radius: 50%; }
.ambient-designs { position: absolute; inset: 0; z-index: 0; pointer-events: none; overflow: hidden; }
.shadow-ribbon { position: absolute; left: 8%; right: 16%; top: 84px; height: 64px; border-radius: 999px; background: linear-gradient(90deg, rgba(255,223,0,.26), rgba(154,139,238,.22), rgba(40,36,95,.16)); filter: blur(22px); opacity: .72; }
.shadow-ribbon::after { content: ""; position: absolute; inset: 14px 8%; border-top: 2px solid rgba(255,255,255,.72); border-radius: 50%; }
.side-shadow { position: absolute; width: 118px; height: 290px; top: 180px; border-radius: 80px; filter: blur(18px); opacity: .48; }
.side-shadow.left { left: -78px; background: radial-gradient(ellipse at right, rgba(255,223,0,.72), transparent 68%); }
.side-shadow.right { right: -70px; background: radial-gradient(ellipse at left, rgba(139,121,232,.48), transparent 68%); }
.home-shell > :not(.ambient-designs) { position: relative; z-index: 1; }
.day-panel {
    display: inline-flex; align-items: center; gap: 9px; float: right; margin: 3px 0 22px;
    padding: 10px 15px; border: 1px solid rgba(40,36,95,.18); border-radius: 999px; background: #e9e6f5;
    color: #29264e; font-size: clamp(17px, 1.5vw, 22px); font-weight: 750; letter-spacing: -.35px; box-shadow: 0 7px 18px rgba(27,27,58,.08);
}
.day-panel::before { content: ""; width: 8px; height: 8px; border-radius: 50%; background: #ffcb05; box-shadow: 0 0 0 4px #fff5c4; }
.eyebrow { margin: 0 0 10px; color: #ffdf00; font-size: 12px; font-weight: 700; letter-spacing: .13em; text-transform: uppercase; }
.mall-hero {
    clear: both; position: relative; display: grid; grid-template-columns: .9fr 1.1fr; align-items: center; gap: clamp(20px, 4vw, 60px);
    min-height: clamp(410px, 48vw, 560px); border-radius: 28px; overflow: hidden;
    background-color: #e9e6f5;
    background-image: linear-gradient(135deg, transparent 0 47%, rgba(255,255,255,.58) 47% 49%, transparent 49% 100%),
                      radial-gradient(circle at 7% 88%, rgba(255,223,0,.72) 0 46px, transparent 47px);
    box-shadow: 0 18px 46px rgba(40,36,95,.14); margin: 0 clamp(126px, 9vw, 145px) 34px; padding: clamp(28px, 4vw, 58px);
}
.mall-hero::before { content: none; }
.mall-copy { display: flex; flex-direction: column; justify-content: center; color: #28245f; }
.mall-copy .eyebrow { color: #605c91; }
.mall-copy h2 { margin: 0; max-width: 520px; font-size: clamp(32px, 4.2vw, 54px); line-height: 1.03; letter-spacing: -1.7px; }
.mall-copy p { max-width: 450px; margin: 18px 0 0; color: #56516f; font-size: 15px; line-height: 1.65; }
.mall-copy .mall-pill { display: none; }
.shop-cta { display: inline-flex; align-items: center; width: max-content; margin-top: 25px; padding: 12px 17px; border-radius: 999px; background: #ffdf00; color: #1b1b3a !important; text-decoration: none; font-size: 13px; font-weight: 750; transition: transform .18s ease, background .18s ease; }
.shop-cta:hover { transform: translateY(-2px); background: #fff; }
.shopping-gallery { position: relative; display: grid; grid-template-columns: 1fr 1fr; grid-template-rows: 155px 155px; gap: 13px; }
.shopping-photo { display: block; width: 100%; height: 100%; border-radius: 28px 12px 28px 12px; object-fit: cover; box-shadow: 0 14px 28px rgba(40,36,95,.19); border: 5px solid rgba(255,255,255,.58); }
.shopping-photo:first-child { grid-row: 1 / span 2; min-height: 323px; border-radius: 56px 16px 56px 16px; }
.shopping-photo:nth-child(2) { transform: translateY(-10px) rotate(2deg); }
.shopping-photo:nth-child(3) { transform: translateX(10px) rotate(-2deg); }
.shopping-gallery::after { content: ""; position: absolute; z-index: 2; top: -24px; left: -24px; width: 80px; height: 80px; border: 12px solid rgba(40,36,95,.20); border-radius: 50%; pointer-events: none; }
.fun-stickers { position: absolute; z-index: 4; top: 20px; right: clamp(24px, 4vw, 58px); display: flex; align-items: flex-start; gap: 9px; pointer-events: none; }
.fun-sticker { display: grid; place-items: center; width: 54px; height: 54px; border-radius: 18px; background: #ffdf00; color: #28245f; font-size: 26px; box-shadow: 0 8px 16px rgba(40,36,95,.17); transform: rotate(-8deg); }
.fun-sticker:nth-child(2) { width: 42px; height: 42px; margin-top: 27px; border-radius: 50%; background: #ffffff; color: #f0a900; font-size: 25px; transform: rotate(12deg); }
.fun-sticker:nth-child(3) { width: auto; height: 34px; margin-top: 4px; padding: 0 12px; border-radius: 999px; background: #28245f; color: #ffffff; font-size: 11px; font-weight: 800; letter-spacing: .08em; transform: rotate(6deg); }
.discover-head { display: flex; align-items: end; justify-content: space-between; gap: 20px; margin-bottom: 18px; }
.discover-head h2 { margin: 0; color: #ffffff; font-size: 30px; letter-spacing: -.8px; }
.discover-head p { margin: 0; color: rgba(255,255,255,.72); font-size: 14px; }
.discover-card { position: relative; display: block; min-height: 270px; padding: 24px; border-radius: 22px; overflow: hidden; color: #fff !important; text-decoration: none; background-size: cover; background-position: center; isolation: isolate; transition: transform .2s ease, box-shadow .2s ease; }
.discover-card:hover { transform: translateY(-5px); box-shadow: 0 16px 28px rgba(27,27,58,.18); }
.discover-card::before { content: ""; position: absolute; inset: 0; z-index: -1; background: linear-gradient(180deg, rgba(19,17,48,.04) 18%, rgba(19,17,48,.92) 100%); }
.discover-card .card-tag { display: inline-block; padding: 6px 10px; border-radius: 999px; background: rgba(255,255,255,.18); backdrop-filter: blur(8px); font-size: 11px; font-weight: 700; letter-spacing: .08em; text-transform: uppercase; }
.discover-card h3 { position: absolute; bottom: 43px; left: 24px; right: 24px; margin: 0; font-size: 24px; line-height: 1.1; letter-spacing: -.5px; }
.discover-card .card-link { position: absolute; bottom: 20px; left: 24px; font-size: 13px; font-weight: 700; color: #ffdf00; }
.shop-note { display: flex; align-items: center; gap: 9px; margin-top: 20px; color: rgba(255,255,255,.72); font-size: 13px; }
.shop-note::before { content: ""; width: 28px; height: 1px; background: #ffcb05; }
/* The homepage intentionally uses one hero image only: no category options. */
.shop-cta, .mall-copy .mall-pill, .discover-head, .discover-card, .shop-note { display: none !important; }

/* Reusable shopping-decoration system: visual only, never blocks interaction. */
.shopping-decorations { pointer-events: none; user-select: none; }
.decor-strip { clear: both; position: relative; z-index: 1; display: flex; align-items: center; justify-content: space-between; gap: 18px; min-height: 126px; margin: 0 clamp(1rem, 5vw, 5rem) 18px; padding: 16px clamp(18px, 3vw, 38px); border: 1px solid rgba(255,255,255,.62); border-radius: 26px; background: linear-gradient(100deg, rgba(255,255,255,.30), rgba(255,255,255,.12)); box-shadow: 0 16px 32px rgba(54,47,111,.07), inset 0 1px 0 rgba(255,255,255,.8); overflow: hidden; }
.decor-strip::before { content: ""; position: absolute; inset: 0; background-image: radial-gradient(rgba(40,36,95,.16) 1px, transparent 1.3px); background-size: 16px 16px; mask-image: linear-gradient(90deg, transparent, #000 16%, #000 84%, transparent); }
.decor-item { position: relative; z-index: 1; display: flex; align-items: center; justify-content: center; flex: 0 0 auto; border: 1px solid rgba(255,255,255,.78); background: rgba(255,255,255,.55); box-shadow: 0 9px 18px rgba(54,47,111,.12); backdrop-filter: blur(10px); }
.decor-icon { width: 60px; height: 60px; border-radius: 20px; color: #28245f; }
.decor-icon.yellow { background: #ffdf00; }
.decor-icon.lilac { background: #d9d2ff; }
.decor-icon.white { background: rgba(255,255,255,.76); }
.decor-icon svg { width: 30px; height: 30px; fill: none; stroke: currentColor; stroke-width: 1.8; stroke-linecap: round; stroke-linejoin: round; }
.decor-promo { min-width: 142px; padding: 12px 17px; border-radius: 18px; color: #28245f; font-size: 12px; font-weight: 800; line-height: 1.1; letter-spacing: .04em; text-transform: uppercase; }
.decor-promo small { display: block; margin-top: 5px; color: #6d6791; font-size: 10px; font-weight: 650; letter-spacing: 0; text-transform: none; }
.decor-promo.yellow { background: #ffdf00; }
.decor-promo.purple { background: #28245f; color: #fff; }
.decor-promo.purple small { color: #dcd8ff; }
.float-one { animation: decor-float 5s ease-in-out infinite; }
.float-two { animation: decor-float 6s ease-in-out -2s infinite; }
.float-three { animation: decor-float 5.5s ease-in-out -3s infinite; }
@keyframes decor-float { 0%, 100% { transform: translateY(0) rotate(0); } 50% { transform: translateY(-7px) rotate(2deg); } }
@media (prefers-reduced-motion: reduce) {
    .float-one, .float-two, .float-three { animation: none; }
}

.side-decor { position: absolute; z-index: 2; display: grid; gap: 14px; width: 106px; pointer-events: none; }
.side-decor.left { left: 16px; top: 286px; }
.side-decor.right { right: 16px; top: 272px; }
.side-card { display: grid; place-items: center; min-height: 94px; padding: 10px; border: 1px solid rgba(255,255,255,.8); border-radius: 26px 14px 26px 14px; background: rgba(255,255,255,.46); box-shadow: 0 14px 26px rgba(54,47,111,.12); backdrop-filter: blur(9px); }
.side-card svg { width: 42px; height: 42px; fill: none; stroke: #28245f; stroke-width: 1.7; stroke-linecap: round; stroke-linejoin: round; }
.side-card.yellow { background: rgba(255,223,0,.82); }
.side-card.purple { background: rgba(217,210,255,.72); }
.side-card .mini-label { color: #28245f; font-size: 9px; font-weight: 850; letter-spacing: .1em; text-transform: uppercase; }
@media (max-width: 700px) {
    .day-panel { margin-bottom: 16px; }
    .mall-hero { grid-template-columns: 1fr; gap: 26px; min-height: 0; margin-left: 0; margin-right: 0; }
    .mall-copy { min-height: 0; }
    .shopping-gallery { grid-template-rows: 130px 130px; }
    .shopping-photo:first-child { min-height: 273px; }
    .fun-stickers { top: 14px; right: 18px; transform: scale(.82); transform-origin: top right; }
    .discover-head { display: block; }
    .discover-head p { margin-top: 7px; }
    .decor-strip { min-height: 92px; margin: 0 0 16px; padding: 12px 14px; gap: 9px; border-radius: 20px; }
    .decor-strip .decor-promo, .decor-strip .decor-item:nth-of-type(4) { display: none; }
    .decor-icon { width: 48px; height: 48px; border-radius: 16px; }
    .decor-icon svg { width: 24px; height: 24px; }
    .side-decor { display: none; }
}

@media (min-width: 701px) and (max-width: 1180px) {
    .side-decor { display: none; }
    .mall-hero { margin-left: 0; margin-right: 0; }
    .decor-strip { margin-left: 1.5rem; margin-right: 1.5rem; }
}

/* Hero slideshow: one slide every 3 seconds, crossfade, pure CSS */
.hero-slideshow { position: relative; z-index: 1; width: 100%; height: clamp(300px, 34vw, 430px); overflow: hidden; border-radius: 56px 16px 56px 16px; border: 5px solid rgba(255,255,255,.58); box-shadow: 0 14px 28px rgba(40,36,95,.19); background: #28245f; }
.hs-slide { position: absolute; inset: 0; opacity: 0; }
.hs-panel { position: absolute; top: 0; bottom: 0; overflow: hidden; }
.hs-panel img { width: 100%; height: 100%; object-fit: cover; display: block; }
.hs-slide::after { content: ""; position: absolute; inset: auto 0 0 0; height: 55%; background: linear-gradient(0deg, rgba(25,22,60,.82), transparent); pointer-events: none; }
.hs-tag { position: absolute; z-index: 2; left: 26px; bottom: 34px; right: 26px; display: flex; flex-direction: column; align-items: flex-start; gap: 7px; color: #fff; text-shadow: 0 2px 12px rgba(0,0,0,.45); }
.hs-tag strong { font-size: clamp(17px, 2vw, 26px); letter-spacing: -.5px; }
.hs-label { padding: 5px 12px; border-radius: 999px; background: #ffdf00; color: #28245f; font-size: 11px; font-weight: 800; letter-spacing: .12em; text-transform: uppercase; text-shadow: none; }
.hs-chips { display: flex; flex-wrap: wrap; gap: 6px; }
.hs-chips em { padding: 4px 10px; border-radius: 999px; background: rgba(255,255,255,.93); color: #28245f; font-size: 11px; font-style: normal; font-weight: 700; text-shadow: none; }
.hs-dots { position: absolute; z-index: 3; right: 22px; bottom: 16px; display: flex; gap: 7px; }
.hs-dots i { width: 8px; height: 8px; border-radius: 8px; background: rgba(255,255,255,.55); }
@keyframes hs-fade { 0% { opacity: 0; } 2.2% { opacity: 1; } 16.67% { opacity: 1; } 18.9% { opacity: 0; } 100% { opacity: 0; } }
@keyframes hs-dot { 0% { width: 26px; background: #ffdf00; } 16.66% { width: 26px; background: #ffdf00; } 16.67% { width: 8px; background: rgba(255,255,255,.55); } 100% { width: 8px; background: rgba(255,255,255,.55); } }
@media (max-width: 700px) { .hero-slideshow { height: 260px; border-radius: 36px 14px 36px 14px; } .hs-tag { left: 16px; bottom: 30px; } }
</style>
""",
    unsafe_allow_html=True,
)


# ------------------------------------------------------------
# LOAD SCRAPED CSV DATA
# ------------------------------------------------------------
DATA_COLUMNS = ["title", "url", "content", "content_status"]


# Browser-scraped shop pages (run scrape_shop_pages_browser.py to create it).
SHOP_BROWSER_FILE = config.BROWSER_RESTAURANT_FILE.with_name(
    "livli_shop_pages_browser.csv"
)


def _read_search_csv():
    """Read and clean the CSV file. No caching here (see load_data)."""
    cols = DATA_COLUMNS

    if not os.path.exists(DATA_FILE):
        return pd.DataFrame(columns=cols)

    data = pd.read_csv(DATA_FILE).fillna("")

    for col in cols:
        if col not in data.columns:
            data[col] = ""
        data[col] = data[col].astype(str)

    data = data[data["title"].str.strip().ne("")]
    data = data.drop_duplicates(subset=["url"], keep="first")

    for browser_file in (config.BROWSER_RESTAURANT_FILE, SHOP_BROWSER_FILE):
        if browser_file.exists():
            browser_data = pd.read_csv(browser_file).fillna("")
            data = merge_browser_data.attach_browser_details(data, browser_data)

    return data.reset_index(drop=True)


def _frame_to_payload(frame):
    return {"columns": list(frame.columns), "rows": frame.values.tolist()}


def _frame_from_payload(payload):
    return pd.DataFrame(payload["rows"], columns=payload["columns"])


def load_data():
    """Latest CSV rows, served from process memo / Redis when possible.

    The key contains the CSV's modified-time and size. When the refresh
    pipeline replaces the file, the app asks for a NEW key and reads the new
    CSV at once (no restart). If Redis is not available the CSV is simply read
    directly. If the CSV cannot be read, the last good copy in Redis is used.
    """
    before = (
        cache_manager.file_signature(DATA_FILE),
        cache_manager.file_signature(config.BROWSER_RESTAURANT_FILE),
        cache_manager.file_signature(SHOP_BROWSER_FILE),
    )
    name = (
        f"data:sig:{before[0][0]}:{before[0][1]}:"
        f"business:{before[1][0]}:{before[1][1]}:"
        f"shops:{before[2][0]}:{before[2][1]}"
    )
    cache = redis_cache.get_cache()
    payload = cache.get_json(name)
    if payload is not None:
        try:
            return _frame_from_payload(payload)
        except Exception:
            cache.delete(name)  # damaged entry: rebuild it below

    try:
        frame = governance.RetryBudget(max_attempts=2, base_delay=0.05).run(
            _read_search_csv, retry_exceptions=(OSError,)
        )
    except Exception:
        log_event("data_load_failed")
        payload = cache.get_json("data:last_good")
        if payload is not None:
            return _frame_from_payload(payload)
        return pd.DataFrame(columns=DATA_COLUMNS)

    payload = _frame_to_payload(frame)
    # Only cache if the file did not change while it was being read.
    current = (
        cache_manager.file_signature(DATA_FILE),
        cache_manager.file_signature(config.BROWSER_RESTAURANT_FILE),
        cache_manager.file_signature(SHOP_BROWSER_FILE),
    )
    if current == before:
        cache.set_json(name, payload, config.CSV_CACHE_TTL_SECONDS)
        if not frame.empty:
            cache.set_json("data:last_good", payload, config.LAST_GOOD_TTL_SECONDS)
    return frame


# ------------------------------------------------------------
# HELPER FUNCTIONS
# ------------------------------------------------------------
def norm(value):
    """Convert text into lowercase searchable words."""
    text = str(value).lower().replace("'", "").replace("\u2019", "")
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def title_of(row):
    title = str(row.get("title", "")).strip()
    if title:
        return title
    return (
        str(row.get("url", "")).rstrip("/").split("/")[-1]
        .replace("-", " ").title()
    )


VALID_PATHS = [
    "/shops/", "/eat-and-drink/", "/restaurants/", "/food-and-drink/",
    "/services/", "/offers", "/events", "/whats-on", "/what-s-on",
    "/news",
]


def is_directory_page(row):
    title = norm(title_of(row))
    url = str(row.get("url", "")).lower()

    if any(norm(term) in title for term in NON_DIRECTORY_TERMS):
        return False

    if any(
        term in url
        for term in ["cookie", "privacy", "contact", "terms",
                     "accessibility", "sitemap"]
    ):
        return False

    return any(path in url for path in VALID_PATHS)


def main_category(row):
    url = str(row.get("url", "")).lower()
    title = norm(title_of(row))

    if any(p in url for p in ["/eat-and-drink/", "/restaurants/", "/food-and-drink/"]):
        return "Food & Drink"

    if any(p in url for p in ["/offers", "/events", "/whats-on", "/what-s-on"]):
        return "Offers & Events"

    if "/news" in url:
        return "News"

    if "/services/" in url or "/service/" in url:
        return "Services"

    if "/shops/" in url:
        return "Shops"

    if any(
        name in title
        for name in ["costa coffee", "wasabi", "chamber 9", "ikea restaurant"]
    ):
        return "Food & Drink"

    return "Shops"


def shop_categories(title):
    title_normalized = norm(title)
    for known_name, categories in KNOWN_SHOP_CATEGORIES.items():
        if norm(known_name) == title_normalized:
            return categories
    return ["Other"]


def _has_any(text, terms, exact=()):
    """True if a WORD in `text` starts with one of `terms` ('tea' no longer
    matches 'steak'). Terms listed in `exact` must match the whole word."""
    for word in text.split():
        for term in terms:
            if word == term or (term not in exact and word.startswith(term)):
                return True
    return False


def food_subcategory(title, content=""):
    text = norm(title + " " + content)
    if _has_any(text, ["costa", "coffee", "cafe", "caf", "espresso", "latte"]):
        return "Coffee"
    if _has_any(text, ["tea"], exact=["tea"]) or "teas" in text.split():
        return "Tea"
    if _has_any(text, ["juice", "smoothie"]):
        return "Juice"
    return "Food"


def service_subcategory(title, content=""):
    text = norm(title + " " + content)
    if _has_any(text, ["bank", "financial", "atm"], exact=["atm"]):
        return "Banking"
    if _has_any(text, ["mobile", "phone", "technology", "telecom"]):
        return "Mobile & Technology"
    if _has_any(text, ["health", "optical", "optician", "pharmacy", "wellness"]):
        return "Health & Optical"
    return "Community & Other Services"


def event_subcategory(title, content=""):
    text = norm(title + " " + content)
    if _has_any(text, ["offer", "discount", "sale", "promotion", "deal"]):
        return "Offers"
    if _has_any(text, ["event", "festival", "workshop", "celebration"]):
        return "Events"
    return "What's On"


def image_for(title, category):
    title_normalized = norm(title)

    for name, image_url in SHOP_IMAGES.items():
        if norm(name) == title_normalized:
            return image_url

    if category == "Food & Drink":
        return FOOD_IMAGES[food_subcategory(title)]
    if category == "Services":
        return SERVICE_IMAGES[service_subcategory(title)]
    if category in ("Offers & Events", "News"):
        return EVENT_IMAGES[event_subcategory(title)]

    return SHOP_CATEGORY_IMAGES.get(
        shop_categories(title)[0], SHOP_CATEGORY_IMAGES["Other"]
    )


# ------------------------------------------------------------
# OFFLINE FALLBACK ILLUSTRATIONS
# If a remote photo fails to load, the card shows one of these built-in
# SVG scenes (no network needed), matched to what the shop really sells.
# ------------------------------------------------------------
def _svg_uri(body, bg):
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 700 420">'
        f'<rect width="700" height="420" fill="{bg}"/>{body}</svg>'
    )
    return "data:image/svg+xml;utf8," + urllib.parse.quote(svg)


_GROCERY_SVG = _svg_uri(
    # shelves
    '<rect x="40" y="70" width="620" height="12" fill="#8d6e63"/>'
    '<rect x="40" y="190" width="620" height="12" fill="#8d6e63"/>'
    '<rect x="40" y="310" width="620" height="12" fill="#8d6e63"/>'
    # top shelf: boxes + bottles
    '<rect x="70" y="20" width="60" height="50" rx="4" fill="#e53935"/>'
    '<rect x="140" y="30" width="55" height="40" rx="4" fill="#fb8c00"/>'
    '<rect x="215" y="14" width="32" height="56" rx="8" fill="#43a047"/>'
    '<rect x="260" y="14" width="32" height="56" rx="8" fill="#1e88e5"/>'
    '<rect x="330" y="26" width="70" height="44" rx="4" fill="#fdd835"/>'
    '<rect x="420" y="20" width="60" height="50" rx="4" fill="#8e24aa"/>'
    '<rect x="500" y="30" width="55" height="40" rx="4" fill="#00acc1"/>'
    '<rect x="575" y="14" width="32" height="56" rx="8" fill="#e53935"/>'
    # middle shelf: fruit
    '<circle cx="100" cy="162" r="28" fill="#e53935"/><circle cx="165" cy="166" r="24" fill="#fb8c00"/>'
    '<circle cx="230" cy="164" r="26" fill="#fdd835"/><circle cx="300" cy="166" r="24" fill="#7cb342"/>'
    '<circle cx="375" cy="162" r="28" fill="#e53935"/><circle cx="445" cy="166" r="24" fill="#fb8c00"/>'
    '<circle cx="515" cy="164" r="26" fill="#fdd835"/><circle cx="585" cy="166" r="24" fill="#7cb342"/>'
    # bottom shelf: bread + cans
    '<ellipse cx="110" cy="285" rx="46" ry="22" fill="#d4a15f"/><ellipse cx="205" cy="285" rx="46" ry="22" fill="#c68b45"/>'
    '<rect x="290" y="250" width="40" height="60" rx="5" fill="#ef5350"/><rect x="340" y="250" width="40" height="60" rx="5" fill="#42a5f5"/>'
    '<rect x="390" y="250" width="40" height="60" rx="5" fill="#66bb6a"/><rect x="440" y="250" width="40" height="60" rx="5" fill="#ffa726"/>'
    '<rect x="510" y="244" width="110" height="66" rx="6" fill="#ec7a1c"/>'
    '<text x="565" y="285" font-family="Arial" font-size="20" font-weight="700" fill="#fff" text-anchor="middle">FRESH</text>'
    '<text x="350" y="395" font-family="Arial" font-size="26" font-weight="700" fill="#5d4037" text-anchor="middle">Groceries &amp; fresh food</text>',
    "#fff3e0",
)

_HOME_SVG = _svg_uri(
    # wall + floor
    '<rect y="300" width="700" height="120" fill="#d7c4a8"/>'
    # window
    '<rect x="470" y="50" width="150" height="150" rx="6" fill="#bbdefb" stroke="#fff" stroke-width="8"/>'
    '<line x1="545" y1="50" x2="545" y2="200" stroke="#fff" stroke-width="6"/>'
    '<line x1="470" y1="125" x2="620" y2="125" stroke="#fff" stroke-width="6"/>'
    # frames on wall
    '<rect x="90" y="70" width="70" height="90" fill="#fff" stroke="#8d6e63" stroke-width="5"/>'
    '<rect x="105" y="90" width="40" height="50" fill="#ffca28"/>'
    '<rect x="180" y="90" width="90" height="60" fill="#fff" stroke="#8d6e63" stroke-width="5"/>'
    '<rect x="195" y="105" width="60" height="30" fill="#0058a3"/>'
    # sofa
    '<rect x="150" y="230" width="300" height="80" rx="14" fill="#0058a3"/>'
    '<rect x="130" y="205" width="60" height="105" rx="14" fill="#004a87"/>'
    '<rect x="410" y="205" width="60" height="105" rx="14" fill="#004a87"/>'
    '<rect x="190" y="212" width="110" height="50" rx="10" fill="#1976d2"/>'
    '<rect x="300" y="212" width="110" height="50" rx="10" fill="#1976d2"/>'
    '<rect x="160" y="310" width="12" height="22" fill="#5d4037"/><rect x="430" y="310" width="12" height="22" fill="#5d4037"/>'
    # table + plant
    '<rect x="510" y="280" width="110" height="12" rx="4" fill="#a1887f"/>'
    '<rect x="520" y="292" width="10" height="46" fill="#8d6e63"/><rect x="600" y="292" width="10" height="46" fill="#8d6e63"/>'
    '<rect x="540" y="250" width="34" height="30" rx="4" fill="#fdd835"/>'
    '<ellipse cx="557" cy="238" rx="22" ry="16" fill="#43a047"/>'
    # lamp
    '<rect x="58" y="190" width="6" height="140" fill="#6d4c41"/><path d="M30 190 L92 190 L76 150 L46 150 Z" fill="#ffca28"/>'
    '<text x="350" y="395" font-family="Arial" font-size="26" font-weight="700" fill="#4e342e" text-anchor="middle">Furniture, home &amp; decor</text>',
    "#fff8e1",
)

_STORE_SVG = _svg_uri(
    '<rect x="120" y="150" width="460" height="200" fill="#fff"/>'
    '<path d="M100 150 L120 80 L580 80 L600 150 Z" fill="#28245f"/>'
    '<rect x="150" y="190" width="150" height="110" fill="#e3f2fd"/>'
    '<rect x="320" y="190" width="100" height="160" fill="#c5cae9"/>'
    '<rect x="440" y="190" width="110" height="110" fill="#e3f2fd"/>'
    '<text x="350" y="395" font-family="Arial" font-size="26" font-weight="700" fill="#28245f" text-anchor="middle">Livat Hammersmith</text>',
    "#ede7f6",
)

# Which built-in scene suits which shop / category (used only if the photo fails).
_BLANK_SHOP_SVG = _svg_uri("", "#ffffff")

SHOP_FALLBACK_SCENES = {
    "jd sports": SHOP_IMAGES["JD Sports"],
    "sainsburys": _GROCERY_SVG,
    "lidl": _GROCERY_SVG,
    "lidl 1": _GROCERY_SVG,
    "ikea": _HOME_SVG,
    "ikea restaurant": _HOME_SVG,
}
CATEGORY_FALLBACK_SCENES = {
    "Grocery": _GROCERY_SVG,
    "Home & Decor": _HOME_SVG,
}

# Known-working generic fallback photo (kept for backwards compatibility).
IMAGE_FALLBACK_URL = _img("photo-1542838132-92c53300491e", 600)


def fallback_image_for(title, category):
    """Pick an offline illustration that matches what the shop sells."""
    scene = SHOP_FALLBACK_SCENES.get(norm(title))
    if scene:
        return scene
    if category == "Shops":
        first_category = shop_categories(title)[0]
        if first_category in CATEGORY_FALLBACK_SCENES:
            return CATEGORY_FALLBACK_SCENES[first_category]
    return _STORE_SVG


# ------------------------------------------------------------
# ORIGINAL-WEBSITE LOOK: shop photo + brand-logo badge + category line
# ------------------------------------------------------------
SHOP_IMAGE_DIR = Path(__file__).resolve().parent / "shop_images"

# Storefront / editorial cover photos saved from the original Livat website.
ORIGINAL_SHOP_PHOTOS = {
    norm(name): filename
    for name, filename in {
        "Atelier100": "atelier100.jpg",
        "Bluebird - 1": "bluebird-1.jpg",
        "Clarks": "clarks.jpg",
        "EE": "ee.jpg",
        "Foot Locker": "foot-locker.jpg",
        "Frame": "frame.jpg",
        "H&M": "h-and-m.jpg",
        "IKEA": "ikea.jpg",
        "Library of Things": "library-of-things.jpg",
        "Lidl": "lidl.jpg",
        "Lidl-1": "lidl-1.jpg",
        "Metro Bank": "metro-bank.jpg",
        "NatWest Bank": "natwest-bank.jpg",
        "O2": "o2.jpg",
        "Primark": "primark.jpg",
        "Sainsbury’s": "sainsburys.jpg",
        "Santander": "santander.jpg",
        "Sook": "sook.jpg",
        "Specsavers": "specsavers.jpg",
        "The Fragrance Shop": "the-fragrance-shop.jpg",
        "Three": "three.jpg",
        "Three333": "three.jpg",
        "Chamber 9": "chamber-9.jpg",
        "IKEA Restaurant": "ikea-restaurant.jpg",
        "Wasabi": "wasabi.jpg",
    }.items()
}

# Brand logo badges saved from the original Livat website: (remote URL, local file).
SHOP_LOGOS = {
    norm(name): value
    for name, value in {
        "Atelier100": (
            "https://images.ctfassets.net/vy8x7x5kxmef/5fJYyO6nHVXVrLMoctFbnR/"
            "2463933cd4ce014c8bb9712669bfccb2/Hammersmith_store_atelier100_cover.jpg?q=85",
            "logo-atelier100.jpg",
        ),
        "Bluebird - 1": (
            "https://images.ctfassets.net/vy8x7x5kxmef/6VH7vVqPqi68ybMzORVVJc/"
            "08fb2c852837ab8b24db6e0007c3cf6e/logo_bluebird_2019.jpg?q=85",
            "logo-bluebird-1.jpg",
        ),
        "Clarks": (
            "https://images.ctfassets.net/vy8x7x5kxmef/1YwfAtYR8tYMt1QmOlFaDx/"
            "86e8e2bb052b9f9902aeb3cf9129396d/clarks_logo_800x800.jpg?q=85",
            "logo-clarks.jpg",
        ),
        "EE": (
            "https://images.ctfassets.net/vy8x7x5kxmef/2AWrAIh6eYPnQsXnbfgQK4/"
            "0af3e9fdb92231b11474f9972c569b89/ee_logo_800x800.jpg?q=85",
            "logo-ee.jpg",
        ),
        "Foot Locker": (
            "https://images.ctfassets.net/vy8x7x5kxmef/7jKhA4DzbQn9T7tiGOkuJZ/"
            "89acff6cb7f3b7e3925d211622cf2572/footlocker_logo_800x800.jpg?q=85",
            "logo-foot-locker.jpg",
        ),
        "Frame": (
            "https://images.ctfassets.net/vy8x7x5kxmef/kt199R6BjrWQIsFWjxMvK/"
            "2bcf07fb8eb61282513d03bd72a83c3a/frame_logo_800x800.jpg?q=85",
            "logo-frame.jpg",
        ),
        "H&M": (
            "https://images.ctfassets.net/vy8x7x5kxmef/40JL4eSIJjQawX0wuY1RAl/"
            "ad9b71e9ccfed2b46f324c63dcc99ece/hm_logo_800x800.jpg?q=85",
            "logo-h-and-m.jpg",
        ),
        "IKEA": (
            "https://images.ctfassets.net/vy8x7x5kxmef/25xA0M2TAflOcw7rwGsAj0/"
            "5452e91c1144f9a824110ce52d712a76/IKEA_1000x1000.jpg?q=85",
            "logo-ikea.jpg",
        ),
        "JD Sports": (
            "https://images.ctfassets.net/vy8x7x5kxmef/7kdAdzeWBq7HLVeR5nCyMd/"
            "b6af2c74ed0a69d936f520f40e835d85/JD_Sports_Logo.jpg?q=85",
            "logo-jd-sports.jpg",
        ),
        "Library of Things": (
            "https://images.ctfassets.net/vy8x7x5kxmef/3Ybc00vNrl2mAPpfLBVarB/"
            "c999bb0ef5959dd1b17b33546afc1075/LOT_-_Logo.png?q=85",
            "logo-library-of-things.png",
        ),
        "Lidl": (
            "https://images.ctfassets.net/vy8x7x5kxmef/34bER43MoWc825xipKOaT/"
            "e677e41d32f27e1a88d8efc2308dd0e3/lidl_logo_800x800.jpg?q=85",
            "logo-lidl.jpg",
        ),
        "Lidl-1": (
            "https://images.ctfassets.net/vy8x7x5kxmef/34bER43MoWc825xipKOaT/"
            "e677e41d32f27e1a88d8efc2308dd0e3/lidl_logo_800x800.jpg?q=85",
            "logo-lidl.jpg",
        ),
        "Metro Bank": (
            "https://images.ctfassets.net/vy8x7x5kxmef/3JqO81hrqeoU2WxiWBahwi/"
            "092848b00d6d31182d62c5d6de84ca12/metrobank_logo_800x800.jpg?q=85",
            "logo-metro-bank.jpg",
        ),
        "NatWest Bank": (
            "https://images.ctfassets.net/vy8x7x5kxmef/fSv0X8FPvlafFfXiNTSZZ/"
            "1c587f5ddb1337727059a93d4094425e/natwest_bank_logo_800x800.jpg?q=85",
            "logo-natwest-bank.jpg",
        ),
        "O2": (
            "https://images.ctfassets.net/vy8x7x5kxmef/4I0cVUA8l3TtlF0BADDBFP/"
            "322716b17ed1a9882bce896a7b096cae/o2_logo800x800.jpg?q=85",
            "logo-o2.jpg",
        ),
        "Primark": (
            "https://images.ctfassets.net/vy8x7x5kxmef/6HCf4PzFXCM87nZYQDOAsp/"
            "73b0864117c19575a213714ddae42c8a/primark_logo_800x800.jpg?q=85",
            "logo-primark.jpg",
        ),
        "Sainsbury’s": (
            "https://images.ctfassets.net/vy8x7x5kxmef/6So7E3wXxWGiULbhs0BTPE/"
            "df59efbd00cb2cb9405b66c659d73d3e/sainsburys_logo_800x800.jpg?q=85",
            "logo-sainsburys.jpg",
        ),
        "Santander": (
            "https://images.ctfassets.net/vy8x7x5kxmef/7HF9VzglFXjLsYtbHyR015/"
            "16e6154da4ae0a9845c141bcdf231906/santander_logo_800x800.jpg?q=85",
            "logo-santander.jpg",
        ),
        "Sook": (
            "https://images.ctfassets.net/vy8x7x5kxmef/6rkIgWqKMgVlTmSF9sKHCn/"
            "9ee584222d3f7c090afd63e86f1b350b/sook_logo_800x800.jpg?q=85",
            "logo-sook.jpg",
        ),
        "Specsavers": (
            "https://images.ctfassets.net/vy8x7x5kxmef/2H7LKEyxQeFYzxVVGFRlIV/"
            "46f6c532f77de788990ff198470d2870/specsavers_logo_800x800.jpg?q=85",
            "logo-specsavers.jpg",
        ),
        "The Fragrance Shop": (
            "https://images.ctfassets.net/vy8x7x5kxmef/59RQyKNXHIz6mz2tDzlLUI/"
            "1c0826ce94cce91a41d1aeba2ed6aa57/TFS-20Logo.jpg?q=85",
            "logo-the-fragrance-shop.jpg",
        ),
        "Three": (
            "https://images.ctfassets.net/vy8x7x5kxmef/4okfPyh8c8kEzkSTehi1Kk/"
            "a0befdf13441271c91e8c0212663012b/Global_Brand_Three3_logo_392x392.jpg?q=85",
            "logo-three.jpg",
        ),
        "Three333": (
            "https://images.ctfassets.net/vy8x7x5kxmef/4okfPyh8c8kEzkSTehi1Kk/"
            "a0befdf13441271c91e8c0212663012b/Global_Brand_Three3_logo_392x392.jpg?q=85",
            "logo-three.jpg",
        ),
        "Chamber 9": (
            "https://images.ctfassets.net/vy8x7x5kxmef/72lGL5tq9Fgm8wbzQgAqhd/"
            "7480de344ecd1f8aabf7a6251b86fae3/Screenshot_2025-06-17_153900.png?q=85",
            "logo-chamber-9.png",
        ),
        "IKEA Restaurant": (
            "https://images.ctfassets.net/vy8x7x5kxmef/7poxUqt7vsQL4DtQ10Q07j/"
            "796301930e06ad58abb3a3111008b94a/Global_Brand_IKEA_logo.jpg?q=85",
            "logo-ikea-restaurant.jpg",
        ),
        "Wasabi": (
            "https://images.ctfassets.net/vy8x7x5kxmef/2VqQopVgsgRHt6fDUL3fuq/"
            "d98032432beab4ed0f140503fbdf304b/wasabi_logo_800x800.jpg?q=85",
            "logo-wasabi.jpg",
        ),
    }.items()
}

# Text badge (brand name + brand colour) fallback for any shop without a logo file.
SHOP_WORDMARKS = {
    norm(name): (label, colour)
    for name, (label, colour) in {
        "JD Sports": ("JD", "#111111"),
        "Metro Bank": ("Metro Bank", "#e4002b"),
        "NatWest Bank": ("NatWest", "#42145f"),
        "O2": ("O2", "#0019a5"),
        "Specsavers": ("Specsavers", "#00a651"),
        "Three": ("Three", "#111111"),
        "Three333": ("Three", "#111111"),
    }.items()
}


def _asset_data_uri(filename):
    """Read a file from shop_images/ and return it as a process-cached inline data URI."""
    if not filename or "/" in str(filename) or "\\" in str(filename) or ".." in str(filename):
        return ""
    memo = cache_manager.process_state().setdefault("_runtime_memo", {}).setdefault("assets", {})
    path = SHOP_IMAGE_DIR / filename
    try:
        st_sig = path.stat().st_mtime_ns
        cached = memo.get(filename)
        if cached and cached[0] == st_sig:
            return cached[1]
        raw = path.read_bytes()
        mime = "image/png" if raw.startswith(b"\x89PNG\r\n\x1a\n") else "image/jpeg"
        uri = f"data:{mime};base64," + base64.b64encode(raw).decode("ascii")
        memo[filename] = (st_sig, uri)
        return uri
    except OSError:
        return ""


def shop_logo_html(title):
    """Brand-logo badge shown on the top-left of the photo (original-site style)."""
    key = norm(title)
    if key in SHOP_LOGOS:
        remote, local = SHOP_LOGOS[key]
        local_uri = html.escape(_asset_data_uri(local), quote=True) if local else ""
        remote_uri = html.escape(remote, quote=True) if remote else ""
        src = local_uri or remote_uri
        if src:
            onerror = (
                f' onerror="this.onerror=null;this.src=\'{remote_uri}\';"'
                if local_uri and remote_uri else ""
            )
            return (
                f'<span class="shop-logo-badge"><img class="shop-logo" src="{src}" '
                f'alt="{html.escape(title, quote=True)} logo"{onerror}></span>'
            )
    if key in SHOP_WORDMARKS:
        label, colour = SHOP_WORDMARKS[key]
        return (
            f'<span class="shop-logo-badge shop-wordmark" style="color:{colour}">'
            f"{html.escape(label)}</span>"
        )
    return ""


def card_text(title, category, fallback_description):
    """Under a shop's name show what it sells (e.g. 'Fashion, Accessories & Watches')."""
    for known_name, categories in KNOWN_SHOP_CATEGORIES.items():
        if norm(known_name) == norm(title):
            return ", ".join(categories)
    return fallback_description


def image_tag(title, category, href=None):
    """Original-site style card image: photo + brand-logo badge, optionally linked."""
    key = norm(title)
    original = ORIGINAL_SHOP_PHOTOS.get(key)
    photo_uri = _asset_data_uri(original) if original else ""
    image_url = html.escape(photo_uri or image_for(title, category), quote=True)
    fallback_url = html.escape(fallback_image_for(title, category), quote=True)
    alt = html.escape(title, quote=True)
    is_shop = key in ORIGINAL_SHOP_PHOTOS or key in SHOP_LOGOS or key in SHOP_WORDMARKS
    shop_attr = ' data-shop="1"' if is_shop else ""
    media = (
        f'<div class="card-media"{shop_attr}>'
        f'<img class="shop-photo" src="{image_url}" alt="{alt}" loading="lazy" decoding="async" '
        f'onerror="this.onerror=null;this.src=\'{fallback_url}\';">'
        f"{shop_logo_html(title)}</div>"
    )
    if href:
        safe_href = html.escape(href, quote=True)
        link_attrs = (
            'target="_top"'
            if href.startswith("?")
            else 'target="_blank" rel="noopener noreferrer"'
        )
        return (
            f'<a class="card-image-link" href="{safe_href}" '
            f'{link_attrs} title="Open {alt}">{media}</a>'
        )
    return media


def description_of(row):
    content = re.sub(r"\s+", " ", str(row.get("content", "")).strip())

    if not content:
        return "Explore this destination at Livat Hammersmith."

    content = re.sub(r"https?://\S+", "", content).strip()

    if len(content) > 135:
        content = content[:132].rsplit(" ", 1)[0] + "..."

    return content or "Explore this destination at Livat Hammersmith."


def get_page_url(row):
    url = str(row.get("url", "")).strip()
    if not url:
        return SITE_URL
    if url.startswith("http://") or url.startswith("https://"):
        return url
    return urljoin(SITE_URL + "/", url.lstrip("/"))


# ------------------------------------------------------------
# SEARCH
# ------------------------------------------------------------
_VOICE_FILLER_WORDS = {
    "where", "can", "could", "would", "should", "do", "does", "did", "is", "are", "am",
    "how", "what", "which", "who", "i", "we", "you", "me", "my", "find", "get", "buy",
    "purchase", "look", "looking", "search", "searching", "need", "want", "show", "tell",
    "take", "go", "visit", "see", "have", "there", "any", "some", "a", "an", "the", "to",
    "in", "at", "on", "of", "for", "from", "near", "nearest", "closest", "around", "here",
    "please", "pls", "hey", "hello", "ok", "okay", "bye",
}


def _extract_natural_query(query):
    """Turn natural spoken questions ('where can i bye coffee') into clean keywords."""
    raw = str(query or "").strip()
    if not raw:
        return ""
    fixed = re.sub(r"\bbye\b", "buy", raw, flags=re.IGNORECASE)
    fixed = re.sub(r"\bshoo+e?s?\b|\bshoos\b|\bshues?\b", "shoes", fixed, flags=re.IGNORECASE)
    fixed = re.sub(r"\bkoffee\b|\bcofee\b", "coffee", fixed, flags=re.IGNORECASE)
    tokens = norm(fixed).split()
    kept = [t for t in tokens if t not in _VOICE_FILLER_WORDS]
    non_generic = [t for t in kept if t not in {"shop", "shops", "store", "stores", "place", "places"}]
    if non_generic:
        return " ".join(non_generic)
    if kept:
        return " ".join(kept)
    return norm(fixed)


def _get_norm_columns(data):
    """Process-cached normalized title/url/content Series to keep searches sub-5ms."""
    memo = cache_manager.process_state().setdefault("_runtime_memo", {})
    sig = (id(data), len(data))
    cached = memo.get("norm_cols")
    if cached and cached[0] == sig:
        return cached[1]
    cols = (
        data["title"].map(norm),
        data["url"].map(norm),
        data["content"].map(norm),
    )
    memo["norm_cols"] = (sig, cols)
    return cols


def search_data(data, query, return_scores=False):
    """Rank pages by title first, then URL, then (longer queries) content."""
    if data.empty or not str(query or "").strip():
        return data.iloc[0:0].copy()

    q_extracted = _extract_natural_query(query)
    q = q_extracted or norm(query)
    if not q:
        return data.iloc[0:0].copy()

    scored = data.copy()
    _t_col, _u_col, _c_col = _get_norm_columns(data)
    scored["_title"] = _t_col.values
    scored["_url"] = _u_col.values
    scored["_content"] = _c_col.values
    scored["_score"] = 0

    pattern = re.escape(q)

    def has(series, text):
        """Short text (1-3 letters) must start a word: 'tea' no longer matches 'steak'."""
        if len(text.replace(" ", "")) <= 3:
            return series.str.contains(r"(?:^| )" + re.escape(text), na=False)
        return series.str.contains(re.escape(text), na=False)

    in_title = has(scored["_title"], q)
    scored.loc[in_title, "_score"] += 100

    # Titles that START with the query rank above mid-title matches.
    scored.loc[scored["_title"].str.startswith(q, na=False), "_score"] += 40

    scored.loc[has(scored["_url"], q), "_score"] += 15

    if len(q.replace(" ", "")) >= 3:
        scored.loc[has(scored["_content"], q), "_score"] += 2

    if q in ("shop", "shops", "store", "stores", "all shops", "all stores"):
        is_individual_shop = scored["url"].str.lower().str.contains(
            r"/(?:shops|eat-and-drink)/[^/]+", regex=True, na=False
        )
        scored.loc[is_individual_shop, "_score"] += 160

    for term in q.split():
        if len(term) < 2:
            continue
        t = re.escape(term)
        scored.loc[has(scored["_title"], term), "_score"] += 8
        scored.loc[has(scored["_url"], term), "_score"] += 4

    # Short category prefixes should search the directory, not just literal
    # titles. For example, "sh" should return shop/footwear listings rather
    # than only "The Fragrance Shop"; "piz" should return food listings.
    hint = intent_match(query)
    if hint and len(q.replace(" ", "")) <= 3:
        hint_terms = [norm(term) for term in hint[1] if norm(term)]
        for idx, row in data.iterrows():
            labels = page_labels(row)
            content = norm(str(row.get("content", ""))[:300])
            if any(
                word.startswith(term)
                for term in hint_terms
                for word in (labels + " " + content).split()
            ):
                scored.loc[idx, "_score"] += 25

    results = scored[scored["_score"] > 0].copy()
    if results.empty:
        return data.iloc[0:0].copy()

    results = results.sort_values(by=["_score", "title"], ascending=[False, True])
    drop = ["_title", "_url", "_content"] + ([] if return_scores else ["_score"])
    return results.drop(columns=drop, errors="ignore")


# ------------------------------------------------------------
# AI SEARCH  (hybrid: semantic embeddings + TF-IDF + fuzzy)
# ------------------------------------------------------------
# 1. Semantic  - sentence embeddings (meaning): "buy trainers" -> JD Sports
# 2. TF-IDF    - word + character n-grams (importance + typo tolerance)
# 3. Fuzzy     - edit-distance similarity on the title
# Each part is optional: whatever is installed is used, the rest is skipped.
#   pip install scikit-learn rapidfuzz sentence-transformers
try:
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.metrics.pairwise import cosine_similarity
    HAS_SKLEARN = True
except ImportError:
    HAS_SKLEARN = False

try:
    from rapidfuzz import fuzz as _rf_fuzz
except ImportError:
    _rf_fuzz = None


CACHE_DIR = str(config.CACHE_DIR)


def page_text(row):
    content = re.sub(r"\s+", " ", str(row.get("content", ""))).strip()[:500]
    return f"{title_of(row)}. {main_category(row)}. {content}"


# ---- Background model warm-up -------------------------------------------
# Importing the AI library and loading the model is the slow part (it can
# take minutes on a cold start). We start it in a background thread as soon
# as the app opens, so it is usually ready before anyone clicks Smart search.
# The state is shared by every browser tab/session on the server.
def ai_state():
    """State of the AI model, shared by every session of this server.

    Held in memory by cache_manager: a loaded model cannot be stored in Redis.
    """
    return cache_manager.process_state()


def _build_encoder():
    """Prefer fastembed (ONNX, light and fast to load); fall back to
    sentence-transformers. Returns (encode_function, model_name)."""
    try:
        from fastembed import TextEmbedding

        model = TextEmbedding("BAAI/bge-small-en-v1.5")

        def encode(texts):
            vecs = np.array(list(model.embed(list(texts))), dtype="float32")
            norms = np.clip(np.linalg.norm(vecs, axis=1, keepdims=True), 1e-9, None)
            return vecs / norms

        return encode, "bge-small-en-v1.5"
    except Exception as exc:
        logger.debug("fastembed unavailable, falling back to SentenceTransformer: %s", exc)

    try:
        from sentence_transformers import SentenceTransformer

        model = SentenceTransformer("all-MiniLM-L6-v2")

        def encode(texts):
            return np.asarray(
                model.encode(
                    list(texts), normalize_embeddings=True, show_progress_bar=False
                ),
                dtype="float32",
            )

        return encode, "all-MiniLM-L6-v2"
    except Exception:
        return None, ""


def _warmup_worker(state, texts, key):
    try:
        # The AI model is loaded once per server process and then reused.
        encode, name = state["encode"], state["model_name"]
        if encode is None:
            encode, name = _build_encoder()
        if encode is None:
            with state["lock"]:
                if state["started_key"] == key:
                    state["failed"] = True
            return

        # Page embeddings are stored in Redis, so restarts and unchanged data
        # never recompute them. Changed text = new key = new embeddings.
        emb = cache_manager.load_or_build_embeddings(
            texts, key, name, encode, CACHE_DIR
        )

        with state["lock"]:
            if state["started_key"] != key:
                return  # newer data arrived while we worked; drop this result
            state["encode"] = encode
            state["model_name"] = name
            state["doc_emb"] = emb
            state["key"] = key
            state["failed"] = False
            state["ready"] = True
    except Exception:
        with state["lock"]:
            if state["started_key"] == key:
                state["failed"] = True


def texts_key(texts):
    return hashlib.md5("\n".join(texts).encode("utf-8"), usedforsecurity=False).hexdigest()[:12]


def start_warmup(texts):
    """Start (or restart) the background embedding work.

    A no-op while the page text is unchanged. When the CSV changes, the text
    key changes, so embeddings are rebuilt for the new data; the old vectors
    are never matched with the new rows.
    """
    state = ai_state()
    texts = tuple(texts)
    key = texts_key(texts)
    with state["lock"]:
        if state.get("started_key") == key:
            return
        state["started"] = True
        state["started_key"] = key
        state["ready"] = False   # semantic part waits for matching embeddings
        state["failed"] = False
    threading.Thread(
        target=_warmup_worker,
        args=(state, texts, key),
        daemon=True,
    ).start()


def build_tfidf_index(texts):
    """Fast classic-ML index.

    Normally rebuilt for each search, but cached in the process state while
    the page text is unchanged, so repeated searches on the same data do not
    recompute the vectors.
    """
    index = {"word": None, "char": None, "wm": None, "cm": None}
    if not HAS_SKLEARN:
        return index
    state = cache_manager.process_state()
    key = texts_key(tuple(texts))
    with state["lock"]:
        if state.get("tfidf_key") == key and state.get("tfidf_index") is not None:
            return state["tfidf_index"]
    index["word"] = TfidfVectorizer(
        stop_words="english", ngram_range=(1, 2), sublinear_tf=True
    )
    index["wm"] = index["word"].fit_transform(texts)
    index["char"] = TfidfVectorizer(
        analyzer="char_wb", ngram_range=(2, 4), sublinear_tf=True
    )
    index["cm"] = index["char"].fit_transform(texts)
    with state["lock"]:
        state["tfidf_key"] = key
        state["tfidf_index"] = index
    return index


def _fuzzy_score(query, title):
    q, t = norm(query), norm(title)
    if _rf_fuzz is not None:
        return _rf_fuzz.WRatio(q, t) / 100.0
    return SequenceMatcher(None, q, t).ratio()


def _unit(values):
    top = max(values) if len(values) else 0
    return [v / top if top > 0 else 0.0 for v in values]


def _smart_category_results(frame, query, limit=32):
    """Return every directory page matching a recognised category intent.

    Category matches are deterministic and take priority over embedding/fuzzy
    ranking. This prevents a query such as "Electronic" or "fas" from returning
    only the single highest-scoring shop.
    """
    hint = intent_match(query)
    if not hint:
        return frame.iloc[0:0].copy()

    hint_label = str(hint[0]).lower()
    raw_terms = [norm(term) for term in hint[1] if norm(term)]
    try:
        expanded_terms = set(_expand(raw_terms))
    except NameError:
        expanded_terms = set(raw_terms)

    # Fashion is also represented in the scraped directory as menswear,
    # womenswear and childrenswear rather than always using the word fashion.
    if any(term in expanded_terms for term in ("fashion", "clothes", "clothing")):
        expanded_terms.update({
            "fashion", "clothes", "clothing", "apparel",
            "menswear", "womenswear", "childrenswear",
        })

    food_intent = any(word in hint_label for word in ("food", "restaurant", "cafe", "coffee"))
    allowed_paths = (
        ("/eat-and-drink/", "/restaurants/", "/food-and-drink/")
        if food_intent else ("/shops/",)
    )

    scored = []
    for idx, (_, row) in enumerate(frame.iterrows()):
        url = str(row.get("url", "")).lower()
        # Only actual listing detail pages belong in category results;
        # don't accidentally include the home page or directory index.
        if not any(path in url for path in allowed_paths):
            continue

        title = norm(title_of(row))
        labels = page_labels(row)
        content = norm(str(row.get("content", ""))[:1200])
        score = 0

        # Category labels are the strongest evidence. For example, "Electronic
        # & Media" is stored as "electronic media" in page_labels().
        for term in expanded_terms:
            if not term:
                continue
            if _word_start(labels, term):
                score += 100
            if _word_start(title, term):
                score += 35
            if _word_start(content, term):
                score += 8

        # Keep only genuine category/title/content matches.
        if score:
            scored.append((score, idx))

    scored.sort(key=lambda item: (-item[0], title_of(frame.iloc[item[1]])))
    if not scored:
        return frame.iloc[0:0].copy()

    indexes = [idx for _, idx in scored[:limit]]
    return frame.iloc[indexes].copy()


def ai_search(frame, query, limit=32):
    """Return (results_dataframe, note, pending).

    Category intent is resolved before semantic ranking, so a category query
    returns the full relevant set rather than only the top semantic result.
    """
    if frame.empty or not query.strip():
        return frame.iloc[0:0].copy(), "", False

    frame = frame.reset_index(drop=True)
    texts = tuple(page_text(row) for _, row in frame.iterrows())
    state = ai_state()

    q_short = norm(query)
    compact_len = len(q_short.replace(" ", ""))

    # 1) Category intent takes priority for category searches of any length:
    # "Electronic" -> EE, O2, Three333; "fas"/"fashion" -> all fashion shops.
    category_results = _smart_category_results(frame, query, limit=limit)

    # 2) For 1-3 character queries, return word-prefix matches as well as
    # category matches. One-letter queries remain conservative (title words).
    if 0 < compact_len <= 3:
        names = frame["title"].map(norm)
        starts = names.str.startswith(q_short)
        word_starts = names.map(
            lambda name: any(w.startswith(q_short) for w in name.split())
        )
        direct = frame[word_starts].copy()

        if not category_results.empty:
            combined = pd.concat([category_results, direct], ignore_index=False)
            combined = combined.drop_duplicates(subset=["url"], keep="first")
            return (
                combined.head(limit),
                f'Showing matching names and relevant categories for "{query.strip()}".',
                False,
            )

        matched = direct.copy()
        if not matched.empty:
            matched["_first"] = (~starts[word_starts]).astype(int)
            matched = matched.sort_values(["_first", "title"]).drop(columns=["_first"])
        return (
            matched.head(limit),
            f'Showing pages whose name starts with "{query.strip()}".',
            False,
        )

    # If a recognised category has results, return immediately. Do not load
    # the large embedding model for searches that CSV/category matching solves.
    if not category_results.empty:
        return (
            category_results.head(limit),
            f'Showing all matching listings for {intent_match(query)[0]}.',
            False,
        )

    # Only start the expensive semantic model for longer, unclassified queries.
    # TF-IDF and fuzzy matching below still provide immediate fallback results.
    start_warmup(texts)
    state = ai_state()

    parts, weights, used = [], [], []
    pending = False

    # 1) Semantic embeddings (only if the model is ready)
    if state["ready"] and state["doc_emb"] is not None and state["key"] == texts_key(texts):
        qv = state["encode"]([query])[0]
        sims = (state["doc_emb"] @ qv).clip(min=0)
        parts.append(_unit(list(sims)))
        weights.append(0.5)
        used.append("semantic embeddings")
    elif not state["failed"] and not state["ready"]:
        pending = True

    # 2) TF-IDF (instant)
    index = build_tfidf_index(texts)
    if index["wm"] is not None:
        word_sim = cosine_similarity(index["word"].transform([query]), index["wm"])[0]
        char_sim = cosine_similarity(index["char"].transform([query]), index["cm"])[0]
        parts.append(_unit(list(0.6 * word_sim + 0.4 * char_sim)))
        weights.append(0.3)
        used.append("TF-IDF")

    # 3) Fuzzy title match (instant)
    parts.append(_unit([_fuzzy_score(query, title_of(r)) for _, r in frame.iterrows()]))
    weights.append(0.2)
    used.append("fuzzy matching")

    total = sum(weights)
    final = [
        sum(w * part[i] for w, part in zip(weights, parts)) / total
        for i in range(len(frame))
    ]

    ranked = frame.assign(_ai=final).sort_values("_ai", ascending=False)
    ranked = ranked[ranked["_ai"] > 0.15].head(limit)

    note = "Ranked using " + " + ".join(used) + "."
    return ranked.drop(columns=["_ai"]), note, pending


@st.fragment(run_every=2)
def wait_for_ai_model():
    """While the model loads, check every 2 s and refresh when it is ready."""
    state = ai_state()
    if state["ready"] or state["failed"]:
        st.rerun()
    st.info("Updating search results...")


# ------------------------------------------------------------
# SEARCH SUGGESTIONS PIPELINE
# Runs when the primary search has no (or only weak) results.
#   Tier 1  fuzzy / phonetic name match       -> SPELLING_CORRECTION
#   Tier 2  synonym + category / cuisine      -> SIMILAR_CATEGORY
#   Tier 3  relaxed partial match on terms    -> PARTIAL_MATCH
#   Tier 4  popular (by logged clicks)        -> POPULAR / FEATURED
# Stops as soon as enough suggestions (default 5) are found.
# ------------------------------------------------------------
SYNONYM_GROUPS = [
    {"trainers", "sneakers", "shoes", "footwear", "boots"},
    {"coffee", "cafe", "espresso", "latte", "tea"},
    {"sushi", "japanese", "asian", "ramen", "noodles"},
    {"pizza", "italian", "pasta"},
    {"burger", "burgers", "grill", "fastfood"},
    {"restaurant", "food", "dining", "eat", "lunch", "dinner"},
    {"glasses", "optician", "opticians", "eyewear", "optical"},
    {"phone", "mobile", "electronics", "telecom"},
    {"bank", "banking", "atm", "financial"},
    {"clothes", "clothing", "fashion", "apparel"},
    {"supermarket", "grocery", "groceries"},
    {"chemist", "pharmacy"},
    {"gym", "fitness", "sport", "sports"},
    {"perfume", "fragrance", "perfumery"},
    {"furniture", "home", "decor", "kitchen"},
]
SYNONYM_MAP = {}
for _group in SYNONYM_GROUPS:
    for _word in _group:
        SYNONYM_MAP.setdefault(_word, set()).update(_group - {_word})

# Well-known brands that may NOT be on our site, mapped to the kind of place
# they are. Searching "starbucks" then falls back to our coffee shops, and
# "nike" / "adidas" to our sports and footwear shops (never a blank page).
# Format: brand -> (friendly label, category words used to find similar shops)
BRAND_CATEGORIES = {}


def _register_brands(label, terms, *brands):
    for brand in brands:
        BRAND_CATEGORIES[norm(brand)] = (label, list(terms))


_register_brands("coffee shops", ["coffee", "cafe"],
                 "starbucks", "costa", "caffe nero", "nero", "pret", "pret a manger",
                 "tim hortons", "dunkin", "dunkin donuts", "gail's", "greggs")
_register_brands("sports shops", ["sport", "sports", "trainers", "sportswear"],
                 "nike", "adidas", "puma", "reebok", "under armour", "new balance",
                 "asics", "fila", "umbro", "decathlon", "sports direct", "jd")
_register_brands("footwear shops", ["footwear", "shoes", "trainers"],
                 "converse", "vans", "skechers", "dr martens", "timberland",
                 "schuh", "office", "clarks", "birkenstock")
_register_brands("burger restaurants", ["burger", "restaurant"],
                 "mcdonalds", "mcdonald's", "burger king", "five guys", "shake shack")
_register_brands("pizza restaurants", ["pizza", "italian", "restaurant"],
                 "pizza hut", "dominos", "domino's", "papa johns", "pizza express")
_register_brands("restaurants", ["restaurant", "food"],
                 "kfc", "subway", "nandos", "nando's", "wagamama", "pizzaexpress",
                 "wetherspoons", "five guys")
_register_brands("sushi restaurants", ["sushi", "japanese"],
                 "yo sushi", "itsu", "wasabi", "sushi")
_register_brands("fashion shops", ["fashion", "clothes"],
                 "zara", "gap", "uniqlo", "next", "topshop", "river island", "asos",
                 "mango", "marks and spencer", "m&s", "h&m", "primark")
_register_brands("phone and electronics shops", ["phone", "mobile", "electronics"],
                 "apple", "samsung", "vodafone", "o2", "ee", "three", "currys",
                 "carphone warehouse")
_register_brands("pharmacies and opticians", ["pharmacy", "optician", "glasses"],
                 "boots", "superdrug", "vision express", "specsavers")
_register_brands("supermarkets", ["grocery", "supermarket"],
                 "tesco", "asda", "aldi", "waitrose", "morrisons", "lidl",
                 "sainsburys", "sainsbury's", "co op")
_register_brands("banks", ["bank", "banking"],
                 "barclays", "hsbc", "lloyds", "santander", "natwest", "monzo",
                 "halifax", "metro bank")


# Generic words -> the kind of place they mean in OUR database. Searching
# "pizza" or "burger" shows the food section, "menswear" / "womenswear" /
# "childrens clothes" show the clothing shops, "tea" shows coffee shops/cafes.
_register_brands('shops', ['shops'], 'shop', 'shops', 'shopping')
_register_brands('clothing shops', ['fashion', 'womenswear', 'menswear', 'childrenswear', 'clothes'],
    'menswear', 'mens wear', 'mens clothes', 'mens clothing', 'mensware', 'men clothes', 'gents', 'womenswear', 'womens wear', 'womens clothes', 'womens clothing', 'womensware', 'women clothes', 'ladies', 'ladieswear', 'dress', 'dresses', 'skirt', 'skirts', 'childrenswear', 'childrens wear', 'childrens clothes', 'childrens clothing', 'childrens cloths', 'childernswear', 'childerns clothes', 'childerns cloths', 'childernscloths', 'childrenscloths', 'childern clothes', 'kids clothes', 'kids clothing', 'kidswear', 'kids wear', 'kids', 'children', 'baby clothes', 'boys', 'girls', 'clothes', 'clothing', 'clothings', 'cloths', 'cloth', 'fashion', 'fashon', 'fashen', 'apparel', 'outfit', 'outfits', 'jeans', 'shirt', 'shirts', 'tshirt', 'jacket', 'jackets', 'trousers', 'coat', 'coats')
_register_brands('restaurants and food', ['food', 'restaurant'],
    'pizza', 'pizzas', 'piza', 'pizaa', 'pizz', 'burger', 'burgers', 'buger', 'burgr', 'burgur', 'burgar', 'brgr', 'bug', 'food', 'fod', 'restaurant', 'restaurants', 'resturant', 'restaraunt', 'eat', 'eating', 'lunch', 'dinner', 'breakfast', 'brunch', 'dessert', 'desserts', 'cake', 'cakes', 'ice cream', 'sandwich', 'sandwiches', 'chicken', 'steak', 'pasta', 'noodles', 'curry', 'kebab', 'fish and chips', 'salad', 'snack', 'snacks', 'takeaway', 'cocktail', 'cocktails', 'bar')
_register_brands('coffee shops and cafes', ['coffee', 'cafe', 'tea'],
    'tea', 'teas', 'chai', 'matcha', 'latte', 'cappuccino', 'espresso', 'hot drink', 'hot drinks', 'bubble tea', 'cafe', 'cafes', 'coffee', 'coffees', 'cofe', 'cofee', 'caffee', 'caffeine', 'bakery', 'pastry', 'pastries')
_register_brands('footwear shops', ['footwear', 'shoes', 'trainers'],
    'shoes', 'shoe', 'shose', 'shos', 'shoess', 'trainers', 'sneakers', 'snikers', 'sneker', 'footwear', 'footware', 'boots', 'sandals', 'heels', 'slippers')
_register_brands('sports shops', ['sport', 'sports', 'trainers', 'sportswear'],
    'sport', 'sports', 'sportswear', 'gym', 'fitness', 'football', 'running', 'yoga', 'workout')
_register_brands('phone and electronics shops', ['electronic', 'phone', 'mobile'],
    'phone', 'phones', 'mobile', 'mobiles', 'electronics', 'electronic', 'elektronics', 'elctronics', 'laptop', 'headphones', 'tv', 'charger', 'sim', 'broadband')
_register_brands('banks', ['bank', 'banking'],
    'bank', 'banks', 'bnk', 'atm', 'money', 'loan', 'mortgage', 'savings', 'account')
_register_brands('supermarkets', ['grocery', 'supermarket'],
    'grocery', 'groceries', 'grocry', 'grocries', 'supermarket', 'supermarkets', 'suprmarket', 'vegetables', 'fruit', 'milk', 'bread')
_register_brands('opticians and pharmacies', ['pharmacy', 'optometry', 'optician', 'glasses'],
    'glasses', 'eye test', 'optician', 'opticians', 'optican', 'contact lenses', 'pharmacy', 'chemist', 'medicine')
_register_brands('perfume shops', ['perfumery', 'perfume', 'fragrance'],
    'perfume', 'perfumes', 'fragrance', 'fragrances', 'frgrance', 'aftershave', 'cologne', 'beauty', 'beuty', 'buty')
_register_brands('home and furniture shops', ['home', 'decor', 'furniture'],
    'furniture', 'furnitur', 'sofa', 'bed', 'beds', 'kitchen', 'home', 'homeware', 'decor', 'decoration', 'lamp')
_register_brands('accessories and watches', ['accessories', 'watches'],
    'watch', 'watches', 'waatch', 'wtch', 'woch', 'jewellery', 'jewelry', 'jwelery', 'accessories', 'accesories', 'bag', 'bags', 'handbag', 'sunglasses')


def brand_match(query):
    """Exact match: (label, category_terms) if the query names a known brand/word."""
    padded = f" {norm(query)} "
    best = None
    for brand in BRAND_CATEGORIES:
        if brand and f" {brand} " in padded and (best is None or len(brand) > len(best)):
            best = brand
    return BRAND_CATEGORIES[best] if best else None


def intent_match(query):
    """Resolve category intent from exact words, short prefixes, or typos.

    Prefix matching is deliberately limited to 2+ characters. This lets
    queries such as ``piz`` resolve to pizza/food and ``sho`` resolve to
    footwear, while avoiding noisy one-letter category guesses.
    """
    exact = brand_match(query)
    if exact:
        return exact

    keys = [k for k in BRAND_CATEGORIES if " " not in k and len(k) >= 3]
    tokens = norm(query).split()

    # A prefix may match more than one useful intent. Merge those category
    # terms rather than selecting an arbitrary first match (e.g. "sh" can
    # mean shops, shoes, or shirts).
    prefix_matches = []
    for token in tokens:
        if len(token) >= 2:
            prefix_matches.extend(k for k in keys if k.startswith(token))
    if prefix_matches:
        terms = []
        labels = []
        for key in dict.fromkeys(prefix_matches):
            label, category_terms = BRAND_CATEGORIES[key]
            labels.append(label)
            terms.extend(category_terms)
        return (" / ".join(dict.fromkeys(labels)), list(dict.fromkeys(terms)))

    # Typo correction for complete or short misspelled words (e.g. "pizzzza", "burgur", "bug").
    for token in tokens:
        if len(token) < 3:
            continue
        close = get_close_matches(token, keys, n=2, cutoff=0.72)
        if close:
            terms = []
            labels = []
            for key in close:
                label, category_terms = BRAND_CATEGORIES[key]
                labels.append(label)
                terms.extend(category_terms)
            return (" / ".join(dict.fromkeys(labels)), list(dict.fromkeys(terms)))
        # Ordered subsequence fallback with matching first letter (e.g. "fshn" -> "fashion", "wtch" -> "watch").
        long_keys = [k for k in keys if len(k) >= 4 and k[0] == token[0]]
        for key in long_keys:
            it = iter(key)
            if all(ch in it for ch in token):
                return BRAND_CATEGORIES[key]
    return None


def soundex(word):
    """Classic phonetic code: 'costa' and 'kosta' get the same code."""
    word = re.sub(r"[^a-z]", "", str(word).lower())
    if not word:
        return ""
    codes = {}
    for letters, digit in (("bfpv", "1"), ("cgjkqsxz", "2"), ("dt", "3"),
                           ("l", "4"), ("mn", "5"), ("r", "6")):
        for letter in letters:
            codes[letter] = digit
    first, last, out = word[0].upper(), codes.get(word[0], ""), ""
    for ch in word[1:]:
        digit = codes.get(ch, "")
        if digit and digit != last:
            out += digit
        if ch not in "hw":
            last = digit
    return (first + out + "000")[:4]


def _similarity(a, b):
    return SequenceMatcher(None, a, b).ratio()


def _truthy(value):
    """Interpret common CSV boolean values safely."""
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "y", "active", "available"}


def is_active(row):
    """Reject inactive pages and any explicitly inactive/unserviceable listing."""
    title = str(row.get("title", "")).strip()
    status = str(row.get("content_status", "")).strip().lower()
    if not title or status in SUGGESTIONS_CONFIG["inactive_statuses"]:
        return False

    active_columns = ("is_active", "active")
    serviceable_columns = ("serviceable", "is_serviceable", "is_available")

    for column in active_columns:
        if column in row.index and str(row.get(column, "")).strip():
            if not _truthy(row.get(column)):
                return False

    for column in serviceable_columns:
        if column in row.index and str(row.get(column, "")).strip():
            if not _truthy(row.get(column)):
                return False

    return True


def _user_coordinates():
    """Return configured visitor coordinates, or None when not configured."""
    try:
        lat = float(SUGGESTIONS_CONFIG["user_lat"])
        lon = float(SUGGESTIONS_CONFIG["user_lon"])
        if -90 <= lat <= 90 and -180 <= lon <= 180:
            return lat, lon
    except (TypeError, ValueError):
        pass
    return None


def _row_coordinates(row):
    """Read common latitude/longitude column names from the source CSV."""
    lat_value = next(
        (row.get(c) for c in ("latitude", "lat", "location_lat") if c in row.index),
        None,
    )
    lon_value = next(
        (row.get(c) for c in ("longitude", "lon", "lng", "location_lon") if c in row.index),
        None,
    )
    try:
        lat, lon = float(lat_value), float(lon_value)
        if -90 <= lat <= 90 and -180 <= lon <= 180:
            return lat, lon
    except (TypeError, ValueError):
        pass
    return None


def _distance_km(a, b):
    """Haversine distance between two latitude/longitude pairs."""
    lat1, lon1 = map(math.radians, a)
    lat2, lon2 = map(math.radians, b)
    dlat, dlon = lat2 - lat1, lon2 - lon1
    value = (
        math.sin(dlat / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    )
    return 6371.0 * 2 * math.asin(math.sqrt(value))


def page_labels(row):
    """Category words for a page (e.g. 'shops footwear menswear')."""
    category = main_category(row)
    title = title_of(row)
    labels = [category.lower()]
    if category == "Shops":
        labels += [c.lower() for c in shop_categories(title)]
    elif category == "Food & Drink":
        labels.append(food_subcategory(title, str(row.get("content", ""))).lower())
    return norm(" ".join(labels))


def _candidate_rows(directory):
    rows = []
    for _, row in directory.iterrows():
        if main_category(row) in SUGGESTIONS_CONFIG["categories"] and is_active(row):
            rows.append(row)
    return rows


def _query_terms(query, min_len=3):
    return [w for w in norm(query).split() if len(w) >= min_len]


def _spelling_sim(a, b):
    """Similarity, tolerating short typos while avoiding single-letter noise."""
    score = _similarity(a, b)
    needed = 0.72 if min(len(a), len(b)) <= 4 else max(0.68, SUGGESTIONS_CONFIG["fuzzy_min"] - 0.05)
    return score if score >= needed else 0.0


def _tier_spelling(rows, query):
    qfull = norm(query)
    qwords = _query_terms(query)
    scored = []
    for i, row in enumerate(rows):
        title = norm(title_of(row))
        if title == qfull:
            continue
        twords = title.split()
        best = _spelling_sim(qfull, title)
        for qw in qwords:
            for tw in twords:
                best = max(best, _spelling_sim(qw, tw))
        phonetic = any(
            len(tw) >= 3 and soundex(qw) == soundex(tw)
            for qw in qwords for tw in twords
        )
        if best >= SUGGESTIONS_CONFIG["fuzzy_min"] or phonetic:
            scored.append((max(best, 0.75 if phonetic else 0.0), i))
    scored.sort(key=lambda x: (-x[0], title_of(rows[x[1]])))
    return scored


def _expand(terms):
    expanded = set(terms)
    for term in terms:
        matched = False
        for key in (term, term.rstrip("s")):
            if key in SYNONYM_MAP:
                expanded |= SYNONYM_MAP[key]
                matched = True
        if not matched and len(term) >= 4:
            for syn_key, syn_vals in SYNONYM_MAP.items():
                if len(syn_key) >= 4 and _similarity(term, syn_key) >= 0.78:
                    expanded.add(syn_key)
                    expanded |= syn_vals
    return expanded


def _word_start(text, term):
    """True if some word in `text` starts with `term` ('tea' matches 'tea', not 'steak')."""
    return any(word.startswith(term) for word in text.split())


def _tier_category(rows, query):
    terms = _query_terms(query)
    brand = intent_match(query)
    if brand:
        terms = terms + list(brand[1])
    expanded = _expand(terms)
    if not expanded:
        return []
    scored = []
    for i, row in enumerate(rows):
        title = norm(title_of(row))
        labels = page_labels(row)
        content = norm(str(row.get("content", ""))[:300])
        score = 0
        for term in expanded:
            if _word_start(title, term):
                score += 3
            if _word_start(labels, term):
                score += 2
            if _word_start(content, term):
                score += 1
        if score:
            scored.append((score, i))
    scored.sort(key=lambda x: (-x[0], title_of(rows[x[1]])))
    return scored


def _tier_partial(rows, query):
    terms = _query_terms(query, min_len=2)
    scored = []
    for i, row in enumerate(rows):
        title = norm(title_of(row))
        twords = title.split()
        content = norm(str(row.get("content", ""))[:300])
        score = 0
        for term in terms:
            stem = term[: max(3, len(term) - 1)]
            if any(w.startswith(stem) for w in twords):
                score += 2
            elif _word_start(content, stem):
                score += 1
        if score:
            scored.append((score, i))
    scored.sort(key=lambda x: (-x[0], title_of(rows[x[1]])))
    return scored


def _tier_nearby(rows):
    """Rank nearby shops/restaurants when both visitor and listing coordinates exist."""
    origin = _user_coordinates()
    if origin is None:
        return []
    radius = max(0.1, SUGGESTIONS_CONFIG["nearby_radius_km"])
    scored = []
    for i, row in enumerate(rows):
        coords = _row_coordinates(row)
        if coords is None:
            continue
        distance = _distance_km(origin, coords)
        if distance <= radius:
            scored.append((distance, i))
    scored.sort(key=lambda item: (item[0], title_of(rows[item[1]])))
    return scored


def _make_item(row, reason, tier):
    return {
        "title": title_of(row),
        "url": get_page_url(row),
        "category": main_category(row),
        "description": description_of(row),
        "reason": reason,
        "tier": tier,
    }


def build_suggestions(directory, query, exclude_urls=(), allow_fallback=True):
    """Return (items, corrected_query, tiers_used)."""
    limit = SUGGESTIONS_CONFIG["limit"]
    rows = _candidate_rows(directory)
    seen = set(exclude_urls)
    items, tiers_used, corrected = [], [], None

    def add(candidates, reason, tier):
        added = False
        for _, idx in candidates:
            if len(items) >= limit:
                break
            item = _make_item(rows[idx], reason, tier)
            if item["url"] in seen:
                continue
            seen.add(item["url"])
            items.append(item)
            added = True
        if added:
            tiers_used.append(tier)

    # Tier 1: typos and spelling variants (skipped for a known brand name,
    # e.g. "nike" is not a misspelling of "ikea")
    spelling = [] if brand_match(query) else _tier_spelling(rows, query)
    if spelling and spelling[0][0] >= SUGGESTIONS_CONFIG["corrected_min"]:
        corrected = title_of(rows[spelling[0][1]])
    add(spelling, "SPELLING_CORRECTION", 1)

    # Tier 2: synonyms, category, cuisine
    if len(items) < limit:
        add(_tier_category(rows, query), "SIMILAR_CATEGORY", 2)

    # Tier 3: relaxed partial match
    if len(items) < limit:
        add(_tier_partial(rows, query), "PARTIAL_MATCH", 3)

    # Tier 4: nearby listings (only when coordinates are available).
    if len(items) < limit:
        add(_tier_nearby(rows), "NEARBY", 4)

    # Tier 5: popular by real suggestion click-through counts.
    if allow_fallback and len(items) < limit and (
        not items or SUGGESTIONS_CONFIG["pad_with_popular"]
    ):
        counts = click_counts()
        ranked = sorted(
            range(len(rows)),
            key=lambda i: (-counts.get(get_page_url(rows[i]), 0), title_of(rows[i])),
        )
        popular = [(0, i) for i in ranked if counts.get(get_page_url(rows[i]), 0) > 0]
        if popular:
            add(popular, "POPULAR", 5)

        # Final fallback: eligible directory pages, clearly labelled Featured.
        if len(items) < limit:
            add([(0, i) for i in ranked], "FEATURED", 6)

    return items, corrected, tiers_used


def search_with_suggestions(directory, query):
    """One response: primary results + a `suggestions` object
    {triggered, correctedQuery, items}.

    Recognised food/restaurant intents (including short prefixes and common
    misspellings) fall back to actual food listings in the scraped directory.
    This prevents typo queries from surfacing unrelated shop names.
    """
    _cache = st.session_state.setdefault("_search_cache", {})
    _ckey = str(query or "").strip().lower()
    if _ckey in _cache:
        return _cache[_ckey]

    results = search_data(directory, query, return_scores=True)

    hint = intent_match(query)
    if hint and any(
        word in norm(hint[0]).split()
        for word in ("food", "restaurant", "restaurants")
    ):
        candidate_rows = _candidate_rows(directory)
        category_matches = _tier_category(candidate_rows, query)
        if category_matches:
            category_frame = pd.DataFrame(
                [candidate_rows[idx] for _, idx in category_matches]
            )
            category_frame["_score"] = 30.0
            if results.empty:
                results = category_frame
            else:
                results = pd.concat(
                    [results, category_frame], ignore_index=True
                ).drop_duplicates(subset=["url"], keep="first")
                results["_score"] = results["_score"].fillna(30.0)
            results = results.reset_index(drop=True)

    top_score = float(results["_score"].max()) if not results.empty else 0.0
    cfg = SUGGESTIONS_CONFIG

    triggered = cfg["enabled"] and (
        len(results) < cfg["min_results"] or top_score < cfg["min_top_score"]
    )

    brand = intent_match(query)
    category_hint = brand[0] if brand else None
    suggestions = {
        "triggered": False,
        "correctedQuery": None,
        "categoryHint": category_hint,
        "items": [],
    }
    tiers_used = []
    if triggered:
        # Weak primary results are hidden when we know what was meant, so they
        # may still be suggested; strong ones are never repeated.
        weak_with_hint = bool(category_hint) and top_score < cfg["min_top_score"]
        items, corrected, tiers_used = build_suggestions(
            directory,
            query,
            exclude_urls=set() if weak_with_hint else set(results["url"]),
            allow_fallback=False,
        )
        suggestions = {
            "triggered": True,
            "correctedQuery": corrected,
            "categoryHint": category_hint,
            "items": items,
        }

    _payload = {
        "query": query,
        "results": results.drop(columns=["_score"], errors="ignore"),
        "resultCount": len(results),
        "topScore": top_score,
        "tiersUsed": tiers_used,
        "suggestions": suggestions,
    }
    if len(_cache) > 100:
        _cache.clear()
    _cache[_ckey] = _payload
    return _payload


def suggestions_payload(response):
    """Convert the search result into a JSON-serializable API response."""
    results = response.get("results")
    if isinstance(results, pd.DataFrame):
        results = results.to_dict(orient="records")
    return {
        "query": response.get("query", ""),
        "resultCount": int(response.get("resultCount", 0)),
        "topScore": float(response.get("topScore", 0.0)),
        "tiersUsed": list(response.get("tiersUsed", [])),
        "suggestions": {
            "triggered": bool(response.get("suggestions", {}).get("triggered", False)),
            "correctedQuery": response.get("suggestions", {}).get("correctedQuery"),
            "categoryHint": response.get("suggestions", {}).get("categoryHint"),
            "items": list(response.get("suggestions", {}).get("items", [])),
        },
        "results": results or [],
    }


# ------------------------------------------------------------
# SYSTEM STATUS (sidebar panel)
# ------------------------------------------------------------
def _display_system_status():
    """Compact sidebar status: page rows, Redis health, AI-model state."""
    info = redis_cache.get_cache().describe()
    state = ai_state()
    redis_text = (
        "online" if info["available"] else "offline (serving from CSV directly)"
    )
    if state["ready"]:
        model_text = "ready"
    elif state["failed"]:
        model_text = "failed (Smart search disabled until data changes)"
    elif state["started"]:
        model_text = "warming up (quick results active)"
    else:
        model_text = "not started"
    with st.sidebar:
        st.markdown("#### Livat Hammersmith — system status")
        st.caption(f"🗄️ Redis: {redis_text} · {info['keys']} keys")
        st.caption(f"📄 Pages: {len(data)}")


# ------------------------------------------------------------
# RECENT SEARCHES
# ------------------------------------------------------------
def _remember_query(query):
    """Keep the last few searches, most recent first, without duplicates."""
    q = str(query or "").strip()
    if not q:
        return
    history = [h for h in st.session_state.get("_recent_queries", []) if h != q]
    st.session_state["_recent_queries"] = [q] + history[:9]


def _display_recent_searches():
    """A select box of recent searches, shown on the results pages."""
    history = st.session_state.get("_recent_queries", [])
    if not history:
        return
    selected = st.selectbox(
        "Recent searches", [""] + history, label_visibility="collapsed"
    )
    if selected:
        st.query_params["q"] = selected
        st.rerun()


# ------------------------------------------------------------
# SESSION STATE
# ------------------------------------------------------------
data = load_data()

# ------------------------------------------------------------
# DIRECTORY PAGES
# ------------------------------------------------------------
directory = (
    data[data.apply(is_directory_page, axis=1)].copy()
    if not data.empty
    else data.copy()
)


_display_system_status()


# The semantic model is loaded lazily only for longer, unclassified queries.


# ------------------------------------------------------------
# LIVE SEARCH (header band + search bar + suggestions)
# ------------------------------------------------------------
# Everything is drawn inside one small embedded widget so that
# suggestions can update on every keystroke (st.text_input only
# updates on Enter). The widget filters the scraped data in the
# browser, expands over the page while open, and dims the page.
SEARCH_WIDGET = """
<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<meta name="color-scheme" content="light">
<style>
:root { color-scheme: light; --navy: #1b1b3a; --yellow: #ffdf00; }
* { box-sizing: border-box; }
html, body {
    margin: 0; padding: 0; background: transparent;
    font-family: 'Plus Jakarta Sans', 'Segoe UI', Arial, sans-serif;
    color: #171717; overflow: hidden;
}

/* Clean architectural header band matching editorial front-page layout */
#herobg {
    position: absolute; top: 0; left: 0; right: 0; height: 84px; overflow: hidden;
    background: linear-gradient(95deg, #0f172a 0%, #16203a 52%, #0f172a 100%);
    border-bottom: 2px solid rgba(255, 223, 0, .55);
    box-shadow: 0 8px 26px rgba(15, 23, 42, .22);
}
#herobg::before {
    content: ""; position: absolute; inset: 0; pointer-events: none;
    background-image: linear-gradient(90deg, rgba(255, 255, 255, .04) 1px, transparent 1px);
    background-size: 48px 100%;
}
#herobg::after {
    content: ""; position: absolute; right: 5%; top: -58px; width: 156px; height: 156px;
    border-radius: 50%; border: 16px solid rgba(255, 223, 0, .10);
    pointer-events: none;
}
#hdr-dots {
    position: absolute; left: 16%; top: 14px; width: 88px; height: 52px; z-index: 1;
    pointer-events: none;
    background-image: radial-gradient(rgba(255, 255, 255, .20) 1.4px, transparent 2px);
    background-size: 14px 14px;
}
body.results-page #herobg {
    background: linear-gradient(115deg, #fbfaf7 0%, #f6f0e6 52%, #fffdfa 100%);
    border-bottom-color: #e8dfd1;
    box-shadow: 0 5px 18px rgba(67, 55, 35, .06);
}
body.results-page #herobg::before {
    background-image:
        radial-gradient(circle at 16% 25%, rgba(196, 170, 127, .14), transparent 34%),
        linear-gradient(128deg, transparent 0 41%, rgba(255, 255, 255, .68) 41.5% 48%, transparent 48.5%),
        linear-gradient(145deg, transparent 0 64%, rgba(229, 215, 193, .20) 64.5% 73%, transparent 73.5%);
}
body.results-page #herobg::after { border-color: rgba(185, 157, 111, .10); }
body.results-page #hdr-dots { display: none; }
body.results-page #day-pill {
    background: rgba(255, 255, 255, .72); border-color: #e4dbcd;
    color: #51493d; box-shadow: 0 4px 12px rgba(67, 55, 35, .06);
}
body.results-page #day-dot { background: #849b79; }

#topbar {
    position: relative; z-index: 2; width: 100%; max-width: none; height: 84px;
    margin: 0 auto; padding: 0 clamp(16px, 2.5vw, 40px);
    display: grid; grid-template-columns: 1fr minmax(260px, 760px) 1fr;
    align-items: center; gap: 16px;
}
/* Release #topbar stacking context when open so #content (z: 10) sits IN FRONT of #dim (z: 5) */
body.open #topbar { z-index: auto; }

#day-wrap { position: relative; z-index: 2; display: flex; align-items: center; justify-content: flex-start; }
#day-pill {
    display: inline-flex; align-items: center; gap: 9px;
    padding: 9px 18px; border-radius: 999px;
    background: rgba(255, 255, 255, .12); color: #f8fafc;
    border: 1px solid rgba(255, 255, 255, .28);
    font-size: 13px; font-weight: 800; letter-spacing: .04em;
    box-shadow: 0 4px 12px rgba(10, 24, 34, .22);
    white-space: nowrap;
}
#day-dot {
    width: 8px; height: 8px; border-radius: 50%;
    background: #2dd4bf;
}
@keyframes dot-blink {
    0%, 100% { opacity: 1; transform: scale(1.15); }
    50%      { opacity: .20; transform: scale(.70); }
}
#menu-wrap {
    position: relative; z-index: 2;
    display: flex; align-items: center; justify-content: flex-end;
}
#menu-btn {
    width: 46px; height: 46px; border-radius: 50%;
    border: 2px solid rgba(27, 27, 58, .12);
    background: #ffdf00; color: #1b1b3a;
    display: inline-flex; align-items: center; justify-content: center;
    cursor: pointer; flex: 0 0 auto; padding: 0;
    box-shadow: 0 6px 18px rgba(10, 24, 34, .24);
    transition: transform .16s ease, background .16s ease, box-shadow .16s ease;
}
#menu-btn:hover {
    background: #ffe94d; transform: translateY(-1px) scale(1.04);
    box-shadow: 0 10px 24px rgba(10, 24, 34, .30);
}
#menu-btn:active { transform: scale(.97); }
#menu-btn:focus-visible { outline: 3px solid #1b1b3a; outline-offset: 2px; }
body.open #menu-btn { visibility: hidden; pointer-events: none; }

/* Full-screen Livat-style navigation panel */
#nav-drawer {
    position: fixed; inset: 0; z-index: 30;
    background-color: #ffffff;
    background-image:
        radial-gradient(circle at 92% 8%, rgba(255, 223, 0, .20), transparent 34%),
        radial-gradient(circle at 8% 88%, rgba(13, 148, 136, .12), transparent 36%),
        radial-gradient(circle at 74% 86%, rgba(124, 58, 237, .10), transparent 34%),
        radial-gradient(rgba(27, 27, 58, .06) 1px, transparent 1.4px);
    background-size: 100% 100%, 100% 100%, 100% 100%, 24px 24px;
    color: #1b1b3a;
    display: none; overflow-y: auto; overscroll-behavior: contain;
}
body.menu-open #nav-drawer {
    display: block;
    animation: nav-fade-in .18s ease-out;
}
@keyframes nav-fade-in {
    from { opacity: 0; transform: translateY(-6px); }
    to   { opacity: 1; transform: translateY(0); }
}
.nav-accent-bar {
    position: sticky; top: 0; z-index: 5;
    width: 100%; height: 4px;
    background: linear-gradient(90deg, #16a34a 0%, #eab308 32%, #ef4444 62%, #ec4899 84%, #7c3aed 100%);
}
.nav-inner {
    position: relative; z-index: 1;
    max-width: 1220px; margin: 0 auto;
    padding: 20px clamp(20px, 4vw, 48px) 56px;
}
.nav-header {
    display: flex; align-items: center; justify-content: space-between; gap: 16px;
    padding-bottom: 22px; margin-bottom: 28px;
    border-bottom: 1px solid rgba(27, 27, 58, .09);
}
.nav-brand {
    display: inline-flex; align-items: center; gap: 12px;
    text-decoration: none; color: #1b1b3a;
}
.nav-brand img { height: 34px; width: auto; display: block; }
.nav-brand-city {
    font-size: 12px; font-weight: 800; letter-spacing: .16em;
    text-transform: uppercase; color: #5b5772;
}
#nav-close {
    width: 46px; height: 46px; border-radius: 50%;
    border: 2px solid rgba(27, 27, 58, .12);
    background: #ffdf00; color: #1b1b3a;
    display: inline-flex; align-items: center; justify-content: center;
    cursor: pointer; flex: 0 0 auto; padding: 0;
    box-shadow: 0 6px 18px rgba(10, 24, 34, .18);
    transition: transform .16s ease, background .16s ease, box-shadow .16s ease;
}
#nav-close:hover {
    background: #ffe94d; transform: scale(1.05);
    box-shadow: 0 10px 24px rgba(10, 24, 34, .24);
}
#nav-close:active { transform: scale(.97); }
#nav-close:focus-visible { outline: 3px solid #1b1b3a; outline-offset: 2px; }
.nav-cols {
    display: grid; grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: clamp(18px, 3vw, 28px);
}
.nav-col {
    background: rgba(255, 255, 255, .92);
    border: 1px solid #eceaf3;
    border-top: 4px solid #ffdf00;
    border-radius: 20px;
    padding: 22px 20px 18px;
    box-shadow: 0 12px 32px rgba(27, 27, 58, .05);
    backdrop-filter: blur(6px);
}
.nav-col:nth-child(2) { border-top-color: #0d9488; }
.nav-col:nth-child(3) { border-top-color: #7c3aed; }
.nav-col-title {
    margin: 0 0 14px; padding-bottom: 8px; display: inline-block;
    border-bottom: 2px solid rgba(27, 27, 58, .10);
    font-size: 12.5px; font-weight: 800; letter-spacing: .12em;
    text-transform: uppercase; color: #1b1b3a;
}
.nav-list {
    list-style: none; margin: 0; padding: 0;
    display: flex; flex-direction: column; gap: 4px;
}
.nav-link {
    display: flex; align-items: center; justify-content: space-between; gap: 12px;
    padding: 10px 12px; border-radius: 11px;
    text-decoration: none; color: #1b1b3a;
    font-size: 16.5px; font-weight: 600; line-height: 1.3;
    transition: background .16s ease, color .16s ease, transform .16s ease;
}
.nav-link:hover, .nav-link:focus-visible {
    background: #fff8c5; color: #111129; transform: translateX(4px); outline: none;
}
.nav-arr {
    font-size: 15px; color: #7c7894; flex: 0 0 auto;
    transition: transform .16s ease, color .16s ease;
}
.nav-link:hover .nav-arr, .nav-link:focus-visible .nav-arr {
    color: #1b1b3a; transform: translateX(3px);
}
.nav-showcase-head {
    display: flex; align-items: center; justify-content: space-between; gap: 12px;
    margin: 28px 0 14px;
}
.nav-showcase-title {
    margin: 0; font-size: 12px; font-weight: 800; letter-spacing: .14em;
    text-transform: uppercase; color: #5b5772;
}
.nav-showcase {
    display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 16px;
}
.nav-card {
    position: relative; display: block; height: 138px; overflow: hidden;
    border-radius: 16px; border: 1px solid rgba(27, 27, 58, .10);
    text-decoration: none; color: #ffffff;
    box-shadow: 0 10px 24px rgba(27, 27, 58, .10);
    transition: transform .18s ease, box-shadow .18s ease;
}
.nav-card:hover, .nav-card:focus-visible {
    transform: translateY(-3px); box-shadow: 0 16px 32px rgba(27, 27, 58, .18); outline: none;
}
.nav-card img {
    width: 100%; height: 100%; object-fit: cover; display: block;
    transition: transform .35s ease;
}
.nav-card:hover img { transform: scale(1.06); }
.nav-card-scrim {
    position: absolute; inset: 0;
    background: linear-gradient(180deg, rgba(16, 20, 44, .06) 20%, rgba(16, 20, 44, .82) 100%);
}
.nav-card-body {
    position: absolute; left: 14px; right: 14px; bottom: 12px; z-index: 1;
    display: flex; align-items: flex-end; justify-content: space-between; gap: 8px;
}
.nav-card-tag {
    display: inline-block; padding: 2px 8px; margin-bottom: 5px; border-radius: 999px;
    background: #ffdf00; color: #1b1b3a; font-size: 10px; font-weight: 800;
    letter-spacing: .08em; text-transform: uppercase;
}
.nav-card-name {
    display: block; font-size: 15px; font-weight: 800; line-height: 1.2; color: #ffffff;
}
.nav-card-go {
    width: 28px; height: 28px; border-radius: 50%; flex: 0 0 auto;
    background: rgba(255, 255, 255, .92); color: #1b1b3a;
    display: inline-flex; align-items: center; justify-content: center;
    font-size: 14px; font-weight: 800;
}

#dim {
    position: fixed; inset: 0;
    background: rgba(10, 10, 28, .66);
    backdrop-filter: blur(5px);
    display: none; z-index: 5;
}
body.open #dim { display: block; }

/* Search bar jumps sharp and crisp IN FRONT of #dim when clicked */
#content {
    position: relative; z-index: 4; width: 100%;
    transition: transform .22s ease;
}
body.open #content {
    position: fixed; top: 82px; left: 50%; transform: translateX(-50%);
    width: min(720px, calc(100vw - 28px)); z-index: 10;
}
body.open.voice-modal #content {
    top: 50%;
    left: 50%;
    transform: translate(-50%, -50%);
    width: min(760px, calc(100vw - 24px));
    z-index: 15;
}
body.open.voice-modal #list {
    max-height: 44vh;
}

#box {
    background: rgba(255, 255, 255, .96);
    border: 2px solid #28245f;
    border-radius: 16px;
    text-align: left;
    box-shadow: 0 8px 24px rgba(27, 27, 58, .12);
    overflow: hidden;
    transition: box-shadow .2s ease, background .2s ease, border-radius .2s ease;
}
#box:hover { background: #ffffff; }
body.open #box {
    background: #ffffff;
    border-radius: 22px;
    border-color: #ffdf00;
    box-shadow: 0 28px 72px rgba(0, 0, 0, .48);
}

#row { position: relative; height: 50px; display: flex; align-items: center; }
body.open #row { height: 60px; }
#q {
    flex: 1; height: 100%; border: 0; outline: 0; background: transparent;
    padding: 0 88px 0 52px; font: inherit; font-size: 15px; font-weight: 500; color: #171717;
}
body.open #q { font-size: 17px; padding: 0 132px 0 56px; }
#q::placeholder { color: #6e6c82; }
#search-icon {
    position: absolute; left: 18px; top: 50%; z-index: 1;
    width: 18px; height: 18px; transform: translateY(-50%);
    color: #55545d; pointer-events: none;
}
#search-icon svg { display: block; width: 100%; height: 100%; stroke: currentColor; }

#voice {
    display: inline-flex; align-items: center; justify-content: center;
    width: 100%; height: 100%; pointer-events: none;
}
#go:disabled { opacity: .45; cursor: not-allowed; }
#voice svg { stroke: currentColor; transition: transform .18s ease; }
#go:hover #voice svg { transform: scale(1.08); }
@keyframes voice-blink {
    0%, 100% {
        background: #dc2626;
        color: #ffffff;
        box-shadow: 0 0 0 0 rgba(220, 38, 38, .65);
        transform: translateY(-50%) scale(1);
    }
    50% {
        background: #ef4444;
        color: #ffffff;
        box-shadow: 0 0 0 8px rgba(220, 38, 38, 0);
        transform: translateY(-50%) scale(1.05);
    }
}
@keyframes voice-dot-blink {
    0%, 100% { opacity: 1; transform: scale(1); }
    50%      { opacity: .25; transform: scale(.72); }
}
@keyframes voice-bar {
    0%, 100% { transform: scaleY(.38); }
    50%      { transform: scaleY(1); }
}
.voice-sr-only { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden; clip: rect(0,0,0,0); white-space: nowrap; border: 0; }

#clear {
    position: absolute; right: 98px; top: 50%; transform: translateY(-50%);
    width: 26px; height: 26px; border: 0; background: transparent; cursor: pointer;
    padding: 0; display: none;
}
body.open.has-q #clear { display: block; }
#sep { display: none; }
#go {
    position: absolute; right: 5px; top: 50%; transform: translateY(-50%);
    width: 74px; height: 38px; padding: 0; border: 0; border-radius: 12px;
    background: #1b1b3a; color: #ffdf00;
    font: inherit; cursor: pointer; display: inline-flex; align-items: center; justify-content: center;
    transition: background .18s ease, color .18s ease, box-shadow .18s ease;
}
body.open #go { width: 84px; height: 46px; right: 7px; border-radius: 14px; }
#go:hover { background: #292954; color: #ffdf00; }
#go.listening {
    background: #dc2626 !important; color: #ffffff !important;
    animation: voice-blink .9s ease-in-out infinite;
}
body.voice-active #box {
    border-color: #dc2626;
    box-shadow: 0 24px 64px rgba(220, 38, 38, .28), 0 12px 32px rgba(0, 0, 0, .38);
}
#go svg { stroke: currentColor; }

#voice-banner {
    display: none; align-items: center; flex-wrap: wrap; gap: 10px;
    padding: 11px 16px; border-top: 1px solid #f2e8e8;
    background: #fff5f5; color: #991b1b;
    font-size: 13.5px; font-weight: 600;
}
#voice-banner.visible { display: flex; }
body:not(.open) #voice-banner,
body:not(.voice-modal) #voice-banner,
body:not(.open) #voice-try,
body:not(.voice-modal) #voice-try {
    display: none !important;
}
#voice-banner.error { background: #fef2f2; color: #991b1b; }
#voice-banner.done { background: #f4f6fb; color: #1b1b3a; border-top-color: #eceaf3; }
.voice-dot {
    width: 10px; height: 10px; border-radius: 50%; flex: 0 0 auto;
    background: #dc2626; animation: voice-dot-blink .85s ease-in-out infinite;
}
#voice-banner.done .voice-dot,
#voice-banner.error .voice-dot { display: none; }
.voice-bars {
    display: none; align-items: center; gap: 3px; height: 15px; flex: 0 0 auto;
}
#voice-banner.listening .voice-bars { display: inline-flex; }
.voice-bars i {
    display: block; width: 3px; height: 100%; border-radius: 99px;
    background: #dc2626; transform-origin: center;
    animation: voice-bar .7s ease-in-out infinite;
}
.voice-bars i:nth-child(2) { animation-delay: .15s; }
.voice-bars i:nth-child(3) { animation-delay: .3s; }
#voice-banner-text { flex: 1 1 180px; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
#voice-banner-hint { font-size: 12px; font-weight: 600; opacity: .78; flex: 0 0 auto; }
#voice-lang {
    height: 30px;
    max-width: 175px;
    padding: 0 10px;
    border-radius: 999px;
    border: 1px solid rgba(153, 27, 27, .24);
    background: #ffffff;
    color: #1b1b3a;
    font: inherit;
    font-size: 12px;
    font-weight: 700;
    cursor: pointer;
    flex: 0 0 auto;
    outline: none;
    transition: border-color .16s ease, box-shadow .16s ease;
}
#voice-lang:hover, #voice-lang:focus {
    border-color: #991b1b;
    box-shadow: 0 2px 8px rgba(153, 27, 27, .14);
}
@media (max-width: 600px) {
    #voice-lang { max-width: 135px; font-size: 11px; padding: 0 6px; }
}
#voice-try {
    display: none;
    padding: 14px 18px 16px;
    border-top: 1px solid #eceaf3;
    background: #faf9fd;
    color: #1b1b3a;
}
#voice-try.visible { display: block; }
.voice-try-head {
    display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px;
    margin-bottom: 6px;
}
.voice-try-title {
    font-size: 15px; font-weight: 800; color: #991b1b;
}
#voice-retry {
    padding: 7px 14px; border-radius: 999px; border: 0;
    background: #dc2626; color: #ffffff; font: inherit; font-size: 12.5px; font-weight: 700;
    cursor: pointer; transition: background .16s ease, transform .16s ease;
}
#voice-retry:hover { background: #b91c1c; transform: translateY(-1px); }
.voice-try-sub {
    font-size: 12.5px; font-weight: 700; color: #56536b; margin-bottom: 9px;
}
.voice-try-chips {
    display: flex; flex-wrap: wrap; gap: 7px;
}
.voice-try-chip {
    padding: 7px 13px; border-radius: 999px;
    border: 1px solid #d9d5e8; background: #ffffff; color: #1b1b3a;
    font: inherit; font-size: 12.5px; font-weight: 700; cursor: pointer;
    transition: background .16s ease, border-color .16s ease, color .16s ease;
}
.voice-try-chip:hover {
    background: #1b1b3a; border-color: #1b1b3a; color: #ffdf00;
}

#list { display: none; border-top: 1px solid #eceaf3; padding: 8px; max-height: 62vh; overflow: auto; }
body.open.has-q #list { display: block; }
.item {
    display: flex; align-items: center; justify-content: space-between; gap: 12px;
    padding: 11px 14px; text-decoration: none; color: #171717;
    font-size: 15.5px; line-height: 1.35; border-radius: 12px; cursor: pointer;
}
.item:hover, .item.active { background: #f2effa; }
.item b { font-weight: 700; color: #1b1b3a; }
.item span { font-size: 12px; color: #666677; font-weight: 500; text-align: right; }
.item.smart { border-top: 1px solid #eceaf3; border-radius: 0 0 12px 12px; margin-top: 6px; }
.empty { padding: 12px 14px 6px; font-size: 13.5px; color: #666677; }

#close {
    position: fixed; right: 24px; top: 18px; z-index: 12; width: 46px; height: 46px;
    border-radius: 50%; border: 0; background: #fff; cursor: pointer; display: none;
    align-items: center; justify-content: center; box-shadow: 0 6px 18px rgba(0, 0, 0, .32);
}
body.open #close { display: flex; }

.ed-rail { display: none !important; }
@media (max-width: 900px) {
    .nav-cols { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 20px; }
    .nav-showcase { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 780px) {
    #herobg, #topbar { height: 76px; }
    #topbar {
        padding: 0 12px; gap: 8px;
        grid-template-columns: auto minmax(0, 1fr) auto;
    }
    #hdr-dots { display: none; }
    #content, #box { min-width: 0; }
    #day-pill { padding: 7px 11px; font-size: 11px; gap: 6px; }
    #row { height: 44px; }
    #q { font-size: 13.5px; padding: 0 68px 0 38px; min-width: 0; }
    body.open #q { font-size: 14.5px; padding: 0 106px 0 38px; }
    #search-icon { left: 12px; width: 16px; height: 16px; }
    #go { width: 56px; height: 34px; right: 5px; padding: 0; }
    body.open #go { width: 62px; height: 40px; right: 6px; }
    #clear { right: 74px; }
    #close { right: 12px; top: 12px; width: 40px; height: 40px; }
    #menu-btn { width: 40px; height: 40px; }
    #menu-btn svg { width: 19px; height: 19px; }
}
@media (max-width: 640px) {
    .nav-cols { grid-template-columns: 1fr; gap: 16px; }
    .nav-header { margin-bottom: 20px; padding-bottom: 16px; }
    .nav-brand img { height: 28px; }
    .nav-link { font-size: 16px; padding: 9px 11px; }
    #nav-close { width: 40px; height: 40px; }
    .nav-showcase { grid-template-columns: 1fr; gap: 12px; }
    .nav-card { height: 118px; }
}
@media (max-width: 440px) {
    #day-wrap { display: none; }
    #topbar { grid-template-columns: minmax(0, 1fr) auto; }
}
</style>
</head>
<body class="__RESULTS_PAGE_CLASS__">
<div id="herobg"><div id="hdr-dots" aria-hidden="true"></div></div>
<div id="dim"></div>
<div id="topbar">
    <div id="day-wrap">
        <div id="day-pill" aria-live="polite"><span id="day-dot"></span><span id="day-text">Happy Today</span></div>
    </div>
    <div id="content">
        <div id="box">
            <div id="row">
                <span id="search-icon" aria-hidden="true">
                    <svg viewBox="0 0 24 24" fill="none" stroke-width="2.2" stroke-linecap="round">
                        <circle cx="10.5" cy="10.5" r="6.5"></circle>
                        <line x1="15.5" y1="15.5" x2="21" y2="21"></line>
                    </svg>
                </span>
                <input id="q" type="text" autocomplete="off" spellcheck="false"
                       placeholder="Search shops, brands, food, services..." aria-label="Search">
                <button id="clear" aria-label="Clear" title="Clear">
                    <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="#444" stroke-width="2.6" stroke-linecap="round"><line x1="5" y1="5" x2="19" y2="19"/><line x1="19" y1="5" x2="5" y2="19"/></svg>
                </button>
                <span id="voice-status" class="voice-sr-only" aria-live="polite"></span>
                <span id="sep"></span>
                <button id="go" type="button" aria-label="Start voice search" title="Search by voice">
                    <span id="voice" aria-hidden="true">
                        <svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="2" width="6" height="12" rx="3"></rect><path d="M5 10v2a7 7 0 0 0 14 0v-2M12 19v3M8 22h8"></path></svg>
                    </span>
                </button>
            </div>
            <div id="voice-banner" aria-live="polite">
                <span class="voice-dot" aria-hidden="true"></span>
                <span class="voice-bars" aria-hidden="true"><i></i><i></i><i></i></span>
                <span id="voice-banner-text"></span>
                <span id="voice-banner-hint"></span>
                <select id="voice-lang" aria-label="Voice language" title="Change voice language">
                    <optgroup label="English (Default)">
                        <option value="en-GB" selected>English (UK)</option>
                        <option value="en-US">English (USA)</option>
                        <option value="en-IN">English (India)</option>
                    </optgroup>
                    <optgroup label="Indian Languages">
                        <option value="ta-IN">Tamil (தமிழ்)</option>
                        <option value="kn-IN">Kannada (ಕನ್ನಡ)</option>
                        <option value="hi-IN">Hindi (हिन्दी)</option>
                        <option value="ml-IN">Malayalam (മലയാളം)</option>
                        <option value="te-IN">Telugu (తెలుగు)</option>
                        <option value="mr-IN">Marathi (मराठी)</option>
                        <option value="bn-IN">Bengali (বাংলা)</option>
                        <option value="gu-IN">Gujarati (ગુજરાતી)</option>
                        <option value="pa-IN">Punjabi (ਪੰਜਾਬੀ)</option>
                    </optgroup>
                    <optgroup label="International">
                        <option value="pt-PT">Portuguese (Portugal)</option>
                        <option value="pt-BR">Portuguese (Brazil)</option>
                        <option value="es-ES">Spanish (Español)</option>
                        <option value="fr-FR">French (Français)</option>
                        <option value="de-DE">German (Deutsch)</option>
                        <option value="it-IT">Italian (Italiano)</option>
                        <option value="nl-NL">Dutch (Nederlands)</option>
                        <option value="pl-PL">Polish (Polski)</option>
                        <option value="sv-SE">Swedish (Svenska)</option>
                        <option value="ar-SA">Arabic (العربية)</option>
                        <option value="ja-JP">Japanese (日本語)</option>
                        <option value="ko-KR">Korean (한국어)</option>
                        <option value="zh-CN">Chinese (中文)</option>
                    </optgroup>
                </select>
            </div>
            <div id="voice-try" aria-live="polite">
                <div class="voice-try-head">
                    <span class="voice-try-title" id="voice-try-title">Sorry, I didn't hear that.</span>
                    <button id="voice-retry" type="button">Tap mic &amp; try again</button>
                </div>
            </div>
            <div id="list"></div>
        </div>
    </div>
    <div id="menu-wrap">
        <button id="menu-btn" type="button" aria-label="Open navigation menu" aria-expanded="false" aria-controls="nav-drawer" title="Menu">
            <svg viewBox="0 0 24 24" width="21" height="21" fill="none" stroke="#1b1b3a" stroke-width="2.5" stroke-linecap="round" aria-hidden="true">
                <line x1="4" y1="6.5" x2="20" y2="6.5"/>
                <line x1="4" y1="12" x2="20" y2="12"/>
                <line x1="4" y1="17.5" x2="20" y2="17.5"/>
            </svg>
        </button>
    </div>
</div>
<button id="close" aria-label="Close search">
    <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="#1b1b3a" stroke-width="3.2" stroke-linecap="round"><line x1="5" y1="5" x2="19" y2="19"/><line x1="19" y1="5" x2="5" y2="19"/></svg>
</button>
<div id="nav-drawer" role="dialog" aria-modal="true" aria-label="Site navigation" aria-hidden="true" tabindex="-1">
    <div class="nav-accent-bar" aria-hidden="true"></div>
    <div class="nav-inner">
        <div class="nav-header">
            <a class="nav-brand" href="?" data-route="?" aria-label="Livat Hammersmith Home">
                <img src="__LOGO__" alt="Livat">
                <span class="nav-brand-city">Hammersmith</span>
            </a>
            <button id="nav-close" type="button" aria-label="Close navigation menu" title="Close menu (Esc)">
                <svg viewBox="0 0 24 24" width="21" height="21" fill="none" stroke="#1b1b3a" stroke-width="2.6" stroke-linecap="round" aria-hidden="true">
                    <line x1="6" y1="6" x2="18" y2="18"/>
                    <line x1="18" y1="6" x2="6" y2="18"/>
                </svg>
            </button>
        </div>
        <nav class="nav-cols" aria-label="Main navigation">
            <div class="nav-col">
                <h3 class="nav-col-title">Shops</h3>
                <ul class="nav-list">
                    <li><a class="nav-link" href="?cat=shops" data-route="?cat=shops"><span>Shops</span><span class="nav-arr" aria-hidden="true">&#8594;</span></a></li>
                    <li><a class="nav-link" href="?cat=food" data-route="?cat=food"><span>Eat &amp; Drink</span><span class="nav-arr" aria-hidden="true">&#8594;</span></a></li>
                    <li><a class="nav-link" href="?cat=offers" data-route="?cat=offers"><span>Offers</span><span class="nav-arr" aria-hidden="true">&#8594;</span></a></li>
                    <li><a class="nav-link" href="?info=floor-plan" data-route="?info=floor-plan"><span>Floor plan</span><span class="nav-arr" aria-hidden="true">&#8594;</span></a></li>
                    <li><a class="nav-link" href="?cat=entertainment" data-route="?cat=entertainment"><span>Entertainment</span><span class="nav-arr" aria-hidden="true">&#8594;</span></a></li>
                </ul>
            </div>
            <div class="nav-col">
                <h3 class="nav-col-title">The Meeting Place</h3>
                <ul class="nav-list">
                    <li><a class="nav-link" href="?cat=news" data-route="?cat=news"><span>News</span><span class="nav-arr" aria-hidden="true">&#8594;</span></a></li>
                    <li><a class="nav-link" href="?cat=services" data-route="?cat=services"><span>Services</span><span class="nav-arr" aria-hidden="true">&#8594;</span></a></li>
                    <li><a class="nav-link" href="?cat=events" data-route="?cat=events"><span>Events</span><span class="nav-arr" aria-hidden="true">&#8594;</span></a></li>
                    <li><a class="nav-link" href="?shop=https%3A%2F%2Fpreprod.livli.com%2Fhammersmith%2Fen%2Fshops%2Fikea-shop" data-route="?shop=https%3A%2F%2Fpreprod.livli.com%2Fhammersmith%2Fen%2Fshops%2Fikea-shop"><span>IKEA</span><span class="nav-arr" aria-hidden="true">&#8594;</span></a></li>
                    <li><a class="nav-link" href="?cat=offers" data-route="?cat=offers"><span>Test offer</span><span class="nav-arr" aria-hidden="true">&#8594;</span></a></li>
                </ul>
            </div>
            <div class="nav-col">
                <h3 class="nav-col-title">About Livat</h3>
                <ul class="nav-list">
                    <li><a class="nav-link" href="?info=who-we-are" data-route="?info=who-we-are"><span>Who we are</span><span class="nav-arr" aria-hidden="true">&#8594;</span></a></li>
                    <li><a class="nav-link" href="?info=sustainability" data-route="?info=sustainability"><span>Sustainability</span><span class="nav-arr" aria-hidden="true">&#8594;</span></a></li>
                    <li><a class="nav-link" href="?info=opening-hours" data-route="?info=opening-hours"><span>Opening hours</span><span class="nav-arr" aria-hidden="true">&#8594;</span></a></li>
                    <li><a class="nav-link" href="?info=get-to-us" data-route="?info=get-to-us"><span>Get to us</span><span class="nav-arr" aria-hidden="true">&#8594;</span></a></li>
                    <li><a class="nav-link" href="?info=contact-us" data-route="?info=contact-us"><span>Contact us</span><span class="nav-arr" aria-hidden="true">&#8594;</span></a></li>
                    <li><a class="nav-link" href="?info=newsletter" data-route="?info=newsletter"><span>Newsletter subscription</span><span class="nav-arr" aria-hidden="true">&#8594;</span></a></li>
                    <li><a class="nav-link" href="?cat=offers" data-route="?cat=offers"><span>campaign test</span><span class="nav-arr" aria-hidden="true">&#8594;</span></a></li>
                </ul>
            </div>
        </nav>
        <div class="nav-bg-visual" aria-hidden="true">
            <div class="nav-bg-slide s1"><img src="https://images.unsplash.com/photo-1517836357463-d25dfeac3438?auto=format&fit=crop&w=2400&q=85" alt=""><span>Sports</span></div>
            <div class="nav-bg-slide s2"><img src="https://images.unsplash.com/photo-1504674900247-0877df9cc836?auto=format&fit=crop&w=2400&q=85" alt=""><span>Food</span></div>
            <div class="nav-bg-slide s3"><img src="https://images.unsplash.com/photo-1483985988635-767283783840?auto=format&fit=crop&w=2400&q=85" alt=""><span>Fashion</span></div>
            <div class="nav-bg-slide s4"><img src="https://images.unsplash.com/photo-1498049794561-7780e7231661?auto=format&fit=crop&w=2400&q=85" alt=""><span>Electronics</span></div>
            <div class="nav-bg-slide s5"><img src="https://images.unsplash.com/photo-1514362545857-3bc16c4c7d1b?auto=format&fit=crop&w=2400&q=85" alt=""><span>Drink</span></div>
            <div class="nav-bg-slide s6"><img src="https://images.unsplash.com/photo-1492684223066-81342ee5ff30?auto=format&fit=crop&w=2400&q=85" alt=""><span>Events</span></div>
        </div>
        <style>
        .nav-bg-visual {
            position: fixed;
            inset: 0;
            z-index: -1;
            overflow: hidden;
            pointer-events: none;
        }
        .nav-bg-slide {
            position: absolute;
            inset: 0;
            opacity: 0;
            animation: navBgCycle 12s infinite ease-in-out;
        }
        .nav-bg-slide.s1 { animation-delay: 0s; }
        .nav-bg-slide.s2 { animation-delay: 2s; }
        .nav-bg-slide.s3 { animation-delay: 4s; }
        .nav-bg-slide.s4 { animation-delay: 6s; }
        .nav-bg-slide.s5 { animation-delay: 8s; }
        .nav-bg-slide.s6 { animation-delay: 10s; }
        .nav-bg-slide img {
            width: 100%;
            height: 100%;
            object-fit: cover;
            filter: saturate(1.2) contrast(1.05);
            transform: scale(1.06);
            animation: navBgPan 12s infinite alternate ease-in-out;
        }
        .nav-bg-slide span {
            position: absolute;
            bottom: 24px;
            right: 32px;
            padding: 8px 18px;
            border-radius: 999px;
            background: rgba(17, 22, 43, .82);
            color: #ffdf00;
            font-size: 13px;
            font-weight: 700;
            letter-spacing: .05em;
            text-transform: uppercase;
        }
        .nav-bg-visual::after {
            content: "";
            position: absolute;
            inset: 0;
            background: rgba(255, 255, 255, .36);
            backdrop-filter: blur(1px);
        }
        @keyframes navBgCycle {
            0% { opacity: 0; }
            3%, 17% { opacity: 1; }
            22%, 100% { opacity: 0; }
        }
        @keyframes navBgPan {
            0% { transform: scale(1.03) translate3d(0, 0, 0); }
            100% { transform: scale(1.13) translate3d(-1.5%, -1%, 0); }
        }
        </style>
    </div>
</div>

<script>
const DATA = __DATA__;
const BRANDS = __BRANDS__;
const SYN = __SYN__;
const frame = window.frameElement;
if (frame) {
    try {
        frame.style.setProperty('position', 'fixed', 'important');
        frame.style.setProperty('top', '0px', 'important');
        frame.style.setProperty('left', '0px', 'important');
        frame.style.setProperty('width', '100%', 'important');
        frame.style.setProperty('height', (window.innerWidth < 780 ? 76 : 84) + 'px', 'important');
        frame.style.setProperty('z-index', '2147483000', 'important');
        frame.style.setProperty('border', '0', 'important');
        frame.setAttribute('data-livat-search-frame', '1');
        frame.setAttribute('allow', 'microphone *; clipboard-read *; clipboard-write *');
    } catch (e) {}
}
const q = document.getElementById('q');
const list = document.getElementById('list');
const voiceBox = document.getElementById('go');
const voiceButton = document.getElementById('go');
const voiceStatus = document.getElementById('voice-status');
const voiceBanner = document.getElementById('voice-banner');
const voiceBannerText = document.getElementById('voice-banner-text');
const voiceBannerHint = document.getElementById('voice-banner-hint');
const voiceTryBox = document.getElementById('voice-try');
const voiceTryTitle = document.getElementById('voice-try-title');
const voiceRetryBtn = document.getElementById('voice-retry');
const voiceLangSelect = document.getElementById('voice-lang');
let voiceRecognition = null;
let voiceListening = false;
let voiceBannerTimer = null;
let voiceSilenceTimer = null;
let voicePauseTimer = null;
let voiceGotSpeech = false;
let voiceLastRaw = '';
let shown = [];
let active = -1;

try {
    const savedLang = localStorage.getItem('livat_voice_lang');
    if (savedLang && voiceLangSelect && Array.from(voiceLangSelect.options).some(o => o.value === savedLang)) {
        voiceLangSelect.value = savedLang;
    }
} catch (err) {}

function getSelectedVoiceLang() {
    const chosen = voiceLangSelect ? String(voiceLangSelect.value || '').trim() : 'en-GB';
    return chosen || 'en-GB';
}

if (voiceLangSelect) {
    voiceLangSelect.addEventListener('change', () => {
        try { localStorage.setItem('livat_voice_lang', voiceLangSelect.value); } catch (err) {}
        if (voiceListening && voiceRecognition) {
            try { voiceRecognition.abort(); } catch (err) {}
            voiceListening = false;
            setTimeout(() => startVoiceListening(), 120);
        }
    });
}

function clearVoiceTimers() {
    if (voiceSilenceTimer) { clearTimeout(voiceSilenceTimer); voiceSilenceTimer = null; }
    if (voicePauseTimer) { clearTimeout(voicePauseTimer); voicePauseTimer = null; }
}

function showVoiceTry(show, titleText) {
    if (!voiceTryBox) return;
    if (titleText && voiceTryTitle) voiceTryTitle.textContent = titleText;
    voiceTryBox.classList.toggle('visible', Boolean(show));
}

// Speech-to-text voice search. Clicking the dark voice box centers the panel,
// turns the box red & blinks while listening across any language, and understands
// full spoken questions ('where can i bye coffee', 'where can i find shoe shop').
function setVoiceVisual(activeState) {
    document.body.classList.toggle('voice-active', activeState);
    if (voiceBox) voiceBox.classList.toggle('listening', activeState);
    if (voiceButton) voiceButton.classList.toggle('listening', activeState);
}

function showVoiceBanner(mode, text, hint, autoHideMs) {
    if (voiceBannerTimer) { clearTimeout(voiceBannerTimer); voiceBannerTimer = null; }
    if (!voiceBanner) return;
    voiceBanner.className = mode ? ('visible ' + mode) : '';
    if (voiceBannerText) voiceBannerText.textContent = text || '';
    if (voiceBannerHint) voiceBannerHint.textContent = hint || '';
    if (autoHideMs && mode) {
        voiceBannerTimer = setTimeout(() => {
            if (!voiceListening && voiceBanner) voiceBanner.className = '';
        }, autoHideMs);
    }
}

const VOICE_MULTILINGUAL_MAP = [
    [/காபி|கஃபே|கொஃபி|ಕಾಫಿ|ಕಫೆ|काफी|कॉफी|कॉफ़ी|കാപ്പി|കഫേ|కాఫీ|కెఫే|caf[eé]|kaffee|caff[eè]|قهوة|コーヒー|珈琲|咖啡|커피|kawa|kahve/gi, 'coffee'],
    [/காலணி|ஷூ|செருப்பு|ಶೂ|ಶೂಸ್|ಚಪ್ಪಲಿ|ಪಾದರಕ್ಷೆ|जूते|जूता|चप्पल|ഷൂ|ഷൂസ്|ചെരുപ്പ്|షూ|షూస్|చెప్పులు|zapatos|calzado|chaussures|schuhe|scarpe|sapatos?|buty|ayakkab[ıi]|أحذية|حذاء|靴|シューズ|鞋|신발/gi, 'shoes'],
    [/உடை|ஆடை|துணி|பேன்ட்|சட்டை|ಬಟ್ಟೆ|ಉಡುಪು|ಫ್ಯಾಷನ್|कपड़े|फैशन|വസ്ത്രം|വസ്ത്രങ്ങൾ|ഫാഷൻ|బట్టలు|దుస్తులు|ఫ్యాషన్|ropa|roupas?|moda|v[êe]tements|kleidung|abbigliamento|odzie[żz]|giyim|ملابس|موضة|ファッション|服|服装|时尚|패션/gi, 'fashion'],
    [/விளையாட்டு|ஸ்போர்ட்ஸ்|ಕ್ರೀಡೆ|ಸ್ಪೋರ್ಟ್ಸ್|खेल|स्पोर्ट्स|സ്പോർട്സ്|കായികം|స్పోర్ట్స్|క్రీడలు|deportes|desporto|esporte|sport[s]?|спорт|رياضة|スポーツ|運動|体育|运动|스포츠/gi, 'sports'],
    [/உணவு|உணவகம்|சாப்பாடு|ஆಹಾರ|ಊಟ|ಹೋಟೆಲ್|खाना|भोजन|रेस्तरां|ഭക്ഷണം|ഹോട്ടൽ|റസ്റ്റോറന്റ്|భోజనం|ఆహారం|రెస్టారెంట్|comida|restaurante|nourriture|essen|cibo|jedzenie|yemek|طعام|مطعم|食事|レストラン|美食|餐厅|음식|식당/gi, 'food restaurant'],
    [/மருந்து|மருந்தகம்|ಔಷಧ|ಫಾರ್ಮಸಿ|दवा|फार्मेसी|ഫാർമസി|മരുന്ന്|ఫార్మసీ|మందులు|farm[aá]cia|pharmacie|apotheke|apteka|eczane|صيدلية|薬局|药店|약국/gi, 'pharmacy'],
    [/வங்கி|பணம்|ಬ್ಯಾಂಕ್|ಹಣ|बैंक|ബാങ്ക്|പണം|బ్యాంక్|డబ్బు|banco|banque|bank|banca|بنك|مصرف|銀行|银行|은행/gi, 'bank'],
    [/மின்னணு|மொபைல்|போன்|ಫೋನ್|ಮೊಬೈಲ್|ಎಲೆಕ್ಟ್ರಾನಿಕ್ಸ್|मोबाइल|फोन|लैपटॉप|ഫോൺ|മൊബൈൽ|ഇലക്ട്രോണിക്സ്|ఫోన్|మొబైల్|ఎలక్ట్రానిక్స్|electr[oó]nica|eletr[oó]nica|tel[eé]fono|telem[oó]vel|t[eé]l[eé]phone|handy|elektronik|إلكترونيات|هاتف|電子|スマホ|电子|手机|전자/gi, 'electronics mobile'],
    [/கடிகாரம்|வாட்ச்|ವಾಚ್|ಗಡಿಯಾರ|घड़ी|വാച്ച്|വച്ച|వాచ్|గడియారం|reloj|rel[oó]gio|montre|uhr|orologio|zegarek|saat|ساعة|時計|手表|시계/gi, 'watch'],
    [/பல்பொருள்|மளிகை|ಸೂಪರ್|ಕಿರಾಣಿ|सुपरमार्केट|किराना|സൂപ്പർമാർക്കറ്റ്|പലചരക്ക്|సూపర్|కిరాణా|supermercado|supermarch[eé]|supermarkt|supermercato|سوبرماركت|スーパー|超市|슈퍼/gi, 'grocery supermarket'],
    [/아이케아|ikea|இகியா|ஐகியா|ಐಕಿಯಾ|आइकिया|ഐകിയ|ఐకియా|ايكيا|イケア|宜家/gi, 'ikea']
];

const VOICE_FILLER_SET = new Set([
    'where','can','could','would','should','do','does','did','is','are','am','was','were',
    'how','what','which','who','when','i','we','you','me','my','find','get','buy','purchase',
    'look','looking','search','searching','need','want','show','tell','take','go','visit',
    'see','have','has','there','any','some','a','an','the','to','in','at','on','of','for',
    'from','with','by','near','nearest','closest','around','here','please','pls','hey','hi',
    'hello','ok','okay','available','sell','selling','sells','sold',
    'donde','puedo','comprar','buscar','encontrar','quiero','necesito','hay',
    'ou','puis','acheter','trouver','veux','cherche','wo','kann','kaufen','finden',
    'dove','posso','comprare','onde','posso','procurar','kahan','milega','chahiye',
    'enga','venum','irukku','kidaikkum','kitte'
]);

function translateVoicePhrases(raw) {
    let text = String(raw || '').trim();
    VOICE_MULTILINGUAL_MAP.forEach(([re, eng]) => {
        text = text.replace(re, ' ' + eng + ' ');
    });
    return text.replace(/\\s+/g, ' ').trim();
}

function cleanSpokenQuery(raw) {
    let text = translateVoicePhrases(raw).replace(/[.!?,;:"'“”‘’؟。、]+$/g, '').trim();
    const spokenNorms = [
        [/\\bh\\s+and\\s+m\\b/gi, 'H&M'],
        [/\\bo\\s+two\\b/gi, 'O2'],
        [/\\bj\\s+d\\s+sports?\\b/gi, 'JD Sports'],
        [/\\be\\s+e\\b/gi, 'EE'],
        [/\\bsainsbury\\s*s\\b/gi, 'Sainsburys'],
        [/\\bbye\\b/gi, 'buy'],
        [/\\bshoo+e?s?\\b|\\bshoos\\b|\\bshues?\\b/gi, 'shoes'],
        [/\\bkoffee\\b|\\bcofee\\b/gi, 'coffee'],
        [/\\bresturant\\b|\\brestarant\\b/gi, 'restaurant'],
    ];
    spokenNorms.forEach(([re, rep]) => { text = text.replace(re, rep); });
    return text.replace(/\\s+/g, ' ').trim();
}

function extractSearchIntent(raw) {
    const cleaned = cleanSpokenQuery(raw);
    if (!cleaned) return '';
    // Keep exact brand phrases intact when present
    if (/\\b(h&m|o2|jd sports|ee|sainsburys|ikea restaurant|ikea|clarks|foot locker|primark|lidl|costa|wasabi|specsavers|atelier100)\\b/i.test(cleaned)) {
        const tokensAll = cleaned.split(' ').filter(Boolean);
        const kept = tokensAll.filter(w => !VOICE_FILLER_SET.has(norm(w)));
        if (kept.length) return kept.join(' ').trim();
    }
    const tokens = norm(cleaned).split(' ').filter(Boolean);
    if (!tokens.length) return cleaned;
    const meaningful = tokens.filter(t => !VOICE_FILLER_SET.has(t));
    const nonGeneric = meaningful.filter(t => !['shop','shops','store','stores','place','places'].includes(t));
    if (nonGeneric.length) return nonGeneric.join(' ');
    if (meaningful.length) return meaningful.join(' ');
    return cleaned;
}

function pickBestTranscript(result) {
    if (!result || !result.length) return '';
    let fallback = cleanSpokenQuery(result[0].transcript);
    for (let j = 0; j < result.length; j++) {
        const candidate = cleanSpokenQuery(result[j].transcript);
        if (!candidate) continue;
        const intentQ = extractSearchIntent(candidate) || candidate;
        const s = norm(intentQ);
        if (!s) continue;
        const terms = s.split(' ');
        const matched = DATA.some(r => score(r, s, terms) > 0) || Boolean(intentOf(s)) || related(s, terms).items.length > 0;
        if (matched) return candidate;
    }
    return fallback;
}

function stopVoiceSearch() {
    clearVoiceTimers();
    if (voiceRecognition && voiceListening) {
        try { voiceRecognition.stop(); } catch (e) {}
    }
}

function getSpeechRecognitionCtor() {
    try {
        if (window.top && (window.top.SpeechRecognition || window.top.webkitSpeechRecognition)) {
            return window.top.SpeechRecognition || window.top.webkitSpeechRecognition;
        }
    } catch (e) {}
    try {
        if (window.parent && (window.parent.SpeechRecognition || window.parent.webkitSpeechRecognition)) {
            return window.parent.SpeechRecognition || window.parent.webkitSpeechRecognition;
        }
    } catch (e) {}
    return window.SpeechRecognition || window.webkitSpeechRecognition || null;
}

function toggleVoiceSearch() {
    if (voiceListening) { stopVoiceSearch(); return; }

    const SpeechRecognition = getSpeechRecognitionCtor();
    document.body.classList.add('voice-modal');
    setOpen(true);

    if (!SpeechRecognition) {
        const msg = 'Voice search is not supported in this browser. Try Chrome or Edge.';
        voiceStatus.textContent = msg;
        voiceButton.title = msg;
        showVoiceBanner('error', msg, '', 0);
        showVoiceTry(true, "Sorry, I couldn't start voice search.");
        return;
    }

    // Center card, clear stale query/fallback, turn dark box red & blinking immediately
    q.value = '';
    render();
    showVoiceTry(false);
    voiceGotSpeech = false;
    voiceLastRaw = '';
    setVoiceVisual(true);
    showVoiceBanner('listening', 'Listening... Speak now', 'Any language · Tap mic when done');

    try {
        clearVoiceTimers();
        voiceRecognition = new SpeechRecognition();
        voiceRecognition.lang = getSelectedVoiceLang();
        voiceRecognition.continuous = true;
        voiceRecognition.interimResults = true;
        voiceRecognition.maxAlternatives = 5;

        voiceRecognition.onstart = () => {
            voiceListening = true;
            setVoiceVisual(true);
            voiceButton.setAttribute('aria-label', 'Stop voice search');
            voiceButton.title = 'Listening... click to stop';
            voiceStatus.textContent = 'Listening. Speak your search query in any language.';
            showVoiceBanner('listening', 'Listening... Speak now', 'Speak naturally · Tap mic when done');
            clearVoiceTimers();
            voiceSilenceTimer = setTimeout(() => {
                if (voiceListening && !voiceGotSpeech) {
                    try { voiceRecognition.stop(); } catch (e) {}
                }
            }, 6500);
        };

        voiceRecognition.onresult = (event) => {
            let finalParts = [];
            let interimParts = [];
            for (let i = 0; i < event.results.length; i++) {
                const res = event.results[i];
                if (res.isFinal) {
                    finalParts.push(pickBestTranscript(res));
                } else {
                    interimParts.push(cleanSpokenQuery(res[0].transcript));
                }
            }
            const combinedRaw = [...finalParts, ...interimParts].filter(Boolean).join(' ').trim();
            if (combinedRaw) {
                voiceGotSpeech = true;
                voiceLastRaw = combinedRaw;
                if (voiceSilenceTimer) { clearTimeout(voiceSilenceTimer); voiceSilenceTimer = null; }
                const extracted = extractSearchIntent(combinedRaw) || combinedRaw;
                q.value = extracted;
                setOpen(true);
                render();
                if (shown.length) { active = 0; highlight(); }
                voiceStatus.textContent = 'Recognized: ' + combinedRaw;
                showVoiceBanner('listening', 'Hearing: “' + combinedRaw + '”', 'Searching “' + extracted + '”');
                if (voicePauseTimer) clearTimeout(voicePauseTimer);
                const hasFinal = finalParts.length > 0 && interimParts.length === 0;
                voicePauseTimer = setTimeout(() => {
                    if (voiceListening) {
                        try { voiceRecognition.stop(); } catch (e) {}
                    }
                }, hasFinal ? 1600 : 2600);
            }
        };

        voiceRecognition.onerror = (event) => {
            clearVoiceTimers();
            const messages = {
                'not-allowed': 'Microphone permission denied. Please allow microphone access.',
                'service-not-allowed': 'Microphone access is blocked by browser settings.',
                'no-speech': "Sorry, I didn't hear that.",
                'audio-capture': 'No microphone found on this device.',
                'network': 'Speech recognition needs an internet connection.'
            };
            const msg = messages[event.error] || "Sorry, I didn't hear that.";
            voiceListening = false;
            setVoiceVisual(false);
            voiceStatus.textContent = msg;
            voiceButton.title = msg;
            if (event.error !== 'aborted' || !voiceGotSpeech) {
                if (document.body.classList.contains('open') && document.body.classList.contains('voice-modal')) {
                    showVoiceBanner('error', 'Voice status', 'Try speaking closer to the mic', 0);
                    showVoiceTry(true, msg);
                }
            }
        };

        voiceRecognition.onend = () => {
            clearVoiceTimers();
            voiceListening = false;
            setVoiceVisual(false);
            voiceButton.setAttribute('aria-label', 'Start voice search');
            voiceButton.title = 'Search by voice';
            if (!document.body.classList.contains('open') || !document.body.classList.contains('voice-modal')) {
                showVoiceBanner('', '', '');
                showVoiceTry(false);
                return;
            }
            if (voiceGotSpeech && q.value.trim()) {
                const extracted = extractSearchIntent(q.value.trim()) || q.value.trim();
                q.value = extracted;
                render();
                if (shown.length) { active = 0; highlight(); }
                showVoiceTry(false);
                const heardNote = (voiceLastRaw && norm(voiceLastRaw) !== norm(extracted))
                    ? ('Heard “' + voiceLastRaw + '” — showing “' + extracted + '”')
                    : ('Heard “' + extracted + '”');
                voiceStatus.textContent = heardNote;
                showVoiceBanner('done', heardNote, 'Press Enter or click a match', 0);
            } else if (!voiceTryBox || !voiceTryBox.classList.contains('visible')) {
                const sorryMsg = "Sorry, I didn't hear that.";
                voiceStatus.textContent = sorryMsg + ' Try saying coffee, shoes, sports, or a shop name.';
                showVoiceBanner('error', 'Voice status', 'Try speaking closer to the mic', 0);
                showVoiceTry(true, sorryMsg);
            }
        };

        voiceRecognition.start();
    } catch (error) {
        clearVoiceTimers();
        voiceListening = false;
        setVoiceVisual(false);
        const msg = "Sorry, I couldn't hear that.";
        voiceStatus.textContent = msg;
        voiceButton.title = msg;
        showVoiceBanner('error', msg, '', 0);
        showVoiceTry(true, msg);
    }
}

if (voiceButton) {
    voiceButton.addEventListener('click', (e) => {
        e.stopPropagation();
        toggleVoiceSearch();
    });
}
if (voiceRetryBtn) {
    voiceRetryBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        toggleVoiceSearch();
    });
}
if (voiceTryBox) {
    voiceTryBox.querySelectorAll('.voice-try-chip').forEach(chip => {
        chip.addEventListener('click', (e) => {
            e.stopPropagation();
            const phrase = chip.getAttribute('data-say') || chip.textContent || '';
            const extracted = extractSearchIntent(phrase) || phrase;
            q.value = extracted;
            showVoiceTry(false);
            setOpen(true);
            render();
            if (shown.length) { active = 0; highlight(); }
            showVoiceBanner('done', 'Trying “' + phrase + '” — showing “' + extracted + '”', 'Click a match below', 0);
        });
    });
}

function paintDay() {
    try {
        const day = new Intl.DateTimeFormat('en-GB', { weekday: 'long', timeZone: 'Europe/London' }).format(new Date());
        document.getElementById('day-text').textContent = 'Happy ' + day;
    } catch (e) {
        const days = ['Sunday','Monday','Tuesday','Wednesday','Thursday','Friday','Saturday'];
        document.getElementById('day-text').textContent = 'Happy ' + days[new Date().getDay()];
    }
}
paintDay();
setInterval(paintDay, 60000);

const norm = s => String(s).toLowerCase().replace(/['\u2019]/g, '').replace(/[^a-z0-9]+/g, ' ').trim();
const hasText = (hay, t) => t.length <= 3 ? hay.split(' ').some(w => w.startsWith(t)) : hay.includes(t);
const esc = s => String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

DATA.forEach(r => { r._t = norm(r.t); r._u = norm(r.u); r._x = norm(r.x); r._l = norm(r.l || ''); });

function closedH(pw) { return pw < 780 ? 76 : 84; }

function _hideDuplicateIframe(el, doc) {
    try {
        el.setAttribute('data-livat-retired', '1');
        el.removeAttribute('data-livat-search-frame');
        el.style.setProperty('display', 'none', 'important');
        el.style.setProperty('visibility', 'hidden', 'important');
        el.style.setProperty('height', '0px', 'important');
        el.style.setProperty('width', '0px', 'important');
        if (el.contentDocument && el.contentDocument.body) {
            el.contentDocument.body.innerHTML = '';
        }
        const box = el.closest('[data-testid="stElementContainer"], [data-testid="stCustomComponentV1"], [data-testid="stIFrame"]');
        if (box && box !== doc.body) {
            box.style.setProperty('display', 'none', 'important');
            box.style.setProperty('height', '0px', 'important');
            box.style.setProperty('min-height', '0px', 'important');
            box.style.setProperty('margin', '0px', 'important');
            box.style.setProperty('padding', '0px', 'important');
        }
    } catch (e) {}
}

function _isSearchIframe(el) {
    if (!el || el.tagName !== 'IFRAME') return false;
    if (el.getAttribute('data-livat-search-frame') === '1') return true;
    const sd = el.getAttribute('srcdoc') || '';
    if (sd.includes('id="herobg"') || sd.includes("id='herobg'")) return true;
    try {
        return Boolean(el.contentDocument && el.contentDocument.getElementById('herobg'));
    } catch (e) {
        return false;
    }
}

function dedupeSearchFrames() {
    if (!frame) return;
    try {
        const pwin = window.parent;
        const pdoc = pwin.document;
        pwin.__livatActiveSearchFrame = frame;
        frame.removeAttribute('data-livat-retired');
        frame.setAttribute('data-livat-search-frame', '1');
        frame.setAttribute('allow', 'microphone *; clipboard-read *; clipboard-write *');

        if (!pdoc.getElementById('livat-pin-search-css')) {
            const stEl = pdoc.createElement('style');
            stEl.id = 'livat-pin-search-css';
            stEl.textContent = (
                '[data-testid="stHeader"] { display: none !important; height: 0 !important; }' +
                'iframe[data-livat-retired="1"] { display: none !important; height: 0 !important; width: 0 !important; }' +
                '[data-testid="stElementContainer"]:has(iframe[data-livat-search-frame="1"]),' +
                '[data-testid="stCustomComponentV1"]:has(iframe[data-livat-search-frame="1"]),' +
                '[data-testid="stIFrame"]:has(iframe[data-livat-search-frame="1"]) { position: relative !important; z-index: 2147483000 !important; overflow: visible !important; }' +
                'iframe[data-livat-search-frame="1"]:not([data-livat-retired="1"]) { position: fixed !important; left: 0 !important; right: 0 !important; z-index: 2147483000 !important; }'
            );
            (pdoc.head || pdoc.documentElement).appendChild(stEl);
        }

        // Sweep current parent window AND any outer ancestor windows if hosted in an outer frame
        let curWin = window;
        let childFrame = frame;
        while (curWin && curWin.parent && curWin.parent !== curWin) {
            const ancWin = curWin.parent;
            try {
                const ancDoc = ancWin.document;
                ancDoc.querySelectorAll('iframe').forEach(el => {
                    if (el === childFrame) return;
                    if (_isSearchIframe(el)) _hideDuplicateIframe(el, ancDoc);
                });
                childFrame = ancWin.frameElement;
                curWin = ancWin;
            } catch (e) {
                break;
            }
        }

        const ownElem = frame.closest('[data-testid="stElementContainer"]');
        if (ownElem) {
            ownElem.style.setProperty('position', 'relative', 'important');
            ownElem.style.setProperty('z-index', '2147483000', 'important');
            ownElem.style.setProperty('overflow', 'visible', 'important');
            ownElem.style.setProperty('height', '0px', 'important');
            ownElem.style.setProperty('min-height', '0px', 'important');
            ownElem.style.setProperty('margin', '0px', 'important');
            ownElem.style.setProperty('padding', '0px', 'important');
        }
        const cBox = frame.parentElement
            ? frame.parentElement.closest('[data-testid="stCustomComponentV1"], [data-testid="stIFrame"]')
            : null;
        if (cBox && cBox !== frame) {
            cBox.style.setProperty('position', 'relative', 'important');
            cBox.style.setProperty('z-index', '2147483000', 'important');
            cBox.style.setProperty('overflow', 'visible', 'important');
        }

        // Watch parent DOM for async React stale/re-inserted iframes
        if (!pwin.__livatSearchObs && pdoc.body && typeof MutationObserver !== 'undefined') {
            pwin.__livatSearchObs = new MutationObserver(() => {
                const frames = Array.from(pdoc.querySelectorAll('iframe')).filter(_isSearchIframe);
                const keeper = frames.length ? frames[frames.length - 1] : null;
                if (keeper) {
                    pwin.__livatActiveSearchFrame = keeper;
                    keeper.removeAttribute('data-livat-retired');
                    keeper.setAttribute('data-livat-search-frame', '1');
                    keeper.style.setProperty('display', 'block', 'important');
                    keeper.style.setProperty('visibility', 'visible', 'important');
                }
                frames.forEach(el => {
                    if (el !== keeper) _hideDuplicateIframe(el, pdoc);
                });
            });
            pwin.__livatSearchObs.observe(pdoc.body, { childList: true, subtree: true });
        }
    } catch (e) {}
}

function setFrame(open) {
    if (!frame) return;
    try {
        const pwin = window.parent;
        if (pwin && pwin.document) {
            const liveFrames = Array.from(pwin.document.querySelectorAll('iframe')).filter(_isSearchIframe);
            const newest = liveFrames.length ? liveFrames[liveFrames.length - 1] : frame;
            if (newest !== frame && newest.isConnected) {
                _hideDuplicateIframe(frame, pwin.document);
                return;
            }
        }
    } catch (e) {}
    dedupeSearchFrames();
    let pw = window.innerWidth;
    let ph = window.innerHeight;
    try {
        const pdoc = window.parent.document;
        const cw = pdoc && pdoc.documentElement ? pdoc.documentElement.clientWidth : 0;
        pw = cw || window.parent.innerWidth || pw;
        ph = window.parent.innerHeight || ph;
    } catch (e) {}
    frame.style.setProperty('position', 'fixed', 'important');
    frame.style.setProperty('top', '0px', 'important');
    frame.style.setProperty('left', '0px', 'important');
    frame.style.setProperty('width', pw + 'px', 'important');
    frame.style.setProperty('transform', 'none', 'important');
    frame.style.setProperty('border', '0', 'important');
    frame.style.setProperty('z-index', '2147483000', 'important');
    frame.style.setProperty('background', 'transparent', 'important');
    frame.style.setProperty('display', 'block', 'important');
    const targetH = open ? (ph ? ph + 'px' : '100vh') : closedH(pw) + 'px';
    frame.style.setProperty('height', targetH, 'important');
    try {
        const cBox = frame.parentElement
            ? frame.parentElement.closest('[data-testid="stCustomComponentV1"], [data-testid="stIFrame"]')
            : null;
        if (cBox && cBox !== frame) {
            cBox.style.setProperty('overflow', 'visible', 'important');
            cBox.style.setProperty('z-index', '2147483000', 'important');
            cBox.style.setProperty('height', open ? targetH : '1px', 'important');
        }
    } catch (e) {}
}
function isFrameExpanded() {
    return document.body.classList.contains('open') || document.body.classList.contains('menu-open');
}
function lockParentScroll(lock) {
    try {
        const pdoc = window.parent.document;
        const htmlEl = pdoc.documentElement;
        const bodyEl = pdoc.body;
        if (lock) {
            if (!pdoc.__livatScrollSaved) {
                pdoc.__livatScrollSaved = {
                    htmlOverflow: htmlEl ? htmlEl.style.overflow : '',
                    bodyOverflow: bodyEl ? bodyEl.style.overflow : '',
                };
            }
            if (htmlEl) htmlEl.style.setProperty('overflow', 'hidden', 'important');
            if (bodyEl) bodyEl.style.setProperty('overflow', 'hidden', 'important');
        } else if (pdoc.__livatScrollSaved) {
            if (htmlEl) htmlEl.style.overflow = pdoc.__livatScrollSaved.htmlOverflow;
            if (bodyEl) bodyEl.style.overflow = pdoc.__livatScrollSaved.bodyOverflow;
            delete pdoc.__livatScrollSaved;
        }
    } catch (e) {}
}
const menuBtn = document.getElementById('menu-btn');
const navDrawer = document.getElementById('nav-drawer');
const navClose = document.getElementById('nav-close');
const LIVAT_WIDGET_OWNER = String(Date.now()) + '_' + Math.random().toString(36).slice(2);
function mountParentMegaMenu() {
    try {
        const pwin = window.parent;
        const pdoc = pwin.document;
        if (!pdoc || !pdoc.body) return null;
        pwin.__livatSetMenuOpen = setMenuOpen;
        if (!pdoc.getElementById('livat-mega-menu-css')) {
            const st = pdoc.createElement('style');
            st.id = 'livat-mega-menu-css';
            st.textContent = `
#livat-mega-menu {
    position: fixed !important; inset: 0 !important; z-index: 2147483647 !important;
    background-color: #ffffff !important;
    background-image:
        radial-gradient(circle at 92% 8%, rgba(255, 223, 0, .20), transparent 34%),
        radial-gradient(circle at 8% 88%, rgba(13, 148, 136, .12), transparent 36%),
        radial-gradient(circle at 74% 86%, rgba(124, 58, 237, .10), transparent 34%),
        radial-gradient(rgba(27, 27, 58, .06) 1px, transparent 1.4px) !important;
    background-size: 100% 100%, 100% 100%, 100% 100%, 24px 24px !important;
    color: #1b1b3a; font-family: 'Plus Jakarta Sans', 'Segoe UI', Arial, sans-serif;
    display: none; overflow-y: auto; overscroll-behavior: contain;
}
#livat-mega-menu.open { display: block !important; animation: livatNavIn .18s ease-out; }
@keyframes livatNavIn { from { opacity: 0; transform: translateY(-6px); } to { opacity: 1; transform: translateY(0); } }
#livat-mega-menu .nav-accent-bar { position: sticky; top: 0; z-index: 5; width: 100%; height: 4px; background: linear-gradient(90deg, #16a34a 0%, #eab308 32%, #ef4444 62%, #ec4899 84%, #7c3aed 100%); }
#livat-mega-menu .nav-inner { max-width: 1220px; margin: 0 auto; padding: 20px clamp(20px, 4vw, 48px) 56px; }
#livat-mega-menu .nav-header { display: flex; align-items: center; justify-content: space-between; gap: 16px; padding-bottom: 22px; margin-bottom: 28px; border-bottom: 1px solid rgba(27, 27, 58, .09); }
#livat-mega-menu .nav-brand { display: inline-flex; align-items: center; gap: 12px; text-decoration: none; color: #1b1b3a; }
#livat-mega-menu .nav-brand img { height: 34px; width: auto; display: block; }
#livat-mega-menu .nav-brand-city { font-size: 12px; font-weight: 800; letter-spacing: .16em; text-transform: uppercase; color: #5b5772; }
#livat-mega-menu #livat-mega-close { width: 46px; height: 46px; border-radius: 50%; border: 2px solid rgba(27, 27, 58, .12); background: #ffdf00; color: #1b1b3a; display: inline-flex; align-items: center; justify-content: center; cursor: pointer; box-shadow: 0 6px 18px rgba(10, 24, 34, .18); }
#livat-mega-menu #livat-mega-close:hover { background: #ffe94d; transform: scale(1.05); }
#livat-mega-menu .nav-cols { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: clamp(18px, 3vw, 28px); }
#livat-mega-menu .nav-col { background: rgba(255, 255, 255, .94); border: 1px solid #eceaf3; border-top: 4px solid #ffdf00; border-radius: 20px; padding: 22px 20px 18px; box-shadow: 0 12px 32px rgba(27, 27, 58, .05); }
#livat-mega-menu .nav-col:nth-child(2) { border-top-color: #0d9488; }
#livat-mega-menu .nav-col:nth-child(3) { border-top-color: #7c3aed; }
#livat-mega-menu .nav-col-title { margin: 0 0 14px; padding-bottom: 8px; display: inline-block; border-bottom: 2px solid rgba(27, 27, 58, .10); font-size: 12.5px; font-weight: 800; letter-spacing: .12em; text-transform: uppercase; color: #1b1b3a; }
#livat-mega-menu .nav-list { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 4px; }
#livat-mega-menu .nav-link { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 10px 12px; border-radius: 11px; text-decoration: none; color: #1b1b3a; font-size: 16.5px; font-weight: 600; line-height: 1.3; transition: background .16s ease, transform .16s ease; }
#livat-mega-menu .nav-link:hover { background: #fff8c5; color: #111129; transform: translateX(4px); }
#livat-mega-menu .nav-arr { font-size: 15px; color: #7c7894; flex: 0 0 auto; }
#livat-mega-menu .nav-showcase-head { margin: 28px 0 14px; }
#livat-mega-menu .nav-showcase-title { margin: 0; font-size: 12px; font-weight: 800; letter-spacing: .14em; text-transform: uppercase; color: #5b5772; }
#livat-mega-menu .nav-showcase { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 16px; }
#livat-mega-menu .nav-card { position: relative; display: block; height: 138px; overflow: hidden; border-radius: 16px; border: 1px solid rgba(27, 27, 58, .10); text-decoration: none; color: #ffffff; box-shadow: 0 10px 24px rgba(27, 27, 58, .10); transition: transform .18s ease, box-shadow .18s ease; }
#livat-mega-menu .nav-card:hover { transform: translateY(-3px); box-shadow: 0 16px 32px rgba(27, 27, 58, .18); }
#livat-mega-menu .nav-card img { width: 100%; height: 100%; object-fit: cover; display: block; }
#livat-mega-menu .nav-card-scrim { position: absolute; inset: 0; background: linear-gradient(180deg, rgba(16, 20, 44, .06) 20%, rgba(16, 20, 44, .82) 100%); }
#livat-mega-menu .nav-card-body { position: absolute; left: 14px; right: 14px; bottom: 12px; z-index: 1; display: flex; align-items: flex-end; justify-content: space-between; gap: 8px; }
#livat-mega-menu .nav-card-tag { display: inline-block; padding: 2px 8px; margin-bottom: 5px; border-radius: 999px; background: #ffdf00; color: #1b1b3a; font-size: 10px; font-weight: 800; letter-spacing: .08em; text-transform: uppercase; }
#livat-mega-menu .nav-card-name { display: block; font-size: 15px; font-weight: 800; line-height: 1.2; color: #ffffff; }
#livat-mega-menu .nav-card-go { width: 28px; height: 28px; border-radius: 50%; flex: 0 0 auto; background: rgba(255, 255, 255, .92); color: #1b1b3a; display: inline-flex; align-items: center; justify-content: center; font-weight: 800; font-size: 14px; }
.ed-rail { display: none !important; }
@media (max-width: 900px) {
    #livat-mega-menu .nav-cols { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    #livat-mega-menu .nav-showcase { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 640px) {
    #livat-mega-menu .nav-cols, #livat-mega-menu .nav-showcase { grid-template-columns: 1fr; }
}`;
            (pdoc.head || pdoc.documentElement).appendChild(st);
        }
        let host = pdoc.getElementById('livat-mega-menu');
        if (!host) {
            host = pdoc.createElement('div');
            host.id = 'livat-mega-menu';
            host.setAttribute('role', 'dialog');
            host.setAttribute('aria-modal', 'true');
            host.setAttribute('aria-label', 'Site navigation');
            pdoc.body.appendChild(host);
        }
        if (host && navDrawer && host.getAttribute('data-livat-owner') !== LIVAT_WIDGET_OWNER) {
            host.setAttribute('data-livat-owner', LIVAT_WIDGET_OWNER);
            host.classList.remove('open');
            host.innerHTML = navDrawer.innerHTML.replace('id="nav-close"', 'id="livat-mega-close"');
            const pClose = host.querySelector('#livat-mega-close');
            if (pClose) pClose.addEventListener('click', () => {
                if (pwin.__livatSetMenuOpen) pwin.__livatSetMenuOpen(false);
            });
            host.addEventListener('click', e => {
                if (e.target === host && pwin.__livatSetMenuOpen) pwin.__livatSetMenuOpen(false);
            });
            host.querySelectorAll('a[data-route]').forEach(link => {
                const route = link.getAttribute('data-route') || '';
                const dest = appUrl(route);
                link.setAttribute('href', dest);
                link.addEventListener('click', e => {
                    if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) {
                        if (pwin.__livatSetMenuOpen) pwin.__livatSetMenuOpen(false);
                        return;
                    }
                    e.preventDefault();
                    if (pwin.__livatSetMenuOpen) pwin.__livatSetMenuOpen(false);
                    navigateTop(dest);
                });
            });
        }
        return host;
    } catch (e) {
        return null;
    }
}
function setMenuOpen(open) {
    if (open && document.body.classList.contains('open')) {
        document.body.classList.remove('open');
        q.blur();
    }
    const parentMenu = mountParentMegaMenu();
    if (parentMenu) {
        parentMenu.classList.toggle('open', open);
        document.body.classList.remove('menu-open');
        if (menuBtn) menuBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
        lockParentScroll(open);
        setFrame(document.body.classList.contains('open'));
        if (open) {
            const pClose = parentMenu.querySelector('#livat-mega-close');
            if (pClose) setTimeout(() => { try { pClose.focus({ preventScroll: true }); } catch (e) {} }, 20);
        }
        return;
    }
    document.body.classList.toggle('menu-open', open);
    if (menuBtn) menuBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
    if (navDrawer) navDrawer.setAttribute('aria-hidden', open ? 'false' : 'true');
    lockParentScroll(open);
    setFrame(isFrameExpanded());
    if (open && navClose) {
        setTimeout(() => {
            try { navClose.focus({ preventScroll: true }); } catch (e) {}
        }, 20);
    } else if (!open && menuBtn && navDrawer) {
        try {
            if (document.activeElement && navDrawer.contains(document.activeElement)) {
                menuBtn.focus({ preventScroll: true });
            }
        } catch (e) {}
    }
}
function setOpen(open) {
    if (open && document.body.classList.contains('menu-open')) {
        setMenuOpen(false);
    }
    if (!open) {
        stopVoiceSearch();
        setVoiceVisual(false);
        document.body.classList.remove('voice-modal');
        showVoiceBanner('', '', '');
        showVoiceTry(false);
        lockParentScroll(false);
    }
    document.body.classList.toggle('open', open);
    setFrame(isFrameExpanded());
}

function mountScrollTopBtn() {
    try {
        const pwin = window.parent;
        const pdoc = pwin.document;
        if (!pdoc || !pdoc.body) return;
        if (!pdoc.getElementById('livat-scroll-top-css')) {
            const st = pdoc.createElement('style');
            st.id = 'livat-scroll-top-css';
            st.textContent = (
                '#livat-scroll-top{' +
                'position:fixed !important;right:24px !important;bottom:26px !important;z-index:2147482000 !important;' +
                'width:46px;height:46px;border-radius:50%;border:2px solid rgba(17,22,43,.14);' +
                'background:#11162b;color:#ffdf00;font-size:20px;font-weight:800;line-height:1;' +
                'display:inline-flex;align-items:center;justify-content:center;cursor:pointer;' +
                'box-shadow:0 10px 26px rgba(15,23,42,.28);' +
                'opacity:0;pointer-events:none;transform:translateY(10px);' +
                'transition:opacity .2s ease,transform .2s ease,background .16s ease,color .16s ease;' +
                '}' +
                '#livat-scroll-top.visible{opacity:1;pointer-events:auto;transform:translateY(0);}' +
                '#livat-scroll-top:hover{background:#ffdf00;color:#11162b;}' +
                '#livat-scroll-rail{' +
                'position:fixed !important;right:4px !important;top:88px !important;bottom:8px !important;' +
                'width:11px !important;z-index:2147481500 !important;border-radius:999px !important;' +
                'background:rgba(15,23,42,.12) !important;border:1px solid rgba(255,255,255,.55) !important;' +
                'box-shadow:inset 0 0 4px rgba(15,23,42,.10) !important;' +
                'cursor:pointer;display:none;user-select:none;-webkit-user-select:none;' +
                '}' +
                '#livat-scroll-rail.visible{display:block !important;}' +
                '#livat-scroll-rail:hover{width:13px !important;background:rgba(15,23,42,.18) !important;}' +
                '#livat-scroll-thumb{' +
                'position:absolute;left:1px;right:1px;top:0;min-height:42px;border-radius:999px;' +
                'background:#1e293b;box-shadow:0 2px 6px rgba(15,23,42,.35);cursor:grab;' +
                'transition:background .15s ease;' +
                '}' +
                '#livat-scroll-thumb:hover,#livat-scroll-rail.dragging #livat-scroll-thumb{background:#0f172a;cursor:grabbing;}'
            );
            (pdoc.head || pdoc.documentElement).appendChild(st);
        }
        let btn = pdoc.getElementById('livat-scroll-top');
        if (!btn) {
            btn = pdoc.createElement('button');
            btn.id = 'livat-scroll-top';
            btn.type = 'button';
            btn.setAttribute('aria-label', 'Scroll to top');
            btn.title = 'Back to top';
            btn.innerHTML = '&#8593;';
            btn.addEventListener('click', () => {
                try { pwin.scrollTo({ top: 0, behavior: 'smooth' }); } catch (e) {}
                pdoc.querySelectorAll('[data-testid="stAppViewContainer"], [data-testid="stMain"], section.main').forEach(el => {
                    try { el.scrollTo({ top: 0, behavior: 'smooth' }); } catch (e) { el.scrollTop = 0; }
                });
            });
            pdoc.body.appendChild(btn);
        }
        let rail = pdoc.getElementById('livat-scroll-rail');
        let thumb = pdoc.getElementById('livat-scroll-thumb');
        if (!rail) {
            rail = pdoc.createElement('div');
            rail.id = 'livat-scroll-rail';
            rail.setAttribute('role', 'scrollbar');
            rail.setAttribute('aria-label', 'Page scroll slider');
            rail.setAttribute('aria-orientation', 'vertical');
            thumb = pdoc.createElement('div');
            thumb.id = 'livat-scroll-thumb';
            rail.appendChild(thumb);
            pdoc.body.appendChild(rail);
        }
        const getScrollHost = () => {
            let best = null;
            let bestDiff = 20;
            pdoc.querySelectorAll('[data-testid="stMain"], [data-testid="stAppViewContainer"], section.main').forEach(el => {
                const diff = el.scrollHeight - el.clientHeight;
                if (diff > bestDiff) { bestDiff = diff; best = el; }
            });
            if (best) {
                return {
                    el: best,
                    top: best.scrollTop,
                    max: Math.max(1, best.scrollHeight - best.clientHeight),
                    sh: best.scrollHeight,
                    ch: best.clientHeight,
                    scrollToY: (y) => { best.scrollTop = y; }
                };
            }
            const de = pdoc.documentElement;
            const sh = Math.max(de ? de.scrollHeight : 0, pdoc.body ? pdoc.body.scrollHeight : 0);
            const ch = pwin.innerHeight || (de ? de.clientHeight : 900);
            return {
                el: null,
                top: pwin.scrollY || pwin.pageYOffset || 0,
                max: Math.max(1, sh - ch),
                sh: sh,
                ch: ch,
                scrollToY: (y) => { pwin.scrollTo(0, y); }
            };
        };
        if (!pwin.__livatScrollRailBound) {
            pwin.__livatScrollRailBound = true;
            let dragStartY = 0;
            let dragStartTop = 0;
            let dragging = false;
            thumb.addEventListener('mousedown', (e) => {
                e.preventDefault();
                e.stopPropagation();
                dragging = true;
                rail.classList.add('dragging');
                dragStartY = e.clientY;
                dragStartTop = getScrollHost().top;
            });
            pdoc.addEventListener('mousemove', (e) => {
                if (!dragging) return;
                const h = getScrollHost();
                const railH = Math.max(40, rail.clientHeight);
                const thumbH = Math.max(42, Math.round(railH * (h.ch / Math.max(1, h.sh))));
                const trackSpan = Math.max(1, railH - thumbH);
                const dy = e.clientY - dragStartY;
                h.scrollToY(Math.max(0, Math.min(h.max, dragStartTop + (dy / trackSpan) * h.max)));
            });
            pdoc.addEventListener('mouseup', () => {
                if (!dragging) return;
                dragging = false;
                rail.classList.remove('dragging');
            });
            rail.addEventListener('click', (e) => {
                if (e.target === thumb) return;
                const rect = rail.getBoundingClientRect();
                const h = getScrollHost();
                const ratio = Math.max(0, Math.min(1, (e.clientY - rect.top) / Math.max(1, rect.height)));
                h.scrollToY(ratio * h.max);
            });
        }
        if (!pwin.__livatScrollBtnBound) {
            pwin.__livatScrollBtnBound = true;
            const updateBtn = () => {
                const h = getScrollHost();
                const y = h.top;
                btn.classList.toggle('visible', y > 160);
                const hasOverflow = h.sh > h.ch + 20;
                rail.classList.toggle('visible', hasOverflow);
                if (hasOverflow && thumb) {
                    const railH = Math.max(40, rail.clientHeight || (pwin.innerHeight - 96));
                    const thumbH = Math.max(42, Math.min(railH, Math.round(railH * (h.ch / Math.max(1, h.sh)))));
                    const thumbTop = Math.round((y / Math.max(1, h.max)) * Math.max(0, railH - thumbH));
                    thumb.style.height = thumbH + 'px';
                    thumb.style.top = thumbTop + 'px';
                }
            };
            pwin.__livatUpdateScrollUI = updateBtn;
            pdoc.addEventListener('scroll', updateBtn, true);
            pwin.addEventListener('scroll', updateBtn, { passive: true });
            pwin.addEventListener('resize', updateBtn, { passive: true });
            if (typeof MutationObserver !== 'undefined') {
                const mo = new MutationObserver(() => { updateBtn(); });
                mo.observe(pdoc.body, { childList: true, subtree: true });
            }
            setInterval(updateBtn, 500);
            updateBtn();
        } else if (pwin.__livatUpdateScrollUI) {
            pwin.__livatUpdateScrollUI();
        }
    } catch (e) {}
}

function lev(a, b) {
    const m = a.length, n = b.length;
    let prev = Array.from({length: n + 1}, (_, j) => j);
    for (let i = 1; i <= m; i++) {
        const cur = [i];
        for (let j = 1; j <= n; j++) {
            cur[j] = Math.min(prev[j] + 1, cur[j - 1] + 1,
                              prev[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
        }
        prev = cur;
    }
    return prev[n];
}

function fuzzy(r, terms) {
    let n = 0;
    const words = r._t.split(' ');
    for (const t of terms) {
        if (t.length < 3) continue;
        let best = 0;
        for (const w of words) {
            if (Math.abs(w.length - t.length) > 2) continue;
            const sim = 1 - lev(t, w) / Math.max(t.length, w.length);
            if (sim > best) best = sim;
        }
        if (best >= 0.7) n += Math.round(25 * best);
    }
    return n;
}

function queryUrl() {
    let base = location.href;
    try { base = window.parent.location.href; } catch (e) {}
    return base.split('?')[0] + '?q=' + encodeURIComponent(q.value.trim());
}

function smartUrl() {
    let base = location.href;
    try { base = window.parent.location.href; } catch (e) {}
    return base.split('?')[0] + '?ai=' + encodeURIComponent(q.value.trim());
}

function score(r, s, terms) {
    let n = 0;
    if ((s === 'shop' || s === 'shops' || s === 'store' || s === 'stores') &&
        (r.u.includes('/shops/') || r.u.includes('/eat-and-drink/'))) {
        n += 160;
    }
    if (hasText(r._t, s)) n += 100;
    if (r._t.startsWith(s)) n += 40;
    if (r._t.split(' ').some(w => w.startsWith(s))) n += 30;
    if (hasText(r._u, s)) n += 15;
    if (s.replace(/ /g, '').length >= 3 && r._x.includes(s)) n += 2;
    for (const t of terms) {
        if (t.length < 2) continue;
        if (hasText(r._t, t)) n += 12;
        if (hasText(r._l, t)) n += 8;
        if (hasText(r._u, t)) n += 4;
        if (t.length >= 3 && r._x.includes(t)) n += 3;
    }
    // Expand with directory synonyms so queries like 'coffee' or 'shoe' match Costa Coffee / Foot Locker / Clarks
    const exp = expandTerms(terms.filter(t => t.length >= 3));
    exp.forEach(et => {
        if (terms.includes(et) || et.length < 3) return;
        if (wordStart(r._t, et)) n += 14;
        if (wordStart(r._l, et)) n += 9;
        if (wordStart(r._x, et)) n += 4;
    });
    if (n === 0) n += fuzzy(r, terms);
    return n;
}

const wordStart = (hay, t) => hay.split(' ').some(w => w.startsWith(t));

function brandOf(s) {
    const padded = ' ' + s + ' ';
    let best = null;
    for (const b in BRANDS) {
        if (b && padded.includes(' ' + b + ' ') && (best === null || b.length > best.length)) best = b;
    }
    return best === null ? null : BRANDS[best];
}

function intentOf(s) {
    const exact = brandOf(s);
    if (exact) return exact;
    const keys = Object.keys(BRANDS).filter(k => k.indexOf(' ') === -1 && k.length >= 3);
    const prefixMatches = [];
    for (const token of s.split(' ')) {
        if (token.length >= 2) {
            for (const k of keys) if (k.startsWith(token)) prefixMatches.push(k);
        }
    }
    if (prefixMatches.length) {
        const labels = [], terms = [];
        for (const k of [...new Set(prefixMatches)]) {
            const value = BRANDS[k];
            labels.push(value[0]);
            terms.push(...value[1]);
        }
        return [[...new Set(labels)].join(' / '), [...new Set(terms)]];
    }
    for (const token of s.split(' ')) {
        if (token.length < 4) continue;
        let best = null, bestSim = 0;
        for (const k of keys) {
            if (Math.abs(k.length - token.length) > 2) continue;
            const sim = 1 - lev(token, k) / Math.max(token.length, k.length);
            if (sim > bestSim) { bestSim = sim; best = k; }
        }
        if (best && bestSim >= 0.75) return BRANDS[best];
    }
    return null;
}

function expandTerms(terms) {
    const out = new Set(terms);
    for (const t of terms) {
        for (const k of [t, t.replace(/s$/, '')]) (SYN[k] || []).forEach(x => out.add(x));
    }
    return out;
}

function related(s, terms) {
    const brand = intentOf(s);
    let base = terms.filter(t => t.length >= 3);
    if (brand) base = base.concat(brand[1]);
    const expanded = expandTerms(base);
    const scored = [];
    for (const r of DATA) {
        if (!r.a || !(r.k === 'Shops' || r.k === 'Food & Drink')) continue;
        let n = 0;
        expanded.forEach(t => {
            if (wordStart(r._t, t)) n += 3;
            if (wordStart(r._l, t)) n += 2;
            if (wordStart(r._x, t)) n += 1;
        });
        if (n) scored.push({ r, n });
    }
    scored.sort((a, b) => b.n - a.n || a.r.t.localeCompare(b.r.t));
    return { items: scored.slice(0, 5).map(o => o.r) };
}

function noMatchHtml(s, terms) {
    const text = esc(q.value.trim());
    const rel = related(s, terms);
    if (!rel.items.length) {
        return '<div class="empty">No results found</div>';
    }
    const seeAll = '<a class="item" href="' + esc(queryUrl()) + '" target="_blank" rel="noopener noreferrer">' +
        '<b>See all suggestions</b><span>for \u201c' + text + '\u201d</span></a>';
    const head = '<div class="empty">No results for \u201c' + text +
        '\u201d. Here are some places you might like:</div>';
    return head + rel.items.map(r =>
        '<a class="item" href="' + esc(r.u) + '" target="_blank" rel="noopener noreferrer"><b>' +
        esc(r.t) + '</b></a>').join('') + seeAll;
}

function render() {
    const rawTyped = q.value;
    const rawNorm = norm(rawTyped);
    document.body.classList.toggle('has-q', rawTyped.trim().length > 0);
    active = -1;
    if (!rawNorm) { shown = []; list.innerHTML = ''; return; }

    // Support long natural queries even when typed/pasted ('where can i bye coffee', 'where can i find shoe shop')
    const extracted = extractSearchIntent(rawTyped);
    const s = norm(extracted) || rawNorm;
    const terms = s.split(' ').filter(Boolean);
    const scored = DATA
        .map(r => ({ r, n: score(r, s, terms) }))
        .filter(o => o.n > 0)
        .sort((a, b) => b.n - a.n || a.r.t.localeCompare(b.r.t));
    const top = scored.length ? scored[0].n : 0;
    const intent = intentOf(s);
    const cap = (s === 'shop' || s === 'shops' || s === 'store' || s === 'stores') ? 32 : 8;
    shown = scored.slice(0, cap).map(o => o.r);
    const shortQuery = s.replace(/ /g, '').length <= 3;
    if (intent && (top < 20 || shortQuery)) {
        const relatedItems = related(s, terms).items;
        const combined = [...relatedItems, ...shown];
        const seen = new Set();
        shown = combined.filter(r => {
            if (seen.has(r.u)) return false;
            seen.add(r.u);
            return true;
        }).slice(0, 8);
    }

    if (shown.length) {
        list.innerHTML = shown.map((r, i) =>
            '<a class="item" data-i="' + i + '" href="' + esc(r.u) +
            '" target="_blank" rel="noopener noreferrer"><b>' + esc(r.t) +
            '</b></a>').join('');
        list.innerHTML += '<a class="item smart" href="' + esc(smartUrl()) +
            '" target="_blank" rel="noopener noreferrer"><b>All search results</b>' +
            '<span>explore matches for \u201c' + esc(s) + '\u201d</span></a>';
    } else {
        const htmlNoMatch = noMatchHtml(s, terms);
        list.innerHTML = htmlNoMatch;
        if (related(s, terms).items.length > 0) {
            list.innerHTML += '<a class="item smart" href="' + esc(smartUrl()) +
                '" target="_blank" rel="noopener noreferrer"><b>All search results</b>' +
                '<span>explore matches for \u201c' + esc(s) + '\u201d</span></a>';
        }
    }
}

function highlight() {
    list.querySelectorAll('.item').forEach((el, i) => el.classList.toggle('active', i === active));
}

q.addEventListener('focus', () => { setOpen(true); render(); });
q.addEventListener('input', () => {
    setOpen(true);
    if (!voiceListening) {
        showVoiceTry(false);
        showVoiceBanner('', '', '');
    }
    render();
});
q.addEventListener('keydown', e => {
    if (e.key === 'ArrowDown' && shown.length) { e.preventDefault(); active = (active + 1) % shown.length; highlight(); }
    else if (e.key === 'ArrowUp' && shown.length) { e.preventDefault(); active = (active <= 0 ? shown.length : active) - 1; highlight(); }
    else if (e.key === 'Enter' && q.value.trim()) { window.open(queryUrl(), '_blank', 'noopener'); }
    else if (e.key === 'Escape') { q.blur(); setOpen(false); }
});

document.getElementById('clear').addEventListener('click', () => {
    q.value = '';
    if (!voiceListening) showVoiceBanner('', '', '');
    render();
    q.focus();
});
document.getElementById('close').addEventListener('click', () => { q.blur(); setOpen(false); });
document.getElementById('dim').addEventListener('click', () => { q.blur(); setOpen(false); });
function appUrl(route) {
    let base = location.href;
    try { base = window.parent.location.href; } catch (e) {}
    const clean = base.split('#')[0].split('?')[0];
    return (!route || route === '?') ? clean : clean + route;
}
function ensureParentNavBridge() {
    try {
        const pwin = window.parent;
        const pdoc = pwin.document;
        if (!pwin.__livatNavReady && !pdoc.getElementById('livat-nav-bridge')) {
            const sc = pdoc.createElement('script');
            sc.id = 'livat-nav-bridge';
            sc.textContent = (
                '(function(){' +
                'if(window.__livatNavReady)return;' +
                'window.__livatNavReady=true;' +
                'window.addEventListener("message",function(ev){' +
                'if(!ev.data||ev.data.type!=="livat-nav"||typeof ev.data.url!=="string")return;' +
                'try{' +
                'var u=new URL(ev.data.url,window.location.href);' +
                'if(u.origin===window.location.origin){window.location.assign(u.href);}' +
                '}catch(err){}' +
                '});' +
                '})();'
            );
            (pdoc.head || pdoc.documentElement).appendChild(sc);
        }
    } catch (e) {}
}
ensureParentNavBridge();
function navigateTop(targetUrl) {
    ensureParentNavBridge();
    try {
        if (window.parent && window.parent !== window) {
            window.parent.postMessage({ type: 'livat-nav', url: targetUrl }, '*');
            return;
        }
    } catch (e) {}
    try {
        window.top.location.assign(targetUrl);
        return;
    } catch (e) {}
    try {
        window.parent.location.assign(targetUrl);
        return;
    } catch (e) {}
    window.location.assign(targetUrl);
}
if (menuBtn) {
    menuBtn.addEventListener('click', () => {
        let isOpen = document.body.classList.contains('menu-open');
        try {
            const host = window.parent.document.getElementById('livat-mega-menu');
            if (host) isOpen = host.classList.contains('open');
        } catch (e) {}
        setMenuOpen(!isOpen);
    });
}
if (navClose) {
    navClose.addEventListener('click', () => setMenuOpen(false));
}
if (navDrawer) {
    navDrawer.addEventListener('click', e => {
        if (e.target === navDrawer) setMenuOpen(false);
    });
    navDrawer.querySelectorAll('a').forEach(link => {
        const route = link.getAttribute('data-route');
        if (route) link.setAttribute('href', appUrl(route));
        link.addEventListener('click', e => {
            if (route) {
                if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) {
                    setMenuOpen(false);
                    return;
                }
                e.preventDefault();
                const dest = appUrl(route);
                setMenuOpen(false);
                navigateTop(dest);
            } else {
                setMenuOpen(false);
            }
        });
    });
}
const onEscKey = e => {
    let open = document.body.classList.contains('menu-open');
    try {
        const host = window.parent.document.getElementById('livat-mega-menu');
        if (host && host.classList.contains('open')) open = true;
    } catch (err) {}
    if (e.key === 'Escape' && open) {
        e.preventDefault();
        setMenuOpen(false);
    }
};
document.addEventListener('keydown', onEscKey);
try {
    const pwin = window.parent;
    const pdoc = pwin.document;
    if (pwin.__livatMenuEscHandler) {
        pdoc.removeEventListener('keydown', pwin.__livatMenuEscHandler);
    }
    pwin.__livatMenuEscHandler = onEscKey;
    pdoc.addEventListener('keydown', onEscKey);
} catch (e) {}

const onResize = () => setFrame(isFrameExpanded());
window.addEventListener('resize', onResize);
try { window.parent.addEventListener('resize', onResize); } catch (e) {}

setFrame(isFrameExpanded());
mountParentMegaMenu();
mountScrollTopBtn();
[30, 80, 180, 400, 900, 1800].forEach(ms => setTimeout(() => setFrame(isFrameExpanded()), ms));
window.addEventListener('load', () => setFrame(isFrameExpanded()));
if (document.fonts && document.fonts.ready) {
    document.fonts.ready.then(() => setFrame(isFrameExpanded())).catch(() => {});
}
</script>
</body>
</html>
"""


def _build_search_records(frame):
    records = []
    for _, row in frame.iterrows():
        records.append(
            {
                "t": title_of(row),
                "k": main_category(row),
                "u": get_page_url(row),
                "x": re.sub(r"\s+", " ", str(row.get("content", "")))[:300],
                "l": page_labels(row),
                "a": bool(is_active(row)),
            }
        )
    return records


def build_search_records(frame):
    """Records for the browser search widget, cached in Redis by content hash."""
    cache = redis_cache.get_cache()
    fingerprint = hashlib.sha256(
        json.dumps(
            [list(frame.columns), frame.values.tolist()], ensure_ascii=False
        ).encode("utf-8")
    ).hexdigest()[:16]
    name = f"records:{fingerprint}"

    cached = cache.get_json(name)
    if isinstance(cached, list):
        return cached

    records = _build_search_records(frame)
    cache.set_json(name, records, config.CSV_CACHE_TTL_SECONDS)
    return records


def _get_search_widget_html(frame, is_results_page=False):
    """Process-cached widget HTML so search reruns avoid re-hashing CSV or JSON."""
    memo = cache_manager.process_state().setdefault("_runtime_memo", {})
    sig = (id(frame), len(frame))
    cached = memo.get("widget_tpl")
    if not cached or cached[0] != sig:
        records = build_search_records(frame)
        payload = json.dumps(records, ensure_ascii=False).replace("</", "<\\/")
        tpl = (
            SEARCH_WIDGET
            .replace("__DATA__", payload)
            .replace("__BRANDS__", json.dumps(BRAND_CATEGORIES, ensure_ascii=False).replace("</", "<\\/"))
            .replace("__SYN__", json.dumps({k: sorted(v) for k, v in SYNONYM_MAP.items()}).replace("</", "<\\/"))
            .replace("__SITE_URL__", SITE_URL.rstrip("/"))
            .replace("__LOGO__", LIVAT_LOGO_URL)
        )
        memo["widget_tpl"] = (sig, tpl)
    else:
        tpl = cached[1]
    return tpl.replace("__RESULTS_PAGE_CLASS__", "results-page" if is_results_page else "")


components.html(
    _get_search_widget_html(
        directory,
        is_results_page=bool(
            governance.sanitize_query_param(st.query_params.get("q", ""))
            or governance.sanitize_query_param(st.query_params.get("business", ""))
            or governance.sanitize_query_param(st.query_params.get("cat", ""))
            or governance.sanitize_query_param(st.query_params.get("info", ""))
            or governance.sanitize_query_param(st.query_params.get("shop", ""))
            or governance.sanitize_query_param(st.query_params.get("ai", ""))
        ),
    ),
    height=1,
)


# ------------------------------------------------------------
# SEARCH RESULTS PAGE WITH SUGGESTIONS  (?q=...)
# ------------------------------------------------------------
def render_primary_cards(
    frame,
    view="grid",
    compact=False,
    include_food_categories=False,
):
    cols = st.columns(1 if view == "list" else 4, gap="medium")
    for i, (_, row) in enumerate(frame.head(32).iterrows()):
        title = title_of(row)
        category = main_category(row)
        target_url = (
            _internal_shop_href(row, query="")
            if category == "Food & Drink"
            else get_page_url(row)
        )
        if compact:
            if category == "Shops":
                description = card_text(title, category, "")
            elif include_food_categories and category == "Food & Drink":
                description = _food_result_category(row)
            else:
                description = ""
        else:
            description = card_text(title, category, description_of(row))
        description_html = (
            '<div class="result-description">'
            + html.escape(description)
            + "</div>"
            if description
            else ""
        )
        card_html = (
            f'<div class="result-card result-card--{view}">'
            f'{image_tag(title, category, href=target_url)}'
            '<div class="result-body">'
            f'<div class="result-name">{html.escape(title)}</div>'
            f'{description_html}</div></div>'
        )
        with cols[i % len(cols)]:
            st.markdown(card_html, unsafe_allow_html=True)


def render_suggestion_cards(items, query, view="grid", compact=False):
    cols = st.columns(1 if view == "list" else 4, gap="medium")
    for i, item in enumerate(items):
        direct_url = _safe_result_href(item["url"])
        if compact:
            description = (
                card_text(item["title"], item["category"], "")
                if item["category"] == "Shops"
                else ""
            )
        else:
            description = card_text(
                item["title"],
                item["category"],
                description_of(
                    {
                        "title": item["title"],
                        "content": item.get("description", ""),
                    }
                ),
            )
        description_html = (
            '<div class="result-description">'
            + html.escape(description)
            + "</div>"
            if description
            else ""
        )
        card_html = (
            f'<div class="result-card result-card--{view}">'
            f"{image_tag(item['title'], item['category'], href=direct_url)}"
            '<div class="result-body">'
            f'<div class="result-name">{html.escape(item["title"])}</div>'
            f'{description_html}</div></div>'
        )
        with cols[i % len(cols)]:
            st.markdown(card_html, unsafe_allow_html=True)


def _clean_result_text(value):
    text = html.unescape(str(value or ""))
    text = re.sub(
        r"(?is)<(script|style|noscript)\b[^>]*>.*?</\1\s*>",
        " ",
        text,
    )
    text = re.sub(r"(?s)<!--.*?-->", " ", text)
    text = re.sub(r"<[^>]*>", " ", text)
    text = re.sub(r"\[([^\]]+)\]\((?:https?://|www\.)[^)]+\)", r"\1", text)
    text = re.sub(
        r"(?<![\w@])(?:https?://|www\.)[^\s<>()]+",
        " ",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b",
        " ",
        text,
        flags=re.IGNORECASE,
    )
    return re.sub(r"\s+", " ", text).strip(" .|,-")


def _safe_result_href(value):
    candidate = html.unescape(str(value or "")).strip()
    if candidate.startswith("?"):
        return candidate
    parsed = urlparse(candidate)
    if (
        parsed.scheme.lower() in {"http", "https"}
        and parsed.hostname
        and not parsed.username
        and not parsed.password
    ):
        return candidate
    return SITE_URL


def _safe_external_url(value):
    candidate = html.unescape(str(value or "")).strip()
    if not candidate:
        return ""
    if candidate.startswith("//"):
        candidate = "https:" + candidate
    elif re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", candidate):
        if not re.match(r"^https?://", candidate, re.IGNORECASE):
            return ""
    elif not re.match(r"^[A-Za-z0-9.-]+(?::\d+)?(?:/|$)", candidate):
        return ""
    if not re.match(r"^https?://", candidate, re.IGNORECASE):
        candidate = "https://" + candidate.lstrip("/")
    parsed = urlparse(candidate)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return ""
    if parsed.username or parsed.password:
        return ""
    try:
        _ = parsed.port
    except ValueError:
        return ""
    return candidate


def _search_result_details(row):
    title = title_of(row)
    raw_content = html.unescape(str(row.get("content", "") or ""))
    browser_content = html.unescape(
        str(row.get("business_detail_content", "") or "")
    )
    metadata_raw_content = " ".join(
        value for value in (raw_content, browser_content) if value
    )
    content = _clean_result_text(raw_content)
    metadata_content = _clean_result_text(metadata_raw_content)
    footer_match = re.search(
        r"\bLivat Hammersmith\s+hammersmith@",
        raw_content,
        re.IGNORECASE,
    )
    primary_content = (
        _clean_result_text(raw_content[:footer_match.start()])
        if footer_match
        else content
    )
    secondary_content = (
        _clean_result_text(raw_content[footer_match.end():])
        if footer_match
        else ""
    )

    def row_value(*names):
        for name in names:
            value = row.get(name, "")
            if value is not None and pd.notna(value):
                if isinstance(value, (list, tuple, set)):
                    value = ", ".join(str(item) for item in value)
                value = str(value).strip()
                if value and value.lower() not in {"nan", "none"}:
                    return value
        return ""

    day = r"(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)"
    clock = (
        r"(?:(?:\d{1,2}[:.]\d{2}|\d{3}|\d{1,2})\s*[ap]\.?m\.?"
        r"|\d{1,2}[:.]\d{2}(?!\d)|closed)"
    )
    hours_pattern = re.compile(
        rf"\b{day}\s*(?:(?:[-–]|to)\s*{day})?\s*:?\s*{clock}\s*(?:[-–]|to)\s*{clock}\b",
        re.IGNORECASE,
    )
    hours_header_pattern = re.compile(
        r"(?:(?i:Opening\s+Hours)\s+)?"
        r"(?P<label>[A-Z][A-Za-z0-9&'/-]*(?:\s+[A-Z][A-Za-z0-9&'/-]*){0,4})"
        r"\s+(?i:opening\s+hours)\s*:",
    )

    title_markers = list(
        re.finditer(
            re.escape(title) + r"\s*\|\s*Home\b",
            secondary_content or content,
            re.IGNORECASE,
        )
    )
    hours_content = primary_content if hours_pattern.search(primary_content) else content
    if not hours_pattern.search(hours_content):
        hours_content = metadata_content

    hours = "\n".join(
        line
        for line in (
            _clean_result_text(part)
            for part in re.split(r"[\n;·]+", row_value(
                "business_opening_hours", "opening_hours", "hours"
            ))
        )
        if line
    )
    if not hours:
        headers = list(hours_header_pattern.finditer(hours_content))
        labelled_hours = []
        seen_labels = set()
        for index, header in enumerate(headers):
            end = headers[index + 1].start() if index + 1 < len(headers) else len(hours_content)
            section = hours_content[header.end():end]
            footer = re.search(
                r"\bLivat Hammersmith\s+hammersmith@",
                section,
                re.IGNORECASE,
            )
            if footer:
                section = section[:footer.start()]
            schedules = hours_pattern.findall(section)
            label = re.sub(
                r"^(?:Opening\s+Hours\s+)+",
                "",
                header.group("label"),
                flags=re.IGNORECASE,
            ).strip(" :")
            label_key = label.casefold()
            if schedules and label and label_key not in seen_labels:
                seen_labels.add(label_key)
                labelled_hours.append(f"{label}: {'; '.join(schedules)}")
        if labelled_hours:
            hours = "\n".join(labelled_hours)
        else:
            hours = " · ".join(hours_pattern.findall(hours_content)[:3])

    phone = _clean_result_text(
        row_value("business_phone", "phone", "telephone", "tel")
    )
    if not phone:
        phone_match = re.search(
            r"(?<!\d)(?:\+44(?:\s*\(0\))?\s*|0)(?:[\s().-]*\d){9,10}(?!\d)",
            metadata_content,
        )
        phone = phone_match.group(0).strip() if phone_match else ""

    social_hosts = {
        "facebook": ("facebook.com", "fb.com"),
        "x": ("twitter.com", "x.com"),
        "instagram": ("instagram.com",),
        "pinterest": ("pinterest.com", "pinterest.co.uk"),
        "youtube": ("youtube.com", "youtu.be"),
    }
    socials = {}
    for net in social_hosts:
        value = _safe_external_url(row_value(f"business_{net}", net))
        if value:
            socials[net] = value
    for match in re.finditer(
        r"(?<![@\w])(?:https?://|www\.)[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?:/[^\s,;<>\"')]*)?",
        metadata_raw_content,
        re.IGNORECASE,
    ):
        candidate = match.group(0).rstrip(".,;)")
        host = urlparse(
            candidate if "://" in candidate else "https://" + candidate
        ).netloc.lower()
        for net, hosts in social_hosts.items():
            if net not in socials and any(
                host == h or host.endswith("." + h) for h in hosts
            ):
                socials[net] = _safe_external_url(candidate)
    social_domains = tuple(h for hosts in social_hosts.values() for h in hosts)

    website = row_value(
        "business_website", "website", "web_site", "site_url"
    )
    if not website:
        site_domain = urlparse(SITE_URL).netloc.lower()
        for match in re.finditer(
            r"(?<![@\w])(?:https?://|www\.)[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?:/[^\s,;]*)?",
            metadata_raw_content,
            re.IGNORECASE,
        ):
            candidate = match.group(0).rstrip(".,;)")
            host = urlparse(
                candidate if "://" in candidate else "https://" + candidate
            ).netloc.lower()
            if (
                host
                and host != site_domain
                and not host.endswith(".livat.com")
                and host != "livat.com"
                and not any(
                    host == d or host.endswith("." + d) for d in social_domains
                )
            ):
                website = candidate
                break
    website = _safe_external_url(website)

    location = _clean_result_text(
        row_value("business_floor", "location", "floor", "level")
    )
    if not location:
        location_match = re.search(
            r"\b(?:Floor|Level)\s*[:#-]?\s*-?\s*(?:ground|lower|upper|\d+[A-Za-z]?(?:\s*,\s*\d+[A-Za-z]?)?)\b"
            r"|\bGround\s+Floor\b",
            metadata_content,
            re.IGNORECASE,
        )
        location = location_match.group(0) if location_match else ""
    if location:
        location = re.sub(r"\s+", " ", location).strip()
        location = re.sub(
            r"\b(Floor|Level)\s*(?=\d)",
            r"\1 ",
            location,
            flags=re.IGNORECASE,
        )
        if re.fullmatch(r"\d+[A-Za-z]?", location):
            location = "Floor " + location
        elif re.fullmatch(r"(?:ground|lower|upper)", location, re.IGNORECASE):
            location = location.title() + " Floor"

    description = _clean_result_text(
        row_value("business_full_description", "full_description")
    ) or primary_content
    if title_markers:
        page_source = secondary_content or content
        page_description = page_source[title_markers[-1].end():].strip()
        if len(page_description) > 60:
            description = page_description

    description = hours_pattern.sub(" ", description)
    description = re.sub(
        r"\b(?:Opening\s+Hours\s+)?[A-Za-z][A-Za-z0-9 &'/-]{0,45}"
        r"\s+opening\s+hours\s*:?",
        " ",
        description,
        flags=re.IGNORECASE,
    )
    description = re.sub(r"\bOpening Hours\b", " ", description, flags=re.IGNORECASE)
    description = re.split(
        r"\bLivat Hammersmith\s+hammersmith@",
        description,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    description = re.sub(
        r"(?<!\d)(?:\+44(?:\s*\(0\))?\s*|0)(?:[\s().-]*\d){9,10}(?!\d)",
        " ",
        description,
    )
    description = re.sub(
        r"\b(?:Floor|Level)\s*[:#-]?\s*-?\s*(?:ground|lower|upper|\d+[A-Za-z]?(?:\s*,\s*\d+[A-Za-z]?)?)\b"
        r"|\bGround\s+Floor\b",
        " ",
        description,
        flags=re.IGNORECASE,
    )
    description = _clean_result_text(description)
    offerings = list(
        dict.fromkeys(
            match.group(0)
            for match in re.finditer(
                r"\bSwedish Deli\b|\bHot Dog Bar\b",
                metadata_content,
                re.IGNORECASE,
            )
        )
    )
    paragraphs = []
    raw_full = row_value("business_full_description", "full_description")
    if "\n" in raw_full:
        for part in re.split(r"\n\s*\n|\n", raw_full):
            cleaned = _clean_result_text(part)
            if not cleaned:
                continue
            tail = part.rstrip()[-1:]
            if tail in ".!?" and cleaned[-1:] not in ".!?":
                cleaned += tail  # keep the sentence's final punctuation
            paragraphs.append(cleaned)
    short_description = _clean_result_text(
        row_value("business_short_description", "short_description", "summary")
    )
    if not short_description and description:
        sentence_end = re.search(r"(?<=[.!?])\s", description)
        short_description = (
            description[:sentence_end.start() + 1]
            if sentence_end
            else description[:240].rstrip()
        )
    products = _clean_result_text(
        row_value("business_products", "products", "product_list")
    )
    services = _clean_result_text(
        row_value("business_services", "services", "service_list")
    )
    tags = _clean_result_text(
        row_value("business_tags", "tags", "labels")
    )
    category = _clean_result_text(
        row_value("business_category", "category", "categories")
    )

    sub_hours = []
    seen_sub_labels = set()
    sub_source = primary_content if hours_header_pattern.search(primary_content) else metadata_content
    sub_headers = list(hours_header_pattern.finditer(sub_source))
    for index, header in enumerate(sub_headers):
        end = sub_headers[index + 1].start() if index + 1 < len(sub_headers) else len(sub_source)
        section = sub_source[header.end():end]
        footer = re.search(r"\bLivat Hammersmith\s+hammersmith@", section, re.IGNORECASE)
        if footer:
            section = section[:footer.start()]
        schedules = hours_pattern.findall(section)
        label = re.sub(
            r"^(?:(?:AM|PM)\s+|Home\s+|Opening\s+Hours\s+|" + re.escape(title) + r"\s+)+",
            "",
            header.group("label"),
            flags=re.IGNORECASE,
        ).strip(" :")
        label_key = label.casefold()
        if schedules and label and label_key not in seen_sub_labels:
            seen_sub_labels.add(label_key)
            sub_hours.append((f"{label} opening hours:", schedules))

    return {
        "description": description,
        "short_description": short_description,
        "full_description": description,
        "paragraphs": paragraphs,
        "sub_hours": sub_hours,
        "category": category,
        "products": products,
        "services": services,
        "tags": tags,
        "hours": hours,
        "phone": phone,
        "website": website,
        "location": location,
        "socials": socials,
        "offerings": offerings,
        "map_url": _safe_external_url(
            row_value("business_map_url", "map_url")
        ),
        "image_url": _safe_external_url(
            row_value("business_image_url", "image_url")
        ),
        "logo_url": _safe_external_url(
            row_value("business_logo_url", "logo_url")
        ),
    }


def _food_result_category(row, details=None):
    title = title_of(row)
    content = str(row.get("content", "") or "")
    text = norm(title + " " + content)
    details = details or _search_result_details(row)
    offerings = details["offerings"]
    if offerings:
        return " & ".join(offerings)
    if main_category(row) == "Shops" and "Grocery" in shop_categories(title):
        return "Grocery"
    if _has_any(text, ["japanese", "sushi", "soumen", "katsu"]):
        return "Japanese"
    if any(phrase in text for phrase in ("milk tea", "bubble tea", "fruit drink")):
        return "Milk Tea & Fruit Drinks"
    if _has_any(text, ["coffee", "costa", "espresso", "cafe", "caf"]):
        return "Coffee"
    if _has_any(text, ["tea"], exact=["tea"]) or "teas" in text.split():
        return "Tea"
    return "Restaurant"


def _is_business_detail_page(row):
    if "test livat hammersmith" in norm(row.get("content", "")):
        return False

    base_parts = [
        part for part in urlparse(SITE_URL).path.strip("/").split("/") if part
    ]
    page_parts = [
        part for part in urlparse(get_page_url(row)).path.strip("/").split("/")
        if part
    ]
    if page_parts[:len(base_parts)] != base_parts:
        return False

    relative_parts = page_parts[len(base_parts):]
    return (
        len(relative_parts) >= 2
        and relative_parts[0] in {
            config.RESTAURANTS_SECTION,
            config.SHOPS_SECTION,
        }
    )


def _business_category_candidates(directory, query):
    normalized_query = norm(query)
    if normalized_query in {"grocery", "groceries"}:
        return directory[
            directory.apply(
                lambda row: "Grocery" in shop_categories(title_of(row)),
                axis=1,
            )
        ]

    group_aliases = {
        "fashion": "fashion",
        "electronic": "electronics",
        "electronics": "electronics",
        "electronic media": "electronics",
        "sport": "sports",
        "sports": "sports",
        "shoe": "footwear",
        "shoes": "footwear",
        "footwear": "footwear",
        "watch": "watches",
        "watches": "watches",
    }
    group_keys = {
        group_aliases[term]
        for term in normalized_query.split()
        if term in group_aliases
    }
    if normalized_query in {"food", "foods"}:
        group_keys.add("food")

    matched_urls = set()
    for group_key in group_keys:
        group = CATEGORY_SHOWCASE_GROUPS.get(group_key)
        if not group:
            continue
        shop_categories_for_group = group.get("shop_cats", set())
        main_categories_for_group = group.get("main_cats", set())
        extra_titles = {
            norm(title) for title in group.get("extra_titles", set())
        }
        for _, row in directory.iterrows():
            if (
                main_category(row) in main_categories_for_group
                or bool(
                    set(shop_categories(title_of(row)))
                    & shop_categories_for_group
                )
                or norm(title_of(row)) in extra_titles
            ):
                matched_urls.add(get_page_url(row))

    if normalized_query in {
        "restaurant", "restaurants", "dining", "food and drink",
    }:
        matched_urls.update(
            get_page_url(row)
            for _, row in directory.iterrows()
            if main_category(row) == "Food & Drink"
        )

    if not matched_urls:
        category_matches = directory[
            directory.apply(
                lambda row: any(
                    norm(category) == normalized_query
                    or norm(category).rstrip("s")
                    == normalized_query.rstrip("s")
                    for category in shop_categories(title_of(row))
                ),
                axis=1,
            )
        ]
        return category_matches

    return directory[
        directory["url"].astype(str).isin(matched_urls)
    ]


def _business_result_category(row, details):
    if details["category"]:
        return details["category"]
    if main_category(row) == "Food & Drink":
        return _food_result_category(row, details)

    categories = [value for value in shop_categories(title_of(row)) if value != "Other"]
    return ", ".join(categories) if categories else main_category(row)


def _business_result_row_html(row):
    title = title_of(row)
    category = main_category(row)
    target_url = _safe_result_href(get_page_url(row))
    details = _search_result_details(row)
    category_label = _business_result_category(row, details)
    full_description = details["full_description"]
    short_description = details["short_description"] or full_description

    description_html = ""
    if short_description:
        description_html = (
            '<p class="search-detail-description">'
            + html.escape(short_description)
            + "</p>"
        )
        if full_description and full_description != short_description:
            more_text = (
                full_description[len(short_description):].strip()
                if full_description.startswith(short_description)
                else full_description
            )
            description_html += (
                '<details class="search-detail-read-more">'
                '<summary><span class="read-more-label">Read more</span>'
                '<span class="read-less-label">Read less</span></summary>'
                f"<p>{html.escape(more_text)}</p></details>"
            )

    metadata = []

    def add_metadata(label, value, href=None):
        if not value:
            return
        safe_value = html.escape(str(value))
        if href:
            safe_href = html.escape(href, quote=True)
            safe_value = (
                f'<a href="{safe_href}" target="_blank" '
                f'rel="noopener noreferrer">{safe_value}</a>'
            )
        metadata.append(
            '<div class="search-detail-meta-item">'
            f"<strong>{html.escape(label)}</strong>{safe_value}</div>"
        )

    if details["hours"]:
        add_metadata(
            "Opening hours",
            " · ".join(details["hours"].splitlines()),
        )
    add_metadata("Products", details["products"])
    add_metadata("Services", details["services"])
    add_metadata("Floor", details["location"])
    if details["phone"]:
        phone_number = re.sub(r"[^0-9+]", "", details["phone"])
        add_metadata(
            "Phone",
            details["phone"],
            f"tel:{phone_number}" if phone_number else None,
        )
    if details["website"]:
        website_url = _safe_external_url(details["website"])
        add_metadata(
            "Website",
            urlparse(website_url).netloc if website_url else "",
            website_url,
        )
    if details["map_url"]:
        add_metadata("Map", "View on Map", details["map_url"])
    add_metadata("Business tags", details["tags"])

    if details["image_url"]:
        media_html = (
            '<div class="card-media" data-shop><a class="card-image-link" '
            f'href="{html.escape(target_url, quote=True)}" target="_blank" '
            'rel="noopener noreferrer">'
            f'<img class="shop-photo" src="{html.escape(details["image_url"], quote=True)}" '
            f'alt="{html.escape(title, quote=True)}" loading="lazy"></a></div>'
        )
    else:
        media_html = image_tag(title, category, href=target_url)

    if details["logo_url"]:
        logo_html = (
            '<span class="shop-logo-badge"><img class="shop-logo" '
            f'src="{html.escape(details["logo_url"], quote=True)}" '
            f'alt="{html.escape(title, quote=True)} logo"></span>'
        )
    else:
        logo_html = shop_logo_html(title)

    metadata_html = (
        '<div class="search-detail-meta">' + "".join(metadata) + "</div>"
        if metadata
        else ""
    )
    return (
        '<article class="search-detail-row business-detail-row">'
        f'<div class="search-detail-media">{media_html}</div>'
        '<div class="search-detail-info"><div class="search-detail-heading">'
        f'<div class="search-detail-logo">{logo_html}</div>'
        f'<div><h2>{html.escape(title)}</h2>'
        f'<span class="search-detail-category">{html.escape(category_label)}</span>'
        '</div></div>'
        f'{description_html}{metadata_html}'
        f'<a class="search-detail-link" href="{html.escape(target_url, quote=True)}" '
        'target="_blank" rel="noopener noreferrer">View Details '
        '<span aria-hidden="true">↗</span></a></div></article>'
    )


def render_business_result_rows(frame):
    for _, row in frame.head(32).iterrows():
        st.markdown(
            _business_result_row_html(row),
            unsafe_allow_html=True,
        )


def _food_result_description(details, category_label):
    if details["description"]:
        return details["description"]
    if details["offerings"]:
        return "Offers " + " and ".join(details["offerings"]) + "."
    if category_label == "Coffee":
        return "Coffee and cafe beverages."
    return ""


def _is_food_results_query(query, frame):
    query_terms = set(norm(query).split())
    coffee_terms = {"cafe", "cafes", "coffee", "coffees", "costa"}
    explicit_food_terms = {
        "bakery", "burger", "burgers", "chicken", "curry", "dining", "fish",
        "food", "japanese", "noodle", "noodles", "pizza", "restaurant",
        "restaurants", "sushi", "takeaway",
    }
    food_terms = explicit_food_terms | {
        "cake", "cakes", "drink", "drinks", "eat", "eating", "juice", "tea", "teas",
    }
    if query_terms.intersection(coffee_terms):
        return bool(query_terms.intersection(explicit_food_terms))
    if query_terms.intersection(food_terms):
        return True

    resolver = globals().get("intent_match") or brand_match
    intent = resolver(query)
    if intent:
        intent_label = norm(intent[0])
        if "coffee" in intent_label or "cafe" in intent_label:
            return False
        if any(term in intent_label for term in ("food", "restaurant", "sushi")):
            return True
        if "shop" in intent_label or "footwear" in intent_label or "sports" in intent_label:
            return False

    return (
        not frame.empty
        and {main_category(row) for _, row in frame.iterrows()} == {"Food & Drink"}
    )


def _is_food_listing(category, title):
    return category == "Food & Drink" or (
        category == "Shops" and "Grocery" in shop_categories(title)
    )


def _is_general_shops_query(query):
    resolver = globals().get("intent_match") or brand_match
    intent = resolver(query)
    return bool(intent and norm(intent[0]) == "shops")


def _search_result_row_html(row, href=None, view="grid"):
    title = title_of(row)
    category = main_category(row)
    target_url = _safe_result_href(href or get_page_url(row))
    layout = "list" if view == "list" else "grid"
    details = _search_result_details(row)
    category_label = _food_result_category(row, details)
    description = details["description"] or _food_result_description(
        details,
        category_label,
    )

    description_html = ""
    if description:
        if len(description) > 260:
            split_at = description.rfind(" ", 0, 240)
            split_at = split_at if split_at > 0 else 240
            description_html = (
                f'<p class="search-detail-description">{html.escape(description[:split_at])}</p>'
                f'<details class="search-detail-read-more"><summary>Read more</summary>'
                f'<p>{html.escape(description[split_at:].strip())}</p></details>'
            )
        else:
            description_html = (
                f'<p class="search-detail-description">{html.escape(description)}</p>'
            )

    metadata = []
    if details["hours"]:
        hours_html = "<br>".join(
            html.escape(line) for line in details["hours"].splitlines()
        )
        metadata.append(
            '<div class="search-detail-meta-item"><strong>Opening hours</strong>'
            + hours_html
            + "</div>"
        )
    if details["phone"]:
        phone_digits = re.sub(r"[^0-9+]", "", details["phone"])
        metadata.append(
            f'<div class="search-detail-meta-item"><strong>Phone</strong>'
            f'<a href="tel:{html.escape(phone_digits, quote=True)}">{html.escape(details["phone"])}</a></div>'
        )
    if details["website"]:
        website_href = _safe_external_url(details["website"])
        if website_href:
            website_label = urlparse(website_href).netloc
            metadata.append(
                f'<div class="search-detail-meta-item"><strong>Website</strong>'
                f'<a href="{html.escape(website_href, quote=True)}" target="_blank" '
                f'rel="noopener noreferrer">{html.escape(website_label)}</a></div>'
            )
    if details["location"]:
        metadata.append(
            '<div class="search-detail-meta-item"><strong>Location</strong>'
            + html.escape(details["location"])
            + "</div>"
        )
    metadata_html = (
        '<div class="search-detail-meta">' + "".join(metadata) + "</div>"
        if metadata
        else ""
    )

    return (
        f'<article class="search-detail-row search-detail-row--{layout}">'
        '<div class="search-detail-media">'
        f'{image_tag(title, category, href=target_url)}'
        '</div><div class="search-detail-info">'
        '<div class="search-detail-heading">'
        f'<div class="search-detail-logo">{shop_logo_html(title)}</div>'
        f'<div><h2>{html.escape(title)}</h2>'
        f'<span class="search-detail-category">{html.escape(category_label)}</span></div>'
        f'</div>{description_html}{metadata_html}'
        f'<a class="search-detail-link" href="{html.escape(target_url, quote=True)}" '
        'target="_blank" rel="noopener noreferrer">View Details '
        '<span aria-hidden="true">↗</span></a></div></article>'
    )


_SEARCH_BG_THEMES = {
    "footwear": [
        "https://images.unsplash.com/photo-1542291026-7eec264c27ff?auto=format&fit=crop&w=2400&q=85",
        "https://images.unsplash.com/photo-1614252235316-8c857d38b5f4?auto=format&fit=crop&w=2400&q=85",
        "https://images.unsplash.com/photo-1543163521-1bf539c55dd2?auto=format&fit=crop&w=2400&q=85",
        "https://images.unsplash.com/photo-1514989940723-e8e51635b782?auto=format&fit=crop&w=2400&q=85",
        "https://upload.wikimedia.org/wikipedia/commons/5/55/Crocs-synthetic-clogs.jpg",
    ],
    "sports": [
        "__ASSET__:sports_cricket_batting.jpg",
        "__ASSET__:sports_football_barca.jpg",
        "https://upload.wikimedia.org/wikipedia/commons/e/e1/London_2012_Yohan_Blake_200m_Q.jpg",
        "https://upload.wikimedia.org/wikipedia/commons/c/ca/Rafael_Nadal_Roland_Garros_2008.jpg",
    ],
    "food": [
        "https://upload.wikimedia.org/wikipedia/commons/c/ce/Momo_food.jpg",
        "https://images.unsplash.com/photo-1565299624946-b28f40a0ae38?auto=format&fit=crop&w=2400&q=85",
        "https://images.unsplash.com/photo-1550547660-d9450f859349?auto=format&fit=crop&w=2400&q=85",
        "https://images.unsplash.com/photo-1579871494447-9811cf80d66c?auto=format&fit=crop&w=2400&q=85",
        "https://images.unsplash.com/photo-1504674900247-0877df9cc836?auto=format&fit=crop&w=2400&q=85",
    ],
    "drink": [
        "https://images.unsplash.com/photo-1509042239860-f550ce710b93?auto=format&fit=crop&w=2400&q=85",
        "https://images.unsplash.com/photo-1442512595331-e89e73853f31?auto=format&fit=crop&w=2400&q=85",
        "https://images.unsplash.com/photo-1461023058943-07fcbe16d735?auto=format&fit=crop&w=2400&q=85",
        "https://images.unsplash.com/photo-1514362545857-3bc16c4c7d1b?auto=format&fit=crop&w=2400&q=85",
    ],
    "fashion": [
        "https://images.unsplash.com/photo-1507679799987-c73779587ccf?auto=format&fit=crop&w=2400&q=85",
        "https://images.unsplash.com/photo-1483985988355-763728e1935b?auto=format&fit=crop&w=2400&q=85",
        "https://images.unsplash.com/photo-1519238263530-99bdd11df2ea?auto=format&fit=crop&w=2400&q=85",
        "https://images.unsplash.com/photo-1515886657613-9f3515b0c78f?auto=format&fit=crop&w=2400&q=85",
        "https://images.unsplash.com/photo-1445205170230-053b83016050?auto=format&fit=crop&w=2400&q=85",
    ],
    "watches": [
        "https://images.unsplash.com/photo-1523275335684-37898b6baf30?auto=format&fit=crop&w=2400&q=85",
        "https://images.unsplash.com/photo-1524592094714-0f0654e20314?auto=format&fit=crop&w=2400&q=85",
        "https://images.unsplash.com/photo-1547996160-81dfa63595aa?auto=format&fit=crop&w=2400&q=85",
        "https://images.unsplash.com/photo-1522312346375-d1a52e2b99b3?auto=format&fit=crop&w=2400&q=85",
    ],
    "electronics": [
        "https://images.unsplash.com/photo-1498049794561-7780e7231661?auto=format&fit=crop&w=2400&q=85",
        "https://images.unsplash.com/photo-1511707171634-5f897ff02aa9?auto=format&fit=crop&w=2400&q=85",
        "https://images.unsplash.com/photo-1505740420928-5e560c06d30e?auto=format&fit=crop&w=2400&q=85",
        "https://images.unsplash.com/photo-1517336714731-489689fd1ca8?auto=format&fit=crop&w=2400&q=85",
    ],
    "default": [
        "https://images.unsplash.com/photo-1445205170230-053b83016050?auto=format&fit=crop&w=2400&q=85",
        "https://images.unsplash.com/photo-1498049794561-7780e7231661?auto=format&fit=crop&w=2400&q=85",
        "https://images.unsplash.com/photo-1542291026-7eec264c27ff?auto=format&fit=crop&w=2400&q=85",
        "https://images.unsplash.com/photo-1565299624946-b28f40a0ae38?auto=format&fit=crop&w=2400&q=85",
        "https://images.unsplash.com/photo-1523275335684-37898b6baf30?auto=format&fit=crop&w=2400&q=85",
    ],
}


def _pick_search_bg_theme(topic):
    t = str(topic or "").lower()
    if any(k in t for k in ("shoe", "shoes", "footwear", "boot", "sneaker", "trainer", "sandal", "croc", "clog", "heel", "loafer", "clarks", "foot locker")):
        return "footwear"
    if any(k in t for k in ("sport", "sports", "gym", "fitness", "cricket", "football", "running", "tennis", "jd sports")):
        return "sports"
    if any(k in t for k in ("drink", "coffee", "cafe", "tea", "juice", "bar", "costa", "chamber 9", "starbucks", "smoothie", "latte", "espresso")):
        return "drink"
    if any(k in t for k in ("food", "eat", "restaurant", "pizza", "burger", "momo", "dumpling", "sushi", "lunch", "dinner", "grocery", "wasabi", "lidl", "sainsbury", "ikea restaurant", "biryani", "pasta")):
        return "food"
    if any(k in t for k in ("watch", "watches", "jewellery", "jewelry", "goldsmiths", "optical", "specsavers", "vision", "timepiece")):
        return "watches"
    if any(k in t for k in ("electronic", "electronics", "phone", "mobile", "laptop", "tech", "media", "ee", "vodafone", "three", "o2", "cex", "timpson")):
        return "electronics"
    if any(k in t for k in ("fashion", "clothes", "dress", "shirt", "jacket", "track", "tracksuit", "uniform", "h&m", "zara", "uniqlo", "primark", "next", "tk maxx", "menswear", "womenswear", "kids", "apparel")):
        return "fashion"
    return "default"


def _render_search_bg_visual(topic=""):
    theme = _pick_search_bg_theme(topic)
    raw_urls = _SEARCH_BG_THEMES.get(theme, _SEARCH_BG_THEMES["default"])
    urls = [
        (_asset_data_uri(u.split(":", 1)[1]) if u.startswith("__ASSET__:") else u.replace("w=2400&q=85", "w=1280&q=75"))
        for u in raw_urls
    ]
    urls = [u for u in urls if u]
    n = len(urls)
    total_s = n * 2
    slides_html = "".join(
        f'<div class="sbg-slide s{i + 1}"><img src="{html.escape(u, quote=True)}" alt="" loading="{"eager" if i == 0 else "lazy"}" decoding="async"></div>'
        for i, u in enumerate(urls)
    )
    delays_css = "".join(
        f".sbg-slide.s{i + 1} {{ animation-delay: {i * 2}s; }}\n"
        for i in range(n)
    )
    show_pct = round(100 / n, 2)
    fade_in = round(min(4.0, show_pct * 0.2), 2)
    fade_out = round(show_pct + fade_in, 2)
    st.markdown(
        f"""
        <div class="search-bg-visual" data-bg-theme="{theme}" aria-hidden="true">
            {slides_html}
        </div>
        <style>
        .search-bg-visual {{
            position: fixed;
            inset: 0;
            z-index: 0;
            overflow: hidden;
            pointer-events: none;
        }}
        .sbg-slide {{
            position: absolute;
            inset: 0;
            opacity: 0;
            animation: sbgCycle {total_s}s infinite ease-in-out;
        }}
        {delays_css}
        .sbg-slide img {{
            width: 100%;
            height: 100%;
            object-fit: cover;
            object-position: center 22%;
            filter: saturate(1.15);
            transform: scale(1.05);
            animation: sbgPan {total_s}s infinite alternate ease-in-out;
        }}
        .search-bg-visual::after {{
            content: "";
            position: fixed;
            inset: 0;
            background: rgba(248, 246, 240, .62);
            backdrop-filter: blur(1px);
        }}
        .main .block-container {{ position: relative; z-index: 2; }}
        @keyframes sbgCycle {{
            0% {{ opacity: 0; }}
            {fade_in}%, {show_pct}% {{ opacity: 1; }}
            {fade_out}%, 100% {{ opacity: 0; }}
        }}
        @keyframes sbgPan {{
            0% {{ transform: scale(1.03) translate3d(0, 0, 0); }}
            100% {{ transform: scale(1.12) translate3d(-1.2%, -1%, 0); }}
        }}
        </style>
        """,
        unsafe_allow_html=True,
    )


def render_search_result_rows(frame, view="grid"):
    for _, row in frame.iterrows():
        st.markdown(
            _search_result_row_html(row, view=view),
            unsafe_allow_html=True,
        )


def render_suggestion_result_rows(items, query, directory, view="grid"):
    directory_rows = {
        get_page_url(row): row for _, row in directory.iterrows()
    }
    for item in items:
        target_url = item["url"]
        row = directory_rows.get(target_url)
        if row is None:
            row = pd.Series(
                {
                    "title": item["title"],
                    "url": target_url,
                    "content": item.get("description", ""),
                }
            )
        tracked_url = (
            "?shop=" + quote(target_url, safe="")
            + "&sq=" + quote(query, safe="")
            + "&r=" + item["reason"]
            + "&t=" + str(item["tier"])
        )
        st.markdown(
            _search_result_row_html(
                row,
                href=tracked_url,
                view=view,
            ),
            unsafe_allow_html=True,
        )


_SHOP_DETAIL_PIN_SVG = (
    '<svg class="shop-detail-pin" viewBox="0 0 48 48" fill="none" '
    'stroke="currentColor" stroke-width="1.6" stroke-linecap="round" '
    'stroke-linejoin="round" aria-hidden="true" focusable="false">'
    '<path d="M24 6c-5 0-9 4-9 9 0 7 9 15 9 15s9-8 9-15c0-5-4-9-9-9Z"/>'
    '<circle cx="24" cy="15" r="3.5"/>'
    '<path d="M8 38l7-3 9 3 8-3 8 3" stroke-dasharray="2 3"/></svg>'
)
_SHOP_DETAIL_SHARE_SVG = (
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" '
    'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" '
    'aria-hidden="true" focusable="false">'
    '<path d="M12 15V3"/><path d="m7 8 5-5 5 5"/>'
    '<path d="M5 12v7a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-7"/></svg>'
)
_SHOP_DETAIL_PLACE_CATEGORIES = {"Shops", "Food & Drink"}
_SHOP_DETAIL_BREADCRUMBS = {"Food & Drink": "Eat & Drink"}


_SOCIAL_ICON_PATHS = {
    "website": "M12 2a10 10 0 100 20 10 10 0 000-20zm6.9 9h-3a15 15 0 00-1.2-5A8 8 0 0118.9 11zM12 4c.8 1 1.6 3 1.9 7h-3.8c.3-4 1.1-6 1.9-7zM4.1 13h3a15 15 0 001.2 5A8 8 0 014.1 13zm3-2h-3a8 8 0 014.2-5 15 15 0 00-1.2 5zM12 20c-.8-1-1.6-3-1.9-7h3.8c-.3 4-1.1 6-1.9 7zm3.7-2a15 15 0 001.2-5h3a8 8 0 01-4.2 5z",
    "facebook": "M12 2a10 10 0 00-1.6 19.9v-7H7.9V12h2.5V9.8c0-2.5 1.5-3.9 3.8-3.9 1.1 0 2.2.2 2.2.2v2.5h-1.3c-1.2 0-1.6.8-1.6 1.6V12h2.8l-.4 2.9h-2.3v7A10 10 0 0012 2z",
    "x": "M17.7 3h3.1l-6.8 7.7L22 21h-6.2l-4.9-6.4L5.3 21H2.2l7.2-8.3L1.9 3h6.4l4.4 5.8L17.700 3zm-1.100 16.200h1.700L7.400 4.700H5.500l11.100 14.500z",
    "instagram": "M12 7a5 5 0 100 10 5 5 0 000-10zm0 8.2a3.200 3.200 0 110-6.400 3.200 3.200 0 010 6.400zM17.300 5.500a1.200 1.200 0 100 2.400 1.200 1.200 0 000-2.400zM7 2h10a5 5 0 015 5v10a5 5 0 01-5 5H7a5 5 0 01-5-5V7a5 5 0 015-5zm0 2a3 3 0 00-3 3v10a3 3 0 003 3h10a3 3 0 003-3V7a3 3 0 00-3-3H7z",
    "pinterest": "M12 2a10 10 0 00-3.600 19.300c-.1-.8-.2-2 0-2.900l1.200-5s-.3-.6-.3-1.500c0-1.400.8-2.400 1.800-2.400.9 0 1.300.6 1.300 1.400 0 .9-.5 2.100-.8 3.300-.2 1 .5 1.800 1.500 1.800 1.800 0 3.200-1.900 3.200-4.600 0-2.400-1.700-4.100-4.200-4.100-2.900 0-4.600 2.200-4.600 4.400 0 .9.300 1.800.8 2.300.1.100.1.200.1.300l-.3 1.100c0 .2-.2.200-.4.100-1.300-.6-2.100-2.500-2.100-4 0-3.300 2.400-6.400 6.900-6.400 3.600 0 6.400 2.600 6.400 6 0 3.600-2.300 6.500-5.400 6.500-1.100 0-2.100-.5-2.400-1.200l-.7 2.500c-.2.900-.9 2.100-1.300 2.800A10 10 0 1012 2z",
    "youtube": "M21.600 7.200a2.500 2.500 0 00-1.800-1.800C18.200 5 12 5 12 5s-6.200 0-7.800.4A2.500 2.500 0 002.400 7.200C2 8.800 2 12 2 12s0 3.200.4 4.800a2.500 2.500 0 001.800 1.800C5.800 19 12 19 12 19s6.200 0 7.800-.4a2.500 2.500 0 001.800-1.800c.4-1.600.4-4.800.4-4.800s0-3.200-.4-4.800zM10 15V9l5.200 3L10 15z",
}


def _website_label(url):
    """'https://www2.hm.com/en_gb/index.html' -> 'www2.hm.com/en_gb/index.html'."""
    return re.sub(r"^https?://", "", str(url or ""), flags=re.IGNORECASE).rstrip("/")


def _normalize_floor(value):
    """Show the floor the way the original site does: 'Floor 0', 'Floor 1', ...

    Ground floor is shown as 0 (never the words 'Ground Floor'). Returns ''
    when no floor is known so the caller can leave the line out entirely.
    """
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if not text or text.lower() in {"nan", "none", "n/a", "null"}:
        return ""
    text = re.sub(r"^(\d+)\.0+$", r"\1", text)  # 0.0 -> 0
    text = re.sub(r"(?i)\bground(?:\s+floor)?\b|^g$", "0", text)
    text = re.sub(r"(?i)^(?:floor|level)\s*[:#-]?\s*", "", text).strip()
    return ("Floor " + text) if text else ""


def _shop_detail_tags(row, details):
    """Category chips (e.g. 'Footwear', 'Menswear') for the facts column."""
    if norm(title_of(row)) == "ikea restaurant":
        return ["Restaurant", "Lunch", "Dinner", "Snacks", "Breakfast", "Café"]
    raw = details["tags"] or _business_result_category(row, details)
    parts = [part.strip() for part in re.split(r"[,;\n]+", str(raw or "")) if part.strip()]
    return list(dict.fromkeys(parts))[:8]


_HOURS_LINE_RE = re.compile(
    r"(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)"
    r"(?:\s*(?:-|–|to)\s*(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday))?"
    r"\s*:?\s*(?:\d{1,2}[:.]\d{2}\s*(?:[AP]\.?M\.?)?|closed)"
    r"\s*(?:-|–|to)\s*(?:\d{1,2}[:.]\d{2}\s*(?:[AP]\.?M\.?)?|closed)",
    re.IGNORECASE,
)


def _internal_shop_href(row, query=None):
    href = "?shop=" + quote(get_page_url(row), safe="")
    try:
        q_str = str(query if query is not None else st.query_params.get("q", "") or "").strip()
    except Exception:
        q_str = str(query or "").strip()
    if q_str:
        href += "&sq=" + quote(q_str, safe="")
    return href


def _shop_detail_card_html(row, href=None, on_detail_page=False):
    """One search result laid out like a Livat shop page.

    Photo + category chips + phone + website + opening hours on the left;
    logo, name, description, floor and "View on map" on the right. Used for
    every category so each result shows the same detail. Every value is
    HTML-escaped and every link is validated; the markup has no newlines so
    Streamlit's markdown renderer keeps it as one HTML block.
    """
    title = title_of(row)
    category = main_category(row)
    safe_title = html.escape(title)
    external_url = _safe_result_href(get_page_url(row))
    # Search cards open the original Livat listing directly instead of an
    # intermediate internal ?shop= details page.
    target_url = external_url
    safe_target = html.escape(target_url, quote=True)
    # Links that stay inside this app open in the same tab; the shop's own
    # website page opens in a new one.
    link_attrs = (
        'target="_self"'
        if target_url.startswith("?")
        else 'target="_blank" rel="noopener noreferrer"'
    )
    details = _search_result_details(row)
    has_place = category in _SHOP_DETAIL_PLACE_CATEGORIES
    tags = _shop_detail_tags(row, details)

    # --- right panel: description / restaurant sub-hours -----------------
    description = (
        details["full_description"]
        or details["short_description"]
        or _food_result_description(details, tags[0] if tags else "")
    )
    is_restaurant = category == "Food & Drink"
    description_html = ""
    if is_restaurant and details.get("sub_hours"):
        description_html = (
            '<div class="shop-detail-description">'
            + "".join(
                '<div class="shop-detail-subhours">'
                f'<p class="shop-detail-subhours-title">{html.escape(heading)}</p>'
                + "".join(
                    f'<p class="shop-detail-subhours-line">{html.escape(line)}</p>'
                    for line in lines
                )
                + "</div>"
                for heading, lines in details["sub_hours"]
            )
            + "</div>"
        )
    else:
        paras = [p.strip() for p in (details.get("paragraphs") or []) if p and p.strip()]
        if not paras and description:
            paras = [description.strip()]
        if paras:
            combined_text = " ".join(paras)
            if not on_detail_page and (len(combined_text) > 260 or len(paras) > 1):
                first = paras[0]
                if len(first) > 240:
                    cut = first[:240].rsplit(" ", 1)[0].rstrip(" ,;:-")
                    preview_text = (cut or first[:240]) + "..."
                else:
                    preview_text = first
                full_paras_html = "".join(f"<p>{html.escape(part)}</p>" for part in paras)
                description_html = (
                    '<div class="shop-detail-description">'
                    f'<p class="shop-desc-preview">{html.escape(preview_text)}</p>'
                    '<details class="search-detail-read-more">'
                    '<summary><span class="rm-open">Read more &#8595;</span>'
                    '<span class="rm-close">Show less &#8593;</span></summary>'
                    f'<div class="shop-desc-full">{full_paras_html}</div>'
                    "</details></div>"
                )
            else:
                description_html = (
                    '<div class="shop-detail-description">'
                    + "".join(f"<p>{html.escape(part)}</p>" for part in paras)
                    + "</div>"
                )

    # --- left column: photo ----------------------------------------------
    if details["image_url"]:
        media_html = (
            '<div class="card-media" data-shop><a class="card-image-link" '
            f'href="{safe_target}" {link_attrs}>'
            f'<img class="shop-photo" src="{html.escape(details["image_url"], quote=True)}" '
            f'alt="{html.escape(title, quote=True)}" loading="lazy"></a></div>'
        )
    else:
        media_html = image_tag(title, category, href=target_url)

    if details["logo_url"]:
        logo_html = (
            '<span class="shop-logo-badge"><img class="shop-logo" '
            f'src="{html.escape(details["logo_url"], quote=True)}" '
            f'alt="{html.escape(title, quote=True)} logo"></span>'
        )
    else:
        logo_html = shop_logo_html(title)

    # --- left column: chips, phone, website, hours -----------------------
    facts = []
    if tags:
        facts.append(
            '<ul class="shop-detail-tags" aria-label="Categories">'
            + "".join(f"<li>{html.escape(tag)}</li>" for tag in tags)
            + "</ul>"
        )

    phone_digits = re.sub(r"[^0-9+]", "", details["phone"])
    if details["phone"] and phone_digits:
        facts.append(
            f'<p><a href="tel:{html.escape(phone_digits, quote=True)}">'
            f'{html.escape(details["phone"])}</a></p>'
        )

    website_url = _safe_external_url(details["website"])
    if website_url:
        facts.append(
            f'<p><a href="{html.escape(website_url, quote=True)}" target="_blank" '
            f'rel="noopener noreferrer">'
            f'{html.escape(_website_label(website_url))}</a></p>'
        )

    if details["hours"]:
        schedule_lines = []
        raw_hours = details["hours"]
        if norm(title) == "ikea restaurant":
            raw_hours = "Monday - Saturday: 08:00 AM - 07:30 PM\nSunday: 09:00 AM - 04:00 PM"
        for chunk in re.split(r"\s*[·;]\s*|\n", raw_hours):
            chunk = chunk.strip()
            if not chunk:
                continue
            # Several schedules glued on one line -> one bullet each.
            found = [m.group(0) for m in _HOURS_LINE_RE.finditer(chunk)]
            schedule_lines.extend(found if len(found) > 1 else [chunk])
        facts.append(
            '<ul class="shop-detail-hours" aria-label="Opening hours">'
            + "".join(f"<li>{html.escape(line)}</li>" for line in schedule_lines)
            + "</ul>"
        )
    social_icons = []
    if details["website"]:
        social_icons.append(("Website", details["website"], _SOCIAL_ICON_PATHS["website"]))
    for net, label in (
        ("facebook", "Facebook"), ("x", "X"), ("instagram", "Instagram"),
        ("pinterest", "Pinterest"), ("youtube", "YouTube"),
    ):
        url_soc = details["socials"].get(net)
        if not url_soc and norm(title) == "ikea restaurant":
            url_soc = {
                "facebook": "https://www.facebook.com/IKEAUK",
                "x": "https://x.com/IKEAUK",
                "instagram": "https://www.instagram.com/ikeauk",
                "youtube": "https://www.youtube.com/user/IKEAUK",
                "pinterest": "https://www.pinterest.com/ikeauk",
            }.get(net, "")
        if url_soc:
            social_icons.append((label, url_soc, _SOCIAL_ICON_PATHS[net]))
    if social_icons:
        facts.append(
            '<p class="shop-detail-socials">'
            + "".join(
                f'<a href="{html.escape(url, quote=True)}" target="_blank" '
                f'rel="noopener noreferrer" aria-label="{label} for {safe_title}">'
                f'<svg viewBox="0 0 24 24" aria-hidden="true"><path d="{path}"/></svg></a>'
                for label, url, path in social_icons
            )
            + "</p>"
        )
    facts_html = (
        '<div class="shop-detail-facts">' + "".join(facts) + "</div>" if facts else ""
    )

    # --- right panel: floor + map ----------------------------------------
    location_html = ""
    if has_place:
        map_href = details["map_url"] or target_url
        floor_text = _normalize_floor(details["location"])
        floor_line = (
            f'<p class="shop-detail-floor">{html.escape(floor_text)}</p>'
            if floor_text
            else ""
        )
        location_html = (
            '<div class="shop-detail-location">'
            f"{_SHOP_DETAIL_PIN_SVG}"
            '<div class="shop-detail-location-text">'
            f'<p class="shop-detail-location-name">{safe_title}</p>'
            f"{floor_line}</div>"
            f'<a class="shop-detail-map-btn" href="{html.escape(map_href, quote=True)}" '
            'target="_blank" rel="noopener noreferrer">View on map'
            f'<span class="shop-detail-sr"> for {safe_title}</span></a></div>'
        )

    # --- actions: open page + share by email -----------------------------
    share_url = _safe_external_url(get_page_url(row))
    share_html = ""
    if share_url:
        share_href = (
            "mailto:?subject=" + quote(title, safe="")
            + "&body=" + quote(share_url, safe="")
        )
        share_html = (
            f'<a class="shop-detail-share" href="{html.escape(share_href, quote=True)}" '
            f'aria-label="Share {html.escape(title, quote=True)} by email">'
            f"{_SHOP_DETAIL_SHARE_SVG}</a>"
        )

    is_ikea_page = False
    if norm(title) == "ikea restaurant":
        try:
            _qp = norm(st.query_params.get("q", ""))
        except Exception:
            _qp = ""
        is_ikea_page = bool(on_detail_page or _qp == "ikea restaurant")
    grid_cls = "shop-detail-grid shop-detail-grid--restaurant" if is_restaurant else "shop-detail-grid"
    if is_ikea_page:
        grid_cls += " shop-detail-grid--ikea-page"
    crumb_label = html.escape(_SHOP_DETAIL_BREADCRUMBS.get(category, category))
    card = (
        '<article class="shop-detail-card">'
        '<nav class="shop-detail-crumbs" aria-label="Breadcrumb">'
        '<a href="?">Home</a><span aria-hidden="true">›</span>'
        f'<span>{crumb_label}</span><span aria-hidden="true">›</span>'
        f'<span class="crumb-current">{safe_title}</span></nav>'
        f'<div class="{grid_cls}">'
        f'<div class="shop-detail-left"><div class="shop-detail-photo">{media_html}</div>'
        f"{facts_html}</div>"
        '<div class="shop-detail-panel">'
        '<div class="search-detail-heading">'
        f'<div class="search-detail-logo">{logo_html}</div>'
        f"<h2>{safe_title}</h2></div>"
        f"{description_html}{location_html}"
        '<div class="shop-detail-actions">'
        f'<a class="shop-detail-link" href="{safe_target}" {link_attrs}>'
        + (
            'View on Livat website <span aria-hidden="true">↗</span></a>'
            if on_detail_page
            else 'View Details <span aria-hidden="true">›</span></a>'
        )
        + f"{share_html}</div></div></div></article>"
    )
    return card.replace("\r", "").replace("\n", "")


def _render_back_bar(back_query=""):
    """Direct link navigation avoids Streamlit button double-reruns when returning Home."""
    links = []
    if back_query:
        links.append(
            f'<a class="back-nav-pill" href="?q={quote(back_query, safe="")}" target="_top">&#8592; Back to results</a>'
        )
    links.append('<a class="back-nav-pill" href="?" target="_top">&#8592; Back to Home</a>')
    st.markdown(f'<div class="back-nav-row">{"".join(links)}</div>', unsafe_allow_html=True)


def _format_query_heading(raw_q):
    """Display the searched query cleanly as the page heading."""
    words = str(raw_q or "").strip().split()
    if not words:
        return "Shops"
    acronyms = {"ikea", "ee", "o2", "jd", "tk", "h&m", "uk", "ai"}
    return " ".join(
        w.upper()
        if w.lower() in acronyms
        else (w if any(c.isupper() for c in w) else w.capitalize())
        for w in words
    )


def _build_results_jump_parts(primary_titles=(), suggestion_titles=()):
    """Return (total_below, badge_text, note_html, jump_target, pills_html) for results navigation."""
    p_titles = [t for t in primary_titles if t]
    s_titles = [t for t in suggestion_titles if t]
    total_below = max(0, len(p_titles) - 1) + len(s_titles)
    if total_below <= 0:
        return 0, "", "", "", ""
    pills = []
    for idx, t in enumerate(p_titles[1:], start=2):
        pills.append(
            f'<a class="results-jump-pill" href="#shop-res-{idx}">'
            f'{idx}. {html.escape(t)} &#8595;</a>'
        )
    for idx, t in enumerate(s_titles, start=1):
        pills.append(
            f'<a class="results-jump-pill results-jump-pill--sug" href="#sug-res-{idx}">'
            f'{html.escape(t)} &#8595;</a>'
        )
    shown_top = 1 if p_titles else 0
    note = (
        f"Showing 1st shop first &middot; <strong>{total_below} more shop{'s' if total_below != 1 else ''} below</strong>"
        if shown_top
        else f"<strong>{total_below} suggested shop{'s' if total_below != 1 else ''} below</strong>"
    )
    jump_target = "#more-shops-below" if len(p_titles) > 1 else "#suggested-matches"
    badge_text = f"{total_below} MORE BELOW &#8595;"
    return total_below, badge_text, note, jump_target, "".join(pills[:12])


def _results_header_box_html(
    heading_title,
    subtitle_text="",
    result_count=0,
    primary_titles=(),
    suggestion_titles=(),
    parent_crumb="Shops",
    parent_href="?cat=shops",
):
    """Render one unified header box combining query title, count, and below-shop jump controls."""
    safe_title = html.escape(heading_title)
    total_below, badge_text, note, jump_target, pills_html = _build_results_jump_parts(
        primary_titles, suggestion_titles
    )
    count_pill = (
        f'<span class="results-heading-pill">'
        f'{result_count} destination{"s" if result_count != 1 else ""} found</span>'
        if result_count > 0
        else ""
    )
    right_html = ""
    if total_below > 0:
        right_html = (
            '<div class="results-heading-right" role="navigation" aria-label="Jump to shops below">'
            '<div class="results-jump-head">'
            f'<span class="results-jump-badge">{badge_text}</span>'
            f'<span class="results-jump-note">{note}</span>'
            f'{count_pill}'
            f'<a class="results-jump-all" href="{jump_target}">Jump down &#8595;</a>'
            '</div>'
            f'<div class="results-jump-pills">{pills_html}</div>'
            '</div>'
        )
    elif count_pill:
        right_html = f'<div class="results-heading-meta">{count_pill}</div>'

    sub_html = f"<p>{subtitle_text}</p>" if subtitle_text else ""
    crumb_parent = (
        f'<a href="{html.escape(parent_href, quote=True)}">{html.escape(parent_crumb)}</a>'
        '<span aria-hidden="true">›</span>'
        if parent_crumb
        else ""
    )
    return (
        '<div class="results-heading">'
        '<div class="results-heading-main">'
        '<nav class="results-breadcrumb" aria-label="Breadcrumb">'
        '<a href="?">Home</a><span aria-hidden="true">›</span>'
        f'{crumb_parent}'
        f'<span class="crumb-current">{safe_title}</span>'
        '</nav>'
        f'<h1>{safe_title}</h1>'
        f'{sub_html}'
        '</div>'
        f'{right_html}'
        '</div>'
    )


def _render_results_jump_bar(primary_titles=(), suggestion_titles=()):
    """Signal at the top of results so users easily notice & jump to shops below."""
    total_below, badge_text, note, jump_target, pills_html = _build_results_jump_parts(
        primary_titles, suggestion_titles
    )
    if total_below <= 0:
        return
    bar_html = (
        '<div class="results-jump-bar" role="navigation" aria-label="Jump to shops below">'
        '<div class="results-jump-head">'
        f'<span class="results-jump-badge">{badge_text}</span>'
        f'<span class="results-jump-note">{note}</span>'
        f'<a class="results-jump-all" href="{jump_target}">Jump down &#8595;</a>'
        "</div>"
        f'<div class="results-jump-pills">{pills_html}</div>'
        "</div>"
    )
    st.markdown(bar_html, unsafe_allow_html=True)


def render_shop_detail_cards(frame, limit=32):
    rows = list(frame.head(limit).iterrows())
    total = len(rows)
    for idx, (_, row) in enumerate(rows, start=1):
        if idx == 2 and total >= 2:
            st.markdown(
                f'<div id="more-shops-below" class="results-below-divider">'
                f'More matching shops below ({total - 1}) &#8595;</div>',
                unsafe_allow_html=True,
            )
        st.markdown(
            f'<div id="shop-res-{idx}" class="shop-res-anchor"></div>'
            + _shop_detail_card_html(row),
            unsafe_allow_html=True,
        )


def render_suggestion_detail_cards(items, query, directory):
    directory_rows = {
        get_page_url(row): row for _, row in directory.iterrows()
    }
    for idx, item in enumerate(items, start=1):
        target_url = _safe_result_href(item["url"])
        row = directory_rows.get(item["url"])
        if row is None:
            row = directory_rows.get(target_url)
        if row is None:
            row = pd.Series(
                {
                    "title": item["title"],
                    "url": target_url,
                    "content": item.get("description", ""),
                }
            )
        # Suggested cards also open the original Livat listing directly.
        st.markdown(
            f'<div id="sug-res-{idx}" class="shop-res-anchor"></div>'
            + _shop_detail_card_html(row, href=target_url),
            unsafe_allow_html=True,
        )


SEARCH_RESULTS_PAGE_CSS = """
<style>
.stApp:has(.results-page-marker),
.stApp:has(.results-page-marker) [data-testid="stAppViewContainer"],
.stApp:has(.results-page-marker) [data-testid="stMain"] {
    background-color: #e6f2f1 !important;
    background-image:
        radial-gradient(circle at 10% 16%, rgba(13, 148, 136, .14), transparent 34%),
        radial-gradient(circle at 88% 20%, rgba(2, 132, 199, .12), transparent 36%),
        linear-gradient(155deg, #e2efef 0%, #f1f7f7 50%, #e1edf2 100%) !important;
    background-position: center !important;
    background-size: 100% 100% !important;
    background-repeat: no-repeat !important;
    background-attachment: fixed !important;
}
.stApp:has(.search-bg-visual),
.stApp:has(.search-bg-visual) [data-testid="stAppViewContainer"],
.stApp:has(.search-bg-visual) [data-testid="stMain"] {
    background: transparent !important;
    background-image: none !important;
}
.stApp:has(.results-page-marker)::before,
.stApp:has(.results-page-marker)::after {
    display: none !important;
    content: none !important;
}
.stApp:has(.results-page-marker) [data-testid="stMain"] {
    overflow-y: scroll !important;
    overflow-x: hidden !important;
    scrollbar-width: auto !important;
    scrollbar-color: auto !important;
}
.stApp:has(.results-page-marker) .block-container {
    max-width: 100% !important;
    padding: 94px clamp(14px, 2vw, 32px) 28px !important;
}
.stApp:has(.results-page-marker) [data-testid="stVerticalBlock"] {
    gap: 0 !important;
}
.back-nav-row {
    display: flex; flex-wrap: wrap; align-items: center; gap: 10px;
    margin: 0 0 10px !important;
}
.back-nav-pill {
    display: inline-flex; align-items: center; gap: 6px;
    padding: 8px 16px; border-radius: 999px;
    background: #ffffff; border: 1.5px solid #c5dedf;
    color: #102a38 !important; font-size: 14px; font-weight: 700;
    text-decoration: none !important;
    box-shadow: 0 4px 12px rgba(16, 42, 56, .08);
    transition: background .16s ease, border-color .16s ease, color .16s ease, transform .14s ease;
}
.back-nav-pill:hover {
    background: #102a38; border-color: #102a38; color: #ffdf00 !important;
    transform: translateY(-1px);
}
.stApp:has(.results-page-marker) [data-testid="stVerticalBlock"] > [data-testid="stElementContainer"]:has(button),
.stApp:has(.results-page-marker) [data-testid="stVerticalBlock"] > [data-testid="stElementContainer"]:has(.back-nav-row) {
    margin-bottom: 10px !important;
}
.stApp:has(.results-page-marker) .section-title {
    margin: 4px 0 12px; padding: 12px 18px; border-radius: 16px;
    background: rgba(255, 255, 255, .92); border: 1.5px solid #bfe0e2;
    color: #102a38; font-size: 20px; font-weight: 800;
    box-shadow: 0 6px 18px rgba(16, 42, 56, .08);
}
.results-heading {
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
    gap: 10px 24px; margin: 0 0 10px; padding: 12px 20px; border-radius: 18px;
    background: rgba(255, 255, 255, .94); border: 1.5px solid #bfe0e2;
    backdrop-filter: blur(8px); -webkit-backdrop-filter: blur(8px);
    box-shadow: 0 8px 22px rgba(16, 42, 56, .08);
}
.stApp:has(.results-page-marker) [data-testid="stElementContainer"]:has(.results-heading) {
    margin-bottom: 10px !important;
}
.results-heading-main { min-width: min(100%, 220px); flex: 0 1 auto; }
.results-heading-meta { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.results-heading-right {
    flex: 1 1 420px; display: flex; flex-direction: column; align-items: flex-end; gap: 7px;
    min-width: 0;
}
.results-heading-right .results-jump-head {
    justify-content: flex-end; margin-bottom: 0; gap: 8px 10px;
}
.results-heading-right .results-jump-pills {
    justify-content: flex-end;
}
.results-heading-right .results-jump-all {
    margin-left: 2px;
}
.results-heading-pill {
    display: inline-flex; align-items: center; padding: 5px 12px; border-radius: 999px;
    background: #102a38; color: #ffdf00; font-size: 12px; font-weight: 800;
    letter-spacing: .04em; white-space: nowrap;
}
@media (max-width: 900px) {
    .results-heading-right { align-items: flex-start; flex-basis: 100%; }
    .results-heading-right .results-jump-head,
    .results-heading-right .results-jump-pills { justify-content: flex-start; }
}
.results-breadcrumb {
    display: flex; align-items: center; gap: 8px; margin-bottom: 2px;
    color: #3f5866; font-size: 12.5px; font-weight: 600;
}
.results-breadcrumb a { color: #102a38; text-decoration: none; }
.results-breadcrumb a:hover { color: #0d9488; text-decoration: underline; }
.results-breadcrumb .crumb-current { color: #0d9488; font-weight: 700; }
.results-heading h1 {
    margin: 0 !important; padding: 0 !important; color: #102a38;
    font-size: clamp(24px, 2.3vw, 30px);
    font-weight: 800; letter-spacing: -.035em; line-height: 1.15;
}
.results-heading p {
    margin: 3px 0 0 !important; padding: 0 !important; color: #36505e; font-size: 13.5px; line-height: 1.4;
}
.search-detail-row {
    display: grid; grid-template-columns: minmax(280px, 38%) minmax(0, 1fr);
    overflow: hidden; margin: 0 0 22px; border: 1.5px solid #c5dedf;
    border-radius: 22px; background: #ffffff;
    box-shadow: 0 10px 28px rgba(16, 42, 56, .10);
}
.search-detail-row--list { grid-template-columns: minmax(340px, 42%) minmax(0, 1fr); }
.search-detail-row--list .search-detail-media,
.search-detail-row--list .search-detail-media .card-media,
.search-detail-row--list .search-detail-media .shop-photo { min-height: 300px; }
.search-detail-media { min-height: 270px; overflow: hidden; background: #e3eff0; }
.search-detail-media .card-image-link { display: block; width: 100%; height: 100%; }
.search-detail-media .card-media { width: 100%; height: 100%; min-height: 270px; }
.search-detail-media .shop-photo {
    display: block; width: 100%; height: 100%; min-height: 270px; object-fit: cover;
}
.search-detail-media .shop-logo-badge { display: none; }
.search-detail-info {
    display: flex; min-width: 0; flex-direction: column; justify-content: center;
    padding: clamp(22px, 3vw, 36px);
    background: #ffffff;
}
.search-detail-heading { display: flex; align-items: center; gap: 16px; margin-bottom: 15px; }
.search-detail-logo .shop-logo-badge {
    position: static; display: flex; width: 60px; height: 60px; flex: 0 0 60px;
    align-items: center; justify-content: center; overflow: hidden;
    border: 1px solid #d5e5e6; border-radius: 14px; background: #ffffff;
    box-shadow: 0 4px 12px rgba(16, 42, 56, .08);
}
.search-detail-logo .shop-logo { width: 100%; height: 100%; object-fit: contain; padding: 5px; }
.search-detail-heading h2 {
    margin: 0; color: #102a38; font-size: clamp(20px, 2vw, 26px);
    font-weight: 800; line-height: 1.2;
}
.search-detail-category {
    display: inline-block; margin-top: 6px; color: #0d9488;
    font-size: 12px; font-weight: 700; letter-spacing: .04em;
}
.search-detail-description {
    margin: 0; color: #364e5c; font-size: 14px; line-height: 1.7;
}
.search-detail-read-more { margin-top: 8px; color: #364e5c; font-size: 13px; line-height: 1.6; }
.search-detail-read-more summary {
    width: max-content; color: #0d9488; cursor: pointer; font-weight: 700;
}
.search-detail-read-more p { margin: 8px 0 0; }
.search-detail-read-more .read-less-label { display: none; }
.search-detail-read-more[open] .read-more-label { display: none; }
.search-detail-read-more[open] .read-less-label { display: inline; }
.business-detail-row .search-detail-description { overflow-wrap: anywhere; }
.business-detail-row .search-detail-meta-item { overflow-wrap: anywhere; }
.search-detail-meta {
    display: flex; flex-wrap: wrap; gap: 10px 20px; margin-top: 18px;
    padding-top: 15px; border-top: 1px solid #e1eded;
}
.search-detail-meta-item {
    display: flex; min-width: min(100%, 180px); flex-direction: column; gap: 3px;
    color: #364e5c; font-size: 12px; line-height: 1.45;
}
.search-detail-meta-item strong {
    color: #0d9488; font-size: 10px; letter-spacing: .08em; text-transform: uppercase;
}
.search-detail-meta-item a { color: #102a38; text-decoration: none; overflow-wrap: anywhere; font-weight: 600; }
.search-detail-meta-item a:hover { color: #0d9488; text-decoration: underline; }
.search-detail-link {
    display: inline-flex; width: max-content; align-items: center; gap: 8px;
    margin-top: 19px; padding: 10px 16px; border-radius: 999px;
    background: #102a38; color: #ffffff !important; font-size: 12px;
    font-weight: 700; text-decoration: none; transition: background .18s ease, transform .18s ease;
}
.search-detail-link:hover { transform: translateY(-1px); background: #0d9488; }
.st-key-results-toolbar {
    margin: 0 0 22px; padding: 14px 16px !important;
    border: 1.5px solid #c5dedf; border-radius: 20px;
    background: #ffffff;
    box-shadow: 0 8px 24px rgba(16, 42, 56, .08);
}
.st-key-results-toolbar [data-testid="stTextInput"] input,
.st-key-results-toolbar [data-testid="stSelectbox"] [role="combobox"] {
    min-height: 44px; border-color: #c5dedf; border-radius: 12px;
    background: #f5fafa;
}
.st-key-results-toolbar [data-testid="stTextInput"] input:focus,
.st-key-results-toolbar [data-testid="stSelectbox"] [role="combobox"]:focus {
    border-color: #0d9488; box-shadow: 0 0 0 1px #0d9488;
}
.st-key-results-toolbar [data-testid="stPopover"] > button {
    min-height: 44px; border: 1px solid #c5dedf; border-radius: 12px;
    background: #ffffff; color: #102a38; font-weight: 650;
}
.st-key-results-toolbar [data-testid="stPopover"] > button:hover {
    border-color: #0d9488; background: #eef6f6;
}
.st-key-results-toolbar [data-testid="stSegmentedControl"] {
    border: 1px solid #c5dedf; border-radius: 12px; background: #ffffff;
}
.st-key-results-toolbar [data-testid="stSegmentedControl"] button {
    min-height: 42px; color: #36505e;
}
.st-key-results-toolbar [data-testid="stSegmentedControl"] button[aria-pressed="true"] {
    background: #102a38; color: #ffffff;
}
.stApp:has(.results-page-marker) .result-card {
    display: flex; height: 100%; flex-direction: column; overflow: hidden;
    border: 1.5px solid #c5dedf; border-radius: 20px; background: #ffffff;
    box-shadow: 0 8px 24px rgba(16, 42, 56, .09);
    transition: transform .2s ease, box-shadow .2s ease, border-color .2s ease;
}
.stApp:has(.results-page-marker) .result-card:hover {
    transform: translateY(-4px); border-color: #0d9488;
    box-shadow: 0 16px 34px rgba(16, 42, 56, .16);
}
.stApp:has(.results-page-marker) .result-card:has(.card-media[data-shop]) {
    border: 1.5px solid #c5dedf; border-radius: 20px; background: #ffffff;
    box-shadow: 0 8px 24px rgba(16, 42, 56, .09);
}
.stApp:has(.results-page-marker) .result-card .card-media .shop-photo {
    width: 100%; height: clamp(170px, 14vw, 220px); object-fit: cover;
    background: #e3eff0;
}
.stApp:has(.results-page-marker) .result-card .shop-logo-badge {
    top: 14px; left: 14px; width: 58px; height: 58px;
    border: 1px solid rgba(16, 42, 56, .10); border-radius: 14px;
    box-shadow: 0 5px 16px rgba(16, 42, 56, .12);
}
.stApp:has(.results-page-marker) .result-card .result-body {
    flex: 1; padding: 18px 19px 20px; background: #ffffff;
}
.stApp:has(.results-page-marker) .result-card .result-name {
    margin-bottom: 7px; color: #102a38; font-size: 16px; font-weight: 800;
}
.stApp:has(.results-page-marker) .result-card .result-description {
    display: -webkit-box; min-height: 56px; overflow: hidden;
    color: #314754; font-size: 12.5px; font-weight: 600; line-height: 1.55;
    -webkit-box-orient: vertical; -webkit-line-clamp: 3;
}
.stApp:has(.results-page-marker) [data-testid="stHorizontalBlock"]:has(.result-card--list) > [data-testid="column"] {
    width: 100% !important; flex: 1 1 100% !important;
}
.stApp:has(.results-page-marker) .result-card--list {
    min-height: 178px; flex-direction: row;
}
.stApp:has(.results-page-marker) .result-card--list .card-image-link {
    width: min(30%, 280px); flex: 0 0 min(30%, 280px);
}
.stApp:has(.results-page-marker) .result-card--list .card-media,
.stApp:has(.results-page-marker) .result-card--list .card-media .shop-photo {
    height: 100%; min-height: 178px;
}
.stApp:has(.results-page-marker) .result-card--list .result-body {
    align-self: center; padding: 22px 26px;
}
.stApp:has(.results-page-marker) .results-empty {
    margin: 14px 0; padding: 18px 20px; border: 1.5px solid #c5dedf;
    border-radius: 16px; background: #ffffff; color: #102a38;
}
.shop-detail-card {
    margin: 0 0 26px; padding: 0 0 26px; border-bottom: 1px solid #c5dedf;
}
.shop-detail-crumbs {
    display: inline-flex; flex-wrap: wrap; align-items: center; gap: 10px;
    margin: 10px 0 12px; padding: 6px 14px; border-radius: 999px;
    background: rgba(255, 255, 255, .92); border: 1px solid #c5dedf;
    box-shadow: 0 4px 12px rgba(16, 42, 56, .06);
    color: #102a38; font-size: 14px; font-weight: 700;
}
.shop-detail-crumbs a { color: #102a38; text-decoration: none; }
.shop-detail-crumbs a:hover { color: #0d9488; text-decoration: underline; }
.shop-detail-crumbs .crumb-current { color: #0d9488; font-weight: 600; }
.shop-detail-grid {
    display: grid; align-items: stretch; gap: 36px 48px;
    grid-template-columns: minmax(0, 1fr) minmax(0, 1.2fr);
}
.shop-detail-left { min-width: 0; }
.shop-detail-photo {
    aspect-ratio: 3 / 2; overflow: hidden; border-radius: 26px;
    border: 1.5px solid #c5dedf; background: #e3eff0;
    box-shadow: 0 10px 28px rgba(16, 42, 56, .10);
}
.shop-detail-photo .card-image-link { display: block; width: 100%; height: 100%; }
.shop-detail-photo .card-media { width: 100%; height: 100%; }
.shop-detail-photo .shop-photo {
    display: block; width: 100%; height: 100%; object-fit: cover;
}
.shop-detail-photo .shop-logo-badge { display: none; }
.shop-detail-facts {
    display: flex; flex-direction: column; align-items: flex-end; gap: 16px;
    margin-top: 24px; padding: 20px 22px; border-radius: 22px;
    background: #ffffff; border: 1.5px solid #c5dedf;
    box-shadow: 0 8px 22px rgba(16, 42, 56, .08);
    color: #102a38; font-size: 16px; line-height: 1.7; text-align: right;
}
.shop-detail-facts p { margin: 0; overflow-wrap: anywhere; }
.shop-detail-facts a { color: #102a38; text-decoration: underline; text-underline-offset: 2px; }
.shop-detail-facts a:hover { color: #0d9488; }
.shop-detail-tags {
    display: flex; flex-wrap: wrap; justify-content: flex-end; gap: 8px;
    margin: 0; padding: 0; list-style: none;
}
.shop-detail-tags li {
    padding: 8px 18px; border-radius: 999px; background: #e8f3f3;
    border: 1px solid #c5dedf; color: #102a38; font-size: 14px; font-weight: 700;
}
.shop-detail-facts .shop-detail-socials {
    display: flex; flex-wrap: wrap; justify-content: flex-end; gap: 28px; margin-top: 8px;
}
.shop-detail-socials a { display: inline-flex; text-decoration: none; }
.shop-detail-socials svg { width: 22px; height: 22px; fill: #36505e; transition: fill .18s ease; }
.shop-detail-socials a:hover svg { fill: #0d9488; }
.shop-detail-facts .shop-detail-hours {
    margin: 0; padding: 0 0 0 1.2em; text-align: left; list-style: disc;
    align-self: flex-end;
}
.shop-detail-hours li { margin: 0; padding-left: 4px; }
.shop-detail-missing { color: #4f6775; }
.shop-detail-panel {
    position: relative; min-width: 0; height: 100%; display: flex; flex-direction: column;
    padding: 40px 44px 88px;
    border-radius: 26px; background: #ffffff;
    border: 1.5px solid #c5dedf;
    box-shadow: 0 12px 32px rgba(16, 42, 56, .10);
}
.shop-detail-panel .search-detail-heading { margin-bottom: 0; }
.shop-detail-panel .search-detail-heading h2 {
    color: #102a38; font-size: clamp(28px, 2.6vw, 36px); font-weight: 800;
}
.shop-detail-description {
    margin-top: 26px; color: #314754; font-size: 17px; line-height: 1.8;
    overflow-wrap: anywhere;
}
.shop-detail-description p { margin: 0; }
.shop-detail-description p + p { margin-top: 1.1em; }
.shop-detail-description:has(.search-detail-read-more[open]) .shop-desc-preview { display: none; }
.shop-detail-description .search-detail-read-more { margin-top: 14px; font-size: 14.5px; }
.shop-detail-description .search-detail-read-more summary {
    display: inline-flex; align-items: center; gap: 6px; padding: 7px 16px;
    border-radius: 999px; background: #e8f3f3; border: 1px solid #b8d8da;
    color: #0f4c5c; font-weight: 700; cursor: pointer; text-decoration: none;
    list-style: none; transition: background .16s ease, color .16s ease, border-color .16s ease;
}
.shop-detail-description .search-detail-read-more summary::-webkit-details-marker { display: none; }
.shop-detail-description .search-detail-read-more summary:hover {
    background: #102a38; border-color: #102a38; color: #ffffff;
}
.shop-detail-description .search-detail-read-more[open] .rm-open { display: none; }
.shop-detail-description .search-detail-read-more:not([open]) .rm-close { display: none; }
.shop-detail-description .shop-desc-full { margin-top: 12px; }
.shop-detail-description .shop-desc-full p { margin: 0; }
.shop-detail-description .shop-desc-full p + p { margin-top: 1.05em; }
html { scroll-behavior: smooth; }
.shop-res-anchor { scroll-margin-top: 100px; }
.results-jump-bar {
    margin: 0 0 14px; padding: 12px 16px; border-radius: 18px;
    background: rgba(255, 255, 255, .92); border: 1.5px solid #bfe0e2;
    box-shadow: 0 8px 22px rgba(16, 42, 56, .08);
}
.results-jump-head {
    display: flex; flex-wrap: wrap; align-items: center; gap: 10px 14px;
    margin-bottom: 8px;
}
.results-jump-badge {
    display: inline-flex; align-items: center; padding: 4px 11px; border-radius: 999px;
    background: #ffdf00; color: #11162b; font-size: 11px; font-weight: 800; letter-spacing: .06em;
}
.results-jump-note { font-size: 14px; color: #102a38; }
.results-jump-all {
    margin-left: auto; padding: 6px 14px; border-radius: 999px;
    background: #102a38; color: #ffdf00 !important; font-size: 12.5px;
    font-weight: 700; text-decoration: none !important;
}
.results-jump-all:hover { background: #0d9488; color: #ffffff !important; }
.results-jump-pills { display: flex; flex-wrap: wrap; gap: 8px; }
.results-jump-pill {
    display: inline-flex; align-items: center; padding: 6px 13px; border-radius: 999px;
    background: #eef6f6; border: 1px solid #c5dedf; color: #102a38 !important;
    font-size: 13px; font-weight: 700; text-decoration: none !important;
    transition: background .16s ease, color .16s ease, transform .16s ease;
}
.results-jump-pill:hover {
    background: #102a38; border-color: #102a38; color: #ffffff !important; transform: translateY(-1px);
}
.results-below-divider {
    display: flex; align-items: center; gap: 10px;
    margin: 12px 0 22px; padding: 12px 18px; border-radius: 14px;
    background: #102a38; color: #ffdf00; font-size: 14px; font-weight: 800;
    letter-spacing: .03em; box-shadow: 0 6px 18px rgba(16, 42, 56, .12);
    scroll-margin-top: 100px;
}
.shop-detail-location {
    display: flex; flex-wrap: wrap; align-items: center; gap: 16px;
    margin-top: 28px; padding: 16px 20px; border-radius: 20px;
    background: #f0f7f7; border: 1px solid #d1e5e6;
}
.shop-detail-pin { width: 40px; height: 40px; flex: none; color: #0d9488; }
.shop-detail-location-text { flex: 1 1 140px; min-width: 0; }
.shop-detail-location-name { margin: 0; color: #102a38; font-size: 17px; font-weight: 800; }
.shop-detail-floor { margin: 3px 0 0; color: #3f5866; font-size: 15px; }
.shop-detail-map-btn {
    padding: 11px 22px; border-radius: 999px; background: #102a38;
    color: #ffffff !important; font-size: 14px; font-weight: 700;
    text-decoration: none; transition: background .18s ease, color .18s ease;
}
.shop-detail-map-btn:hover { background: #0d9488; color: #ffffff !important; }
.shop-detail-sr {
    position: absolute; width: 1px; height: 1px; overflow: hidden;
    clip: rect(0 0 0 0); white-space: nowrap;
}
.shop-detail-actions {
    position: absolute; right: 48px; bottom: 32px;
    display: flex; align-items: center; gap: 16px;
}
/* IKEA Restaurant clean pure-white single-page layout (does NOT affect coffee/food searches) */
.stApp:has(.shop-detail-grid--ikea-page) .search-bg-visual {
    display: none !important;
}
.stApp:has(.shop-detail-grid--ikea-page),
.stApp:has(.shop-detail-grid--ikea-page) [data-testid="stAppViewContainer"],
.stApp:has(.shop-detail-grid--ikea-page) [data-testid="stMain"] {
    background: #ffffff !important;
    background-image: none !important;
}
.shop-detail-card:has(.shop-detail-grid--ikea-page) {
    max-width: 1100px;
    margin: 0 auto 48px;
    border-bottom: 0;
}
.shop-detail-card:has(.shop-detail-grid--restaurant) .shop-detail-photo {
    border: 0;
    border-radius: 22px;
    box-shadow: 0 12px 30px rgba(27, 27, 58, .08);
}
.shop-detail-card:has(.shop-detail-grid--restaurant) .shop-detail-tags {
    justify-content: flex-end;
}
.shop-detail-card:has(.shop-detail-grid--restaurant) .shop-detail-facts {
    background: transparent;
    border: 0;
    box-shadow: none;
    padding: 20px 0 0;
    color: #3a3833;
    text-align: right;
}
.shop-detail-card:has(.shop-detail-grid--restaurant) .shop-detail-tags li {
    background: #efede7;
    border: 0;
    color: #3f3d38;
    font-weight: 600;
}
.shop-detail-card:has(.shop-detail-grid--restaurant) .shop-detail-facts a {
    color: #3a3833;
}
.shop-detail-card:has(.shop-detail-grid--restaurant) .shop-detail-facts a:hover {
    color: #1b1b3a;
}
.shop-detail-card:has(.shop-detail-grid--restaurant) .shop-detail-hours {
    list-style: none;
    padding-left: 0;
    text-align: right;
}
.shop-detail-card:has(.shop-detail-grid--restaurant) .shop-detail-socials {
    justify-content: flex-end;
}
.shop-detail-card:has(.shop-detail-grid--restaurant) .shop-detail-socials svg {
    fill: #57534e;
}
.shop-detail-card:has(.shop-detail-grid--restaurant) .shop-detail-panel {
    background: #f5f3ee;
    border: 0;
    box-shadow: none;
}
.shop-detail-card:has(.shop-detail-grid--restaurant) .shop-detail-panel .search-detail-heading h2 {
    color: #2f2e2b;
    font-size: clamp(24px, 2.2vw, 30px);
}
.shop-detail-card:has(.shop-detail-grid--restaurant) .shop-detail-description {
    color: #3f3d38;
    font-size: 15.5px;
    line-height: 1.65;
}
.shop-detail-subhours { margin-bottom: 22px; }
.shop-detail-subhours:last-child { margin-bottom: 0; }
.shop-detail-subhours-title {
    margin: 0 0 10px !important;
    font-weight: 700;
    color: #2f2e2b;
    text-decoration: underline;
    text-underline-offset: 3px;
}
.shop-detail-subhours-line {
    margin: 0 !important;
    color: #3f3d38;
}
.shop-detail-card:has(.shop-detail-grid--restaurant) .shop-detail-location {
    background: #ffffff;
    border: 0;
    box-shadow: 0 4px 16px rgba(27, 27, 58, .05);
}
.shop-detail-card:has(.shop-detail-grid--restaurant) .shop-detail-pin {
    color: #57534e;
}
.shop-detail-card:has(.shop-detail-grid--restaurant) .shop-detail-location-name {
    color: #2f2e2b;
}
.shop-detail-card:has(.shop-detail-grid--restaurant) .shop-detail-map-btn {
    background: #e5e1d8;
    color: #2f2e2b !important;
}
.shop-detail-card:has(.shop-detail-grid--restaurant) .shop-detail-map-btn:hover {
    background: #ffdf00;
    color: #1b1b3a !important;
}
.shop-detail-card:has(.shop-detail-grid--restaurant) .shop-detail-share {
    background: #ffffff;
    border-color: #dedad0;
    color: #2f2e2b !important;
}
.shop-detail-grid--restaurant .shop-detail-link {
    display: none;
}
.shop-detail-link { color: #102a38 !important; font-size: 15px; font-weight: 700; text-decoration: none; }
.shop-detail-link:hover { color: #0d9488 !important; text-decoration: underline; }
.shop-detail-share {
    display: flex; width: 44px; height: 44px; align-items: center; justify-content: center;
    border-radius: 50%; background: #eef6f6; color: #102a38 !important;
    border: 1px solid #c5dedf;
    box-shadow: 0 2px 8px rgba(16, 42, 56, .08); transition: background .18s ease, color .18s ease;
}
.shop-detail-share:hover { background: #102a38; color: #ffffff !important; }
.shop-detail-share svg { width: 20px; height: 20px; }
.shop-detail-card a:focus-visible,
.shop-detail-card summary:focus-visible { outline: 2px solid #0d9488; outline-offset: 3px; }
@media (max-width: 1000px) {
    .shop-detail-grid { grid-template-columns: minmax(0, 1fr); }
    .shop-detail-facts { align-items: flex-start; text-align: left; }
    .shop-detail-tags { justify-content: flex-start; }
}
@media (max-width: 1050px) {
    .stApp:has(.results-page-marker) [data-testid="stHorizontalBlock"]:has(.result-card):not(:has(.result-card--list)) {
        flex-wrap: wrap !important;
    }
    .stApp:has(.results-page-marker) [data-testid="stHorizontalBlock"]:has(.result-card):not(:has(.result-card--list)) > [data-testid="column"] {
        width: calc(50% - .5rem) !important; flex: 1 1 calc(50% - .5rem) !important;
    }
}
@media (max-width: 780px) {
    .stApp:has(.results-page-marker) .block-container { padding-top: 84px !important; }
}
@media (max-width: 700px) {
    .stApp:has(.results-page-marker) .block-container { padding-top: 84px !important; }
    .results-heading { padding: 12px 14px; }
    .search-detail-row { grid-template-columns: minmax(0, 1fr); border-radius: 18px; }
    .search-detail-media, .search-detail-media .card-media,
    .search-detail-media .shop-photo { min-height: 210px; height: 210px; }
    .search-detail-info { padding: 20px; }
    .search-detail-heading { gap: 12px; }
    .search-detail-logo .shop-logo-badge { width: 52px; height: 52px; flex-basis: 52px; }
    .search-detail-meta { gap: 12px 16px; }
    .shop-detail-photo { border-radius: 22px; }
    .shop-detail-panel { padding: 28px 24px 84px; border-radius: 22px; }
    .shop-detail-actions { right: 24px; bottom: 24px; }
    .st-key-results-toolbar { padding: 12px !important; border-radius: 16px; }
    .st-key-results-toolbar [data-testid="stHorizontalBlock"] { flex-wrap: wrap !important; }
    .st-key-results-toolbar [data-testid="stHorizontalBlock"] > [data-testid="column"] {
        width: 100% !important; flex: 1 1 100% !important;
    }
    .stApp:has(.results-page-marker) [data-testid="stHorizontalBlock"]:has(.result-card):not(:has(.result-card--list)) > [data-testid="column"] {
        width: 100% !important; flex: 1 1 100% !important;
    }
    .stApp:has(.results-page-marker) .result-card--list { min-height: 132px; }
    .stApp:has(.results-page-marker) .result-card--list .card-image-link {
        width: 38%; flex-basis: 38%;
    }
    .stApp:has(.results-page-marker) .result-card--list .card-media,
    .stApp:has(.results-page-marker) .result-card--list .card-media .shop-photo {
        min-height: 132px;
    }
    .stApp:has(.results-page-marker) .result-card--list .result-body { padding: 14px; }
}
</style>
"""

CATEGORY_SHOWCASE_GROUPS = {
    "shops": {
        "title": "Shops",
        "subtitle": "Browse shops, cafes and restaurants at Livat Hammersmith.",
        "shop_cats": set(),
        "main_cats": set(),
        "all_shops": True,
    },
    "fashion": {
        "title": "Fashion",
        "subtitle": "Clothing, fashion & accessories stores at Livat Hammersmith.",
        "shop_cats": {"Fashion", "Womenswear", "Menswear", "Childrenswear"},
        "main_cats": set(),
    },
    "electronics": {
        "title": "Electronics & Media",
        "subtitle": "Mobile networks, electronics & media stores at Livat Hammersmith.",
        "shop_cats": {"Electronic & Media"},
        "main_cats": set(),
    },
    "sports": {
        "title": "Sports",
        "subtitle": "Sports, fitness & athletic stores at Livat Hammersmith.",
        "shop_cats": {"Sport", "Health & Wellness"},
        "main_cats": set(),
        "extra_titles": {"Foot Locker"},
    },
    "footwear": {
        "title": "Footwear",
        "subtitle": "Shoes, trainers & footwear stores at Livat Hammersmith.",
        "shop_cats": {"Footwear"},
        "main_cats": set(),
        "extra_titles": {"JD Sports"},
    },
    "food": {
        "title": "Food & Grocery",
        "subtitle": "Cafes, restaurants & grocery stores at Livat Hammersmith.",
        "shop_cats": {"Grocery"},
        "main_cats": {"Food & Drink"},
    },
    "watches": {
        "title": "Watch Shop & Optical",
        "subtitle": "Watches, jewellery, accessories & optical boutiques at Livat Hammersmith.",
        "shop_cats": {"Accessories & Watches"},
        "main_cats": set(),
    },
    "banks": {
        "title": "Banks & Financial Services",
        "subtitle": "High-street banks & everyday financial branches at Livat Hammersmith.",
        "shop_cats": {"Bank"},
        "main_cats": set(),
    },
    "events": {
        "title": "Events & What's On",
        "subtitle": "Live events, community workshops & centre happenings at Livat Hammersmith.",
        "shop_cats": set(),
        "main_cats": {"Offers & Events", "News"},
        "extra_titles": {"Events", "News"},
    },
    "offers": {
        "title": "Offers & Deals",
        "subtitle": "Exclusive store offers, seasonal discounts & promotions at Livat Hammersmith.",
        "shop_cats": set(),
        "main_cats": {"Offers & Events"},
        "extra_titles": {"Offers"},
    },
    "entertainment": {
        "title": "Entertainment & Lifestyle",
        "subtitle": "Fitness studios, pop-up spaces & community experiences at Livat Hammersmith.",
        "shop_cats": {"Health & Wellness", "Other"},
        "main_cats": set(),
        "extra_titles": {"Sook", "Library of Things", "Frame"},
    },
    "services": {
        "title": "Services & Banking",
        "subtitle": "High-street banks, opticians, mobile networks & everyday services at Livat Hammersmith.",
        "shop_cats": {"Bank", "Pharmacy & Optometry", "Electronic & Media", "Other"},
        "main_cats": {"Services"},
        "extra_titles": {"Library of Things"},
    },
    "news": {
        "title": "News & Happenings",
        "subtitle": "Latest centre news, store launches & community stories at Livat Hammersmith.",
        "shop_cats": set(),
        "main_cats": {"News", "Offers & Events"},
        "extra_titles": {"News", "Atelier100"},
    },
}

cat_param = governance.sanitize_slug_param(st.query_params.get("cat", ""))
if cat_param in CATEGORY_SHOWCASE_GROUPS:
    grp = CATEGORY_SHOWCASE_GROUPS[cat_param]
    st.markdown(
        '<div class="results-page-marker" aria-hidden="true"></div>',
        unsafe_allow_html=True,
    )
    st.markdown(SEARCH_RESULTS_PAGE_CSS, unsafe_allow_html=True)
    _render_search_bg_visual(cat_param)
    _render_back_bar()

    def _matches_group(row):
        title = title_of(row)
        cat = main_category(row)
        if grp.get("all_shops") and cat in {"Shops", "Food & Drink"}:
            return True
        if cat in grp["main_cats"]:
            return True
        if title in grp.get("extra_titles", set()):
            return True
        if cat == "Shops":
            return bool(set(shop_categories(title)) & grp["shop_cats"])
        return False

    matched_mask = directory.apply(_matches_group, axis=1)
    cat_results = directory[matched_mask].sort_values(by="title").reset_index(drop=True)
    st.markdown(
        f'<div class="section-title">{html.escape(grp["title"])}</div>',
        unsafe_allow_html=True,
    )
    st.caption(f'{len(cat_results)} destination(s) · {grp["subtitle"]}')
    if not cat_results.empty:
        render_primary_cards(
            cat_results,
            compact=cat_param == "shops",
            include_food_categories=cat_param == "shops",
        )
    else:
        st.info("No matching stores were found for this category.")
    st.stop()


def _info_page_row(slug):
    """Find a scraped Livat info row matching the URL slug across clean or full CSV."""
    target_suffix = "/" + str(slug or "").strip("/")
    for _, r in directory.iterrows():
        u = get_page_url(r).rstrip("/")
        if u.endswith(target_suffix):
            return r
    raw_csv = Path(DATA_FILE).parent / "livli_search_data.csv"
    if raw_csv.exists():
        try:
            raw_df = pd.read_csv(raw_csv)
            for _, r in raw_df.iterrows():
                u = str(r.get("url", "")).rstrip("/")
                if u.endswith(target_suffix):
                    return r
        except Exception as exc:
            logger.debug("raw CSV info lookup skipped: %s", exc)
    return None


INFO_PAGES = {
    "floor-plan": {
        "title": "Floor Plan & Centre Directory",
        "subtitle": "Browse every shop, café & service grouped by floor at Livat Hammersmith.",
    },
    "opening-hours": {
        "title": "Opening Hours",
        "subtitle": "Centre & seasonal trading times for Livat Hammersmith.",
    },
    "who-we-are": {
        "title": "Who We Are",
        "subtitle": "Discover the Swedish roots and community spirit of Livat Hammersmith.",
    },
    "sustainability": {
        "title": "Sustainability",
        "subtitle": "How Livat Hammersmith and Ingka Centres support a more sustainable everyday life.",
    },
    "get-to-us": {
        "title": "Get To Us",
        "subtitle": "Tube, bus, cycle & walking directions to Livat Hammersmith (W6 9HW).",
    },
    "contact-us": {
        "title": "Contact Us",
        "subtitle": "Reach the Livat Hammersmith Guest Services team.",
    },
    "newsletter": {
        "title": "Newsletter Subscription",
        "subtitle": "Stay up to date with new openings, exclusive offers and events at Livat Hammersmith.",
    },
}

info_param = governance.sanitize_slug_param(st.query_params.get("info", ""))
if info_param in INFO_PAGES:
    meta = INFO_PAGES[info_param]
    st.markdown(
        '<div class="results-page-marker" aria-hidden="true"></div>',
        unsafe_allow_html=True,
    )
    st.markdown(SEARCH_RESULTS_PAGE_CSS, unsafe_allow_html=True)
    _render_back_bar()

    st.markdown(
        '<div class="results-heading">'
        f'<div class="results-breadcrumb"><a href="?">Home</a>'
        f'<span>›</span><span class="crumb-current">{html.escape(meta["title"])}</span></div>'
        f'<h1>{html.escape(meta["title"])}</h1>'
        f'<p>{html.escape(meta["subtitle"])}</p>'
        "</div>",
        unsafe_allow_html=True,
    )

    if info_param == "floor-plan":
        floor_groups = {}
        for _, r in directory.iterrows():
            cat = main_category(r)
            if cat not in {"Shops", "Food & Drink"}:
                continue
            details = _search_result_details(r)
            fl = _normalize_floor(details["location"]) or "Centre Stores"
            floor_groups.setdefault(fl, []).append(r)

        def _floor_sort_key(name):
            m = re.search(r"\d+", name)
            return (0, int(m.group(0)), name) if m else (1, 999, name)

        for fl_name in sorted(floor_groups.keys(), key=_floor_sort_key):
            rows_in_floor = sorted(floor_groups[fl_name], key=lambda r: title_of(r).lower())
            st.markdown(
                f'<div class="section-title" style="margin-top:20px;">{html.escape(fl_name)} ({len(rows_in_floor)})</div>',
                unsafe_allow_html=True,
            )
            floor_df = pd.DataFrame([dict(r) for r in rows_in_floor])
            render_primary_cards(floor_df, compact=True, include_food_categories=True)

    elif info_param == "newsletter":
        st.markdown(
            '<div style="background:#ffffff;border:1.5px solid #d7d2f2;border-radius:20px;'
            'padding:28px 30px;box-shadow:0 10px 28px rgba(45,30,90,.09);margin-bottom:20px;">'
            '<h3 style="margin:0 0 8px;color:#1b1b3a;">Livat Hammersmith Updates</h3>'
            '<p style="margin:0;color:#475569;line-height:1.65;">Sign up to hear first about new store launches, '
            'seasonal centre hours, workshops and exclusive member offers.</p></div>',
            unsafe_allow_html=True,
        )
        with st.form("livat_newsletter_form"):
            nl_name = st.text_input("Full name", placeholder="e.g. Alex Taylor")
            nl_email = st.text_input("Email address", placeholder="e.g. alex@example.com")
            nl_agree = st.checkbox("I agree to receive Livat Hammersmith news and events updates.")
            if st.form_submit_button("Subscribe to Newsletter"):
                _nl_name = governance.sanitize_query_param(nl_name, max_len=100)
                _nl_email = governance.sanitize_query_param(nl_email, max_len=160)
                if re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", _nl_email) and nl_agree:
                    st.success(f"Thank you{', ' + html.escape(_nl_name) if _nl_name else ''}! Subscription recorded for {html.escape(_nl_email)}.")
                else:
                    st.warning("Please enter a valid email address and tick the consent box.")

    else:
        matched_row = _info_page_row(info_param)
        raw_content = ""
        source_url = ""
        if matched_row is not None:
            raw_content = _clean_result_text(matched_row.get("content", ""))
            source_url = _safe_external_url(str(matched_row.get("url", "")))
        for noise in ("Livat Hammersmith Search", "Livat Hammersmith"):
            raw_content = raw_content.replace(noise, "").strip()
        if not raw_content:
            raw_content = meta["subtitle"]
        card_html = (
            '<div style="background:#ffffff;border:1.5px solid #d7d2f2;border-radius:22px;'
            'padding:30px 34px;box-shadow:0 12px 32px rgba(45,30,90,.09);margin-bottom:24px;">'
            f'<div style="color:#1e293b;font-size:15.5px;line-height:1.78;">{html.escape(raw_content)}</div>'
        )
        if source_url:
            card_html += (
                f'<div style="margin-top:22px;"><a class="search-detail-link" href="{html.escape(source_url, quote=True)}" '
                'target="_blank" rel="noopener noreferrer">Open official Livat Hammersmith page ↗</a></div>'
            )
        card_html += "</div>"
        st.markdown(card_html, unsafe_allow_html=True)

        if info_param == "contact-us":
            with st.form("livat_contact_form"):
                c_name = st.text_input("Your name")
                c_email = st.text_input("Your email")
                c_msg = st.text_area("Message")
                if st.form_submit_button("Send enquiry"):
                    _c_name = governance.sanitize_query_param(c_name, max_len=100)
                    _c_email = governance.sanitize_query_param(c_email, max_len=160)
                    _c_msg = governance.sanitize_query_param(c_msg, max_len=1000)
                    if _c_name and re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", _c_email) and _c_msg:
                        st.success("Thank you for reaching out! Our Livat Hammersmith team will reply to " + html.escape(_c_email) + " shortly.")
                    else:
                        st.warning("Please fill in your name, valid email address, and message.")

    st.stop()


shop_param = governance.sanitize_query_param(st.query_params.get("shop", ""), max_len=512)
if shop_param:
    st.markdown(
        '<div class="results-page-marker" aria-hidden="true"></div>',
        unsafe_allow_html=True,
    )
    st.markdown(SEARCH_RESULTS_PAGE_CSS, unsafe_allow_html=True)
    if st.query_params.get("r"):
        log_event(
            "suggestion_click",
            url=shop_param,
            query=governance.sanitize_query_param(st.query_params.get("sq", "")),
            reason=governance.sanitize_query_param(st.query_params.get("r", ""), max_len=64),
            tier=governance.sanitize_query_param(st.query_params.get("t", ""), max_len=64),
        )
    back_query = governance.sanitize_query_param(st.query_params.get("sq", ""))
    _render_back_bar(back_query)
    shop_matches = directory[
        directory.apply(lambda r: get_page_url(r) == shop_param, axis=1)
    ]
    if not shop_matches.empty:
        _r0 = shop_matches.iloc[0]
        if norm(title_of(_r0)) != "ikea restaurant":
            _render_search_bg_visual(f"{title_of(_r0)} {shop_category(_r0)} {main_category(_r0)}")
    else:
        _render_search_bg_visual(shop_param)
    if shop_matches.empty:
        st.info("We could not find that shop.")
    else:
        st.markdown(
            _shop_detail_card_html(shop_matches.iloc[0], on_detail_page=True),
            unsafe_allow_html=True,
        )
    st.stop()


business_query = governance.sanitize_query_param(st.query_params.get("business", ""))
if business_query:
    _remember_query(business_query)
    business_response = search_with_suggestions(directory, business_query)
    business_results = business_response["results"]
    if not business_results.empty:
        business_results = business_results[
            business_results.apply(_is_business_detail_page, axis=1)
        ]
    category_results = _business_category_candidates(directory, business_query)
    if not category_results.empty:
        category_results = category_results[
            category_results.apply(_is_business_detail_page, axis=1)
        ]
        business_results = (
            pd.concat([business_results, category_results], ignore_index=True)
            .drop_duplicates(subset=["url"], keep="first")
            .reset_index(drop=True)
        )

    safe_business_query = html.escape(business_query)
    st.markdown(
        '<div class="results-page-marker" aria-hidden="true"></div>',
        unsafe_allow_html=True,
    )
    st.markdown(SEARCH_RESULTS_PAGE_CSS, unsafe_allow_html=True)
    _render_back_bar()
    st.markdown(
        f"""
        <div class="results-heading">
            <nav class="results-breadcrumb" aria-label="Breadcrumb">
                <a href="?">Home</a><span aria-hidden="true">›</span>
                <span class="crumb-current">Business Search</span>
            </nav>
            <h1>Business Search</h1>
            <p>Detailed business information matching “{safe_business_query}”.</p>
        </div>
        """,
        unsafe_allow_html=True,
    )

    if business_results.empty:
        st.info("No matching results found.")
    else:
        st.caption(f"{len(business_results)} matching business(es)")
        render_business_result_rows(business_results)
    st.stop()


q_param = governance.sanitize_query_param(st.query_params.get("q", ""))
if q_param:
    _remember_query(q_param)
    response = search_with_suggestions(directory, q_param)
    found = response["results"]
    sug = response["suggestions"]

    # Log once per query per visit (Streamlit reruns on every interaction).
    if st.session_state.get("_logged_query") != q_param:
        st.session_state["_logged_query"] = q_param
        if response["resultCount"] == 0:
            log_event("search_no_results", query=q_param)
        if sug["triggered"]:
            log_event(
                "suggestions_triggered",
                query=q_param,
                resultCount=response["resultCount"],
                topScore=response["topScore"],
                tiersUsed=response["tiersUsed"],
                correctedQuery=sug["correctedQuery"],
            )
            for position, item in enumerate(sug["items"], start=1):
                log_event(
                    "suggestion_impression",
                    query=q_param,
                    url=item["url"],
                    reason=item["reason"],
                    tier=item["tier"],
                    position=position,
                )

    exact_restaurant = (
        found[
            found.apply(
                lambda row: main_category(row) == "Food & Drink"
                and norm(title_of(row)) == norm(q_param),
                axis=1,
            )
        ]
        if not found.empty
        else found
    )
    if not exact_restaurant.empty:
        found = exact_restaurant
        sug["triggered"] = False
        response["resultCount"] = len(exact_restaurant)

    safe_q = html.escape(q_param)
    st.markdown('<div class="results-page-marker" aria-hidden="true"></div>', unsafe_allow_html=True)
    st.markdown(SEARCH_RESULTS_PAGE_CSS, unsafe_allow_html=True)
    _is_exact_ikea = not exact_restaurant.empty and norm(title_of(exact_restaurant.iloc[0])) == "ikea restaurant"
    if not _is_exact_ikea:
        _render_search_bg_visual(q_param)
    _render_back_bar()
    _res_count = response["resultCount"]
    _heading_query = _format_query_heading(q_param)
    _res_subtitle = (
        f'Browse {_res_count} destination{"" if _res_count == 1 else "s"} matching “{safe_q}”.'
        if _res_count > 0
        else f"No destinations matched “{safe_q}”."
    )

    selected_category = "All"
    selected_shop_types = set()
    results_view = "grid"

    def _matches_results_filters(category, title):
        if is_general_shops_query and category != "Shops":
            return False
        if selected_category != "All" and category != selected_category:
            return False
        if selected_shop_types and (
            category != "Shops"
            or not selected_shop_types.intersection(shop_categories(title))
        ):
            return False
        return True

    is_general_shops_query = _is_general_shops_query(q_param)
    food_search_mode = _is_food_results_query(q_param, found)
    filtered_found = found
    if not found.empty:
        filtered_found = found[
            found.apply(
                lambda row: _matches_results_filters(
                    main_category(row), title_of(row)
                ),
                axis=1,
            )
        ]
    if food_search_mode and not filtered_found.empty:
        filtered_found = filtered_found[
            filtered_found.apply(
                lambda row: _is_food_listing(
                    main_category(row), title_of(row)
                ),
                axis=1,
            )
        ].copy()
        if not filtered_found.empty:
            def _food_rank(row):
                _t = title_of(row)
                _mc = main_category(row)
                if _mc == "Food & Drink":
                    _sub = food_subcategory(_t, str(row.get("content", "")))
                    return 0 if _sub == "Food" else 1
                if "Grocery" in shop_categories(_t) or norm(_t) in {"lidl", "sainsburys", "sainsbury's"}:
                    return 3
                return 2
            filtered_found["_food_rank"] = filtered_found.apply(_food_rank, axis=1)
            filtered_found = filtered_found.sort_values(by=["_food_rank", "title"], kind="stable").drop(columns=["_food_rank"])
    matched_intent = intent_match(q_param)
    suggestion_reasons = set()
    if sug.get("correctedQuery"):
        suggestion_reasons.add("SPELLING_CORRECTION")
    if matched_intent or sug.get("categoryHint"):
        suggestion_reasons.add("SIMILAR_CATEGORY")
    filtered_suggestions = [
        item
        for item in sug["items"]
        if item.get("reason") in suggestion_reasons
        and (not is_general_shops_query or item["category"] == "Shops")
        and (not food_search_mode or _is_food_listing(item["category"], item["title"]))
        and _matches_results_filters(item["category"], item["title"])
    ]
    if not filtered_suggestions:
        filtered_suggestions = [
            item
            for item in sug["items"]
            if item.get("reason") == "PARTIAL_MATCH"
            and (not is_general_shops_query or item["category"] == "Shops")
            and (not food_search_mode or _is_food_listing(item["category"], item["title"]))
            and _matches_results_filters(item["category"], item["title"])
        ]
    if not filtered_suggestions and sug.get("items"):
        filtered_suggestions = [
            item
            for item in sug["items"]
            if (not is_general_shops_query or item["category"] == "Shops")
            and _matches_results_filters(item["category"], item["title"])
        ]

    weak_with_hint = bool(sug.get("categoryHint")) and (
        response["topScore"] < SUGGESTIONS_CONFIG["min_top_score"]
    )
    filters_active = selected_category != "All" or bool(selected_shop_types)
    has_primary_results = (
        not filtered_found.empty
        and not weak_with_hint
        and response["topScore"] >= SUGGESTIONS_CONFIG["min_top_score"]
    )

    fallback_rows = pd.DataFrame()

    if sug["triggered"] and sug["correctedQuery"]:
        corrected = sug["correctedQuery"]
        st.markdown(
            f"Did you mean **[{corrected}](?q={quote(corrected, safe='')})**?"
        )

    primary_titles = (
        [title_of(row) for _, row in filtered_found.head(32).iterrows()]
        if has_primary_results
        else ([title_of(row) for _, row in fallback_rows.iterrows()] if not fallback_rows.empty else [])
    )
    suggestion_titles = (
        [item["title"] for item in filtered_suggestions]
        if ((sug["triggered"] or not has_primary_results) and filtered_suggestions)
        else []
    )
    if not _is_exact_ikea:
        st.markdown(
            _results_header_box_html(
                _heading_query,
                _res_subtitle,
                result_count=_res_count,
                primary_titles=primary_titles,
                suggestion_titles=suggestion_titles,
            ),
            unsafe_allow_html=True,
        )

    # Every result - shops, food & drink, anything else - is shown as a full
    # detail card (photo, tags, phone, website, hours, floor, map).
    if has_primary_results:
        render_shop_detail_cards(filtered_found)
    elif not fallback_rows.empty:
        render_shop_detail_cards(fallback_rows)

    if (sug["triggered"] or not has_primary_results) and filtered_suggestions:
        if has_primary_results:
            st.markdown(
                '<div id="suggested-matches" class="shop-res-anchor"></div>'
                '<div class="section-title">Suggested matches below &#8595;</div>',
                unsafe_allow_html=True,
            )
        render_suggestion_detail_cards(
            filtered_suggestions,
            q_param,
            directory,
        )

    if not has_primary_results and not filtered_suggestions and fallback_rows.empty:
        st.markdown(
            '<div class="results-empty">No results found</div>',
            unsafe_allow_html=True,
        )

    st.stop()


# ------------------------------------------------------------
# RESULTS
# ------------------------------------------------------------
ai_query = governance.sanitize_query_param(st.query_params.get("ai", ""))
if ai_query:
    results, ai_note, ai_pending = ai_search(directory, ai_query)
    heading = f'Search results for "{html.escape(ai_query)}"'

    st.markdown(
        '<div class="results-page-marker" aria-hidden="true"></div>',
        unsafe_allow_html=True,
    )
    st.markdown(SEARCH_RESULTS_PAGE_CSS, unsafe_allow_html=True)
    _render_search_bg_visual(ai_query)
    _render_back_bar()
    if ai_pending:
        wait_for_ai_model()

    _ai_title = _format_query_heading(ai_query)
    if results.empty:
        st.markdown(
            _results_header_box_html(
                _ai_title,
                f'No destinations matched “{html.escape(ai_query)}”.',
                result_count=0,
            ),
            unsafe_allow_html=True,
        )
        st.info("No matching results found.")
    else:
        _ai_titles = [title_of(row) for _, row in results.head(32).iterrows()]
        st.markdown(
            _results_header_box_html(
                _ai_title,
                html.escape(ai_note or f'Browse {len(results)} destination{"" if len(results) == 1 else "s"} matching “{ai_query}”.'),
                result_count=len(results),
                primary_titles=_ai_titles,
            ),
            unsafe_allow_html=True,
        )
        render_shop_detail_cards(results)

    st.stop()


# ------------------------------------------------------------
# EDITORIAL 5-SLIDE HOMEPAGE STAGE & DISCOVERY LAYOUT
# ------------------------------------------------------------
FULLSCREEN_SLIDER_WIDGET = """
<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<style>
* { box-sizing: border-box; }
html, body {
    margin: 0; padding: 0; width: 100%; height: 100%; overflow: hidden;
    font-family: 'Plus Jakarta Sans', 'Segoe UI', Arial, sans-serif;
    display: flex; align-items: center; justify-content: center;
    background: transparent;
}
#ed-stage {
    position: relative;
    width: 97.5%;
    max-width: none;
    height: calc(100% - 10px);
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: minmax(0, 1fr) auto;
    border-radius: 26px;
    overflow: hidden;
    background: #11162b;
    border: 1px solid rgba(15, 23, 42, .16);
    box-shadow: 0 26px 64px rgba(15, 23, 42, .18), 0 4px 16px rgba(15, 23, 42, .08);
}
.ed-slides {
    position: relative;
    width: 100%;
    height: 100%;
    min-width: 0;
    min-height: 0;
    overflow: hidden;
}
.ed-slide {
    position: absolute; inset: 0;
    display: grid;
    width: 100%;
    grid-template-columns: minmax(270px, .58fr) minmax(0, 1.62fr);
    opacity: 0;
    visibility: hidden;
    z-index: 0;
    pointer-events: none;
    overflow: hidden;
    transition: opacity .52s ease, visibility .52s ease;
    background: radial-gradient(circle at 12% 14%, rgba(255, 223, 0, .10), transparent 46%),
                var(--slide-accent, #12182d);
}
.ed-slide.active {
    opacity: 1;
    visibility: visible;
    z-index: 1;
    pointer-events: auto;
}

.ed-left {
    display: flex;
    flex-direction: column;
    justify-content: center;
    padding: clamp(22px, 3vw, 42px) clamp(22px, 3vw, 40px);
    color: #f8fafc;
    min-width: 0;
}
.ed-left-top {
    display: flex;
    align-items: center;
    gap: 10px;
    margin-bottom: 16px;
}
.ed-count {
    font-size: 12px;
    font-weight: 800;
    letter-spacing: .12em;
    color: rgba(248, 250, 252, .62);
    font-variant-numeric: tabular-nums;
}
.ed-badge {
    display: inline-flex;
    align-items: center;
    padding: 5px 13px;
    border-radius: 999px;
    background: var(--badge-bg, #ffdf00);
    color: var(--badge-fg, #12182d);
    font-size: 11px;
    font-weight: 800;
    letter-spacing: .09em;
    text-transform: uppercase;
}
.ed-title {
    margin: 0 0 12px;
    font-size: clamp(26px, 2.85vw, 42px);
    font-weight: 800;
    line-height: 1.07;
    letter-spacing: -.03em;
    color: #ffffff;
}
.ed-sub {
    margin: 0 0 18px;
    font-size: clamp(13.5px, 1.05vw, 15.5px);
    line-height: 1.6;
    color: rgba(226, 232, 240, .86);
    max-width: 44ch;
}
.ed-chips {
    display: flex;
    flex-wrap: wrap;
    gap: 7px;
    margin-bottom: 22px;
}
.ed-chip {
    padding: 6px 12px;
    border-radius: 999px;
    border: 1px solid rgba(255, 255, 255, .20);
    background: rgba(255, 255, 255, .08);
    color: #f1f5f9;
    font: inherit;
    font-size: 12px;
    font-weight: 600;
    cursor: pointer;
    transition: background .16s ease, border-color .16s ease, color .16s ease, transform .16s ease;
}
.ed-chip:hover {
    background: #ffffff;
    border-color: #ffffff;
    color: #0f172a;
    transform: translateY(-1px);
}
.ed-actions {
    display: flex;
    align-items: center;
    gap: 12px;
}
.ed-cta {
    display: inline-flex;
    align-items: center;
    gap: 9px;
    padding: 12px 22px;
    border-radius: 999px;
    border: 0;
    background: #ffdf00;
    color: #0f172a;
    font: inherit;
    font-size: 13.5px;
    font-weight: 800;
    cursor: pointer;
    box-shadow: 0 10px 24px rgba(0, 0, 0, .28);
    transition: transform .18s ease, background .18s ease, box-shadow .18s ease;
}
.ed-cta:hover {
    background: #ffffff;
    transform: translateY(-2px);
    box-shadow: 0 14px 28px rgba(0, 0, 0, .34);
}

.ed-right {
    padding: 16px 16px 14px 4px;
    min-width: 0;
    min-height: 0;
    display: flex;
}
.ed-mosaic {
    width: 100%;
    height: 100%;
    display: grid;
    grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
    grid-template-rows: minmax(0, 1fr) minmax(0, 1fr);
    gap: 10px;
}
.ed-mosaic.single-hero,
.ed-mosaic.spotlight-single,
.ed-mosaic.showcase-single {
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: minmax(0, 1fr);
    gap: 0;
}
.ed-mosaic.spotlight-single {
    padding: 6px;
    background: radial-gradient(circle at 50% 45%, rgba(56, 189, 248, .18), rgba(15, 23, 42, .85));
    border-radius: 22px;
}
.ed-mosaic.showcase-single .ed-tile {
    border: 2px solid rgba(255, 223, 0, .34);
    box-shadow: 0 18px 44px rgba(0, 0, 0, .35);
}
.ed-mosaic.featured-3 {
    grid-template-columns: minmax(0, 1.18fr) minmax(0, .82fr);
    grid-template-rows: minmax(0, 1fr) minmax(0, 1fr);
    gap: 10px;
}
.ed-mosaic.split-2 {
    grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
    grid-template-rows: minmax(0, 1fr);
    gap: 12px;
}
.ed-mosaic.featured-3 .tile-1 {
    grid-row: 1 / span 2;
}
.ed-tile {
    position: relative;
    width: 100%;
    height: 100%;
    border-radius: 18px;
    overflow: hidden;
    background: rgba(255, 255, 255, .06);
    border: 1px solid rgba(255, 255, 255, .12);
    cursor: pointer;
}
.ed-tile img {
    display: block;
    width: 100%;
    height: 100%;
    object-fit: cover;
    transition: transform 4.5s ease;
}
.ed-slide.active .ed-tile img { transform: scale(1.04); }
.ed-tile:hover img { transform: scale(1.08); }
.ed-tile::after {
    content: "";
    position: absolute;
    inset: 0;
    pointer-events: none;
    background: linear-gradient(180deg, transparent 58%, rgba(12, 16, 32, .62) 100%);
}
.ed-tile-tag {
    position: absolute;
    left: 11px;
    bottom: 10px;
    z-index: 2;
    padding: 4px 10px;
    border-radius: 999px;
    background: rgba(15, 23, 42, .74);
    backdrop-filter: blur(6px);
    border: 1px solid rgba(255, 255, 255, .20);
    color: #ffffff;
    font-size: 11px;
    font-weight: 700;
    letter-spacing: .04em;
}

.ed-rail {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 14px;
    min-width: 0;
    max-width: 100%;
    padding: 12px 18px;
    background: rgba(9, 13, 27, .94);
    border-top: 1px solid rgba(255, 255, 255, .10);
}
.ed-tabs {
    display: flex;
    align-items: center;
    gap: 8px;
    overflow-x: auto;
    scrollbar-width: none;
    flex: 1;
    min-width: 0;
}
.ed-tabs::-webkit-scrollbar { display: none; }
.ed-tab {
    position: relative;
    flex: 0 0 auto;
    overflow: hidden;
    display: inline-flex;
    align-items: center;
    gap: 8px;
    padding: 9px 15px 11px;
    border-radius: 12px;
    border: 1px solid rgba(255, 255, 255, .14);
    background: rgba(255, 255, 255, .06);
    color: rgba(241, 245, 249, .86);
    font: inherit;
    font-size: 13px;
    font-weight: 700;
    cursor: pointer;
    transition: background .18s ease, color .18s ease, border-color .18s ease;
}
.ed-tab:hover {
    background: rgba(255, 255, 255, .14);
    color: #ffffff;
}
.ed-tab.active {
    background: #ffffff;
    color: #0f172a;
    border-color: #ffdf00;
}
.ed-tab-num {
    font-size: 11px;
    font-weight: 800;
    opacity: .62;
    font-variant-numeric: tabular-nums;
}
.ed-tab.active .ed-tab-num { opacity: 1; color: #0f172a; }
.ed-tab-bar {
    position: absolute;
    left: 0; right: 0; bottom: 0;
    height: 3px;
    background: transparent;
}
.ed-tab.active .ed-tab-bar i {
    display: block;
    width: 100%;
    height: 100%;
    background: #ffdf00;
    transform-origin: left center;
    animation: ed-prog __SECONDS__s linear forwards;
}
@keyframes ed-prog { from { transform: scaleX(0); } to { transform: scaleX(1); } }

.ed-arrows {
    position: absolute;
    bottom: 18px;
    right: 22px;
    z-index: 8;
    display: inline-flex;
    align-items: center;
    gap: 10px;
}
.ed-arrow {
    width: 40px;
    height: 40px;
    border-radius: 50%;
    border: 1px solid rgba(255, 255, 255, .36);
    background: rgba(15, 23, 42, .72);
    backdrop-filter: blur(8px);
    color: #ffffff;
    font-size: 18px;
    font-weight: 700;
    cursor: pointer;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    box-shadow: 0 6px 18px rgba(0, 0, 0, .28);
    transition: background .16s ease, color .16s ease, border-color .16s ease, transform .16s ease;
}
.ed-arrow:hover {
    background: #ffdf00;
    border-color: #ffdf00;
    color: #0f172a;
    transform: scale(1.06);
}

.ed-rail { display: none !important; }
@media (max-width: 900px) {
    #ed-stage { width: 96%; height: calc(100% - 14px); border-radius: 22px; }
    .ed-slide { grid-template-columns: minmax(0, 1fr); grid-template-rows: auto minmax(0, 1fr); }
    .ed-left { width: 100%; max-width: 100%; padding: 14px 16px 10px; }
    .ed-left-top { margin-bottom: 6px; }
    .ed-title { font-size: 21px; margin-bottom: 5px; }
    .ed-sub { font-size: 12.5px; line-height: 1.45; margin-bottom: 10px; max-width: 100%; }
    .ed-chips { margin-bottom: 10px; gap: 5px; }
    .ed-chip { padding: 4px 10px; font-size: 11px; }
    .ed-cta { padding: 9px 16px; font-size: 12.5px; }
    .ed-right { width: 100%; padding: 4px 14px 12px; }
    .ed-mosaic { gap: 8px; }
    .ed-tile { border-radius: 13px; }
    .ed-rail { padding: 9px 12px; gap: 8px; }
    .ed-tab { padding: 7px 11px 9px; font-size: 12px; }
    .ed-arrows { bottom: 14px; right: 16px; }
}
@media (prefers-reduced-motion: reduce) {
    .ed-slide, .ed-tile img { transition: none; transform: none; }
    .ed-tab.active .ed-tab-bar i { animation: none; }
}
</style>
</head>
<body>
__SLIDESHOW__
<script>
(function() {
    const frame = window.frameElement;
    function layoutFrame() {
        if (!frame) return;
        let pw = window.innerWidth, ph = window.innerHeight;
        try { pw = window.parent.innerWidth; ph = window.parent.innerHeight; } catch (e) {}
        const topH = pw < 780 ? 76 : 84;
        const slideH = pw < 900 ? Math.max(580, Math.round(ph * 0.84)) : Math.max(580, Math.round((ph - topH) * 0.90));
        Object.assign(frame.style, {
            position: 'relative',
            display: 'block',
            width: '100%',
            height: slideH + 'px',
            border: '0',
            background: 'transparent'
        });
        try {
            const cBox = frame.parentElement
                ? frame.parentElement.closest('[data-testid="stCustomComponentV1"], [data-testid="stIFrame"]')
                : null;
            const eBox = frame.closest('[data-testid="stElementContainer"]');
            if (cBox && cBox !== frame) {
                cBox.style.height = slideH + 'px';
                cBox.style.minHeight = slideH + 'px';
                cBox.style.overflow = 'hidden';
            }
            if (eBox) {
                eBox.style.height = slideH + 'px';
                eBox.style.minHeight = slideH + 'px';
                eBox.style.marginBottom = '0px';
            }
        } catch (e) {}
    }
    layoutFrame();
    window.addEventListener('resize', layoutFrame);
    try { window.parent.addEventListener('resize', layoutFrame); } catch (e) {}

    const slides = Array.from(document.querySelectorAll('.ed-slide'));
    const tabs = Array.from(document.querySelectorAll('.ed-tab'));
    const total = slides.length;
    const INTERVAL = __INTERVAL_MS__;
    let current = 0;
    let paused = false;
    let timer = null;

    function navigateFromSlider(targetUrl) {
        try {
            if (window.parent && window.parent !== window) {
                window.parent.postMessage({ type: 'livat-nav', url: targetUrl }, '*');
                return;
            }
        } catch (e) {}
        try {
            window.top.location.assign(targetUrl);
            return;
        } catch (e) {}
        window.location.assign(targetUrl);
    }

    function openCategory(catId) {
        if (!catId) return;
        let base = location.href;
        try { base = window.parent.location.href; } catch (e) {}
        const target = base.split('#')[0].split('?')[0] + '?cat=' + encodeURIComponent(catId);
        navigateFromSlider(target);
    }

    function openQuery(queryText) {
        if (!queryText) return;
        let base = location.href;
        try { base = window.parent.location.href; } catch (e) {}
        const target = base.split('#')[0].split('?')[0] + '?q=' + encodeURIComponent(queryText);
        navigateFromSlider(target);
    }

    function show(idx) {
        current = ((idx % total) + total) % total;
        slides.forEach((s, i) => s.classList.toggle('active', i === current));
        tabs.forEach((t, i) => {
            t.classList.remove('active');
            if (i === current) {
                void t.offsetWidth;
                t.classList.add('active');
            }
        });
    }

    function restartTimer() {
        if (timer) clearInterval(timer);
        timer = setInterval(() => {
            if (!paused) show(current + 1);
        }, INTERVAL);
    }

    document.querySelectorAll('.ed-tile').forEach(tile => {
        tile.addEventListener('click', (e) => {
            e.stopPropagation();
            const slideEl = tile.closest('.ed-slide');
            if (slideEl) openCategory(slideEl.getAttribute('data-cat'));
        });
    });

    document.querySelectorAll('.ed-cta').forEach(btn => {
        btn.addEventListener('click', (e) => {
            e.stopPropagation();
            openCategory(btn.getAttribute('data-cat'));
        });
    });

    document.querySelectorAll('.ed-chip').forEach(chip => {
        chip.addEventListener('click', (e) => {
            e.stopPropagation();
            openQuery(chip.getAttribute('data-query'));
        });
    });

    tabs.forEach(tab => {
        tab.addEventListener('click', () => {
            show(Number(tab.getAttribute('data-idx')));
            restartTimer();
        });
    });

    const prevBtn = document.getElementById('ed-prev');
    const nextBtn = document.getElementById('ed-next');
    if (prevBtn) prevBtn.addEventListener('click', () => { show(current - 1); restartTimer(); });
    if (nextBtn) nextBtn.addEventListener('click', () => { show(current + 1); restartTimer(); });

    const stage = document.getElementById('ed-stage');
    if (stage) {
        stage.addEventListener('mouseenter', () => { paused = true; });
        stage.addEventListener('mouseleave', () => { paused = false; });
    }

    restartTimer();
})();
</script>
</body>
</html>
"""

st.markdown(
    """<style>
    html, body, .stApp, [data-testid="stAppViewContainer"] {
        overflow-x: hidden !important;
    }
    [data-testid="stMain"] {
        overflow-y: scroll !important;
        overflow-x: hidden !important;
        scrollbar-width: auto !important;
        scrollbar-color: auto !important;
    }
    [data-testid="stMainBlockContainer"], .block-container {
        max-width: 100% !important;
        padding: 88px 0 0 0 !important;
    }
    [data-testid="stVerticalBlock"] {
        gap: 0 !important;
    }
    @media (max-width: 780px) {
        [data-testid="stMainBlockContainer"], .block-container {
            padding-top: 80px !important;
        }
    }

    /* ---------- Editorial Bento Showcase ---------- */
    .home-sec-wrap {
        position: relative;
        z-index: 2;
        width: 100%;
        max-width: none;
        margin: 0 auto;
        padding: 14px clamp(16px, 2vw, 36px) 56px;
        font-family: 'Plus Jakarta Sans', 'DM Sans', 'Segoe UI', sans-serif;
    }
    .quick-dock {
        display: flex;
        align-items: center;
        justify-content: center;
        flex-wrap: wrap;
        gap: 10px;
        margin: 0 auto 32px;
        padding: 12px 16px;
        border-radius: 20px;
        background: rgba(255, 255, 255, .86);
        border: 1px solid #e2ddd3;
        box-shadow: 0 8px 24px rgba(15, 23, 42, .05);
    }
    .quick-pill {
        display: inline-flex;
        align-items: center;
        gap: 7px;
        padding: 9px 16px;
        border-radius: 999px;
        background: #f4f1ea;
        border: 1px solid #e2ddd3;
        color: #11162b !important;
        text-decoration: none !important;
        font-size: 13px;
        font-weight: 700;
        transition: background .16s ease, color .16s ease, border-color .16s ease, transform .16s ease;
    }
    .quick-pill:hover {
        background: #11162b;
        border-color: #11162b;
        color: #ffdf00 !important;
        transform: translateY(-1px);
    }

    .home-sec-head {
        display: flex;
        align-items: flex-end;
        justify-content: space-between;
        gap: 16px;
        margin: 0 0 22px;
        padding-bottom: 14px;
        border-bottom: 1px solid #dfd9ce;
    }
    .home-sec-eyebrow {
        margin: 0 0 4px;
        font-size: 11px;
        font-weight: 800;
        letter-spacing: .14em;
        text-transform: uppercase;
        color: #5b6275;
    }
    .home-sec-title {
        margin: 0;
        font-size: clamp(22px, 2.2vw, 30px);
        font-weight: 800;
        letter-spacing: -.03em;
        color: #11162b;
    }
    .home-sec-all {
        display: inline-flex;
        align-items: center;
        gap: 6px;
        padding: 9px 16px;
        border-radius: 999px;
        background: #11162b;
        color: #ffdf00 !important;
        text-decoration: none !important;
        font-size: 12.5px;
        font-weight: 700;
        flex: 0 0 auto;
        transition: transform .16s ease, background .16s ease;
    }
    .home-sec-all:hover {
        background: #1f2847;
        transform: translateY(-1px);
    }

    .bento-grid {
        display: grid;
        grid-template-columns: repeat(4, minmax(0, 1fr));
        gap: 20px;
    }
    .bento-card {
        display: flex;
        flex-direction: column;
        min-width: 0;
        border-radius: 22px;
        overflow: hidden;
        background: #ffffff;
        border: 1px solid #e2ddd3;
        color: #11162b !important;
        text-decoration: none !important;
        box-shadow: 0 10px 26px rgba(15, 23, 42, .06);
        transition: transform .2s ease, box-shadow .2s ease, border-color .2s ease;
    }
    .bento-card:hover {
        transform: translateY(-4px);
        border-color: #11162b;
        box-shadow: 0 18px 38px rgba(15, 23, 42, .13);
    }
    .bento-card--feature {
        grid-column: span 2;
        display: grid;
        grid-template-columns: 1.15fr 1fr;
        min-height: 290px;
    }
    .bento-media {
        position: relative;
        width: 100%;
        aspect-ratio: 16 / 10;
        overflow: hidden;
        background: #ece8df;
    }
    .bento-card--feature .bento-media {
        aspect-ratio: auto;
        height: 100%;
    }
    .bento-media img {
        display: block;
        width: 100%;
        height: 100%;
        object-fit: cover;
        transition: transform .4s ease;
    }
    .bento-card:hover .bento-media img {
        transform: scale(1.05);
    }
    .bento-body {
        display: flex;
        flex-direction: column;
        justify-content: space-between;
        gap: 10px;
        padding: 18px 20px 20px;
        flex: 1;
    }
    .bento-card--feature .bento-body {
        padding: 26px 26px 24px;
        background: linear-gradient(155deg, #ffffff 0%, #f9f7f2 100%);
    }
    .bento-label {
        display: inline-block;
        width: max-content;
        padding: 4px 10px;
        border-radius: 999px;
        background: #f1eee7;
        color: #3f4659;
        font-size: 10.5px;
        font-weight: 800;
        letter-spacing: .09em;
        text-transform: uppercase;
    }
    .bento-card--feature .bento-label {
        background: #ffdf00;
        color: #11162b;
    }
    .bento-headline {
        display: block;
        margin: 4px 0 0;
        font-size: clamp(17px, 1.3vw, 21px);
        font-weight: 800;
        letter-spacing: -.025em;
        line-height: 1.2;
        color: #11162b;
    }
    .bento-card--feature .bento-headline {
        font-size: clamp(22px, 1.9vw, 28px);
    }
    .bento-cta {
        display: inline-flex;
        align-items: center;
        gap: 6px;
        margin-top: auto;
        font-size: 13px;
        font-weight: 700;
        color: #0f172a;
    }
    .bento-cta-arrow {
        display: inline-flex;
        align-items: center;
        justify-content: center;
        width: 24px;
        height: 24px;
        border-radius: 50%;
        background: #f1eee7;
        transition: background .16s ease, color .16s ease, transform .16s ease;
    }
    .bento-card:hover .bento-cta-arrow {
        background: #11162b;
        color: #ffdf00;
        transform: translateX(3px);
    }

    @media (max-width: 1120px) {
        .bento-grid { grid-template-columns: repeat(3, minmax(0, 1fr)); }
    }
    @media (max-width: 820px) {
        .bento-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; }
        .bento-card--feature { grid-column: span 2; grid-template-columns: 1fr; min-height: 0; }
        .bento-card--feature .bento-media { aspect-ratio: 16 / 9; height: auto; }
        .home-sec-head { flex-direction: column; align-items: flex-start; }
    }
    @media (max-width: 520px) {
        .bento-grid { grid-template-columns: 1fr; }
        .bento-card--feature { grid-column: span 1; }
    }

    /* ---------- Architectural Livat Hammersmith Footer ---------- */
    .livat-footer {
        position: relative;
        width: 100%;
        background: #0f172a;
        color: #e2e8f0;
        margin-top: 12px;
        padding: 52px clamp(20px, 5vw, 72px) 32px;
        border-top: 3px solid #ffdf00;
    }
    .livat-footer-inner {
        max-width: 1480px;
        margin: 0 auto;
    }
    .livat-footer-grid {
        display: grid;
        grid-template-columns: 1.5fr 1fr 1fr;
        gap: 40px;
        padding-bottom: 38px;
        border-bottom: 1px solid rgba(255, 255, 255, .14);
    }
    .livat-brand-row {
        display: flex;
        align-items: center;
        gap: 14px;
        margin-bottom: 16px;
    }
    .livat-logo-card {
        display: inline-flex;
        align-items: center;
        gap: 8px;
        background: #ffffff;
        padding: 10px 16px;
        border-radius: 8px;
        box-shadow: 0 4px 12px rgba(0, 0, 0, .18);
    }
    .livat-logo-card img {
        height: 28px;
        width: auto;
        display: block;
    }
    .livat-brand-city {
        font-size: 13px;
        font-weight: 800;
        letter-spacing: .16em;
        color: #ffffff;
        text-transform: uppercase;
    }
    .livat-footer-tagline {
        max-width: 340px;
        margin: 0;
        font-size: 14px;
        line-height: 1.65;
        color: rgba(226, 232, 240, .82);
    }
    .livat-footer-col h4 {
        margin: 0 0 16px;
        font-size: 12px;
        font-weight: 800;
        letter-spacing: .14em;
        color: #ffdf00;
        text-transform: uppercase;
    }
    .livat-footer-col a {
        display: block;
        width: max-content;
        margin-bottom: 12px;
        color: #f1f5f9 !important;
        text-decoration: none !important;
        font-size: 14.5px;
        font-weight: 500;
        transition: color .16s ease;
    }
    .livat-footer-col a:hover {
        color: #ffdf00 !important;
    }
    .livat-footer-bottom {
        padding-top: 22px;
        font-size: 13px;
        color: rgba(226, 232, 240, .66);
    }
    @media (max-width: 820px) {
        .livat-footer-grid { grid-template-columns: 1fr; gap: 26px; }
    }
    </style>""",
    unsafe_allow_html=True,
)

components.html(
    FULLSCREEN_SLIDER_WIDGET
    .replace("__SLIDESHOW__", _get_hero_slideshow_html())
    .replace("__SECONDS__", str(HERO_SLIDE_SECONDS))
    .replace("__INTERVAL_MS__", str(HERO_SLIDE_SECONDS * 1000)),
    height=740,
)


def _promo_brief_sale_label(row, title, main_cat):
    key = norm(title)
    if key == "ikea restaurant":
        return "IKEA Restaurant · Dining"
    if key == "wasabi":
        return "Sushi & Bento"
    if key == "costa coffee":
        return "Coffee & Pastries"
    if key == "chamber 9":
        return "Specialty Coffee"
    if main_cat == "Food & Drink":
        sub = food_subcategory(title, str(row.get("content", "")))
        return {
            "Coffee": "Coffee & Café",
            "Tea": "Tea & Drinks",
            "Juice": "Juice & Smoothies",
        }.get(sub, "Restaurant & Dining")
    cats = shop_categories(title)
    c0 = cats[0] if cats else "Other"
    if "Footwear" in cats and "Sports" in cats:
        return "Sportswear & Shoes"
    return {
        "Fashion": "Fashion & Apparel",
        "Footwear": "Shoes & Footwear",
        "Sports": "Sportswear & Gear",
        "Mobile & Technology": "Tech & Mobile",
        "Home & Living": "Home & Furniture",
        "Grocery": "Food & Grocery",
        "Health & Beauty": "Beauty & Pharmacy",
        "Accessories & Watches": "Watches & Optical",
        "Bank": "Banking Services",
    }.get(c0, "Shops & Lifestyle")


def _build_promo_logo_slider_widget(frame):
    memo = cache_manager.process_state().setdefault("_runtime_memo", {})
    sig = (len(frame), tuple(frame["title"].head(12).tolist())) if not frame.empty else (0, ())
    cached = memo.get("promo_slider")
    if cached and cached[0] == sig:
        return cached[1]
    items_html = []
    seen = set()
    for _, row in frame.iterrows():
        cat = main_category(row)
        if cat not in {"Shops", "Food & Drink"} or not is_active(row):
            continue
        title = title_of(row)
        key = norm(title)
        if not title or key in seen:
            continue
        seen.add(key)
        href = "?q=" + quote(title, safe="")
        logo_inner = ""
        if key in SHOP_LOGOS:
            remote, local = SHOP_LOGOS[key]
            local_uri = _asset_data_uri(local) if local else ""
            src = local_uri or remote
            if src:
                logo_inner = f'<img src="{html.escape(src, quote=True)}" alt="{html.escape(title, quote=True)}" loading="eager">'
        if not logo_inner:
            label, colour = SHOP_WORDMARKS.get(key, (title, "#1b1b3a"))
            logo_inner = f'<span class="pl-wordmark" style="color:{html.escape(colour, quote=True)}">{html.escape(label)}</span>'
        brief = _promo_brief_sale_label(row, title, cat)
        tag_html = f'<span class="pl-tag">{html.escape(brief)}</span>'
        items_html.append(
            f'<a class="pl-item" href="{html.escape(href, quote=True)}" data-href="{html.escape(href, quote=True)}" title="{html.escape(title, quote=True)}">{logo_inner}{tag_html}</a>'
        )
    track_html = "".join(items_html)
    marquee_html = track_html
    result_html = f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><style>
* {{ box-sizing: border-box; }}
html, body {{
    margin: 0; padding: 34px 28px 24px; width: 100%; height: 100%; overflow: hidden;
    background: transparent;
    font-family: 'Plus Jakarta Sans', 'Segoe UI', Arial, sans-serif;
    display: flex; align-items: center; justify-content: center;
}}
.pl-bar {{
    position: relative;
    width: 100%;
    height: 164px;
    background: linear-gradient(135deg, #d946ef 0%, #9333ea 50%, #6d28d9 100%);
    border: 1px solid rgba(255, 255, 255, .28);
    border-radius: 28px;
    box-shadow: 0 14px 34px rgba(109, 40, 217, .24);
    display: flex;
    align-items: center;
    padding: 0 24px;
}}
.pl-viewport {{
    width: 100%;
    height: 100%;
    overflow: hidden;
    display: flex;
    align-items: center;
}}
.pl-track {{
    display: flex;
    align-items: center;
    width: max-content;
    height: 142px;
    padding: 12px 0;
    will-change: transform;
}}
.pl-item {{
    position: relative;
    flex: 0 0 auto;
    width: 240px;
    height: 122px;
    padding: 4px 16px;
    display: inline-flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 8px;
    text-decoration: none;
    border-right: 1px solid rgba(255, 255, 255, .22);
    transition: transform .42s cubic-bezier(.22, 1, .36, 1), filter .42s ease;
    will-change: transform;
    z-index: 1;
}}
.pl-item.is-front,
.pl-item:hover {{
    transform: translateY(-7px) scale(1.30);
    z-index: 6;
}}
.pl-item img {{
    max-height: 76px;
    max-width: 195px;
    width: auto;
    height: auto;
    object-fit: contain;
    display: block;
    border-radius: 10px;
    filter: drop-shadow(0 2px 10px rgba(255, 255, 255, .45));
    transition: filter .42s ease;
}}
.pl-item.is-front img,
.pl-item:hover img {{
    filter: drop-shadow(0 8px 22px rgba(255, 255, 255, .90));
}}
.pl-wordmark {{
    font-size: 25px;
    font-weight: 800;
    letter-spacing: -.02em;
    white-space: nowrap;
    color: #ffffff !important;
    text-shadow: 0 2px 8px rgba(15, 23, 42, .25);
}}
.pl-tag {{
    display: inline-block;
    padding: 3px 11px;
    border-radius: 999px;
    background: rgba(17, 22, 43, .36);
    color: #ffffff;
    font-size: 11px;
    font-weight: 700;
    letter-spacing: .02em;
    white-space: nowrap;
    transition: background .3s ease, color .3s ease;
}}
.pl-item.is-front .pl-tag,
.pl-item:hover .pl-tag {{
    background: rgba(17, 22, 43, .86);
    color: #ffdf00;
}}
</style></head>
<body>
<div class="pl-bar" role="region" aria-label="Horizontal Brand Logo Slider">
    <div class="pl-viewport" id="pl-vp"><div class="pl-track" id="pl-track">{marquee_html}</div></div>
</div>
<script>
(function() {{
    const vp = document.getElementById('pl-vp');
    const track = document.getElementById('pl-track');
    if (track && track.innerHTML) {{ track.innerHTML += track.innerHTML; }}
    const allItems = Array.from(document.querySelectorAll('.pl-item'));
    let paused = false;
    let spotIdx = 0;
    let scrollX = 0;
    function syncWidths() {{
        if (!vp || !allItems.length) return;
        const w = vp.clientWidth || window.innerWidth || 960;
        const nVis = window.innerWidth <= 600 ? 2 : (window.innerWidth <= 900 ? 3 : 4);
        const slotW = Math.max(120, w / nVis);
        allItems.forEach(el => {{ el.style.width = slotW + 'px'; }});
    }}
    syncWidths();
    window.addEventListener('resize', syncWidths);
    function updateSpotlight() {{
        if (!vp || paused || !allItems.length) return;
        const vr = vp.getBoundingClientRect();
        const vis = allItems.filter(el => {{
            const r = el.getBoundingClientRect();
            return r.right > vr.left + 28 && r.left < vr.right - 28;
        }});
        allItems.forEach(el => el.classList.remove('is-front'));
        if (vis.length) {{
            const pick = vis[spotIdx % vis.length];
            if (pick) pick.classList.add('is-front');
            spotIdx = (spotIdx + 1) % vis.length;
        }}
    }}
    updateSpotlight();
    setInterval(updateSpotlight, 1150);
    const bar = document.querySelector('.pl-bar');
    if (bar) {{
        bar.addEventListener('mouseenter', () => {{
            paused = true;
            allItems.forEach(el => el.classList.remove('is-front'));
        }});
        bar.addEventListener('mouseleave', () => {{
            paused = false;
            updateSpotlight();
        }});
    }}
    function tick() {{
        if (track && !paused) {{
            const half = track.scrollWidth / 2;
            if (half > 0) {{
                scrollX += 0.60;
                if (scrollX >= half) scrollX -= half;
                track.style.transform = 'translate3d(' + (-scrollX).toFixed(2) + 'px, 0, 0)';
            }}
        }}
        requestAnimationFrame(tick);
    }}
    requestAnimationFrame(tick);
    document.querySelectorAll('.pl-item').forEach(a => {{
        a.addEventListener('click', e => {{
            e.preventDefault();
            const rel = a.getAttribute('data-href');
            let base = location.href;
            try {{ base = window.parent.location.href; }} catch (err) {{}}
            const dest = base.split('#')[0].split('?')[0] + rel;
            try {{
                if (window.parent && window.parent !== window) {{
                    window.parent.postMessage({{ type: 'livat-nav', url: dest }}, '*');
                    return;
                }}
            }} catch (err) {{}}
            window.location.assign(dest);
        }});
    }});
}})();
</script>
</body></html>"""


    memo["promo_slider"] = (sig, result_html)
    return result_html


components.html(_build_promo_logo_slider_widget(directory), height=224)


def _home_shop_href(title, fallback_query=None):
    matches = directory[directory["title"].fillna("").map(norm) == norm(title)]
    if matches.empty:
        return "?q=" + quote(fallback_query or title)
    return get_page_url(matches.iloc[0])


home_category_cards = [
    {
        "label": "Offers & Deals",
        "headline": "Discover current offers across Livat",
        "cta": "Explore offers",
        "href": "?cat=offers",
        "image_title": "Offers",
        "image_url": "https://images.unsplash.com/photo-1534452203293-494d7ddbf7e0?auto=format&fit=crop&w=1600&q=90",
        "category": "Offers & Events",
        "alt": "Offers at Livat Hammersmith",
        "feature": True,
    },
    {
        "label": "Bank",
        "headline": "Everyday banking",
        "cta": "Explore banks",
        "href": "?cat=banks",
        "image_title": "Metro Bank",
        "image_url": "https://images.unsplash.com/photo-1563013544-824ae1b704d3?auto=format&fit=crop&w=1400&q=90",
        "category": "Shops",
        "alt": "Banking services",
    },
    {
        "label": "Watch",
        "headline": "Watches & wearables",
        "cta": "Explore watches",
        "href": "?cat=watches",
        "image_title": "Accessories & Watches",
        "category": "Shops",
        "alt": "Watches and wearables",
    },
    {
        "label": "The Fragrance Shop",
        "headline": "Find your signature scent",
        "cta": "Shop now",
        "href": _home_shop_href("The Fragrance Shop"),
        "image_title": "The Fragrance Shop",
        "category": "Shops",
        "alt": "The Fragrance Shop",
    },
    {
        "label": "Events",
        "headline": "See what's on",
        "cta": "Explore events",
        "href": "?cat=events",
        "image_title": "Events",
        "category": "Offers & Events",
        "alt": "Events at Livat Hammersmith",
    },
    {
        "label": "Home & Decor",
        "headline": "Make room for inspiration",
        "cta": "Explore home",
        "href": _home_shop_href("Home & Decor", "home decor"),
        "image_title": "Home & Decor",
        "category": "Shops",
        "alt": "Home and decor",
    },
    {
        "label": "Frame · Fitness",
        "headline": "Feel-good fitness",
        "cta": "Discover Frame",
        "href": _home_shop_href("Frame"),
        "image_title": "Frame",
        "category": "Shops",
        "alt": "Frame health and wellness",
    },
    {
        "label": "Sook · Pop-Up",
        "headline": "A space for something new",
        "cta": "Discover Sook",
        "href": _home_shop_href("Sook"),
        "image_title": "Sook",
        "category": "Shops",
        "alt": "Sook flexible retail space",
        "feature": True,
    },
    {
        "label": "Library of Things",
        "headline": "Borrow useful things",
        "cta": "Explore the library",
        "href": _home_shop_href("Library of Things"),
        "image_title": "Library of Things",
        "category": "Shops",
        "alt": "Library of Things",
        "feature": True,
    },
]

def _build_home_sections_and_footer_html(frame, cards_spec):
    memo = cache_manager.process_state().setdefault("_runtime_memo", {})
    sig = (len(frame), len(cards_spec))
    cached = memo.get("home_sections_html")
    if cached and cached[0] == sig:
        return cached[1]
    cards_html = []
    for card in cards_spec:
        photo_name = ORIGINAL_SHOP_PHOTOS.get(norm(card["image_title"]))
        photo_url = card.get("image_url", "")
        photo_url = photo_url or (_asset_data_uri(photo_name) if photo_name else "")
        photo_url = photo_url or SHOP_CATEGORY_IMAGES.get(card["image_title"]) or image_for(
            card["image_title"], card["category"]
        )
        fallback_url = html.escape(
            fallback_image_for(card["image_title"], card["category"]), quote=True
        )
        cls = "bento-card bento-card--feature" if card.get("feature") else "bento-card"
        cards_html.append(
            textwrap.dedent(
                f"""
                <a class="{cls}" href="{html.escape(card['href'], quote=True)}" target="_top">
                    <div class="bento-media">
                        <img src="{html.escape(photo_url, quote=True)}"
                             alt="{html.escape(card['alt'], quote=True)}"
                             loading="lazy" decoding="async"
                             onerror="this.onerror=null;this.src='{fallback_url}';">
                    </div>
                    <div class="bento-body">
                        <div>
                            <span class="bento-label">{html.escape(card['label'])}</span>
                            <strong class="bento-headline">{html.escape(card['headline'])}</strong>
                        </div>
                        <span class="bento-cta">{html.escape(card['cta'])} <span class="bento-cta-arrow" aria-hidden="true">&#8594;</span></span>
                    </div>
                </a>
                """
            ).strip()
        )
    rendered = textwrap.dedent(f"""
    <section class="home-sec-wrap" aria-label="Featured shops, offers and events">
        <div class="home-sec-head">
            <div>
                <p class="home-sec-eyebrow">Hammersmith Directory</p>
                <h2 class="home-sec-title">Featured Destinations &amp; Services</h2>
            </div>
            <a class="home-sec-all" href="?cat=shops" target="_top">Browse all destinations &#8594;</a>
        </div>
        <div class="bento-grid">
            {''.join(cards_html)}
        </div>
    </section>
    <div class="livat-footer" role="contentinfo" aria-label="Livat Hammersmith footer">
        <div class="livat-footer-inner">
            <div class="livat-footer-grid">
                <div>
                    <div class="livat-brand-row">
                        <span class="livat-logo-card">
                            <img src="{html.escape(LIVAT_LOGO_URL, quote=True)}" alt="Livat">
                        </span>
                        <span class="livat-brand-city">HAMMERSMITH</span>
                    </div>
                    <p class="livat-footer-tagline">
                        Discover shops, food, services and experiences at Livat Hammersmith.
                    </p>
                </div>
                <div class="livat-footer-col">
                    <h4>Explore</h4>
                    <a href="?q=shops" target="_top">Shops</a>
                    <a href="?cat=food" target="_top">Food &amp; Drink</a>
                    <a href="?cat=offers" target="_top">Offers &amp; Events</a>
                    <a href="?cat=events" target="_top">What's On</a>
                </div>
                <div class="livat-footer-col">
                    <h4>Livat</h4>
                    <a href="{html.escape(SITE_URL, quote=True)}" target="_blank" rel="noopener noreferrer">Visit Livat website &#8599;</a>
                    <a href="{html.escape(SITE_URL.rstrip('/') + '/privacy-policy', quote=True)}" target="_blank" rel="noopener noreferrer">Privacy Policy</a>
                    <a href="{html.escape(SITE_URL.rstrip('/') + '/terms-of-use', quote=True)}" target="_blank" rel="noopener noreferrer">Terms &amp; Conditions</a>
                </div>
            </div>
            <div class="livat-footer-bottom">
                &copy; 2026 Livat Hammersmith
            </div>
        </div>
    </div>
    """).strip()
    memo["home_sections_html"] = (sig, rendered)
    return rendered


st.markdown(
    _build_home_sections_and_footer_html(directory, home_category_cards),
    unsafe_allow_html=True,
)
