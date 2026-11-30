import catalogData from "../data/listings.json";
import type { Listing, SearchPage } from "./search";

export type ContentItem = SearchPage & {
  id: string;
  kind: string;
  slug: string;
  subtitle: string;
  featured: boolean;
  startsAt: string;
  endsAt: string;
};

export type Homepage = {
  banners: ContentItem[];
  categories: ContentItem[];
  featuredShops: ContentItem[];
  popularRestaurants: ContentItem[];
  offers: ContentItem[];
  events: ContentItem[];
};

export const listings: Listing[] = catalogData.filter((item) => item.active);

function contentItem(
  item: Partial<Listing> & Pick<Listing, "title" | "category" | "url">,
  kind: string,
  id = item.url,
): ContentItem {
  const path = item.url.split(/[?#]/, 1)[0].replace(/\/+$/, "");
  const slug = path.split("/").pop() || kind;
  return {
    title: item.title,
    category: item.category,
    url: item.url,
    description: item.description ?? "",
    content: item.content ?? "",
    imageUrl: item.imageUrl ?? "",
    logoUrl: item.logoUrl ?? "",
    shopCategories: item.shopCategories ?? [],
    labels: item.labels ?? "",
    active: item.active ?? true,
    id,
    kind,
    slug,
    subtitle: "",
    featured: false,
    startsAt: "",
    endsAt: "",
  };
}

const categoryDetails: ReadonlyArray<readonly [string, string]> = [
  ["Shops", "Fashion, home and everyday finds"],
  ["Food & Drink", "Coffee, restaurants and a little treat"],
  ["Services", "Useful things, all in one place"],
  ["Offers & Events", "See what is happening at Livat"],
];

const categories = categoryDetails.map(([title, subtitle], index) =>
  contentItem(
    {
      title,
      category: "",
      url: "",
      description: subtitle,
    },
    "category",
    `category-${index}`,
  ),
).map((item, index) => ({ ...item, subtitle: categoryDetails[index][1] }));

export const homepage: Homepage = {
  banners: [
    {
      ...contentItem(
        {
          title: "Good things are closer than you think.",
          category: "",
          url: "",
          description: "Find shops, great food and useful services at Livat Hammersmith.",
        },
        "banner",
        "homepage-banner",
      ),
      subtitle: "YOUR DAY, YOUR WAY",
    },
  ],
  categories,
  featuredShops: listings
    .filter((item) => item.category === "Shops")
    .slice(0, 4)
    .map((item) => contentItem(item, "listing")),
  popularRestaurants: listings
    .filter((item) => item.category === "Food & Drink")
    .sort((left, right) => left.title.localeCompare(right.title))
    .slice(0, 4)
    .map((item) => contentItem(item, "listing")),
  offers: listings
    .filter((item) => item.category === "Offers & Events" && /\/offers/i.test(item.url))
    .slice(0, 8)
    .map((item) => contentItem(item, "offer")),
  events: listings
    .filter((item) => /\/(events|whats-on|what-is-on)/i.test(item.url))
    .slice(0, 8)
    .map((item) => contentItem(item, "event")),
};
