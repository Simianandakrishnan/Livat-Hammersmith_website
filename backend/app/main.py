"""FastAPI endpoints for Livat Hammersmith search."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Literal, Optional, cast

import pandas as pd
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

import cache_manager
import shop_logos
from app.search import ai_search, main_category, search_data, title_of

DATA_FILE = Path(__file__).resolve().parents[1] / "livli_search_data_clean.csv"
REQUIRED_COLUMNS = {"title", "url", "content"}
INACTIVE_STATUSES = {"error", "failed", "not_found", "404", "empty", "inactive", "closed"}


class SearchResult(BaseModel):
    title: str
    category: str
    url: str
    description: str
    content: str
    imageUrl: str = ""
    logoUrl: str = ""
    labels: str = ""
    shopCategories: list[str] = Field(default_factory=list)
    active: bool = True


class Suggestions(BaseModel):
    triggered: bool = False
    correctedQuery: Optional[str] = None
    items: list[SearchResult] = Field(default_factory=list)


class SearchResponse(BaseModel):
    query: str
    resultCount: int
    results: list[SearchResult]
    suggestions: Suggestions
    mode: Literal["normal", "smart"]
    note: str = ""
    pending: bool = False


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=200)
    mode: Literal["normal", "smart"] = "normal"
    limit: int = Field(default=24, ge=1, le=100)


def _read_search_csv() -> pd.DataFrame:
    if not DATA_FILE.is_file():
        raise FileNotFoundError(f"Search data file not found: {DATA_FILE}")
    data = pd.read_csv(DATA_FILE).fillna("")
    missing = REQUIRED_COLUMNS - set(data.columns)
    if missing:
        raise ValueError(f"Search data is missing required columns: {sorted(missing)}")

    for column in ("title", "url", "content"):
        data[column] = data[column].astype(str)
    if "content_status" not in data.columns:
        data["content_status"] = ""
    data = data[data["title"].str.strip().ne("")]
    return data.drop_duplicates(subset=["url"], keep="first").reset_index(drop=True)


def _shop_description(content: str, title: str) -> str:
    text = re.sub(r"\s+", " ", str(content).strip())
    page_title = re.search(
        rf"{re.escape(title)}\s*\|\s*Home\b", text, flags=re.IGNORECASE
    )
    if page_title:
        text = text[:page_title.start()]

    opening_hours = re.search(r"\bOpening\s+Hours\b", text, flags=re.IGNORECASE)
    if opening_hours:
        text = text[opening_hours.end():]
    text = re.split(r"\bLivat\s+Hammersmith\b", text, maxsplit=1, flags=re.IGNORECASE)[0]
    text = re.sub(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b", " ", text)
    text = re.sub(r"\b(?:https?://|www\.)\S+", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+", " ", text).strip(" |:-")
    if text.casefold() in {"", "test", "test page"}:
        return ""
    if len(text) > 135:
        text = text[:132].rsplit(" ", 1)[0] + "..."
    return text


def _to_result(
    row: pd.Series,
    image_map: dict[str, str],
    logo_map: dict[str, str],
    description_override: Optional[str] = None,
) -> SearchResult:
    title = title_of(row)
    content = re.sub(r"\s+", " ", str(row.get("content", "")).strip())
    status = str(row.get("content_status", "")).strip().lower()
    category = main_category(row)
    if category == "Shops":
        description = (
            description_override
            if description_override is not None
            else _shop_description(content, title)
        )
    else:
        description = re.sub(r"https?://\S+", "", content).strip()
        if len(description) > 135:
            description = description[:132].rsplit(" ", 1)[0] + "..."
        if not description:
            description = "Explore this destination at Livat Hammersmith."

    labels = re.sub(r"[^a-z0-9]+", " ", f"{category} {title}".lower()).strip()
    url = str(row.get("url", "")).strip()
    logo_url = logo_map.get(shop_logos.page_key(url), "")
    image_url = shop_logos.clean_image_url(str(row.get("image_url", "")), url) or ""
    if image_url == logo_url:
        image_url = ""
    if not image_url:
        image_url = image_map.get(shop_logos.page_key(url), "")
    return SearchResult(
        title=title,
        category=category,
        url=url,
        description=description,
        content=content,
        imageUrl=image_url,
        logoUrl=logo_url,
        labels=labels,
        active=bool(title) and status not in INACTIVE_STATUSES,
    )


def _search(query: str, mode: Literal["normal", "smart"], limit: int) -> SearchResponse:
    normalized_query = query.strip()
    if not normalized_query:
        raise HTTPException(status_code=422, detail="query must not be blank")

    try:
        data = _read_search_csv()
    except (FileNotFoundError, ValueError, pd.errors.ParserError) as error:
        raise HTTPException(status_code=503, detail=str(error)) from error

    pending = False
    note = ""
    if mode == "smart":
        results, note, pending = ai_search(data, normalized_query, limit=limit)
    else:
        results = search_data(data, normalized_query).head(limit)

    image_map = shop_logos.read_photo_file()
    logo_map = shop_logos.read_logo_file()
    base_lidl = data.loc[data["title"].str.casefold().eq("lidl"), "content"]
    lidl_description = (
        _shop_description(str(base_lidl.iloc[0]), "Lidl")
        if not base_lidl.empty
        else None
    )
    items = [
        _to_result(
            row,
            image_map,
            logo_map,
            description_override=(
                lidl_description if title_of(row) == "Lidl-1" else None
            ),
        )
        for _, row in results.iterrows()
    ]
    return SearchResponse(
        query=normalized_query,
        resultCount=len(items),
        results=items,
        suggestions=Suggestions(),
        mode=mode,
        note=note,
        pending=pending,
    )


def _cors_origins() -> list[str]:
    configured = os.getenv("LIVAT_CORS_ORIGINS", "").strip()
    if configured:
        return [origin.strip() for origin in configured.split(",") if origin.strip()]
    return [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ]


app = FastAPI(
    title="Livat Hammersmith Search API",
    version="1.0.0",
    description="Search Livat Hammersmith listings using keyword or hybrid Smart Search.",
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins(),
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type"],
)


@app.get("/health")
def health() -> dict:
    try:
        data_count = len(_read_search_csv())
    except (FileNotFoundError, ValueError, pd.errors.ParserError) as error:
        raise HTTPException(status_code=503, detail=str(error)) from error

    state = cache_manager.process_state()
    return {
        "status": "ok",
        "dataLoaded": True,
        "resultCount": data_count,
        "semanticModel": {
            "started": bool(state["started"]),
            "ready": bool(state["ready"]),
            "failed": bool(state["failed"]),
            "name": state["model_name"] or None,
        },
    }


def _mode(value: str) -> Literal["normal", "smart"]:
    if value not in ("normal", "smart"):
        raise HTTPException(status_code=422, detail="mode must be 'normal' or 'smart'")
    return cast(Literal["normal", "smart"], value)


@app.get("/search", response_model=SearchResponse)
def get_search(
    q: Optional[str] = Query(default=None, min_length=1, max_length=200),
    query: Optional[str] = Query(default=None, min_length=1, max_length=200),
    mode: str = Query(default="normal"),
    limit: int = Query(default=24, ge=1, le=100),
) -> SearchResponse:
    search_query = q if q is not None else query
    if search_query is None:
        raise HTTPException(status_code=422, detail="provide a q or query parameter")
    return _search(search_query, _mode(mode), limit)


@app.post("/search", response_model=SearchResponse)
def post_search(request: SearchRequest) -> SearchResponse:
    return _search(request.query, request.mode, request.limit)
