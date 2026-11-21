"""FastAPI application for the Livat Hammersmith search frontend."""

import os
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse

import search_engine as engine

app = FastAPI(title="Livat Hammersmith Search API", version="1.0.0")
frontend_origins = [
    origin.strip().rstrip("/")
    for origin in os.getenv(
        "FRONTEND_ORIGIN",
        "http://localhost:3000,http://127.0.0.1:3000",
    ).split(",")
    if origin.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=frontend_origins,
    allow_credentials=False,
    allow_methods=["GET"],
    allow_headers=["*"],
)

directory = engine.load_directory()


def serialize_page(row):
    title = engine.title_of(row)
    category = engine.main_category(row)
    image_url = str(row.get("image_url", "")).strip()
    return {
        "title": title,
        "category": category,
        "url": engine.get_page_url(row),
        "description": engine.description_of(row),
        "imageUrl": image_url or engine.image_for(title, category),
        "location": str(row.get("location", "")).strip(),
    }


def serialize_homepage_item(row, kind, position, featured=False):
    page = serialize_page(row)
    path = urlparse(page["url"]).path.rstrip("/")
    return {
        **page,
        "id": page["url"],
        "kind": kind,
        "slug": path.rsplit("/", 1)[-1],
        "subtitle": "",
        "featured": featured,
        "startsAt": "",
        "endsAt": "",
        "sortOrder": position,
        "active": True,
        "source": "csv",
        "deleted": False,
    }


def directory_items():
    featured_counts = {}
    items = []
    for position, (_, row) in enumerate(directory.iterrows()):
        category = engine.main_category(row)
        featured_count = featured_counts.get(category, 0)
        featured = category in {"Shops", "Food & Drink"} and featured_count < 3
        items.append(serialize_homepage_item(row, "listing", position, featured))
        featured_counts[category] = featured_count + 1
    return items


@app.get("/api/health")
def health():
    return {"status": "ok", "pages": len(directory)}


@app.get("/api/homepage")
def homepage():
    listings = directory_items()
    shops = [item for item in listings if item["category"] == "Shops"]
    restaurants = [item for item in listings if item["category"] == "Food & Drink"]
    popularity = engine.click_counts()
    restaurants.sort(key=lambda item: (-popularity.get(item["url"], 0), item["title"].casefold()))
    featured_shops = [item for item in shops if item["featured"]] or shops[:4]

    offers = []
    events = []
    for position, (_, row) in enumerate(directory.iterrows()):
        item = serialize_homepage_item(row, "offer", position)
        path = urlparse(item["url"]).path.lower()
        if "/offers" in path:
            offers.append(item)
        elif any(part in path for part in ("/events", "/whats-on", "/what-is-on")):
            item["kind"] = "event"
            events.append(item)

    categories = [
        {
            "id": f"category-{index}",
            "kind": "category",
            "slug": title.casefold().replace(" & ", "-").replace(" ", "-"),
            "title": title,
            "category": "",
            "subtitle": subtitle,
            "description": subtitle,
            "imageUrl": "",
            "url": "",
            "location": "",
            "featured": False,
            "startsAt": "",
            "endsAt": "",
            "sortOrder": index - 1,
            "active": True,
            "source": "seed",
            "deleted": False,
        }
        for index, (title, subtitle) in enumerate(
            (
                ("Shops", "Fashion, home and everyday finds"),
                ("Food & Drink", "Coffee, restaurants and a little treat"),
                ("Services", "Useful things, all in one place"),
                ("Offers & Events", "See what is happening at Livat"),
            ),
            start=1,
        )
    ]
    return {
        "banners": [
            {
                "id": "homepage-banner",
                "kind": "banner",
                "slug": "homepage",
                "title": "Good things are closer than you think.",
                "category": "",
                "subtitle": "YOUR DAY, YOUR WAY",
                "description": "Find shops, great food and useful services at Livat Hammersmith.",
                "imageUrl": "",
                "url": "",
                "location": "",
                "featured": False,
                "startsAt": "",
                "endsAt": "",
                "sortOrder": 0,
                "active": True,
                "source": "seed",
                "deleted": False,
            }
        ],
        "categories": categories,
        "featuredShops": featured_shops[:4],
        "popularRestaurants": restaurants[:4],
        "offers": offers[:8],
        "events": events[:8],
    }


@app.get("/api/listings")
def listings(category: str = Query(default="", max_length=100)):
    results = directory_items()
    if category.strip():
        normalized = category.strip().casefold()
        results = [item for item in results if item["category"].casefold() == normalized]
    return {"results": results}


@app.get("/api/suggest")
def suggest(q: str = Query(min_length=1, max_length=120)):
    matches = engine.autocomplete_data(directory, q)
    return {"query": q, "results": [serialize_page(row) for _, row in matches.iterrows()]}

@app.get("/api/search")
def search(q: str = Query(min_length=1, max_length=120)):
    response = engine.search_with_suggestions(directory, q)
    payload = engine.suggestions_payload(response)
    payload["results"] = [
        serialize_page(row) for _, row in response["results"].head(32).iterrows()
    ]
    for item in payload["suggestions"]["items"]:
        match = directory[directory["url"] == item["url"]]
        item["imageUrl"] = (
            serialize_page(match.iloc[0])["imageUrl"]
            if not match.empty
            else engine.image_for(item["title"], item["category"])
        )

    if payload["resultCount"] == 0:
        engine.log_event("search_no_results", query=q)
    if payload["suggestions"]["triggered"]:
        engine.log_event(
            "suggestions_triggered",
            query=q,
            resultCount=payload["resultCount"],
            topScore=payload["topScore"],
            tiersUsed=payload["tiersUsed"],
            correctedQuery=payload["suggestions"]["correctedQuery"],
        )
        for position, item in enumerate(payload["suggestions"]["items"], start=1):
            engine.log_event(
                "suggestion_impression",
                query=q,
                url=item["url"],
                reason=item["reason"],
                tier=item["tier"],
                position=position,
            )
    return payload


@app.get("/api/smart-search")
def smart_search(q: str = Query(min_length=1, max_length=120)):
    results, note, pending = engine.ai_search(directory, q)
    return {
        "query": q,
        "note": note,
        "pending": pending,
        "results": [serialize_page(row) for _, row in results.head(32).iterrows()],
    }


@app.get("/api/click")
def suggestion_click(
    url: str = Query(min_length=1, max_length=2048),
    q: str = Query(default="", max_length=120),
    reason: str = Query(default="", max_length=40),
    tier: int = Query(default=0, ge=0, le=6),
):
    target = urlparse(url)
    allowed_host = urlparse(engine.SITE_URL).hostname
    if (
        target.scheme != "https"
        or target.hostname != allowed_host
        or target.port not in (None, 443)
        or target.username
        or target.password
    ):
        raise HTTPException(status_code=400, detail="That link is not allowed.")

    engine.log_event(
        "suggestion_click", url=url, query=q, reason=reason, tier=str(tier)
    )
    return RedirectResponse(url=url, status_code=303)
