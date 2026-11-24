type Category = {
  title: string;
  description: string;
  imageUrl: string;
  href: string;
};

const categories: Category[] = [
  {
    title: "Shops",
    description: "Fashion, home, technology and everyday favourites.",
    imageUrl: "https://images.unsplash.com/photo-1441986300917-64674bd600d8?auto=format&fit=crop&w=900&q=85",
    href: "https://preprod.livli.com/hammersmith/en/shops",
  },
  {
    title: "Food & Drink",
    description: "Coffee, sweet treats and restaurants for every occasion.",
    imageUrl: "https://images.unsplash.com/photo-1555396273-367ea4eb4db5?auto=format&fit=crop&w=900&q=85",
    href: "https://preprod.livli.com/hammersmith/en/eat-and-drink",
  },
  {
    title: "Services",
    description: "Useful places and everyday services, all in one destination.",
    imageUrl: "https://images.unsplash.com/photo-1556742049-0cfed4f6a45d?auto=format&fit=crop&w=900&q=85",
    href: "https://preprod.livli.com/hammersmith/en",
  },
  {
    title: "Offers & Events",
    description: "Discover promotions, workshops and what's happening.",
    imageUrl: "https://images.unsplash.com/photo-1514525253161-7a46d19cd819?auto=format&fit=crop&w=900&q=85",
    href: "https://preprod.livli.com/hammersmith/en/events1",
  },
];

export default function CategorySection() {
  return (
    <section id="services" className="relative overflow-hidden bg-white px-5 py-16 lg:px-8 lg:py-20">
      {/* Subtle decorative background */}
      <div className="pointer-events-none absolute -right-32 -top-32 h-96 w-96 rounded-full bg-livat-lavender/40 blur-3xl" />
      <div className="pointer-events-none absolute -bottom-20 -left-20 h-72 w-72 rounded-full bg-livat-yellow/10 blur-3xl" />
      <div className="relative mx-auto max-w-[1440px]">
        <div className="mb-8 text-center">
          <p className="mb-3 text-xs font-bold uppercase tracking-[0.18em] text-livat-purple/55">
            EXPLORE LIVAT
          </p>
          <h2 className="font-display text-3xl font-bold tracking-tight text-livat-purple md:text-5xl">
            Discover Everything at Livat Hammersmith
          </h2>
        </div>
        <div className="grid gap-5 md:grid-cols-2 xl:grid-cols-4">
          {categories.map((category) => (
            <a
              className="group relative h-[360px] overflow-hidden rounded-[26px] bg-livat-purple shadow-soft transition-all duration-500 hover:shadow-card hover:-translate-y-1"
              href={category.href}
              key={category.title}
              target="_blank"
              rel="noreferrer"
            >
              <img
                className="absolute inset-0 h-full w-full object-cover transition duration-700 group-hover:scale-[1.05]"
                src={category.imageUrl}
                alt=""
                loading="lazy"
              />
              <div className="absolute inset-0 bg-gradient-to-t from-livat-purple via-livat-purple/30 to-transparent" />
              <div className="absolute inset-x-0 bottom-0 p-6 text-white">
                <h3 className="font-display text-2xl font-bold">{category.title}</h3>
                <p className="mt-2 text-sm leading-6 text-white/80">{category.description}</p>
                <span className="mt-5 inline-flex items-center gap-2 rounded-full bg-livat-yellow/90 px-4 py-1.5 text-sm font-bold text-livat-ink transition-all duration-300 group-hover:bg-livat-yellow group-hover:shadow-[0_2px_12px_rgba(255,215,0,0.4)]">
                  Explore <span aria-hidden="true">↗</span>
                </span>
              </div>
            </a>
          ))}
        </div>
      </div>
    </section>
  );
}
