"use client";

import { useEffect, useState } from "react";
import Header from "@/components/Header";
import OfferCarousel from "@/components/OfferCarousel";
import CategorySection from "@/components/CategorySection";
import Footer from "@/components/Footer";
import {
  ListingSection,
  SearchResults,
} from "@/components/ListingSections";
import { homepage } from "@/lib/catalog";
import type { SearchPage } from "@/lib/search";

type SearchEventDetail = {
  mode: "search" | "smart";
  query: string;
  note: string | null;
  results: SearchPage[];
};

export default function Home() {
  const [search, setSearch] = useState<SearchEventDetail | null>(null);

  useEffect(() => {
    function handleSearch(event: Event) {
      setSearch((event as CustomEvent<SearchEventDetail>).detail);
      window.requestAnimationFrame(() => {
        document.getElementById("search-results")?.scrollIntoView({
          behavior: "smooth",
          block: "start",
        });
      });
    }

    window.addEventListener("livat-search", handleSearch);
    return () => window.removeEventListener("livat-search", handleSearch);
  }, []);

  return (
    <main className="min-h-screen bg-livat-cream">
      <Header />

      <div id="search-results">
        {search && (
          <SearchResults
            mode={search.mode}
            note={search.note}
            onClear={() => setSearch(null)}
            query={search.query}
            results={search.results}
          />
        )}
      </div>

      <OfferCarousel />
      <CategorySection />

      <ListingSection
        id="shops"
        eyebrow="EXPLORE OUR SHOPS"
        title="Explore Our Shops"
        items={homepage.featuredShops}
        compact
      />

      <div className="bg-white">
        <ListingSection
          id="food"
          eyebrow="FOOD & DRINK"
          title="Something delicious, right here"
          items={homepage.popularRestaurants}
        />
      </div>

      <ListingSection
        id="offers"
        eyebrow="OFFERS"
        title="Special offers at Livat"
        items={homepage.offers}
        compact
      />

      <div id="whats-on" className="bg-white">
        <ListingSection
          eyebrow="WHAT'S HAPPENING"
          title="What's Happening at Livat"
          items={homepage.events}
          compact
        />
      </div>

      <Footer />
    </main>
  );
}
