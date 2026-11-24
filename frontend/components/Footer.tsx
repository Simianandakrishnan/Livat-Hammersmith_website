export default function Footer() {
  return (
    <footer className="relative overflow-hidden bg-gradient-to-b from-livat-purple to-[#1e1a45] px-5 py-12 text-white lg:px-8">
      {/* Top gradient accent */}
      <div className="absolute inset-x-0 top-0 h-1 bg-gradient-to-r from-livat-teal via-livat-yellow to-livat-coral" />
      <div className="mx-auto grid max-w-[1440px] gap-10 md:grid-cols-[1.5fr_1fr_1fr]">
        <div>
          <div className="flex items-center gap-3">
            <img
              className="h-12 w-auto rounded bg-white px-2"
              src="https://images.ctfassets.net/vy8x7x5kxmef/27fmsyCnbniUE3l4KAgNIG/bf2879e358e7757d7f50fd8eef8f0705/livat.svg"
              alt="Livat"
            />
            <span className="text-xs font-bold tracking-[0.18em]">HAMMERSMITH</span>
          </div>
          <p className="mt-5 max-w-sm text-sm leading-7 text-white/65">
            Discover shops, food, services and experiences at Livat Hammersmith.
          </p>
        </div>
        <nav aria-label="Footer navigation">
          <p className="mb-4 text-xs font-bold uppercase tracking-[0.16em] text-livat-yellow">Explore</p>
          <div className="grid gap-3 text-sm text-white/75">
            <a href="#shops">Shops</a>
            <a href="#food">Food & Drink</a>
            <a href="#offers">Offers & Events</a>
            <a href="#whats-on">What's On</a>
          </div>
        </nav>
        <div>
          <p className="mb-4 text-xs font-bold uppercase tracking-[0.16em] text-livat-yellow">Livat</p>
          <div className="grid gap-3 text-sm text-white/75">
            <a href="https://preprod.livli.com/hammersmith/en" target="_blank" rel="noreferrer">
              Visit Livat website ↗
            </a>
            <a href="https://preprod.livli.com/hammersmith/en/privacy" target="_blank" rel="noreferrer">
              Privacy Policy
            </a>
            <a href="https://preprod.livli.com/hammersmith/en/terms" target="_blank" rel="noreferrer">
              Terms & Conditions
            </a>
          </div>
        </div>
      </div>
      <div className="mx-auto mt-10 max-w-[1440px] border-t border-white/10 pt-6 text-xs text-white/45">
        © {new Date().getFullYear()} Livat Hammersmith
      </div>
    </footer>
  );
}
