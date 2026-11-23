# Livat Hammersmith — Frontend Workflow

```mermaid
flowchart LR
    Visitor[Visitor] --> Home["Next.js homepage"]
    Catalog[("frontend/data/listings.json")] --> Homepage["Homepage sections and categories"]
    Catalog --> Search["Browser-side search"]
    Home --> Homepage
    Home --> Autocomplete["Title-prefix autocomplete"]
    Home --> Search
    Search --> Standard["Keyword matching"]
    Search --> Smart["Fuzzy matching and category intent"]
    Standard --> Results["Search result cards"]
    Smart --> Results
    Autocomplete --> Dropdown["All matching titles + Smart Search button"]
    Homepage --> Cards["Featured shops, restaurants, offers, events"]
    Results --> Livat["Livat Hammersmith listing"]
    Cards --> Livat
```

The site is a static Next.js export with no Python API or database connection.
Autocomplete, standard search, fuzzy Smart Search, category browsing, and the
homepage all use the catalog bundled with the frontend. Update
`frontend/data/listings.json` and rebuild to publish catalog changes.
