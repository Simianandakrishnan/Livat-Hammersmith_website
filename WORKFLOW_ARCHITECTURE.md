# Livat Hammersmith — Workflow Architecture

## System overview

```mermaid
flowchart LR
    Visitor[Visitor] --> Home["Next.js / React homepage"]
    Home -->|GET /api/homepage, /api/listings| HomeAPI
    Home -->|GET /api/suggest| SuggestAPI
    Home -->|GET /api/search or /api/smart-search| SearchAPI
    Home -->|GET /api/click| ClickAPI

    subgraph Frontend["Frontend — frontend/app/page.tsx"]
        Home
        Cards["Homepage, categories, search results"]
    end

    subgraph Backend["Backend — FastAPI / app.py"]
        HomeAPI["Homepage and listing APIs"]
        SuggestAPI["Autocomplete API"]
        SearchAPI["Standard and Smart Search APIs"]
        ClickAPI["Validated listing redirect"]
        Directory["CSV listing data loaded at startup"]
    end

    CSV[("livli_search_data_clean.csv")] --> Directory
    Directory --> HomeAPI
    Directory --> SuggestAPI
    Directory --> SearchAPI

    subgraph SearchLogic["Python search — search_engine.py"]
        Prefix["Title-prefix autocomplete"]
        Keyword["Keyword ranking + fuzzy spelling"]
        Smart["Intent filtering + fuzzy / TF-IDF / semantic ranking"]
        Embeddings[("Embedding cache")]
    end

    SuggestAPI --> Prefix
    SearchAPI --> Keyword
    SearchAPI --> Smart
    Smart <--> Embeddings

    HomeAPI -->|Homepage JSON| Cards
    Prefix -->|All matching prefix suggestions| Home
    Keyword -->|Ranked results| Home
    Smart -->|Relevant fuzzy matches| Home
    ClickAPI -->|Open listing| Livat["Livat Hammersmith listing"]
```

## Homepage and category browsing

1. FastAPI loads `livli_search_data_clean.csv` at startup.
2. The homepage requests `GET /api/homepage` for the banner, categories,
   featured shops, restaurants, offers, and events.
3. Selecting a category requests `GET /api/listings?category=...`.
4. Homepage and listing content comes from the CSV; restart the API after
   updating that file.

## Search

1. As the visitor types, `GET /api/suggest?q=...` returns all matching title
   prefixes. Single-letter input is supported, and the Smart Search option is
   shown at the end of the suggestion list.
2. Normal search uses `GET /api/search?q=...` for keyword ranking and fuzzy
   spelling/category suggestions.
3. Smart Search uses `GET /api/smart-search?q=...` for intent filtering and
   fuzzy, TF-IDF, and semantic ranking.
4. Selecting a result opens its Livat listing through the validated
   `GET /api/click` endpoint.

## Fuzzy matching

- Typo intent matching uses `difflib.get_close_matches`.
- Spelling suggestions compare query and listing text using `SequenceMatcher`.
- Smart ranking uses RapidFuzz `WRatio` when available, with
  `SequenceMatcher` as its fallback.
- A typo such as `pizaa` is matched to relevant food listings.
