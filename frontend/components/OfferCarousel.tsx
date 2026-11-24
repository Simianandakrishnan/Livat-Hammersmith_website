"use client";

import { useEffect, useState } from "react";
import { promotions, type Promotion } from "@/data/promotions";

export default function OfferCarousel() {
  const [active, setActive] = useState(0);
  const [paused, setPaused] = useState(false);
  const [touchStart, setTouchStart] = useState<number | null>(null);
  const [transitionKey, setTransitionKey] = useState(0);

  function goTo(index: number) {
    const next = ((index % promotions.length) + promotions.length) % promotions.length;
    setActive(next);
    setTransitionKey((current) => current + 1);
  }

  useEffect(() => {
    if (paused) return;
    const timer = window.setInterval(() => {
      setActive((current) => (current + 1) % promotions.length);
      setTransitionKey((current) => current + 1);
    }, 5000);
    return () => window.clearInterval(timer);
  }, [paused]);

  return (
    <section
      className="relative overflow-hidden"
      aria-label="Livat promotions"
      onMouseEnter={() => setPaused(true)}
      onMouseLeave={() => setPaused(false)}
    >
      {/* Vibrant gradient accent bar */}
      <div className="h-1.5 bg-gradient-to-r from-livat-yellow via-livat-coral to-livat-teal" />
      <div className="relative mx-auto min-h-[520px] max-w-[1440px] overflow-hidden bg-livat-purple md:min-h-[610px]">
        <div
          className="relative overflow-hidden"
          onTouchStart={(event) => setTouchStart(event.touches[0].clientX)}
          onTouchEnd={(event) => {
            if (touchStart === null) return;
            const distance = touchStart - event.changedTouches[0].clientX;
            if (Math.abs(distance) > 45) goTo(active + (distance > 0 ? 1 : -1));
            setTouchStart(null);
          }}
        >
          <PromotionCard
            key={`${promotions[active].id}-${transitionKey}`}
            promotion={promotions[active]}
            onPrevious={() => goTo(active - 1)}
            onNext={() => goTo(active + 1)}
          />
        </div>

        <div className="absolute bottom-7 left-1/2 z-20 flex -translate-x-1/2 gap-2" aria-label="Promotion pagination">
          {promotions.map((promotion, index) => (
            <button
              aria-label={`Show promotion ${index + 1}: ${promotion.title}`}
              aria-current={active === index}
              className={`h-2.5 rounded-full transition-all duration-300 ${
                active === index ? "w-10 bg-livat-yellow shadow-[0_0_12px_rgba(255,215,0,0.6)]" : "w-2.5 bg-white/30 hover:bg-white/50"
              }`}
              key={promotion.id}
              onClick={() => goTo(index)}
              type="button"
            />
          ))}
        </div>
      </div>
    </section>
  );
}

function PromotionCard({
  promotion,
  onPrevious,
  onNext,
}: {
  promotion: Promotion;
  onPrevious: () => void;
  onNext: () => void;
}) {
  return (
    <article
      data-carousel-card
      className="promotion-card group relative h-[520px] overflow-hidden bg-livat-purple md:h-[610px]"
    >
      <div className="absolute inset-0">
        <img
          className="h-full w-full object-cover object-center transition duration-700 group-hover:scale-[1.02]"
          src={promotion.imageUrl}
          alt=""
          loading="lazy"
        />
        <div className="absolute inset-0 bg-[linear-gradient(90deg,#302b68_0%,#302b68_32%,rgba(48,43,104,0.94)_43%,rgba(48,43,104,0.28)_66%,rgba(48,43,104,0.02)_100%)] max-md:bg-[linear-gradient(90deg,rgba(48,43,104,0.95)_0%,rgba(48,43,104,0.78)_58%,rgba(48,43,104,0.3)_100%)]" />
      </div>
      <div className="relative z-10 flex h-full items-center px-6 md:px-[7%]">
        <div className="max-w-[480px] text-white">
          <p className="mb-5 text-[11px] font-bold tracking-[0.18em] text-livat-yellow">
            {promotion.eyebrow}
          </p>
          <h1 className="font-display text-5xl font-bold leading-[1.02] tracking-[-0.055em] md:text-[76px]">
            {promotion.title}
          </h1>
          <p className="mt-6 max-w-[470px] text-base leading-7 text-white/75">
            {promotion.description}
          </p>
          <a
            className="mt-8 inline-flex items-center gap-2 rounded-full bg-gradient-to-r from-livat-yellow to-livat-yellow-glow px-7 py-3.5 text-sm font-bold text-livat-ink shadow-[0_4px_20px_rgba(255,215,0,0.4)] transition-all duration-300 hover:shadow-[0_6px_28px_rgba(255,215,0,0.55)] hover:scale-[1.03]"
            href={promotion.href}
            target="_blank"
            rel="noreferrer"
          >
            Explore <span aria-hidden="true">↗</span>
          </a>
        </div>
        <div className="absolute bottom-10 right-6 flex gap-2 md:bottom-12 md:right-[7%]">
          <button
            aria-label="Previous promotion"
            className="flex h-12 w-12 items-center justify-center rounded-full border border-white/20 bg-white/10 text-2xl text-white"
            onClick={onPrevious}
            type="button"
          >
            ‹
          </button>
          <button
            aria-label="Next promotion"
            className="flex h-12 w-12 items-center justify-center rounded-full border border-white/20 bg-white/10 text-2xl text-white"
            onClick={onNext}
            type="button"
          >
            ›
          </button>
        </div>
      </div>
    </article>
  );
}
