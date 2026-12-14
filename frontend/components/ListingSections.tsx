import { listings } from "@/lib/catalog";
import { smartSearch, normalSearch, type SearchPage } from "@/lib/search";

const FLOOR_PLAN_URL = "https://preprod.livli.com/hammersmith/en/floor-plan";

export function ListingCard({
  page,
  showLocation = false,
}: {
  page: SearchPage;
  showLocation?: boolean;
}) {
  const categoryText = page.category === "Shops"
    ? page.shopCategories?.join(", ") ?? ""
    : page.category;

  return (
    <article className="group overflow-hidden rounded-[24px] border border-livat-purple/8 bg-white shadow-sm transition-all duration-400 hover:-translate-y-1.5 hover:shadow-card hover:border-livat-purple/15">
      <a
        className="relative block h-[220px] overflow-hidden"
        href={page.url}
        target="_blank"
        rel="noreferrer"
        aria-label={`View ${page.title}`}
      >
        {page.imageUrl ? (
          <img
            className="h-full w-full object-cover transition duration-700 group-hover:scale-[1.04]"
            src={page.imageUrl}
            alt=""
            loading="lazy"
          />
        ) : (
          <span className="flex h-full items-center justify-center bg-livat-purple/10 text-xl font-bold text-livat-purple">
            Livat
          </span>
        )}
        {page.logoUrl && (
          <span className="absolute left-3 top-3 z-10 flex h-16 w-16 items-center justify-center rounded-xl bg-white p-2 shadow-md">
            <img
              className="max-h-full max-w-full object-contain"
              src={page.logoUrl}
              alt={`${page.title} logo`}
              loading="lazy"
            />
          </span>
        )}
      </a>
      <div className="p-5">
        <h3 className="font-display text-xl font-bold text-livat-ink">{page.title}</h3>
        {categoryText && (
          <p className="mt-1 text-xs font-bold uppercase tracking-[0.12em] text-[#173B70]">
            {categoryText}
          </p>
        )}
        {page.description && (
          <p className="mt-2 line-clamp-3 text-sm leading-6 text-livat-ink/60">
            {page.description}
          </p>
        )}
        {showLocation && (
          <div className="mt-4 flex items-center justify-between gap-3 rounded-2xl bg-livat-cream px-3 py-3">
            <div className="flex min-w-0 items-center gap-3">
              <svg
                className="h-8 w-8 shrink-0 text-livat-ink/55"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.5"
                strokeLinecap="round"
                strokeLinejoin="round"
                aria-hidden="true"
              >
                <path d="M20 10c0 5-8 12-8 12S4 15 4 10a8 8 0 1 1 16 0Z" />
                <circle cx="12" cy="10" r="2.5" />
              </svg>
              <div className="min-w-0">
                <p className="truncate text-xs font-semibold text-livat-ink">
                  {page.location ?? page.title}
                </p>
                <p className="text-[11px] text-livat-ink/65">
                  {page.floor ? `Floor ${page.floor}` : "Floor details unavailable"}
                </p>
              </div>
            </div>
            <a
              className="shrink-0 rounded-full bg-[#eee8df] px-3 py-2 text-[11px] font-semibold text-livat-ink transition hover:bg-livat-purple hover:text-white"
              href={FLOOR_PLAN_URL}
              target="_blank"
              rel="noreferrer"
            >
              View on map
            </a>
          </div>
        )}
        <a
          className="mt-5 inline-flex items-center gap-2 text-sm font-bold text-livat-purple-rich transition-colors hover:text-livat-purple"
          href={page.url}
          target="_blank"
          rel="noreferrer"
        >
          View details <span aria-hidden="true">↗</span>
        </a>
      </div>
    </article>
  );
}

const POPULAR_SUGGESTIONS = [
  "IKEA",
  "Coffee",
  "Burger",
  "Fashion",
  "Supermarket",
  "Pharmacy",
  "Services",
];

export function SearchResults({
  query,
  mode,
  note,
  results,
  onClear,
}: {
  query: string;
  mode: "search" | "smart";
  note?: string | null;
  results: SearchPage[];
  onClear: () => void;
}) {
  if (!query) return null;

  function handleQuickSearch(tag: string, smart = false) {
    if (smart) {
      const res = smartSearch(listings, tag);
      window.dispatchEvent(
        new CustomEvent("livat-search", {
          detail: { mode: "smart", query: tag, note: res.note, results: res.results },
        })
      );
    } else {
      const res = normalSearch(listings, tag);
      window.dispatchEvent(
        new CustomEvent("livat-search", {
          detail: { mode: "search", query: tag, note: null, results: res.results },
        })
      );
    }
  }

  return (
    <section className="bg-livat-cream px-5 py-12 lg:px-8" aria-live="polite">
      <div className="mx-auto max-w-[1440px]">
        <div className="mb-7 flex items-end justify-between gap-4">
          <div>
            <p className="mb-2 text-xs font-bold uppercase tracking-[0.18em] text-livat-purple/55">
              {mode === "smart" ? "SMART SEARCH" : "SEARCH"}
            </p>
            <h2 className="font-display text-3xl font-bold text-livat-purple">
              {results.length > 0 ? `Results for “${query}”` : `No Results for “${query}”`}
            </h2>
            {note && <p className="mt-2 text-sm text-livat-ink/60">{note}</p>}
          </div>
          <button
            className="shrink-0 rounded-full border border-livat-purple/20 bg-white px-4 py-2 text-sm font-bold text-livat-purple shadow-sm transition hover:bg-livat-purple hover:text-white"
            onClick={onClear}
            type="button"
          >
            Clear results ✕
          </button>
        </div>

        {results.length ? (
          <div className="grid gap-5 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
            {results.map((page) => (
              <ListingCard key={page.url} page={page} showLocation />
            ))}
          </div>
        ) : (
          /* Enhanced Empty State / Error Scenario */
          <div className="overflow-hidden rounded-[28px] border border-livat-purple/10 bg-white p-8 shadow-sm md:p-12">
            <div className="mx-auto max-w-2xl text-center">
              {/* Illustration icon */}
              <div className="mx-auto mb-6 flex h-20 w-20 items-center justify-center rounded-full bg-gradient-to-tr from-[#f1effb] to-[#fff3cc] text-livat-purple shadow-inner">
                <svg
                  className="h-10 w-10 text-livat-purple/75"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  aria-hidden="true"
                >
                  <circle cx="11" cy="11" r="8" />
                  <path d="m21 21-4.3-4.3" />
                  <line x1="8" y1="11" x2="14" y2="11" />
                </svg>
              </div>

              <h3 className="font-display text-2xl font-bold text-livat-ink md:text-3xl">
                We couldn't find matches for “{query}”
              </h3>
              <p className="mt-3 text-sm leading-6 text-livat-ink/65 md:text-base">
                Don't worry! Double-check your spelling, try fewer keywords, or browse our popular suggestions below.
              </p>

              {/* Troubleshooting Tips */}
              <div className="mt-6 rounded-2xl bg-livat-cream/70 p-4 text-left text-xs text-livat-ink/75 sm:text-sm">
                <p className="font-bold text-livat-purple">Helpful Search Tips:</p>
                <ul className="mt-2 list-inside list-disc space-y-1">
                  <li>Check for simple typos or alternate spellings.</li>
                  <li>Use broader terms (e.g., search <strong>“food”</strong> instead of a specific brand name).</li>
                  <li>Try searching by store type, such as <strong>“cafe”</strong>, <strong>“clothes”</strong>, or <strong>“shoes”</strong>.</li>
                </ul>
              </div>

              {/* Quick suggestions pills */}
              <div className="mt-8">
                <p className="text-xs font-bold uppercase tracking-wider text-livat-purple/60">
                  Try Searching For:
                </p>
                <div className="mt-3 flex flex-wrap justify-center gap-2">
                  {POPULAR_SUGGESTIONS.map((tag) => (
                    <button
                      key={tag}
                      type="button"
                      onClick={() => handleQuickSearch(tag, true)}
                      className="rounded-full border border-livat-purple/15 bg-white px-4 py-2 text-xs font-semibold text-livat-purple transition hover:border-livat-purple hover:bg-livat-purple hover:text-white hover:shadow-sm"
                    >
                      {tag} ↗
                    </button>
                  ))}
                </div>
              </div>

              {/* Action Buttons */}
              <div className="mt-8 flex flex-wrap items-center justify-center gap-4">
                {mode === "search" && (
                  <button
                    type="button"
                    onClick={() => handleQuickSearch(query, true)}
                    className="inline-flex items-center gap-2 rounded-full bg-gradient-to-r from-livat-purple to-[#4a3f9f] px-6 py-3 text-sm font-bold text-white shadow-md transition hover:scale-105"
                  >
                    <span>✨ Try Smart Search for “{query}”</span>
                  </button>
                )}
                <a
                  href="#services"
                  className="inline-flex items-center gap-2 rounded-full border border-livat-purple/20 bg-livat-cream px-6 py-3 text-sm font-bold text-livat-purple transition hover:bg-livat-purple/10"
                >
                  <span>Browse All Categories</span>
                  <span aria-hidden="true">↓</span>
                </a>
              </div>
            </div>
          </div>
        )}
      </div>
    </section>
  );
}

type SectionProps = {
  id?: string;
  eyebrow: string;
  title: string;
  items: SearchPage[];
  compact?: boolean;
};

export function ListingSection({ id, eyebrow, title, items, compact = false }: SectionProps) {
  return (
    <section id={id} className="bg-livat-cream px-5 py-14 lg:px-8 lg:py-20">
      <div className="mx-auto max-w-[1440px]">
        <div className="mb-8">
          <p className="mb-2 text-xs font-bold uppercase tracking-[0.18em] text-livat-purple/55">
            {eyebrow}
          </p>
          <h2 className="font-display text-3xl font-bold tracking-tight text-livat-purple md:text-4xl">
            {title}
          </h2>
        </div>
        {items.length ? (
          <div className={compact
            ? "grid gap-5 sm:grid-cols-2 lg:grid-cols-4"
            : "grid gap-5 sm:grid-cols-2 lg:grid-cols-3"}
          >
            {items.map((page) => <ListingCard key={page.url} page={page} />)}
          </div>
        ) : (
          <p className="text-livat-ink/55">No listings are published here yet.</p>
        )}
      </div>
    </section>
  );
}
