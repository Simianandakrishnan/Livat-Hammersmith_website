import os
import re
import html
import json
import hashlib
import math
import threading
import time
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
import redis_cache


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
    except Exception:
        pass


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
_go_url = str(st.query_params.get("go", "")).strip()
if _go_url:
    _allowed = urlparse(SITE_URL).netloc
    if urlparse(_go_url).scheme in ("http", "https") and urlparse(_go_url).netloc == _allowed:
        log_event(
            "suggestion_click",
            url=_go_url,
            query=str(st.query_params.get("sq", "")),
            reason=str(st.query_params.get("r", "")),
            tier=str(st.query_params.get("t", "")),
        )
        _target = json.dumps(_go_url)
        components.html(
            f"<script>try{{window.top.location.replace({_target});}}"
            f"catch(e){{window.location.replace({_target});}}</script>",
            height=0,
        )
        st.markdown(f"Opening the page... [Continue]({_go_url})")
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
    "Health & Wellness": _img("photo-1544367567-0f2fcb009e0b"),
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
    "Atelier100": _img("photo-1490481651871-ab68de25d43d"),
    "Bluebird - 1": _img("photo-1445205170230-053b83016050"),
    "Clarks": _img("photo-1543163521-1bf539c55dd2"),
    "EE": _img("photo-1556656793-08538906a9f8"),
    "Foot Locker": _img("photo-1552346154-21d32810aba3"),
    "Frame": _img("photo-1576091160550-2173dba999ef"),
    "H&M": _img("photo-1485230895905-ec40ba36b9bc"),
    "IKEA": _img("photo-1555041469-a586c61ea9bc"),
    "JD Sports": _img("photo-1461896836934-ffe607ba8211"),
    "Library of Things": _img("photo-1494438639946-1ebd1d20bf85"),
    "Lidl": _img("photo-1542838132-92c53300491e"),
    "Lidl-1": _img("photo-1604719312566-8912e9c8a213"),
    "Metro Bank": _img("photo-1444653614773-995cb1ef9efa"),
    "NatWest Bank": _img("photo-1486406146926-c627a92ad1ab"),
    "O2": _img("photo-1511707171634-5f897ff02aa9"),
    "Primark": _img("photo-1483985988355-763728e1935b"),
    "Sainsbury’s": _img("photo-1604719312566-8912e9c8a213"),
    "Santander": _img("photo-1460925895917-afdab827c52f"),
    "Sook": _img("photo-1473186505569-9c61870c11f9"),
    "Specsavers": _img("photo-1511499767150-a48a237f0083"),
    "The Fragrance Shop": _img("photo-1541643600914-78b084683601"),
    "Three": _img("photo-1598327105666-5b89351aff97"),
    "Chamber 9": _img("photo-1414235077428-338989a2e8c0"),
    "Costa Coffee": FOOD_IMAGES["Coffee"],
    "IKEA Restaurant": _img("photo-1555396273-367ea4eb4db5"),
    "Wasabi": _img("photo-1579871494447-9811cf80d66c"),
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
}

NON_DIRECTORY_TERMS = [
    "cookie notice", "privacy policy", "terms and conditions",
    "contact us", "accessibility", "christmas at livat",
    "site map", "sitemap", "legal notice",
]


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
    --band-h: 320px;
}

html, body, .stApp,
[data-testid="stAppViewContainer"],
[data-testid="stMain"] {
    background: #e9e6f5 !important;
}

/* Hide Streamlit's own header so our beige band is the header */
[data-testid="stHeader"] {
    background: transparent !important;
    z-index: 1 !important;
}

.stApp::before,
.stApp::after {
    content: "";
    position: fixed;
    z-index: 0;
    pointer-events: none;
    border: clamp(22px,3.2vw,54px) solid #ffdf00;
    border-radius: 50%;
}
.stApp::before {
    width: clamp(330px,36vw,650px);
    height: clamp(520px,58vw,850px);
    left: clamp(-520px,-25vw,-280px);
    bottom: clamp(-560px,-30vw,-300px);
    transform: rotate(-22deg);
}
.stApp::after {
    width: clamp(360px,39vw,700px);
    height: clamp(170px,20vw,360px);
    right: clamp(-520px,-27vw,-260px);
    bottom: clamp(-290px,-17vw,-150px);
    transform: rotate(-30deg);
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
    :root { --band-h: 360px; }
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
[data-testid="stToolbar"], [data-testid="stDeployButton"], #MainMenu, footer {
    display: none !important;
}
.stApp::before, .stApp::after { opacity: .12; }

.section-title {
    font-size: 26px; font-weight: 700; color: #28245f; letter-spacing: -.4px; margin: 30px 0 18px;
}
.result-card {
    border: 0; border-radius: 20px; background: #ffffff; overflow: hidden;
    box-shadow: 0 6px 22px rgba(27,27,58,.08); margin-bottom: 10px;
    transition: transform .18s ease, box-shadow .18s ease;
}
.result-card:hover { transform: translateY(-4px); box-shadow: 0 16px 36px rgba(27,27,58,.16); }
.result-card img { height: 170px; }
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
</style>
""",
    unsafe_allow_html=True,
)


# ------------------------------------------------------------
# LOAD SCRAPED CSV DATA
# ------------------------------------------------------------
DATA_COLUMNS = ["title", "url", "content", "content_status"]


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

    return data.reset_index(drop=True)


def _frame_to_payload(frame):
    return {"columns": list(frame.columns), "rows": frame.values.tolist()}


def _frame_from_payload(payload):
    return pd.DataFrame(payload["rows"], columns=payload["columns"])


def load_data():
    """Latest CSV rows, served from Redis when possible.

    The Redis key contains the CSV's modified-time and size. When the refresh
    pipeline replaces the file, the app asks for a NEW key and reads the new
    CSV at once (no restart). If Redis is not available the CSV is simply read
    directly. If the CSV cannot be read, the last good copy in Redis is used.
    """
    cache = redis_cache.get_cache()
    before = cache_manager.file_signature(DATA_FILE)
    name = f"data:sig:{before[0]}:{before[1]}"

    payload = cache.get_json(name)
    if payload is not None:
        try:
            return _frame_from_payload(payload)
        except Exception:
            cache.delete(name)  # damaged entry: rebuild it below

    try:
        frame = _read_search_csv()
    except Exception:
        log_event("data_load_failed")
        payload = cache.get_json("data:last_good")
        if payload is not None:
            return _frame_from_payload(payload)
        return pd.DataFrame(columns=DATA_COLUMNS)

    payload = _frame_to_payload(frame)
    # Only cache if the file did not change while it was being read.
    if cache_manager.file_signature(DATA_FILE) == before:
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
def search_data(data, query, return_scores=False):
    """Rank pages by title first, then URL, then (longer queries) content."""
    if data.empty or not query.strip():
        return data.iloc[0:0].copy()

    q = norm(query)
    if not q:
        return data.iloc[0:0].copy()

    scored = data.copy()
    scored["_title"] = scored["title"].map(norm)
    scored["_url"] = scored["url"].map(norm)
    scored["_content"] = scored["content"].map(norm)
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

    for term in q.split():
        if len(term) < 2:
            continue
        t = re.escape(term)
        scored.loc[has(scored["_title"], term), "_score"] += 8
        scored.loc[has(scored["_url"], term), "_score"] += 4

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
    except Exception:
        pass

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
    return hashlib.md5("\n".join(texts).encode("utf-8")).hexdigest()[:12]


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


def ai_search(frame, query, limit=24):
    """Return (results_dataframe, note, pending).

    pending=True means the semantic model is still loading: results are
    already shown using TF-IDF + fuzzy matching and will upgrade
    automatically once the model is ready.
    """
    if frame.empty or not query.strip():
        return frame.iloc[0:0].copy(), "", False

    frame = frame.reset_index(drop=True)
    texts = tuple(page_text(row) for _, row in frame.iterrows())
    state = ai_state()
    start_warmup(texts)  # no-op if already started

    # Very short queries (1-2 letters) are a "starts with" filter, not a
    # meaning search: "c" -> only names starting with C, "co" -> "co...".
    q_short = norm(query)
    if 0 < len(q_short.replace(" ", "")) <= 2:
        names = frame["title"].map(norm)
        starts = names.str.startswith(q_short)
        word_starts = names.map(
            lambda name: any(w.startswith(q_short) for w in name.split())
        )
        matched = frame[word_starts].copy()
        matched["_first"] = (~starts[word_starts]).astype(int)  # name-start first
        matched = matched.sort_values(["_first", "title"]).drop(columns=["_first"])
        return (
            matched.head(limit),
            f'Showing pages whose name starts with "{query.strip()}".',
            False,
        )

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
    st.info("AI model is warming up. Showing quick results; they upgrade automatically.")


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
_register_brands('clothing shops', ['fashion', 'womenswear', 'menswear', 'childrenswear', 'clothes'],
    'menswear', 'mens wear', 'mens clothes', 'mens clothing', 'mensware', 'men clothes', 'gents', 'womenswear', 'womens wear', 'womens clothes', 'womens clothing', 'womensware', 'women clothes', 'ladies', 'ladieswear', 'dress', 'dresses', 'skirt', 'skirts', 'childrenswear', 'childrens wear', 'childrens clothes', 'childrens clothing', 'childrens cloths', 'childernswear', 'childerns clothes', 'childerns cloths', 'childernscloths', 'childrenscloths', 'childern clothes', 'kids clothes', 'kids clothing', 'kidswear', 'kids wear', 'kids', 'children', 'baby clothes', 'boys', 'girls', 'clothes', 'clothing', 'clothings', 'cloths', 'cloth', 'fashion', 'apparel', 'outfit', 'outfits', 'jeans', 'shirt', 'shirts', 'tshirt', 'jacket', 'jackets', 'trousers', 'coat', 'coats')
_register_brands('restaurants and food', ['food', 'restaurant'],
    'pizza', 'pizzas', 'burger', 'burgers', 'buger', 'burgr', 'food', 'restaurant', 'restaurants', 'eat', 'eating', 'lunch', 'dinner', 'breakfast', 'brunch', 'dessert', 'desserts', 'cake', 'cakes', 'ice cream', 'sandwich', 'sandwiches', 'chicken', 'steak', 'pasta', 'noodles', 'curry', 'kebab', 'fish and chips', 'salad', 'snack', 'snacks', 'takeaway', 'cocktail', 'cocktails', 'bar')
_register_brands('coffee shops and cafes', ['coffee', 'cafe', 'tea'],
    'tea', 'teas', 'chai', 'matcha', 'latte', 'cappuccino', 'espresso', 'hot drink', 'hot drinks', 'bubble tea', 'cafe', 'cafes', 'coffee', 'coffees', 'caffeine', 'bakery', 'pastry', 'pastries')
_register_brands('footwear shops', ['footwear', 'shoes', 'trainers'],
    'shoes', 'shoe', 'trainers', 'sneakers', 'footwear', 'boots', 'sandals', 'heels', 'slippers')
_register_brands('sports shops', ['sport', 'sports', 'trainers', 'sportswear'],
    'sport', 'sports', 'sportswear', 'gym', 'fitness', 'football', 'running', 'yoga', 'workout')
_register_brands('phone and electronics shops', ['electronic', 'phone', 'mobile'],
    'phone', 'phones', 'mobile', 'mobiles', 'electronics', 'electronic', 'laptop', 'headphones', 'tv', 'charger', 'sim', 'broadband')
_register_brands('banks', ['bank', 'banking'],
    'bank', 'banks', 'atm', 'money', 'loan', 'mortgage', 'savings', 'account')
_register_brands('supermarkets', ['grocery', 'supermarket'],
    'grocery', 'groceries', 'supermarket', 'supermarkets', 'vegetables', 'fruit', 'milk', 'bread')
_register_brands('opticians and pharmacies', ['pharmacy', 'optometry', 'optician', 'glasses'],
    'glasses', 'eye test', 'optician', 'opticians', 'contact lenses', 'pharmacy', 'chemist', 'medicine')
_register_brands('perfume shops', ['perfumery', 'perfume', 'fragrance'],
    'perfume', 'perfumes', 'fragrance', 'fragrances', 'aftershave', 'cologne')
_register_brands('home and furniture shops', ['home', 'decor', 'furniture'],
    'furniture', 'sofa', 'bed', 'beds', 'kitchen', 'home', 'homeware', 'decor', 'decoration', 'lamp')
_register_brands('accessories and watches', ['accessories', 'watches'],
    'watch', 'watches', 'jewellery', 'jewelry', 'accessories', 'bag', 'bags', 'handbag', 'sunglasses')


def brand_match(query):
    """Exact match: (label, category_terms) if the query names a known brand/word."""
    padded = f" {norm(query)} "
    best = None
    for brand in BRAND_CATEGORIES:
        if brand and f" {brand} " in padded and (best is None or len(brand) > len(best)):
            best = brand
    return BRAND_CATEGORIES[best] if best else None


def intent_match(query):
    """Like brand_match, but also tolerates typos ("mensware", "burgr")."""
    exact = brand_match(query)
    if exact:
        return exact
    keys = [k for k in BRAND_CATEGORIES if " " not in k and len(k) >= 4]
    for token in norm(query).split():
        if len(token) < 4:
            continue
        close = get_close_matches(token, keys, n=1, cutoff=0.8)
        if close:
            return BRAND_CATEGORIES[close[0]]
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
    """Similarity, but short words must match almost exactly."""
    score = _similarity(a, b)
    needed = 0.85 if min(len(a), len(b)) <= 4 else SUGGESTIONS_CONFIG["fuzzy_min"]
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
        for key in (term, term.rstrip("s")):
            expanded |= SYNONYM_MAP.get(key, set())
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
    {triggered, correctedQuery, items}."""
    results = search_data(directory, query, return_scores=True)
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
            allow_fallback=True,  # pad remaining slots after relevant tiers
        )
        suggestions = {
            "triggered": True,
            "correctedQuery": corrected,
            "categoryHint": category_hint,
            "items": items,
        }

    return {
        "query": query,
        "results": results.drop(columns=["_score"], errors="ignore"),
        "resultCount": len(results),
        "topScore": top_score,
        "tiersUsed": tiers_used,
        "suggestions": suggestions,
    }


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
        st.caption(f"🤖 AI model: {model_text}")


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


# Start loading the AI model in the background right away
start_warmup(
    tuple(page_text(r) for _, r in directory.reset_index(drop=True).iterrows())
)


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
@import url('https://fonts.googleapis.com/css2?family=Poppins:wght@400;500;600;700&display=swap');
:root { color-scheme: light; --navy: #28245f; --yellow: #ffdf00; }
* { box-sizing: border-box; }
html, body {
    margin: 0; padding: 0; background: transparent;
    font-family: 'Poppins', 'Segoe UI', Arial, sans-serif;
    color: #171717; overflow: hidden;
}

/* Hero band behind the search (always visible) */
#herobg {
    position: absolute; top: 0; left: 0; right: 0; height: 320px; overflow: hidden;
    border-radius: 0 0 36px 36px;
    background:
        radial-gradient(circle at 9% 100%, rgba(255,223,0,.55) 0 4%, transparent 21%),
        radial-gradient(circle at 88% 12%, rgba(143,125,236,.34) 0 8%, transparent 29%),
        linear-gradient(112deg, transparent 0 47%, rgba(255,255,255,.42) 47% 48%, transparent 48% 100%),
        repeating-linear-gradient(90deg, transparent 0 46px, rgba(40,36,95,.035) 46px 47px),
        #e9e6f5;
}
#herobg::after {
    content: ''; position: absolute; right: -90px; bottom: -130px;
    width: 300px; height: 300px; border-radius: 50%;
    border: 36px solid rgba(40,36,95,.12);
}
#herobg::before {
    content: ''; position: absolute; left: clamp(28px, 8vw, 130px); top: 92px;
    width: 74px; height: 82px; border: 3px solid rgba(40,36,95,.22); border-radius: 12px 12px 18px 18px;
    transform: rotate(-9deg); box-shadow: 12px 12px 0 rgba(255,223,0,.28);
}
#top-designs { position: absolute; inset: 0; pointer-events: none; }
#top-designs::before { content: ""; position: absolute; top: 28px; left: 50%; width: min(670px, 48vw); height: 112px; transform: translateX(-50%); border-top: 2px solid rgba(40,36,95,.12); border-radius: 50%; }
#top-designs::after { content: ""; position: absolute; right: clamp(195px, 25vw, 390px); bottom: 47px; width: 94px; height: 32px; border-bottom: 3px solid rgba(40,36,95,.27); border-radius: 50%; transform: rotate(-10deg); }
.sale-tag {
    position: absolute; top: 75px; right: clamp(72px, 16vw, 240px); padding: 9px 14px;
    border-radius: 999px; background: #ffdf00; color: #28245f; font-size: 12px; font-weight: 800;
    letter-spacing: .1em; transform: rotate(8deg); box-shadow: 0 8px 16px rgba(40,36,95,.12);
}
.sparkle { position: absolute; color: #605c91; font-size: 33px; line-height: 1; }
.sparkle.one { left: clamp(125px, 16vw, 240px); top: 72px; }
.sparkle.two { right: clamp(36px, 8vw, 125px); bottom: 54px; font-size: 24px; color: #ffbf00; }
.dot-cluster { position: absolute; left: clamp(42px, 4vw, 80px); bottom: 42px; width: 70px; height: 32px; background-image: radial-gradient(rgba(40,36,95,.30) 2px, transparent 2.8px); background-size: 14px 14px; }
#header-photos { position: absolute; inset: 0; z-index: 1; pointer-events: none; }
.header-photo { position: absolute; display: block; object-fit: cover; border: 5px solid rgba(255,255,255,.72); box-shadow: 0 12px 26px rgba(40,36,95,.18); }
.header-photo.left { left: clamp(190px, 15vw, 290px); top: 54px; width: 82px; height: 98px; border-radius: 26px 10px 26px 10px; transform: rotate(-8deg); }
.header-photo.right { right: clamp(120px, 12vw, 230px); bottom: 35px; width: 104px; height: 72px; border-radius: 10px 26px 10px 26px; transform: rotate(5deg); }
#dim { position: fixed; inset: 0; background: rgba(10,10,30,.58); display: none; z-index: 1; }
body.open #dim { display: block; }

#content {
    position: relative; z-index: 2; max-width: 760px; margin: 0 auto;
    padding: 118px 20px 0; text-align: center;
}
h1 { margin: 0; font-size: 34px; line-height: 1.15; font-weight: 700; color: #fff; letter-spacing: -.5px; }
.sub { margin: 8px 0 0; font-size: 15px; color: rgba(255,255,255,.80); }

/* The search card */
#box {
    margin-top: 22px; background: #fff; border: 1px solid rgba(40,36,95,.12); border-radius: 20px; text-align: left;
    box-shadow: 0 14px 30px rgba(40,36,95,.12); overflow: hidden;
}
#row { position: relative; height: 60px; display: flex; align-items: center; }
#q {
    flex: 1; height: 60px; border: 0; outline: 0; background: transparent;
    padding: 0 116px 0 24px; font: inherit; font-size: 17px; color: #171717;
}
#q::placeholder { color: #8a8a99; }
#clear {
    position: absolute; right: 64px; top: 18px; width: 24px; height: 24px;
    border: 0; background: transparent; cursor: pointer; padding: 0; display: none;
}
body.open.has-q #clear { display: block; }
#sep { display: none; }
#go {
    position: absolute; right: 10px; top: 10px; width: 40px; height: 40px;
    border: 0; border-radius: 50%; background: var(--yellow); cursor: pointer; padding: 0;
    display: flex; align-items: center; justify-content: center;
}
#go:hover { filter: brightness(.95); }
#list { display: none; border-top: 1px solid #eeeef3; padding: 6px 8px 10px; max-height: 62vh; overflow: auto; }
body.open.has-q #list { display: block; }
.item {
    display: flex; align-items: center; justify-content: space-between; gap: 12px;
    padding: 11px 14px; text-decoration: none; color: #171717;
    font-size: 16px; line-height: 1.35; border-radius: 12px; cursor: pointer;
}
.item:hover, .item.active { background: #f4f2ff; }
.item b { font-weight: 600; color: #1b1b3a; }
.item span { font-size: 12px; color: #666677; font-weight: 400; text-align: right; }

.item.smart { border-top: 1px solid #eeeef3; border-radius: 0 0 12px 12px; margin-top: 6px; }
.empty { padding: 12px 14px 6px; font-size: 13.5px; color: #666677; }

#close {
    position: absolute; right: 24px; top: 24px; z-index: 3; width: 48px; height: 48px;
    border-radius: 50%; border: 0; background: #fff; cursor: pointer; display: none;
    align-items: center; justify-content: center; box-shadow: 0 4px 14px rgba(0,0,0,.28);
}
body.open #close { display: flex; }

@media (max-width: 700px) {
    #herobg { height: 360px; border-radius: 0 0 28px 28px; }
    #content { padding-top: 122px; }
    h1 { font-size: 26px; }
    .sub { font-size: 13.5px; }
    .item { font-size: 15px; padding: 10px 10px; }
    #close { right: 12px; top: 12px; width: 42px; height: 42px; }
    #herobg::before, .sale-tag, .sparkle.one, #header-photos { display: none; }
    .dot-cluster { left: 18px; bottom: 38px; }
}
</style>
</head>
<body>
<div id="herobg"></div>
<div id="top-designs" aria-hidden="true">
    <span class="sale-tag">SHOP</span>
    <span class="sparkle one">✦</span>
    <span class="sparkle two">✦</span>
    <span class="dot-cluster"></span>
</div>
<div id="header-photos" aria-hidden="true">
    <img class="header-photo left" src="https://images.unsplash.com/photo-1506794778202-cad84cf45f1d?auto=format&amp;fit=crop&amp;w=400&amp;q=85" alt="">
    <img class="header-photo right" src="https://images.unsplash.com/photo-1503342217505-b0a15ec3261c?auto=format&amp;fit=crop&amp;w=450&amp;q=85" alt="">
</div>
<div id="dim"></div>
<div id="content">
    <div id="box">
        <div id="row">
            <input id="q" type="text" autocomplete="off" spellcheck="false"
                   placeholder="Search shops, food, services..." aria-label="Search">
            <button id="clear" aria-label="Clear" title="Clear">
                <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="#444" stroke-width="2.6" stroke-linecap="round"><line x1="5" y1="5" x2="19" y2="19"/><line x1="19" y1="5" x2="5" y2="19"/></svg>
            </button>
            <span id="sep"></span>
            <button id="go" aria-label="Search">
                <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="#1b1b3a" stroke-width="2.8" stroke-linecap="round"><circle cx="10.5" cy="10.5" r="6.5"/><line x1="15.5" y1="15.5" x2="21" y2="21"/></svg>
            </button>
        </div>
        <div id="list"></div>
    </div>
</div>
<button id="close" aria-label="Close search">
    <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="#1b1b3a" stroke-width="3.2" stroke-linecap="round"><line x1="5" y1="5" x2="19" y2="19"/><line x1="19" y1="5" x2="5" y2="19"/></svg>
</button>

<script>
const DATA = __DATA__;
const BRANDS = __BRANDS__;
const SYN = __SYN__;
const frame = window.frameElement;
const q = document.getElementById('q');
const list = document.getElementById('list');
let shown = [];
let active = -1;

const norm = s => String(s).toLowerCase().replace(/['\u2019]/g, '').replace(/[^a-z0-9]+/g, ' ').trim();
// short queries (1-3 letters) match the START of words, not the middle (tea != steak)
const hasText = (hay, t) => t.length <= 3 ? hay.split(' ').some(w => w.startsWith(t)) : hay.includes(t);
const esc = s => String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

DATA.forEach(r => { r._t = norm(r.t); r._u = norm(r.u); r._x = norm(r.x); r._l = norm(r.l || ''); });

function closedH(pw) { return pw < 700 ? 360 : 320; }

function setFrame(open) {
    if (!frame) return;
    let pw = window.innerWidth;
    try { pw = window.parent.innerWidth; } catch (e) {}
    const left = 0, width = pw;
    Object.assign(frame.style, {
        position: 'fixed', top: '0', left: left + 'px', width: width + 'px',
        transform: 'none', border: '0', zIndex: '1000000',
        background: 'transparent',
        height: open ? '100vh' : closedH(pw) + 'px'
    });
}

function setOpen(open) {
    document.body.classList.toggle('open', open);
    setFrame(open);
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

// Typo tolerance: "specsaver", "foot lokcer", "ikia" still match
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
    if (hasText(r._t, s)) n += 100;
    if (r._t.startsWith(s)) n += 40;
    if (r._t.split(' ').some(w => w.startsWith(s))) n += 30;
    if (hasText(r._u, s)) n += 15;
    if (s.replace(/ /g, '').length >= 3 && r._x.includes(s)) n += 2;
    for (const t of terms) {
        if (t.length < 2) continue;
        if (hasText(r._t, t)) n += 8;
        if (hasText(r._u, t)) n += 4;
    }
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

// like brandOf, but tolerates typos ("mensware", "burgr")
function intentOf(s) {
    const exact = brandOf(s);
    if (exact) return exact;
    const keys = Object.keys(BRANDS).filter(k => k.indexOf(' ') === -1 && k.length >= 4);
    for (const token of s.split(' ')) {
        if (token.length < 4) continue;
        let best = null, bestSim = 0;
        for (const k of keys) {
            if (Math.abs(k.length - token.length) > 2) continue;
            const sim = 1 - lev(token, k) / Math.max(token.length, k.length);
            if (sim > bestSim) { bestSim = sim; best = k; }
        }
        if (best && bestSim >= 0.8) return BRANDS[best];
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

// Related shops/restaurants for a query that matched nothing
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
    const seeAll = '<a class="item" href="' + esc(queryUrl()) + '" target="_blank" rel="noopener noreferrer">' +
        '<b>See all suggestions</b><span>for \u201c' + text + '\u201d</span></a>';
    if (!rel.items.length) {
        const places = DATA.filter(r => r.a && (r.k === 'Shops' || r.k === 'Food & Drink'))
            .sort((a, b) => a.t.localeCompare(b.t)).slice(0, 5);
        return '<div class="empty">Here are some places you might like:</div>' + places.map(r =>
            '<a class="item" href="' + esc(r.u) + '" target="_blank" rel="noopener noreferrer"><b>' +
            esc(r.t) + '</b></a>').join('') + seeAll;
    }
    const head = '<div class="empty">No results for \u201c' + text +
        '\u201d. Here are some places you might like:</div>';
    return head + rel.items.map(r =>
        '<a class="item" href="' + esc(r.u) + '" target="_blank" rel="noopener noreferrer"><b>' +
        esc(r.t) + '</b></a>').join('') + seeAll;
}

function render() {
    const s = norm(q.value);
    document.body.classList.toggle('has-q', q.value.trim().length > 0);
    active = -1;
    if (!s) { shown = []; list.innerHTML = ''; return; }

    const terms = s.split(' ');
    const scored = DATA
        .map(r => ({ r, n: score(r, s, terms) }))
        .filter(o => o.n > 0)
        .sort((a, b) => b.n - a.n || a.r.t.localeCompare(b.r.t));
    const top = scored.length ? scored[0].n : 0;
    shown = scored.slice(0, 8).map(o => o.r);
    if (intentOf(s) && top < 20) shown = [];   // weak matches: show the related section instead

    list.innerHTML = shown.length
        ? shown.map((r, i) =>
            '<a class="item" data-i="' + i + '" href="' + esc(r.u) +
            '" target="_blank" rel="noopener noreferrer"><b>' + esc(r.t) +
            '</b></a>').join('')
        : noMatchHtml(s, terms);

    list.innerHTML += '<a class="item smart" href="' + esc(smartUrl()) +
        '" target="_blank" rel="noopener noreferrer"><b>\u2728 Smart search</b>' +
        '<span>meaning-based results for \u201c' + esc(q.value.trim()) + '\u201d</span></a>';
}

function highlight() {
    list.querySelectorAll('.item').forEach((el, i) => el.classList.toggle('active', i === active));
}

q.addEventListener('focus', () => { setOpen(true); render(); });
q.addEventListener('input', () => { setOpen(true); render(); });
q.addEventListener('keydown', e => {
    if (e.key === 'ArrowDown' && shown.length) { e.preventDefault(); active = (active + 1) % shown.length; highlight(); }
    else if (e.key === 'ArrowUp' && shown.length) { e.preventDefault(); active = (active <= 0 ? shown.length : active) - 1; highlight(); }
    else if (e.key === 'Enter' && shown.length) { window.open(shown[Math.max(active, 0)].u, '_blank', 'noopener'); }
    else if (e.key === 'Enter' && q.value.trim()) { window.open(queryUrl(), '_blank', 'noopener'); }
    else if (e.key === 'Escape') { q.blur(); setOpen(false); }
});

document.getElementById('clear').addEventListener('click', () => { q.value = ''; render(); q.focus(); });
document.getElementById('go').addEventListener('click', () => {
    if (shown.length) window.open(shown[0].u, '_blank', 'noopener');
    else if (q.value.trim()) window.open(queryUrl(), '_blank', 'noopener');
    else q.focus();
});
document.getElementById('close').addEventListener('click', () => { q.blur(); setOpen(false); });
document.getElementById('dim').addEventListener('click', () => { q.blur(); setOpen(false); });
const onResize = () => setFrame(document.body.classList.contains('open'));
window.addEventListener('resize', onResize);
try { window.parent.addEventListener('resize', onResize); } catch (e) {}

setFrame(false);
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


payload = json.dumps(build_search_records(directory), ensure_ascii=False)
payload = payload.replace("</", "<\\/")

components.html(
    SEARCH_WIDGET
    .replace("__DATA__", payload)
    .replace("__BRANDS__", json.dumps(BRAND_CATEGORIES, ensure_ascii=False).replace("</", "<\\/"))
    .replace("__SYN__", json.dumps({k: sorted(v) for k, v in SYNONYM_MAP.items()}).replace("</", "<\\/"))
    .replace("__SITE_URL__", SITE_URL)
    .replace("__LOGO__", LIVAT_LOGO_URL),
    height=1,
)


# ------------------------------------------------------------
# SEARCH RESULTS PAGE WITH SUGGESTIONS  (?q=...)
# ------------------------------------------------------------
def render_primary_cards(frame):
    cols = st.columns(4, gap="medium")
    for i, (_, row) in enumerate(frame.head(32).iterrows()):
        title = title_of(row)
        category = main_category(row)
        with cols[i % 4]:
            st.markdown(
                f"""
                <div class="result-card">
                    <img src="{image_for(title, category)}" alt="{html.escape(title, quote=True)}">
                    <div class="result-body">
                        <div class="result-name">{html.escape(title)}</div>
                        <div class="result-description">{html.escape(description_of(row))}</div>
                    </div>
                </div>
                """,
                unsafe_allow_html=True,
            )
            st.link_button("View details", get_page_url(row), width="stretch")


def render_suggestion_cards(items, query):
    cols = st.columns(4, gap="medium")
    for i, item in enumerate(items):
        go = (
            "?go=" + quote(item["url"], safe="")
            + "&sq=" + quote(query, safe="")
            + "&r=" + item["reason"]
            + "&t=" + str(item["tier"])
        )
        with cols[i % 4]:
            st.markdown(
                f"""
                <div class="result-card">
                    <img src="{image_for(item['title'], item['category'])}" alt="{html.escape(item['title'], quote=True)}">
                    <div class="result-body">
                        <div class="result-name">{html.escape(item['title'])}</div>
                        <div class="result-description">{html.escape(item['description'])}</div>
                    </div>
                </div>
                """,
                unsafe_allow_html=True,
            )
            st.link_button("View details", go, width="stretch")


q_param = str(st.query_params.get("q", "")).strip()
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

    safe_q = html.escape(q_param)
    st.markdown(
        f'<div class="section-title">Search results for "{safe_q}"</div>',
        unsafe_allow_html=True,
    )
    st.caption(f"{response['resultCount']} result(s)")
    _display_recent_searches()

    # Clear message: the user's query is never silently replaced.
    if sug["triggered"]:
        if response["resultCount"] == 0:
            st.markdown(f"**We couldn't find \u201c{safe_q}\u201d.**")
        else:
            st.markdown(f"**Only weak matches for \u201c{safe_q}\u201d.**")
        if sug["correctedQuery"]:
            corrected = sug["correctedQuery"]
            st.markdown(
                f"Did you mean **[{corrected}](?q={quote(corrected, safe='')})**?"
            )

    weak_with_hint = bool(sug.get("categoryHint")) and (
        response["topScore"] < SUGGESTIONS_CONFIG["min_top_score"]
    )
    if not found.empty and not weak_with_hint:
        render_primary_cards(found)

    if sug["triggered"] and sug["items"]:
        st.markdown(
            '<div class="section-title">Suggestions for you</div>',
            unsafe_allow_html=True,
        )
        st.caption(
            "These are shops and restaurants on our site that may be what "
            "you are looking for."
        )
        render_suggestion_cards(sug["items"], q_param)
    elif sug["triggered"]:
        st.info("No suggestions are available right now. Try another search term.")
    elif found.empty:
        st.info("No matching pages were found. Try another search term.")

    st.stop()


# ------------------------------------------------------------
# RESULTS
# ------------------------------------------------------------
ai_query = str(st.query_params.get("ai", "")).strip()
if ai_query:
    results, ai_note, ai_pending = ai_search(directory, ai_query)
    heading = f'Smart results for "{html.escape(ai_query)}"'

    st.markdown(f'<div class="section-title">{heading}</div>', unsafe_allow_html=True)
    if ai_pending:
        wait_for_ai_model()
    if ai_note:
        st.caption(ai_note)
    if st.button("Clear smart search"):
        st.query_params.clear()
        st.rerun()

    if results.empty:
        st.info(
            "No matching pages were found in the scraped data. "
            "Try another search term."
        )
    else:
        cols = st.columns(4, gap="medium")

        for i, (_, row) in enumerate(results.head(32).iterrows()):
            title = title_of(row)
            category = main_category(row)
            image_url = image_for(title, category)
            description = description_of(row)
            target = get_page_url(row)

            with cols[i % 4]:
                st.markdown(
                    f"""
                    <div class="result-card">
                        <img src="{image_url}" alt="{html.escape(title, quote=True)}">
                        <div class="result-body">
                            <div class="result-name">{html.escape(title)}</div>
                            <div class="result-description">{html.escape(description)}</div>
                        </div>
                    </div>
                    """,
                    unsafe_allow_html=True,
                )
                st.link_button("View details", target, width="stretch")

    st.stop()


# ------------------------------------------------------------
# HOMEPAGE DISCOVERY (intentionally below the existing search widget)
# ------------------------------------------------------------
# One reusable, visual-only decoration group for the empty homepage areas.
# SVGs keep the decorations crisp without adding external image dependencies.
SHOPPING_DECORATIONS = """
<div class="shopping-decorations" aria-hidden="true">
  <div class="decor-strip">
    <div class="decor-item decor-icon yellow float-one"><svg viewBox="0 0 32 32"><path d="M7 11h18l-1.3 16H8.3L7 11Z"/><path d="M12 12V9a4 4 0 0 1 8 0v3"/><path d="M12 18h8"/></svg></div>
    <div class="decor-item decor-icon white float-two"><svg viewBox="0 0 32 32"><path d="M5 18c4-6 9-8 22-6-3 6-9 10-18 10L5 18Z"/><path d="M15 13l4 7"/><path d="M7 23h18"/></svg></div>
    <div class="decor-item decor-promo yellow float-three">Fresh finds<small>fashion, beauty &amp; more</small></div>
    <div class="decor-item decor-icon lilac float-one"><svg viewBox="0 0 32 32"><path d="M9 5h14v5l-2 3v14H11V13L9 10V5Z"/><path d="M11 10h10"/><path d="M13 18h6"/></svg></div>
    <div class="decor-item decor-promo purple float-two">Coffee break<small>take a little pause</small></div>
  </div>
  <div class="side-decor left">
    <div class="side-card yellow float-two"><svg viewBox="0 0 32 32"><path d="M7 11h18l-1.3 16H8.3L7 11Z"/><path d="M12 12V9a4 4 0 0 1 8 0v3"/></svg><span class="mini-label">Carry joy</span></div>
    <div class="side-card purple float-three"><svg viewBox="0 0 32 32"><path d="M5 16c2-4 5-6 11-6s9 2 11 6c-2 4-5 6-11 6S7 20 5 16Z"/><circle cx="12" cy="16" r="2"/><circle cx="20" cy="16" r="2"/><path d="M14 16h4"/></svg><span class="mini-label">New style</span></div>
  </div>
  <div class="side-decor right">
    <div class="side-card purple float-one"><svg viewBox="0 0 32 32"><rect x="6" y="11" width="20" height="16" rx="2"/><path d="M16 11v16M6 16h20M12 11c-3 0-4-2-3-4 2-1 5 1 7 4M20 11c3 0 4-2 3-4-2-1-5 1-7 4"/></svg><span class="mini-label">A little gift</span></div>
    <div class="side-card yellow float-three"><svg viewBox="0 0 32 32"><path d="M5 18c4-6 9-8 22-6-3 6-9 10-18 10L5 18Z"/><path d="M15 13l4 7"/><path d="M7 23h18"/></svg><span class="mini-label">Step out</span></div>
  </div>
</div>
"""
# Hammersmith visitors see the local calendar day. It is evaluated on each
# app load, so a visit tomorrow automatically shows tomorrow's weekday.
today_name = datetime.now(ZoneInfo("Europe/London")).strftime("%A")

st.markdown(
    f"""<section class="home-shell" aria-label="Discover Livat Hammersmith">
<div class="ambient-designs" aria-hidden="true">
<span class="shadow-ribbon"></span>
<span class="side-shadow left"></span>
<span class="side-shadow right"></span>
</div>
{SHOPPING_DECORATIONS}
<div class="day-panel">Hello, {today_name}</div>
<div class="mall-hero">
<div class="fun-stickers" aria-hidden="true">
<span class="fun-sticker">🛍️</span>
<span class="fun-sticker">✦</span>
<span class="fun-sticker">NEW</span>
</div>
<div class="mall-copy">
<p class="eyebrow">Style starts here</p>
<h2>Find something that feels like you.</h2>
<p>Discover fashion, home essentials, beauty and everyday favourites — all in one place.</p>
<a class="shop-cta" href="?q=shops">Explore all shops&nbsp; →</a>
<span class="mall-pill">Shop · Eat · Spend time</span>
</div>
<div class="shopping-gallery" aria-label="Shopping inspiration">
<img class="shopping-photo" src="https://images.unsplash.com/photo-1529139574466-a303027c1d8b?auto=format&amp;fit=crop&amp;w=900&amp;q=88" alt="Person browsing a fashion collection">
<img class="shopping-photo" src="https://images.unsplash.com/photo-1521572163474-6864f9cf17ab?auto=format&amp;fit=crop&amp;w=700&amp;q=88" alt="People in fashionable outfits">
<img class="shopping-photo" src="https://images.unsplash.com/photo-1485230895905-ec40ba36b9bc?auto=format&amp;fit=crop&amp;w=700&amp;q=88" alt="Person shopping for clothing">
</div>
</div>
<div class="discover-head">
<div>
<p class="eyebrow">Shop by mood</p>
<h2>Made for your shopping list</h2>
</div>
<p>Choose a category and start browsing.</p>
</div>
</section>""",
    unsafe_allow_html=True,
)

st.markdown(
    '<div class="shop-note">More stores, more ways to find what you need.</div>',
    unsafe_allow_html=True,
)
