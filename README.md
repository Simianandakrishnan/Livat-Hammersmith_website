# Livat Hammersmith

The project is a standalone Next.js homepage. It does not need a Python API,
database, or backend service. Homepage listings are bundled from
`frontend/data/listings.json`, and autocomplete, standard search, and fuzzy
Smart Search run in the browser.

## Run locally

From the `frontend` folder:

```powershell
npm install
npm run dev
```

Open `http://localhost:3000`.

To produce a static website for hosting:

```powershell
npm run build
```

The export is written to `frontend/out`. Update `frontend/data/listings.json`
to change the site content; rebuild the site to publish the changes.

## Search behavior

- Autocomplete returns all listing titles that begin with the typed letters,
  including a single letter.
- Smart Search uses fuzzy matching and category intent, so a typo such as
  `pizaa` can find relevant food and drink listings.
- Results are shopping-centre listings, not individual product inventory.
