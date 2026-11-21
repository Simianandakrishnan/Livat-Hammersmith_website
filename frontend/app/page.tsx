"use client";

import { FormEvent, KeyboardEvent, useEffect, useState } from "react";

const API_URL = (
  process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000"
).replace(/\/$/, "");

type Page = {
  title: string;
  category: string;
  url: string;
  description: string;
  imageUrl: string;
  location?: string;
  reason?: string;
  tier?: number;
};

type ContentItem = Page & {
  id: string;
  kind: string;
  slug: string;
  subtitle: string;
  featured: boolean;
  startsAt: string;
  endsAt: string;
};

type Homepage = {
  banners: ContentItem[];
  categories: ContentItem[];
  featuredShops: ContentItem[];
  popularRestaurants: ContentItem[];
  offers: ContentItem[];
  events: ContentItem[];
};

type SearchResults = {
  query: string;
  resultCount: number;
  results: Page[];
  suggestions: {
    triggered: boolean;
    correctedQuery: string | null;
    items: Page[];
  };
};

type SmartResults = {
  note: string;
  pending: boolean;
  results: Page[];
};

type SuggestResults = {
  results: Page[];
};

function ResultCard({ page, href = page.url }: { page: Page; href?: string }) {
  return (
    <article className="result-card">
      <a className="result-image-link" href={href} rel="noreferrer" target="_blank">
        {page.imageUrl ? (
          <img alt="" className="result-image" src={page.imageUrl} />
        ) : (
          <span className="result-image-placeholder" aria-hidden="true">Livat</span>
        )}
        <span className="category-pill">{page.category}</span>
      </a>
      <div className="result-copy">
        <h3>{page.title}</h3>
        <p>{page.description}</p>
        {page.location && <small className="card-location">{page.location}</small>}
        <a className="details-link" href={href} rel="noreferrer" target="_blank">
          View details <span aria-hidden="true">↗</span>
        </a>
      </div>
    </article>
  );
}

export default function Home() {
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(false);
  const [suggestions, setSuggestions] = useState<Page[]>([]);
  const [suggestionError, setSuggestionError] = useState("");
  const [searchResults, setSearchResults] = useState<SearchResults | null>(null);
  const [smartResults, setSmartResults] = useState<SmartResults | null>(null);
  const [mode, setMode] = useState<"search" | "smart">("search");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [homepage, setHomepage] = useState<Homepage | null>(null);
  const [homepageError, setHomepageError] = useState("");
  const [activeBanner, setActiveBanner] = useState(0);
  const [selectedCategory, setSelectedCategory] = useState("");
  const [categoryListings, setCategoryListings] = useState<ContentItem[]>([]);
  const [categoryLoading, setCategoryLoading] = useState(false);
  const [categoryError, setCategoryError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    fetch(`${API_URL}/api/homepage`, { signal: controller.signal })
      .then(async (response) => {
        if (!response.ok) throw new Error("Homepage content could not be loaded.");
        return (await response.json()) as Homepage;
      })
      .then((content) => {
        setHomepage(content);
        setHomepageError("");
      })
      .catch((requestError) => {
        if (requestError instanceof DOMException && requestError.name === "AbortError") {
          return;
        }
        setHomepageError(
          requestError instanceof Error
            ? requestError.message
            : "Homepage content could not be loaded.",
        );
      });
    return () => controller.abort();
  }, []);

  useEffect(() => {
    if (homepage?.banners.length && homepage.banners.length > 1) {
      const timer = window.setInterval(() => {
        setActiveBanner((current) => (current + 1) % homepage.banners.length);
      }, 6000);
      return () => window.clearInterval(timer);
    }
  }, [homepage?.banners.length]);

  useEffect(() => {
    if (!selectedCategory) {
      setCategoryListings([]);
      return;
    }
    const controller = new AbortController();
    setCategoryLoading(true);
    setCategoryError("");
    fetch(
      `${API_URL}/api/listings?category=${encodeURIComponent(selectedCategory)}`,
      { signal: controller.signal },
    )
      .then(async (response) => {
        if (!response.ok) throw new Error("Listings could not be loaded.");
        return (await response.json()) as { results: ContentItem[] };
      })
      .then((payload) => setCategoryListings(payload.results))
      .catch((requestError) => {
        if (requestError instanceof DOMException && requestError.name === "AbortError") {
          return;
        }
        setCategoryError(
          requestError instanceof Error
            ? requestError.message
            : "Listings could not be loaded.",
        );
      })
      .finally(() => {
        if (!controller.signal.aborted) setCategoryLoading(false);
      });
    return () => controller.abort();
  }, [selectedCategory]);

  useEffect(() => {
    const trimmed = query.trim();
    if (!active || !trimmed) {
      setSuggestions([]);
      setSuggestionError("");
      return;
    }

    const controller = new AbortController();
    const timer = window.setTimeout(async () => {
      try {
        const response = await fetch(
          `${API_URL}/api/suggest?q=${encodeURIComponent(trimmed)}`,
          { signal: controller.signal },
        );
        if (!response.ok) throw new Error("Suggestions could not be loaded.");
        const payload = (await response.json()) as SuggestResults;
        setSuggestions(payload.results);
        setSuggestionError("");
      } catch (requestError) {
        if (requestError instanceof DOMException && requestError.name === "AbortError") {
          return;
        }
        setSuggestions([]);
        setSuggestionError(
          "Search service is offline. Start it with npm run dev from the frontend folder.",
        );
      }
    }, 220);

    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [active, query]);

  async function runSearch(searchQuery: string, smart = false) {
    const trimmed = searchQuery.trim();
    if (!trimmed) return;

    setQuery(trimmed);
    setActive(false);
    setSuggestions([]);
    setLoading(true);
    setError("");
    setMode(smart ? "smart" : "search");
    setSearchResults(null);
    setSmartResults(null);

    try {
      const endpoint = smart ? "smart-search" : "search";
      const response = await fetch(
        `${API_URL}/api/${endpoint}?q=${encodeURIComponent(trimmed)}`,
      );
      if (!response.ok) {
        const detail = await response.json().catch(() => null);
        throw new Error(
          typeof detail?.detail === "string"
            ? detail.detail
            : "Search failed. Please try again.",
        );
      }
      if (smart) {
        setSmartResults((await response.json()) as SmartResults);
      } else {
        setSearchResults((await response.json()) as SearchResults);
      }
    } catch (requestError) {
      setError(
        requestError instanceof Error
          ? requestError.message === "Failed to fetch"
            ? "Cannot connect to the search API. Start both services with npm run dev from the frontend folder."
            : requestError.message
          : "Could not connect to the search service.",
      );
    } finally {
      setLoading(false);
    }
  }

  function submitSearch(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void runSearch(query);
  }

  function handleSearchKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key === "Escape") setActive(false);
  }

  function suggestionHref(page: Page) {
    const params = new URLSearchParams({
      url: page.url,
      q: query,
      reason: page.reason ?? "",
      tier: String(page.tier ?? 0),
    });
    return `${API_URL}/api/click?${params.toString()}`;
  }

  const visibleResults =
    mode === "smart" ? smartResults?.results ?? [] : searchResults?.results ?? [];
  const showSuggestions = active && Boolean(query.trim()) && suggestions.length > 0;
  const banner = homepage?.banners[activeBanner % (homepage.banners.length || 1)];

  return (
    <main>
      <header className="topbar">
        <a className="brand" href="/" aria-label="Livat Hammersmith home">
          <img
            src="https://images.ctfassets.net/vy8x7x5kxmef/27fmsyCnbniUE3l4KAgNIG/bf2879e358e7757d7f50fd8eef8f0705/livat.svg"
            alt="Livat"
          />
          <span>HAMMERSMITH</span>
        </a>
        <span className="topbar-note">Find your next favourite</span>
      </header>

      <section className="hero" aria-labelledby="hero-title">
        {banner?.imageUrl && (
          <div className="hero-image-layer" aria-hidden="true">
            <img src={banner.imageUrl} alt="" />
          </div>
        )}
        <div className="hero-decor" aria-hidden="true">
          <div className="hero-orbit orbit-one" />
          <div className="hero-orbit orbit-two" />
          <div className="hero-sparkle sparkle-one">✦</div>
          <div className="hero-sparkle sparkle-two">✳</div>
        </div>
        <div className="hero-copy">
          <p className="eyebrow">{banner?.subtitle || "YOUR DAY, YOUR WAY"}</p>
          <h1 id="hero-title">{banner?.title || "Good things are closer than you think."}</h1>
          <p className="hero-description">
            {banner?.description ||
              "Find shops, great food and useful services at Livat Hammersmith."}
          </p>

          <div className="search-wrap">
            <form className="search-box" onSubmit={submitSearch} role="search">
              <span className="search-icon" aria-hidden="true">
                ⌕
              </span>
              <input
                aria-label="Search shops, food, services and more"
                autoComplete="off"
                onChange={(event) => {
                  setQuery(event.target.value);
                  setActive(true);
                }}
                onFocus={() => setActive(true)}
                onKeyDown={handleSearchKeyDown}
                placeholder="What are you looking for?"
                value={query}
              />
              {query && (
                <button
                  aria-label="Clear search"
                  className="clear-button"
                  onClick={() => {
                    setQuery("");
                    setActive(true);
                    setSearchResults(null);
                    setSmartResults(null);
                  }}
                  type="button"
                >
                  ×
                </button>
              )}
              <button className="search-button" type="submit">
                Search
              </button>
            </form>

            {showSuggestions && (
              <ul className="suggestion-list" aria-label="Search suggestions">
                {suggestions.map((page) => (
                  <li key={page.url}>
                    <button
                      onClick={() => void runSearch(page.title)}
                      type="button"
                    >
                      <span>{page.title}</span>
                      <small>{page.category}</small>
                    </button>
                  </li>
                ))}
                <li className="smart-suggestion">
                  <button
                    className="smart-suggestion-button"
                    disabled={loading}
                    onClick={() => void runSearch(query, true)}
                    type="button"
                  >
                    <span>
                      <strong>✦ Try smart search</strong>
                      <small>Find meaning-based matches for “{query.trim()}”</small>
                    </span>
                    <span aria-hidden="true">→</span>
                  </button>
                </li>
              </ul>
            )}
            {active && query.trim() && suggestionError && (
              <p className="suggestion-error" role="status">
                {suggestionError}
              </p>
            )}
          </div>

          <div className="hero-actions">
            {!showSuggestions && (
              <button
                className="smart-button"
                disabled={!query.trim() || loading}
                onClick={() => void runSearch(query, true)}
                type="button"
              >
                ✦ &nbsp; Try smart search
              </button>
            )}
            <span>Search by name or describe what you need</span>
          </div>
          {homepage && homepage.banners.length > 1 && (
            <div className="banner-controls" aria-label="Homepage banners">
              {homepage.banners.map((item, index) => (
                <button
                  aria-label={`Show banner ${index + 1}: ${item.title}`}
                  aria-pressed={index === activeBanner}
                  className={index === activeBanner ? "banner-dot active" : "banner-dot"}
                  key={item.id}
                  onClick={() => setActiveBanner(index)}
                  type="button"
                />
              ))}
            </div>
          )}
        </div>
        <div className="hero-sticker" aria-hidden="true">
          <span>SHOP</span>
          <strong>HAPPY</strong>
          <span>HAPPENS HERE</span>
          <b>✳</b>
        </div>
      </section>

      <section className="content-section" aria-live="polite">
        {(loading || error || searchResults || smartResults) && (
          <div className="results-heading">
            <div>
              <p className="eyebrow">
                {mode === "smart" ? "SMART SEARCH" : "SEARCH"}
              </p>
              <h2>
                {loading
                  ? "Finding the good stuff…"
                  : error
                    ? "Search is unavailable"
                    : `Results for “${query}”`}
              </h2>
              {smartResults?.note && (
                <p className="results-note">
                  {smartResults.note}
                  {smartResults.pending ? " More relevant results are still loading." : ""}
                </p>
              )}
            </div>
            <button
              className="text-button"
              onClick={() => {
                setSearchResults(null);
                setSmartResults(null);
                setError("");
              }}
              type="button"
            >
              Clear results
            </button>
          </div>
        )}

        {error && <p className="error-message">{error}</p>}

        {searchResults?.suggestions.correctedQuery && (
          <p className="corrected-query">
            Did you mean{" "}
            <button
              className="inline-link"
              onClick={() =>
                void runSearch(searchResults.suggestions.correctedQuery!)
              }
              type="button"
            >
              {searchResults.suggestions.correctedQuery}
            </button>
            ?
          </p>
        )}

        {visibleResults.length > 0 && (
          <div className="result-grid">
            {visibleResults.map((page) => <ResultCard key={page.url} page={page} />)}
          </div>
        )}

        {searchResults?.suggestions.triggered &&
          searchResults.suggestions.items.length > 0 && (
            <section className="suggestions-section">
              <div className="results-heading">
                <div>
                  <p className="eyebrow">A FEW IDEAS</p>
                  <h2>Maybe you’ll like these</h2>
                </div>
              </div>
              <div className="result-grid">
                {searchResults.suggestions.items.map((page) => (
                  <ResultCard
                    href={suggestionHref(page)}
                    key={page.url}
                    page={page}
                  />
                ))}
              </div>
            </section>
          )}

        {!loading &&
          !error &&
          ((mode === "smart" && smartResults && visibleResults.length === 0) ||
            (mode === "search" &&
              searchResults &&
              searchResults.resultCount === 0 &&
              searchResults.suggestions.items.length === 0)) && (
            <p className="empty-message">
              No matches this time. Try another word or browse a category below.
            </p>
          )}
      </section>

      {homepageError && <p className="homepage-error" role="status">{homepageError}</p>}

      {homepage && (
        <>
          <section className="dynamic-section">
            <div className="section-intro">
              <p className="eyebrow">HANDPICKED FOR YOU</p>
              <h2>Featured shops</h2>
            </div>
            {homepage.featuredShops.length > 0 ? (
              <div className="result-grid">
                {homepage.featuredShops.map((item) => (
                  <ResultCard key={item.id} page={item} />
                ))}
              </div>
            ) : (
              <p className="empty-message">No featured shops are published yet.</p>
            )}
          </section>

          <section className="dynamic-section warm-section">
            <div className="section-intro">
              <p className="eyebrow">GOOD FOOD, CLOSE BY</p>
              <h2>Popular restaurants</h2>
            </div>
            {homepage.popularRestaurants.length > 0 ? (
              <div className="result-grid">
                {homepage.popularRestaurants.map((item) => (
                  <ResultCard key={item.id} page={item} />
                ))}
              </div>
            ) : (
              <p className="empty-message">Restaurant listings will appear here when published.</p>
            )}
          </section>

          {(homepage.offers.length > 0 || homepage.events.length > 0) && (
            <section className="dynamic-section">
              {homepage.offers.length > 0 && (
                <div className="managed-content-group">
                  <div className="section-intro">
                    <p className="eyebrow">JUST FOR YOU</p>
                    <h2>Offers</h2>
                  </div>
                  <div className="result-grid">
                    {homepage.offers.map((item) => <ResultCard key={item.id} page={item} />)}
                  </div>
                </div>
              )}
              {homepage.events.length > 0 && (
                <div className="managed-content-group">
                  <div className="section-intro">
                    <p className="eyebrow">HAPPENING AT LIVAT</p>
                    <h2>Events</h2>
                  </div>
                  <div className="result-grid">
                    {homepage.events.map((item) => <ResultCard key={item.id} page={item} />)}
                  </div>
                </div>
              )}
            </section>
          )}

          <section className="browse-section">
            <div className="section-intro">
              <p className="eyebrow">A LITTLE BIT OF EVERYTHING</p>
              <h2>What are you in the mood for?</h2>
              <p>Choose a category to explore what is here.</p>
            </div>
            <div className="category-grid">
              {homepage.categories.map((category, index) => (
                <button
                  aria-pressed={selectedCategory === category.title}
                  className={selectedCategory === category.title
                    ? "category-card selected"
                    : "category-card"}
                  key={category.id}
                  onClick={() => setSelectedCategory((current) =>
                    current === category.title ? "" : category.title)}
                  type="button"
                >
                  {category.imageUrl && (
                    <img alt="" className="category-image" src={category.imageUrl} />
                  )}
                  <span className="category-number">{String(index + 1).padStart(2, "0")}</span>
                  <span className="category-arrow" aria-hidden="true">↗</span>
                  <strong>{category.title}</strong>
                  <small>{category.subtitle || category.description}</small>
                </button>
              ))}
            </div>
            {selectedCategory && (
              <div className="category-results" aria-live="polite">
                <div className="section-intro">
                  <p className="eyebrow">EXPLORE</p>
                  <h2>{selectedCategory}</h2>
                </div>
                {categoryLoading && <p className="empty-message">Loading listings…</p>}
                {categoryError && <p className="error-message">{categoryError}</p>}
                {!categoryLoading && !categoryError && categoryListings.length === 0 && (
                  <p className="empty-message">No listings are published in this category yet.</p>
                )}
                {!categoryLoading && categoryListings.length > 0 && (
                  <div className="result-grid">
                    {categoryListings.map((item) => <ResultCard key={item.id} page={item} />)}
                  </div>
                )}
              </div>
            )}
          </section>
        </>
      )}

      <footer className="footer">
        <span>Livat Hammersmith</span>
        <a href="https://preprod.livli.com/hammersmith/en" rel="noreferrer" target="_blank">
          Visit the Livat website ↗
        </a>
      </footer>
    </main>
  );
}
