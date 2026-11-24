import type { SearchPage } from "@/lib/search";

export function ListingCard({ page }: { page: SearchPage }) {
  return (
    <article className="group overflow-hidden rounded-[24px] border border-livat-purple/8 bg-white shadow-sm transition-all duration-400 hover:-translate-y-1.5 hover:shadow-card hover:border-livat-purple/15">
      <a
        className="block h-[220px] overflow-hidden"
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
      </a>
      <div className="p-5">
        <p className="mb-2 text-[10px] font-bold uppercase tracking-[0.16em] text-livat-purple/50">
          {page.category}
        </p>
        <h3 className="font-display text-xl font-bold text-livat-ink">{page.title}</h3>
        {page.description && (
          <p className="mt-3 line-clamp-3 text-sm leading-6 text-livat-ink/60">
            {page.description}
          </p>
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
  return (
    <section className="bg-livat-cream px-5 py-12 lg:px-8" aria-live="polite">
      <div className="mx-auto max-w-[1440px]">
        <div className="mb-7 flex items-end justify-between gap-4">
          <div>
            <p className="mb-2 text-xs font-bold uppercase tracking-[0.18em] text-livat-purple/55">
              {mode === "smart" ? "SMART SEARCH" : "SEARCH"}
            </p>
            <h2 className="font-display text-3xl font-bold text-livat-purple">
              Results for “{query}”
            </h2>
            {note && <p className="mt-2 text-sm text-livat-ink/60">{note}</p>}
          </div>
          <button
            className="shrink-0 text-sm font-bold text-livat-purple"
            onClick={onClear}
            type="button"
          >
            Clear results
          </button>
        </div>
        {results.length ? (
          <div className="grid gap-5 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
            {results.map((page) => <ListingCard key={page.url} page={page} />)}
          </div>
        ) : (
          <p className="rounded-2xl bg-white p-6 text-livat-ink/60">
            No matches this time. Try another word or browse a category below.
          </p>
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
