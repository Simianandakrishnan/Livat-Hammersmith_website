export type Promotion = {
  id: string;
  title: string;
  description: string;
  imageUrl: string;
  href: string;
  eyebrow: string;
};

export const promotions: Promotion[] = [
  {
    id: "fashion",
    eyebrow: "FRESH FINDS",
    title: "Discover the latest fashion",
    description: "New-season style, local favourites and everyday essentials.",
    imageUrl: "https://images.unsplash.com/photo-1584917865442-de89df76afd3?auto=format&fit=crop&w=1400&q=85",
    href: "https://preprod.livli.com/hammersmith/en/shops",
  },
  {
    id: "food",
    eyebrow: "TASTE SOMETHING NEW",
    title: "Good food, close by",
    description: "From coffee breaks to relaxed lunches and dinner with friends.",
    imageUrl: "https://images.unsplash.com/photo-1414235077428-338989a2e8c0?auto=format&fit=crop&w=900&q=85",
    href: "https://preprod.livli.com/hammersmith/en/eat-and-drink",
  },
  {
    id: "offers",
    eyebrow: "SPECIAL OFFERS",
    title: "Find a brilliant deal",
    description: "Explore current offers from the shops you love.",
    imageUrl: "https://images.unsplash.com/photo-1607083206968-13611e3d76db?auto=format&fit=crop&w=900&q=85",
    href: "https://preprod.livli.com/hammersmith/en/offers1",
  },
  {
    id: "events",
    eyebrow: "WHAT'S ON",
    title: "Make a day of it",
    description: "Discover workshops, events and experiences at Livat.",
    imageUrl: "https://images.unsplash.com/photo-1506157786151-b8491531f063?auto=format&fit=crop&w=900&q=85",
    href: "https://preprod.livli.com/hammersmith/en/events1",
  },
  {
    id: "family",
    eyebrow: "FOR EVERYONE",
    title: "Family days at Livat",
    description: "Find useful shops, welcoming food and experiences for all ages.",
    imageUrl: "https://images.unsplash.com/photo-1573855619003-97b4799dcd8b?auto=format&fit=crop&w=900&q=85",
    href: "https://preprod.livli.com/hammersmith/en",
  },
];
