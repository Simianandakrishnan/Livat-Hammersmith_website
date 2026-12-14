"""Decide, page by page, whether Playwright content should replace Requests content.

Requests is the primary scraper. Browser (Playwright) text is only used when
BOTH are true:

1. it is *valid*   - real HTTP success, not an error page, long enough, and
                     (for some pages) mentions the expected name; and
2. it is *better*  - the Requests text is missing/too short, or fails the
                     name check, or the browser text is clearly longer.

Anything else keeps the Requests data untouched.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Dict, List, Tuple

import pandas as pd

import config
from combine_browser_data import clean_text  # reuse the existing text cleaner

logger = logging.getLogger(__name__)

DETAIL_FIELD_ALIASES = {
    "business_category": ("business_category", "category", "categories"),
    "business_products": ("business_products", "products", "product_list"),
    "business_services": ("business_services", "services", "service_list"),
    "business_short_description": ("business_short_description", "short_description"),
    "business_full_description": ("business_full_description", "full_description"),
    "business_opening_hours": ("business_opening_hours", "opening_hours", "hours"),
    "business_floor": ("business_floor", "floor", "location", "level"),
    "business_phone": ("business_phone", "phone", "telephone", "tel"),
    "business_website": ("business_website", "website", "web_site", "site_url"),
    "business_map_url": ("business_map_url", "map_url"),
    "business_image_url": ("business_image_url", "image_url"),
    "business_logo_url": ("business_logo_url", "logo_url"),
    "business_tags": ("business_tags", "tags", "labels"),
    "business_facebook": ("business_facebook", "facebook"),
    "business_x": ("business_x", "x", "twitter"),
    "business_instagram": ("business_instagram", "instagram"),
    "business_pinterest": ("business_pinterest", "pinterest"),
    "business_youtube": ("business_youtube", "youtube"),
}


def _required_terms(title: str) -> Tuple[str, ...]:
    return config.REQUIRED_TERMS_BY_TITLE.get(str(title).strip().casefold(), ())


def _mentions(text: str, terms: Tuple[str, ...]) -> bool:
    lowered = text.casefold()
    return any(term in lowered for term in terms)


def validate_browser_record(title: str, content: str, status_code=None) -> Tuple[bool, str]:
    """Return ``(is_valid, reason)`` for one browser-scraped page."""
    text = str(content or "").strip()

    if status_code not in (None, "") and not pd.isna(status_code):
        try:
            if not 200 <= int(float(status_code)) < 300:
                return False, f"HTTP status {status_code}"
        except (TypeError, ValueError):
            return False, f"unreadable HTTP status {status_code!r}"

    if len(text) < config.MIN_CONTENT_CHARS:
        return False, f"too short ({len(text)} chars)"

    lowered = text.casefold()
    for marker in config.ERROR_PAGE_MARKERS:
        if marker in lowered:
            return False, "looks like an error page"

    terms = _required_terms(title)
    if terms and not _mentions(text, terms):
        return False, "expected name missing from content"

    return True, "valid"


def is_browser_better(title: str, requests_content: str, browser_content: str) -> Tuple[bool, str]:
    """Return ``(is_better, reason)`` comparing browser text with Requests text."""
    old = str(requests_content or "").strip()
    new = str(browser_content or "").strip()

    if len(old) < config.MIN_CONTENT_CHARS:
        return True, "Requests content missing or too short"

    terms = _required_terms(title)
    if terms and not _mentions(old, terms) and _mentions(new, terms):
        return True, "only the browser content contains the expected name"

    if len(new) >= len(old) * config.BROWSER_MIN_GAIN_RATIO:
        return True, f"browser content is longer ({len(new)} vs {len(old)} chars)"

    return False, "Requests content is as complete"


def attach_browser_details(
    search_df: pd.DataFrame,
    browser_df: pd.DataFrame,
) -> pd.DataFrame:
    """Attach validated browser metadata without changing search text or ranking."""
    result = search_df.copy()
    if browser_df is None or browser_df.empty:
        return result

    required = {"url", "content"}
    if not required.issubset(browser_df.columns):
        logger.warning(
            "Browser data lacks columns %s; ignoring its business details.",
            required - set(browser_df.columns),
        )
        return result
    if "url" not in result.columns:
        return result

    result["url"] = result["url"].astype(str).str.strip()
    index_by_url = {url: idx for idx, url in result["url"].items()}

    for _, row in browser_df.fillna("").iterrows():
        url = str(row.get("url", "")).strip()
        if url not in index_by_url:
            continue

        title = str(row.get("title", "")) or url.rstrip("/").split("/")[-1]
        browser_text = clean_text(row.get("content", ""))
        valid, _ = validate_browser_record(title, browser_text, row.get("status_code"))
        if not valid:
            continue

        idx = index_by_url[url]
        if "business_detail_content" not in result.columns:
            result["business_detail_content"] = ""
        result.at[idx, "business_detail_content"] = browser_text

        for target, aliases in DETAIL_FIELD_ALIASES.items():
            value = next(
                (
                    str(row.get(alias, "")).strip()
                    for alias in aliases
                    if str(row.get(alias, "")).strip().lower() not in {"", "nan", "none"}
                ),
                "",
            )
            if value:
                if target not in result.columns:
                    result[target] = ""
                result.at[idx, target] = value

    return result


def merge_browser_content(
    search_df: pd.DataFrame,
    browser_df: pd.DataFrame,
) -> Tuple[pd.DataFrame, List[Dict[str, str]]]:
    """Return a copy of ``search_df`` with better browser content applied.

    ``search_df`` needs title/url/content. ``browser_df`` needs url/content
    (title and status_code optional). Rows are never added or removed. Search
    text changes only when browser text passes the existing "better" rule;
    validated browser metadata is kept separately for detail views.
    """
    result = attach_browser_details(search_df, browser_df)
    report: List[Dict[str, str]] = []

    if browser_df is None or browser_df.empty:
        return result, report

    required = {"url", "content"}
    if not required.issubset(browser_df.columns):
        logger.warning("Browser data lacks columns %s; ignoring it.", required - set(browser_df.columns))
        return result, report

    result["url"] = result["url"].astype(str).str.strip()
    result["content"] = result["content"].fillna("").astype(str)
    index_by_url = {url: idx for idx, url in result["url"].items()}

    for _, row in browser_df.fillna("").iterrows():
        url = str(row["url"]).strip()
        title = str(row.get("title", "")) or url.rstrip("/").split("/")[-1]
        entry = {"url": url, "title": title}

        if url not in index_by_url:
            report.append({**entry, "action": "kept", "reason": "URL not in Requests data"})
            continue

        browser_text = clean_text(row["content"])
        valid, reason = validate_browser_record(title, browser_text, row.get("status_code"))
        if not valid:
            report.append({**entry, "action": "kept", "reason": f"browser rejected: {reason}"})
            continue

        idx = index_by_url[url]
        better, reason = is_browser_better(title, result.at[idx, "content"], browser_text)
        details_captured = bool(browser_text)
        if better:
            result.at[idx, "content"] = browser_text
            # The text passed validation, so the earlier "needs verification"
            # flag (set by prepare_search_data.py) no longer applies.
            if "content_status" in result.columns:
                result.at[idx, "content_status"] = "Available"
            report.append({
                **entry,
                "action": "replaced",
                "reason": reason,
                "details_captured": details_captured,
            })
        else:
            report.append({
                **entry,
                "action": "kept",
                "reason": reason,
                "details_captured": details_captured,
            })

    return result, report


def merge_files(search_csv: Path, browser_csv: Path, output_csv: Path) -> List[Dict[str, str]]:
    """File-level wrapper used by the pipeline. Writes ``output_csv``."""
    search_df = pd.read_csv(search_csv).fillna("")
    browser_df = pd.read_csv(browser_csv).fillna("")
    merged, report = merge_browser_content(search_df, browser_df)
    merged.to_csv(output_csv, index=False, encoding="utf-8-sig")
    return report