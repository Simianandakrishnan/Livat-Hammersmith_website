# Livat Hammersmith backend

This folder contains the standalone FastAPI backend, scraper and refresh pipeline,
search data, and backend tests. The Next.js frontend remains in the repository's
`frontend/` folder and is not changed by the API.

## Run the API

From the repository root:

```powershell
cd backend
python -m pip install -r requirements-backend.txt
uvicorn app.main:app --reload --port 8000
```

The semantic model loads the first time Smart Search is used. While it loads,
Smart Search immediately returns TF-IDF and fuzzy-ranked results and marks the
response with `"pending": true`. The semantic component is added on later
requests when ready.

## Endpoints

- `GET /health` — data-file and semantic-model status.
- `GET /search?q=coffee&mode=normal&limit=24` — keyword search.
- `GET /search?q=coffee&mode=smart&limit=24` — hybrid Smart Search.
- `POST /search` — accepts `{"query":"coffee","mode":"smart","limit":24}`.
- `GET /docs` — interactive OpenAPI documentation.

Search responses include `query`, `resultCount`, `results`, and `suggestions`.
Each result provides the fields used by the React/Next.js listing cards:
`title`, `category`, `url`, `description`, `content`, `imageUrl`, `labels`, and
`active`. The API allows browser requests from `http://localhost:3000` and
`http://127.0.0.1:3000` (Next.js / Create React App) and
`http://localhost:5173` / `http://127.0.0.1:5173` (Vite) by default. Set
`LIVAT_CORS_ORIGINS` to a comma-separated list of exact origins for a deployed
frontend.

## Refresh backend CSVs

The repository's GitHub Actions workflow runs the safe refresh pipeline every
five hours and commits changed CSVs plus the shop image map under this
directory. The map contains verified logo URLs and collected storefront photo
URLs; the API serves the photo when available, otherwise the logo, through
`imageUrl`. You can also run the refresh steps manually:

```powershell
python refresh_pipeline.py --no-browser
python shop_logos.py
```

Refresh logs and status are written to `search_logs/refresh.log` and
`search_logs/refresh_status.json`; the Windows wrapper also writes
`search_logs/scheduler_run.log`.

## Tests

```powershell
python -m pip install -r requirements-backend-dev.txt
python -m unittest discover -s tests -t . -v
```
