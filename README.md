# Livat Hammersmith Search

The Streamlit and Admin interfaces have been removed. The project now has one
Next.js homepage backed by FastAPI. Python loads the scraped CSV and provides
autocomplete, standard search, fuzzy matching, and Smart Search.

## Run locally

1. Install the Python dependencies from this folder:

   ```powershell
   py -3 -m pip install -r requirements.txt
   ```

2. From the `frontend` folder, install the frontend packages and start both
   the API and frontend together:

   ```powershell
   cd frontend
   npm install
   npm run dev
   ```

   This starts FastAPI at `http://localhost:8000` and Next.js at
   `http://localhost:3000`. Keep the terminal open while using the app.
   The interactive API docs are at `http://localhost:8000/docs`.

   Open `http://localhost:3000`. If the API uses a different address, set
   `NEXT_PUBLIC_API_URL` in `frontend/.env.local`. Set `FRONTEND_ORIGIN` for the
   API if the frontend is served from a different origin. Separate multiple
   allowed origins with commas.

## API endpoints

- `GET /api/health` — API and loaded page count.
- `GET /api/homepage` — banners, categories, featured shops, popular restaurants,
  offers, and events.
- `GET /api/listings?category=...` — CSV listings filtered by category.
- `GET /api/suggest?q=...` — short autocomplete results.
- `GET /api/search?q=...` — keyword results plus spelling/category suggestions.
- `GET /api/smart-search?q=...` — semantic, TF-IDF and fuzzy-ranked results.
- `GET /api/click?url=...` — validated suggestion click-through and redirect.

The API reads `livli_search_data_clean.csv` from this project folder when it
starts. If you update the CSV, restart the API to load the new listings. The AI
model loads on the first Smart Search request and returns quick results while
its semantic encoder warms up.
