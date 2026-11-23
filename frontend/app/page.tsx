"use client";

import { FormEvent, KeyboardEvent, useEffect, useState } from "react";
import { homepage, listings, type ContentItem } from "@/lib/catalog";
import {
  autocompleteData,
  normalSearch,
  smartSearch,
  type SearchPage,
  type SearchResponse,
} from "@/lib/search";

type Page = SearchPage;

type SmartResults = {
  note: string;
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
  const [searchResults, setSearchResults] = useState<SearchResponse | null>(null);
  const [smartResults, setSmartResults] = useState<SmartResults | null>(null);
  const [mode, setMode] = useState<"search" | "smart">("search");
  const [activeBanner, setActiveBanner] = useState(0);
  const [selectedCategory, setSelectedCategory] = useState("");

  useEffect(() => {
    const trimmed = query.trim();
    if (!active || !trimmed) {
      setSuggestions([]);
      return;
    }

    const timer = window.setTimeout(() => {
      setSuggestions(autocompleteData(listings, trimmed));
    }, 220);

    return () => {
      window.clearTimeout(timer);
    };
  }, [active, query]);

  function runSearch(searchQuery: string, smart = false) {
    const trimmed = searchQuery.trim();
    if (!trimmed) return;

    setQuery(trimmed);
    setActive(false);
    setSuggestions([]);
    setMode(smart ? "smart" : "search");
    setSearchResults(null);
    setSmartResults(null);

    if (smart) {
      setSmartResults(smartSearch(listings, trimmed));
    } else {
      setSearchResults(normalSearch(listings, trimmed));
    }
  }

  function submitSearch(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void runSearch(query);
  }

  function handleSearchKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key === "Escape") setActive(false);
  }

  const visibleResults =
    mode === "smart" ? smartResults?.results ?? [] : searchResults?.results ?? [];
  const showSuggestions = active && Boolean(query.trim());
  const banner = homepage.banners[activeBanner % homepage.banners.length];
  const categoryListings = selectedCategory
    ? listings.filter((item) => item.category === selectedCategory)
    : [];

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
                      onClick={() => runSearch(page.title)}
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
                    onClick={() => runSearch(query, true)}
                    type="button"
                  >
                    <span>
                      <strong>✦ Try smart search</strong>
                      <small>Find fuzzy and category matches for “{query.trim()}”</small>
                    </span>
                    <span aria-hidden="true">→</span>
                  </button>
                </li>
              </ul>
            )}
          </div>

          <div className="hero-actions">
            {!showSuggestions && (
              <button
                className="smart-button"
                disabled={!query.trim()}
                onClick={() => runSearch(query, true)}
                type="button"
              >
                ✦ &nbsp; Try smart search
              </button>
            )}
            <span>Search by name or describe what you need</span>
          </div>
          {homepage.banners.length > 1 && (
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
        {(searchResults || smartResults) && (
          <div className="results-heading">
            <div>
              <p className="eyebrow">
                {mode === "smart" ? "SMART SEARCH" : "SEARCH"}
              </p>
              <h2>
                {`Results for “${query}”`}
              </h2>
              {smartResults?.note && (
                <p className="results-note">{smartResults.note}</p>
              )}
            </div>
            <button
              className="text-button"
              onClick={() => {
                setSearchResults(null);
                setSmartResults(null);
              }}
              type="button"
            >
              Clear results
            </button>
          </div>
        )}

        {searchResults?.suggestions.correctedQuery && (
          <p className="corrected-query">
            Did you mean{" "}
            <button
              className="inline-link"
              onClick={() =>
                runSearch(searchResults.suggestions.correctedQuery!)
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
                    href={page.url}
                    key={page.url}
                    page={page}
                  />
                ))}
              </div>
            </section>
          )}

        {((mode === "smart" && smartResults && visibleResults.length === 0) ||
            (mode === "search" &&
              searchResults &&
              searchResults.resultCount === 0 &&
              searchResults.suggestions.items.length === 0)) && (
            <p className="empty-message">
              No matches this time. Try another word or browse a category below.
            </p>
          )}
      </section>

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
                {categoryListings.length === 0 && (
                  <p className="empty-message">No listings are published in this category yet.</p>
                )}
                {categoryListings.length > 0 && (
                  <div className="result-grid">
                    {categoryListings.map((item) => <ResultCard key={item.url} page={item} />)}
                  </div>
                )}
              </div>
            )}
          </section>
      </>

      <footer className="footer">
        <span>Livat Hammersmith</span>
        <a href="https://preprod.livli.com/hammersmith/en" rel="noreferrer" target="_blank">
          Visit the Livat website ↗
        </a>
      </footer>
    </main>
  );
}
