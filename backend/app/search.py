"""Search functions copied and adapted from the original Streamlit app."""

from __future__ import annotations

import hashlib
import logging
import re
import threading
from difflib import SequenceMatcher
from typing import Any, Sequence

import numpy as np
import pandas as pd

import cache_manager
import config

logger = logging.getLogger(__name__)

try:
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.metrics.pairwise import cosine_similarity
except ImportError as error:  # requirements-backend.txt installs scikit-learn
    raise RuntimeError("scikit-learn is required for hybrid search") from error

try:
    from rapidfuzz import fuzz as _rf_fuzz
except ImportError:
    _rf_fuzz = None


def norm(value: Any) -> str:
    """Convert text into lowercase searchable words."""
    text = str(value).lower().replace("'", "").replace("\u2019", "")
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def title_of(row: Any) -> str:
    title = str(row.get("title", "")).strip()
    if title:
        return title
    return str(row.get("url", "")).rstrip("/").split("/")[-1].replace("-", " ").title()


def main_category(row: Any) -> str:
    url = str(row.get("url", "")).lower()
    title = norm(title_of(row))

    if any(path in url for path in ("/eat-and-drink/", "/restaurants/", "/food-and-drink/")):
        return "Food & Drink"
    if any(path in url for path in ("/offers", "/events", "/whats-on", "/what-s-on")):
        return "Offers & Events"
    if "/news" in url:
        return "News"
    if "/services/" in url or "/service/" in url:
        return "Services"
    if "/shops/" in url:
        return "Shops"
    if any(name in title for name in ("costa coffee", "wasabi", "chamber 9", "ikea restaurant")):
        return "Food & Drink"
    return "Shops"


def page_text(row: Any) -> str:
    content = re.sub(r"\s+", " ", str(row.get("content", ""))).strip()[:500]
    return f"{title_of(row)}. {main_category(row)}. {content}"


def search_data(
    data: pd.DataFrame, query: str, return_scores: bool = False
) -> pd.DataFrame:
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

    def has(series: pd.Series, text: str) -> pd.Series:
        if len(text.replace(" ", "")) <= 3:
            return series.str.contains(r"(?:^| )" + re.escape(text), na=False)
        return series.str.contains(re.escape(text), na=False)

    in_title = has(scored["_title"], q)
    scored.loc[in_title, "_score"] += 100
    scored.loc[scored["_title"].str.startswith(q, na=False), "_score"] += 40
    scored.loc[has(scored["_url"], q), "_score"] += 15

    if len(q.replace(" ", "")) >= 3:
        scored.loc[has(scored["_content"], q), "_score"] += 2

    for term in q.split():
        if len(term) < 2:
            continue
        scored.loc[has(scored["_title"], term), "_score"] += 8
        scored.loc[has(scored["_url"], term), "_score"] += 4

    results = scored[scored["_score"] > 0].copy()
    if results.empty:
        return data.iloc[0:0].copy()

    results = results.sort_values(by=["_score", "title"], ascending=[False, True])
    drop = ["_title", "_url", "_content"] + ([] if return_scores else ["_score"])
    return results.drop(columns=drop, errors="ignore")


def _build_encoder():
    """Load the sentence-transformer encoder used by the original app."""
    try:
        from sentence_transformers import SentenceTransformer

        model = SentenceTransformer("all-MiniLM-L6-v2")

        def encode(texts: Sequence[str]) -> np.ndarray:
            return np.asarray(
                model.encode(
                    list(texts), normalize_embeddings=True, show_progress_bar=False
                ),
                dtype="float32",
            )

        return encode, "all-MiniLM-L6-v2"
    except Exception:
        logger.exception("Could not load the semantic search model.")
        return None, ""


def _warmup_worker(state: dict[str, Any], texts: tuple[str, ...], key: str) -> None:
    try:
        encode, name = state["encode"], state["model_name"]
        if encode is None:
            encode, name = _build_encoder()
        if encode is None:
            with state["lock"]:
                if state["started_key"] == key:
                    state["failed"] = True
                    state["error"] = "Semantic model could not be loaded."
            return

        embeddings = cache_manager.load_or_build_embeddings(
            texts, key, name, encode, config.CACHE_DIR
        )
        with state["lock"]:
            if state["started_key"] != key:
                return
            state["encode"] = encode
            state["model_name"] = name
            state["doc_emb"] = embeddings
            state["key"] = key
            state["failed"] = False
            state["error"] = None
            state["ready"] = True
    except Exception as error:
        logger.exception("Semantic search warm-up failed.")
        with state["lock"]:
            if state["started_key"] == key:
                state["failed"] = True
                state["error"] = str(error)


def texts_key(texts: Sequence[str]) -> str:
    return hashlib.md5("\n".join(texts).encode("utf-8")).hexdigest()[:12]


def start_warmup(texts: Sequence[str]) -> None:
    """Load document embeddings once, asynchronously, for the current corpus."""
    state = cache_manager.process_state()
    texts = tuple(texts)
    key = texts_key(texts)
    with state["lock"]:
        if state.get("started_key") == key:
            return
        state["started"] = True
        state["started_key"] = key
        state["ready"] = False
        state["failed"] = False
        state["error"] = None
    threading.Thread(
        target=_warmup_worker,
        args=(state, texts, key),
        daemon=True,
    ).start()


def build_tfidf_index(texts: Sequence[str]) -> dict[str, Any]:
    """Build and cache word- and character-level TF-IDF matrices."""
    state = cache_manager.process_state()
    key = texts_key(texts)
    with state["lock"]:
        if state.get("tfidf_key") == key and state.get("tfidf_index") is not None:
            return state["tfidf_index"]

    index: dict[str, Any] = {"word": None, "char": None, "wm": None, "cm": None}
    try:
        index["word"] = TfidfVectorizer(
            stop_words="english", ngram_range=(1, 2), sublinear_tf=True
        )
        index["wm"] = index["word"].fit_transform(texts)
        index["char"] = TfidfVectorizer(
            analyzer="char_wb", ngram_range=(2, 4), sublinear_tf=True
        )
        index["cm"] = index["char"].fit_transform(texts)
    except ValueError as error:
        logger.warning("TF-IDF index could not be built; using fuzzy matching: %s", error)
        return index

    with state["lock"]:
        state["tfidf_key"] = key
        state["tfidf_index"] = index
    return index


def _fuzzy_score(query: str, title: str) -> float:
    q, normalized_title = norm(query), norm(title)
    if _rf_fuzz is not None:
        return _rf_fuzz.WRatio(q, normalized_title) / 100.0
    return SequenceMatcher(None, q, normalized_title).ratio()


def _unit(values: Sequence[float]) -> list[float]:
    top = max(values) if values else 0
    return [value / top if top > 0 else 0.0 for value in values]


def ai_search(
    frame: pd.DataFrame, query: str, limit: int = 24
) -> tuple[pd.DataFrame, str, bool]:
    """Rank with semantic embeddings, TF-IDF word/character n-grams, and fuzzy title matching."""
    if frame.empty or not query.strip():
        return frame.iloc[0:0].copy(), "", False

    frame = frame.reset_index(drop=True)
    texts = tuple(page_text(row) for _, row in frame.iterrows())
    state = cache_manager.process_state()
    start_warmup(texts)

    short_query = norm(query)
    if 0 < len(short_query.replace(" ", "")) <= 2:
        names = frame["title"].map(norm)
        starts = names.str.startswith(short_query)
        word_starts = names.map(
            lambda name: any(word.startswith(short_query) for word in name.split())
        )
        matched = frame[word_starts].copy()
        matched["_first"] = (~starts[word_starts]).astype(int)
        matched = matched.sort_values(["_first", "title"]).drop(columns=["_first"])
        return (
            matched.head(limit),
            f'Showing pages whose name starts with "{query.strip()}".',
            False,
        )

    parts: list[list[float]] = []
    weights: list[float] = []
    used: list[str] = []
    pending = False

    if state["ready"] and state["doc_emb"] is not None and state["key"] == texts_key(texts):
        query_vector = state["encode"]([query])[0]
        similarities = (state["doc_emb"] @ query_vector).clip(min=0)
        parts.append(_unit(list(similarities)))
        weights.append(0.5)
        used.append("semantic embeddings")
    elif not state["failed"] and not state["ready"]:
        pending = True

    index = build_tfidf_index(texts)
    if index["wm"] is not None:
        word_similarity = cosine_similarity(
            index["word"].transform([query]), index["wm"]
        )[0]
        char_similarity = cosine_similarity(
            index["char"].transform([query]), index["cm"]
        )[0]
        parts.append(_unit(list(0.6 * word_similarity + 0.4 * char_similarity)))
        weights.append(0.3)
        used.append("TF-IDF")

    parts.append(_unit([_fuzzy_score(query, title_of(row)) for _, row in frame.iterrows()]))
    weights.append(0.2)
    used.append("fuzzy matching")

    total_weight = sum(weights)
    final_scores = [
        sum(weight * part[index] for weight, part in zip(weights, parts)) / total_weight
        for index in range(len(frame))
    ]
    ranked = frame.assign(_ai=final_scores).sort_values("_ai", ascending=False)
    ranked = ranked[ranked["_ai"] > 0.15].head(limit)
    note = "Ranked using " + " + ".join(used) + "."
    return ranked.drop(columns=["_ai"]), note, pending
