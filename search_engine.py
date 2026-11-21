"""Search and ranking logic for the Livat Hammersmith API."""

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
from functools import lru_cache

from urllib.parse import quote, urljoin, urlparse

from zoneinfo import ZoneInfo

import numpy as np

import pandas as pd

SITE_URL = "https://preprod.livli.com/hammersmith/en"

LIVAT_LOGO_URL = (
    "https://images.ctfassets.net/vy8x7x5kxmef/"
    "27fmsyCnbniUE3l4KAgNIG/"
    "bf2879e358e7757d7f50fd8eef8f0705/livat.svg"
)

DATA_FILE = os.path.join(os.path.dirname(__file__), "livli_search_data_clean.csv")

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

LOG_FILE = os.path.join(os.path.dirname(__file__), "search_logs", "events.jsonl")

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
    """How often each URL was clicked from suggestions (used for POPULAR)."""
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
    return counts

def _img(photo_id, width=700):
    return (
        f"https://images.unsplash.com/{photo_id}"
        f"?auto=format&fit=crop&w={width}&q=85"
    )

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

def load_data():
    cols = ["title", "url", "content", "content_status"]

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
    stored_category = str(row.get("category", "")).strip()
    if stored_category:
        return stored_category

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

CACHE_DIR = os.path.join(os.path.dirname(__file__), ".ai_cache")

def page_text(row):
    content = re.sub(r"\s+", " ", str(row.get("content", ""))).strip()[:500]
    return f"{title_of(row)}. {main_category(row)}. {content}"

_AI_STATE = {
        "lock": threading.Lock(),
        "started": False,
        "ready": False,
        "failed": False,
        "warming_key": None,
        "failed_key": None,
        "encode": None,
        "model_name": "",
        "doc_emb": None,
        "key": None,
}


def ai_state():
    return _AI_STATE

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
        encode, name = _build_encoder()
        if encode is None:
            with state["lock"]:
                if state["warming_key"] == key:
                    state["failed"] = True
                    state["failed_key"] = key
                    state["warming_key"] = None
            return

        # Page embeddings are saved to disk so restarts don't recompute them.
        cache_file = os.path.join(CACHE_DIR, f"emb_{name}_{key}.npy")
        emb = None
        if os.path.exists(cache_file):
            try:
                emb = np.load(cache_file)
            except Exception:
                emb = None

        if emb is None or len(emb) != len(texts):
            emb = encode(texts)
            try:
                os.makedirs(CACHE_DIR, exist_ok=True)
                np.save(cache_file, emb)
            except Exception:
                pass

        with state["lock"]:
            if state["warming_key"] != key:
                return
            state["encode"] = encode
            state["model_name"] = name
            state["doc_emb"] = emb
            state["key"] = key
            state["ready"] = True
            state["failed"] = False
            state["failed_key"] = None
            state["warming_key"] = None
    except Exception:
        with state["lock"]:
            if state["warming_key"] == key:
                state["failed"] = True
                state["failed_key"] = key
                state["warming_key"] = None

def texts_key(texts):
    return hashlib.md5("\n".join(texts).encode("utf-8")).hexdigest()[:12]

def start_warmup(texts):
    """Load the AI model or refresh embeddings when the content changes."""
    state = ai_state()
    texts = tuple(texts)
    key = texts_key(texts)
    with state["lock"]:
        if state["ready"] and state["key"] == key:
            return
        if state["warming_key"] == key:
            return
        if state["failed"] and state["failed_key"] == key:
            return
        state["started"] = True
        state["ready"] = False
        state["failed"] = False
        state["warming_key"] = key
    threading.Thread(
        target=_warmup_worker,
        args=(state, texts, key),
        daemon=True,
    ).start()

@lru_cache(maxsize=1)
def build_tfidf_index(texts):
    """Fast classic-ML index (builds in milliseconds for a small site)."""
    index = {"word": None, "char": None, "wm": None, "cm": None}
    if HAS_SKLEARN:
        index["word"] = TfidfVectorizer(
            stop_words="english", ngram_range=(1, 2), sublinear_tf=True
        )
        index["wm"] = index["word"].fit_transform(texts)
        index["char"] = TfidfVectorizer(
            analyzer="char_wb", ngram_range=(2, 4), sublinear_tf=True
        )
        index["cm"] = index["char"].fit_transform(texts)
    return index

def _fuzzy_score(query, title):
    q, t = norm(query), norm(title)
    if _rf_fuzz is not None:
        return _rf_fuzz.WRatio(q, t) / 100.0
    return SequenceMatcher(None, q, t).ratio()

def _unit(values):
    top = max(values) if len(values) else 0
    return [v / top if top > 0 else 0.0 for v in values]


def _smart_intent_matches(frame, query):
    """Return category-matching rows for recognized product or shop intents."""
    intent = intent_match(query)
    if not intent:
        return None, None

    terms = {
        word
        for term in intent[1]
        for word in norm(term).split()
    }
    terms = _expand(terms)
    matches = [
        any(
            _word_start(norm(title_of(row)), term)
            or _word_start(page_labels(row), term)
            for term in terms
        )
        for _, row in frame.iterrows()
    ]
    return matches, intent[0]


def autocomplete_data(frame, query, limit=None):
    """Return all title-prefix matches, then category matches for recognized intent."""
    if frame.empty or not query.strip():
        return frame.iloc[0:0].copy()

    normalized_query = norm(query)
    if not normalized_query:
        return frame.iloc[0:0].copy()

    query_terms = normalized_query.split()
    title_matches = []
    for _, row in frame.iterrows():
        title_words = norm(title_of(row)).split()
        if all(any(word.startswith(term) for word in title_words) for term in query_terms):
            title_matches.append(row)

    results = []
    seen_urls = set()

    def add_rows(rows):
        for row in rows:
            url = str(row.get("url", "")).strip()
            if url not in seen_urls:
                seen_urls.add(url)
                results.append(row)

    if title_matches:
        title_matches.sort(
            key=lambda row: (
                not norm(title_of(row)).startswith(normalized_query),
                title_of(row).casefold(),
            )
        )
        add_rows(title_matches)

    intent_queries = []
    if intent_match(query):
        intent_queries.append(query)
    elif not title_matches and len(normalized_query) >= 2 and " " not in normalized_query:
        intent_queries.extend(
            sorted(
                (term for term in BRAND_CATEGORIES if term.startswith(normalized_query)),
                key=lambda term: (len(term), term),
            )
        )

    for intent_query in intent_queries:
        matches, _ = _smart_intent_matches(frame, intent_query)
        if matches is not None:
            add_rows(
                row
                for _, row in frame.loc[matches].sort_values("title").iterrows()
            )
        if limit is not None and len(results) >= limit:
            break

    if not intent_queries and not title_matches:
        return frame.iloc[0:0].copy()

    result_frame = pd.DataFrame(results)
    if limit is not None:
        result_frame = result_frame.head(limit)
    return result_frame.reset_index(drop=True)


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

    ranked = frame.assign(_ai=final)
    intent_matches, intent_label = _smart_intent_matches(ranked, query)
    if intent_matches is not None:
        ranked = ranked.loc[intent_matches].copy()
        ranked["_ai"] = _unit(list(ranked["_ai"]))

    ranked = ranked.sort_values("_ai", ascending=False)
    if intent_matches is None:
        ranked = ranked[ranked["_ai"] > 0.15]
    ranked = ranked.head(limit)

    note = "Ranked using " + " + ".join(used) + "."
    if intent_label:
        note += f" Focused on {intent_label}."
    return ranked.drop(columns=["_ai"]), note, pending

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

_register_brands("footwear shops", ["footwear", "shoes", "trainers", "sport"],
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

_register_brands('clothing shops', ['fashion', 'womenswear', 'menswear', 'childrenswear', 'clothes'],
    'menswear', 'mens wear', 'mens clothes', 'mens clothing', 'mensware', 'men clothes', 'gents', 'womenswear', 'womens wear', 'womens clothes', 'womens clothing', 'womensware', 'women clothes', 'ladies', 'ladieswear', 'dress', 'dresses', 'skirt', 'skirts', 'childrenswear', 'childrens wear', 'childrens clothes', 'childrens clothing', 'childrens cloths', 'childernswear', 'childerns clothes', 'childerns cloths', 'childernscloths', 'childrenscloths', 'childern clothes', 'kids clothes', 'kids clothing', 'kidswear', 'kids wear', 'kids', 'children', 'baby clothes', 'boys', 'girls', 'clothes', 'clothing', 'clothings', 'cloths', 'cloth', 'fashion', 'apparel', 'outfit', 'outfits', 'jeans', 'shirt', 'shirts', 'tshirt', 'jacket', 'jackets', 'trousers', 'coat', 'coats')

_register_brands('restaurants and food', ['food', 'restaurant'],
    'pizza', 'pizzas', 'burger', 'burgers', 'buger', 'burgr', 'food', 'restaurant', 'restaurants', 'eat', 'eating', 'lunch', 'dinner', 'breakfast', 'brunch', 'dessert', 'desserts', 'cake', 'cakes', 'ice cream', 'sandwich', 'sandwiches', 'chicken', 'steak', 'pasta', 'noodles', 'curry', 'kebab', 'fish and chips', 'salad', 'snack', 'snacks', 'takeaway', 'cocktail', 'cocktails', 'bar')

_register_brands('coffee shops and cafes', ['coffee', 'cafe', 'tea'],
    'tea', 'teas', 'chai', 'matcha', 'latte', 'cappuccino', 'espresso', 'hot drink', 'hot drinks', 'bubble tea', 'cafe', 'cafes', 'coffee', 'coffees', 'caffeine', 'bakery', 'pastry', 'pastries')

_register_brands('footwear shops', ['footwear', 'shoes', 'trainers', 'sport'],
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


def load_directory():
    data = load_data()
    if data.empty:
        return data.copy()
    return data[data.apply(is_directory_page, axis=1)].copy()
