import lexicon from "../data/multilingual-search.json" with { type: "json" };

type WordGroups = Record<string, string[]>;

function foldSearchText(value: string) {
  return value
    .normalize("NFKC")
    .toLowerCase()
    .replace(/\u2019/g, "'")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .normalize("NFC");
}

function canonicalizeQueryText(value: string) {
  return foldSearchText(value).replace(/\s+/g, " ").trim();
}

function escapeSearchRegExp(value: string) {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function buildNativeSearchMatchers(groups: WordGroups) {
  return Object.entries(groups).flatMap(([english, words]) => {
    const aliases = Array.from(new Set(
      words.filter((word) => !/^[a-z0-9 ]+$/i.test(foldSearchText(word))),
    )).sort((left, right) => right.length - left.length);

    return aliases.length
      ? [{ expression: new RegExp(aliases.map(escapeSearchRegExp).join("|"), "gu"), english }]
      : [];
  });
}

const englishPassthrough = new Set(lexicon.englishPassthrough);
const nativeBrandMatchers = buildNativeSearchMatchers(lexicon.brandWords);
const nativeCategoryMatchers = buildNativeSearchMatchers(lexicon.categoryWords);
const latinCategoryMatchers = Object.entries(lexicon.categoryWords).flatMap(
  ([english, words]) => {
    const aliases = Array.from(new Set(
      words
        .map(foldSearchText)
        .filter((word) => /^[a-z0-9 ]+$/.test(word) && !englishPassthrough.has(word)),
    )).sort((left, right) => right.length - left.length);
    if (!aliases.length) return [];

    const alternatives = aliases
      .map((alias) => escapeSearchRegExp(alias).replace(/\s+/g, "\\s+"))
      .join("|");
    return [{
      expression: new RegExp(`(^|[^a-z0-9])(?:${alternatives})(?=$|[^a-z0-9])`, "g"),
      english,
    }];
  },
);

export function translateSearchQuery(query: string) {
  let translated = foldSearchText(query);

  for (const { expression, english } of nativeBrandMatchers) {
    translated = translated.replace(expression, ` ${english} `);
  }
  for (const { expression, english } of nativeCategoryMatchers) {
    translated = translated.replace(expression, ` ${english} `);
  }
  for (const { expression, english } of latinCategoryMatchers) {
    translated = translated.replace(expression, (_match, leading: string) => `${leading} ${english} `);
  }

  return translated.replace(/\s+/g, " ").trim();
}

export type Listing = {
  title: string;
  category: string;
  url: string;
  description: string;
  content: string;
  imageUrl: string;
  logoUrl?: string;
  shopCategories?: string[];
  labels: string;
  active: boolean;
  location?: string;
  floor?: string;
};

export type SearchPage = Listing & {
  reason?: string;
  tier?: number;
};

export type SearchResponse = {
  query: string;
  resultCount: number;
  results: SearchPage[];
  suggestions: {
    triggered: boolean;
    correctedQuery: string | null;
    items: SearchPage[];
  };
};

type SearchIntent = {
  categories: string[];
  aliases: string[];
  terms: string[];
  shopCategories?: string[];
};

const FOOTWEAR_BRANDS = [
  "puma", "nike", "adidas", "reebok", "asics", "new balance", "under armour",
  "vans", "converse", "jordan", "fila", "crocs", "timberland",
];

const INTENTS: SearchIntent[] = [
  {
    categories: ["Food & Drink"],
    aliases: [
      "pizza", "pizzas", "italian", "pasta", "spaghetti", "lasagna", "calzone", "garlic bread"
    ],
    terms: ["pizza", "italian", "pasta", "restaurant", "food"],
  },
  {
    categories: ["Food & Drink"],
    aliases: [
      "sushi", "japanese", "asian", "ramen", "noodles", "bento", "katsu", "curry", "rice", "teriyaki", "wasabi"
    ],
    terms: ["sushi", "japanese", "asian", "ramen", "noodles", "wasabi", "food"],
  },
  {
    categories: ["Food & Drink"],
    aliases: [
      "coffee", "cafe", "cafes", "espresso", "latte", "cappuccino", "americano", "flat white", "mocha", "tea", "chai",
      "croissant", "pastry", "muffin", "cake", "bakery", "cookie", "starbucks", "costa"
    ],
    terms: ["coffee", "cafe", "espresso", "latte", "tea", "chai"],
  },
  {
    categories: ["Food & Drink"],
    aliases: [
      "burger", "burgers", "mcdonalds", "kfc", "nandos", "restaurant", "restaurants", "food", "eat", "eating",
      "lunch", "dinner", "breakfast", "brunch", "dessert", "sandwich", "wrap", "salad", "chicken", "steak", "takeaway", "fast food"
    ],
    terms: ["food", "restaurant", "eat", "dining", "burger", "pizza"],
  },
  {
    categories: ["Shops"],
    aliases: [
      ...FOOTWEAR_BRANDS,
      "trainers", "sneakers", "shoes", "footwear", "boots", "sandals", "runners", "cleats",
      "sportswear", "sport", "sports", "gym", "fitness", "tracksuit", "football", "running", "yoga", "athletic"
    ],
    terms: ["sport", "footwear", "shoes", "trainers", "menswear"],
  },
  {
    categories: ["Shops"],
    aliases: [
      "apple", "iphone", "samsung", "android", "pixel", "ipad", "macbook", "laptop", "tablet",
      "phone", "mobile", "electronics", "headphones", "earphones", "airpods", "charger", "cable", "sim", "broadband", "5g"
    ],
    terms: ["electronic", "media", "phone"],
  },
  {
    categories: ["Shops"],
    aliases: [
      "zara", "topshop", "asos", "shein", "clothes", "clothing", "fashion", "apparel", "dress", "jeans", "shirt", "tshirt", "t-shirt", "jacket", "coat",
      "hoodie", "sweater", "cardigan", "trousers", "pants", "shorts", "skirt", "blazer", "suit", "underwear", "socks", "lingerie", "swimwear", "bag", "handbag", "purse"
    ],
    terms: ["fashion", "clothes", "womenswear", "menswear", "childrenswear"],
    shopCategories: ["Fashion", "Womenswear", "Menswear", "Childrenswear"],
  },
  {
    categories: ["Shops"],
    aliases: [
      "ikea", "furniture", "sofa", "couch", "bed", "mattress", "pillow", "table", "chair", "desk", "wardrobe",
      "kitchen", "homeware", "decor", "home decor", "lamp", "lighting", "curtains", "rug", "cushion", "mirror", "plants", "candle"
    ],
    terms: ["home", "decor", "furniture"],
  },
  {
    categories: ["Shops"],
    aliases: [
      "grocery", "groceries", "supermarket", "market", "vegetables", "fruit", "milk", "bread", "butter", "cheese", "eggs", "meat", "chicken",
      "snacks", "chips", "crisps", "chocolates", "sweets", "candy", "cookies", "water", "juice", "soda", "coke", "wine", "beer"
    ],
    terms: ["grocery", "supermarket"],
  },
  {
    categories: ["Shops"],
    aliases: [
      "optician", "optometry", "glasses", "spectacles", "sunglasses", "ray-ban", "rayban", "frames", "contact lenses", "eye test", "eyes", "vision",
      "pharmacy", "chemist", "medicine", "eyewear", "hearing"
    ],
    terms: ["optometry", "pharmacy", "glasses"],
  },
  {
    categories: ["Shops"],
    aliases: [
      "perfume", "perfumes", "fragrance", "fragrances", "aftershave", "cologne", "scent", "chanel", "dior", "gucci", "armani", "ysl", "beauty", "makeup", "cosmetics", "lipstick"
    ],
    terms: ["perfumery", "perfume", "fragrance"],
  },
  {
    categories: ["Shops"],
    aliases: [
      "bank", "banks", "banking", "atm", "cash", "money", "deposit", "withdraw", "mortgage", "loan", "savings", "account", "currency", "exchange"
    ],
    terms: ["bank", "banking"],
  },
  {
    categories: ["Shops"],
    aliases: [
      "gym", "yoga", "pilates", "fitness", "workout", "exercise", "reformer", "training", "wellness"
    ],
    terms: ["wellness", "health", "sport"],
  },
  {
    categories: ["Shops"],
    aliases: [
      "tools", "drill", "diy", "sewing machine", "carpet cleaner", "projector", "lawnmower", "equipment", "borrow", "rental"
    ],
    terms: ["other"],
  },
  {
    categories: ["Services"],
    aliases: ["service", "services", "help", "information", "centre"],
    terms: ["services"],
  },
];

const LOCALIZED_INTENT_ALIASES: Array<{ intent: SearchIntent; aliases: string[] }> = [
  {
    intent: INTENTS[2],
    aliases: [
      "قهوة", "কফি", "café", "kaffee", "कॉफी", "caffè", "kawa", "café", "cafea",
      "قهوه", "காபி", "کافی",
    ],
  },
  {
    intent: INTENTS[3],
    aliases: [
      "طعام", "খাবার", "nourriture", "essen", "खाना", "cibo", "jedzenie", "comida",
      "mâncare", "comida", "உணவு", "சாப்பாடு", "کھانا",
    ],
  },
  {
    intent: INTENTS[4],
    aliases: [
      "أحذية", "জুতা", "chaussures", "schuhe", "जूते", "scarpe", "buty", "sapatos",
      "pantofi", "zapatos", "காலணி", "செருப்பு", "جوتے",
    ],
  },
  {
    intent: INTENTS[5],
    aliases: [
      "هاتف", "ফোন", "téléphone", "handy", "फोन", "telefono", "telefon", "telefone",
      "telefon", "móvil", "கைபேசி", "தொலைபேசி", "فون",
    ],
  },
  {
    intent: INTENTS[6],
    aliases: [
      "ملابس", "پوشاک", "vêtement", "vêtements", "kleidung", "कपड़े", "कपड़ा",
      "vestiti", "abbigliamento", "ubrania", "roupa", "roupas", "haine", "ropa",
      "ஆடை", "ஆடைகள்", "ஆடம்பாடு", "துணி", "துணிக்கடை", "உடை", "کپڑے",
    ],
  },
  {
    intent: INTENTS[7],
    aliases: [
      "أثاث", "বাড়ি", "maison", "möbel", "घर", "casa", "dom", "casa", "casă",
      "hogar", "வீடு", "گھر",
    ],
  },
  {
    intent: INTENTS[8],
    aliases: [
      "بقالة", "বাজার", "supermarché", "lebensmittel", "किराना", "spesa",
      "sklep spożywczy", "supermercado", "magazin alimentar", "supermercado",
      "மளிகை", "کریانہ",
    ],
  },
  {
    intent: INTENTS[10],
    aliases: [
      "عطور", "সুগন্ধি", "parfum", "parfüm", "इत्र", "profumo", "perfumy",
      "perfume", "parfum", "perfume", "வாசனைத் திரவியம்", "عطر",
    ],
  },
];

export function normalize(value: string) {
  return value
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/['’]/g, "")
    .replace(/[^a-z0-9]+/g, " ")
    .trim();
}

export function collapseRepeated(str: string): string {
  return str.replace(/(.)\1{2,}/g, (_match, char) => char + char);
}

function editDistance(left: string, right: string) {
  const previous = Array.from({ length: right.length + 1 }, (_, index) => index);
  for (let row = 1; row <= left.length; row += 1) {
    let diagonal = previous[0];
    previous[0] = row;
    for (let column = 1; column <= right.length; column += 1) {
      const above = previous[column];
      previous[column] = Math.min(
        previous[column] + 1,
        previous[column - 1] + 1,
        diagonal + (left[row - 1] === right[column - 1] ? 0 : 1),
      );
      diagonal = above;
    }
  }
  return previous[right.length];
}

function similarity(left: string, right: string) {
  if (!left || !right) return 0;
  return 1 - editDistance(left, right) / Math.max(left.length, right.length);
}

function resolveIntent(query: string) {
  const rawQuery = query.toLocaleLowerCase();
  for (const localizedIntent of LOCALIZED_INTENT_ALIASES) {
    if (localizedIntent.aliases.some((alias) => rawQuery.includes(alias))) {
      return localizedIntent.intent;
    }
  }

  const normalized = normalize(query);
  const collapsed = collapseRepeated(normalized);
  const queryVariants = Array.from(new Set([normalized, collapsed]));

  for (const q of queryVariants) {
    for (const intent of INTENTS) {
      if (intent.aliases.some((alias) => q === normalize(alias))) {
        return intent;
      }
    }
  }

  const rawTokens = normalized.split(" ").filter(Boolean);
  const collapsedTokens = collapsed.split(" ").filter(Boolean);
  const tokens = Array.from(new Set([...rawTokens, ...collapsedTokens]));

  let best: { intent: SearchIntent; score: number } | undefined;
  for (const token of tokens) {
    if (token.length < 3) continue;
    for (const intent of INTENTS) {
      for (const alias of intent.aliases) {
        const normalizedAlias = normalize(alias);
        if (normalizedAlias.includes(" ")) continue;

        // 1. Prefix match (e.g. "piz" is prefix of "pizza", "cof" is prefix of "coffee")
        if (normalizedAlias.startsWith(token) && token.length >= 3) {
          const prefixScore = 0.85 + (token.length / normalizedAlias.length) * 0.1;
          if (!best || prefixScore > best.score) {
            best = { intent, score: prefixScore };
          }
          continue;
        }

        // 2. Token starts with alias (e.g. "pizzas" starts with "pizza")
        if (token.startsWith(normalizedAlias) && normalizedAlias.length >= 4) {
          const score = 0.9;
          if (!best || score > best.score) {
            best = { intent, score };
          }
          continue;
        }

        // 3. Fuzzy Levenshtein similarity (e.g. "pizaa", "pizzza", "coffe", "burgur")
        const score = similarity(token, normalizedAlias);
        const threshold = token.length <= 4 ? 0.72 : 0.68;
        if (score >= threshold && (!best || score > best.score)) {
          best = { intent, score };
        }
      }
    }
  }
  return best?.intent;
}

function itemText(item: Listing) {
  return normalize(
    `${item.title} ${item.category} ${item.labels} ${item.shopCategories?.join(" ") ?? ""} ${item.description} ${item.content}`,
  );
}

function matchesIntent(item: Listing, intent: SearchIntent) {
  if (!intent.categories.includes(item.category)) return false;
  if (!intent.shopCategories || !item.shopCategories) return true;

  return item.shopCategories.some((category) =>
    intent.shopCategories?.some(
      (intentCategory) => normalize(category) === normalize(intentCategory),
    ),
  );
}

function searchIntentResults(
  listings: Listing[],
  intent: SearchIntent,
  query: string,
) {
  const scored = listings
    .filter((item) => matchesIntent(item, intent))
    .map((item) => {
      const text = itemText(item);
      const directMatch = intent.terms.filter((term) =>
        containsTerm(text, term),
      ).length;
      return {
        item,
        directMatch,
        score: directMatch * 20 + scoreItem(item, query),
      };
    });

  const hasSpecificMatch = scored.some((item) => item.directMatch > 0 || item.score > 0);
  return (hasSpecificMatch
    ? scored.filter((item) => item.directMatch > 0 || item.score > 0)
    : scored
  )
    .sort((left, right) => right.score - left.score || left.item.title.localeCompare(right.item.title))
    .map(({ item }) => item);
}

function exactTitleMatches(listings: Listing[], query: string) {
  const normalizedQuery = normalize(query);
  if (!normalizedQuery) return [];
  return listings.filter((item) => normalize(item.title) === normalizedQuery);
}

function containsTerm(text: string, term: string) {
  const normalizedTerm = normalize(term);
  if (!normalizedTerm) return false;
  return ` ${text} `.includes(` ${normalizedTerm} `);
}

function footwearBrandQuery(query: string) {
  const normalizedQuery = normalize(query);
  return FOOTWEAR_BRANDS.find((brand) => normalize(brand) === normalizedQuery);
}

function isFootwearCategoryQuery(query: string) {
  return ["shoe", "shoes", "footwear", "trainer", "trainers", "sneaker", "sneakers"]
    .includes(normalize(query));
}

function footwearShops(listings: Listing[]) {
  const footwearTerms = ["footwear", "shoe", "shoes", "trainer", "trainers", "sneaker", "sneakers"];
  return listings.filter((item) => {
    if (item.category !== "Shops") return false;
    if (item.shopCategories?.some((category) => normalize(category) === "footwear")) {
      return true;
    }
    const text = itemText(item);
    return footwearTerms.some((term) => containsTerm(text, term));
  });
}

function footwearBrandShops(listings: Listing[], brand: string) {
  return listings.filter((item) =>
    item.category === "Shops" && containsTerm(itemText(item), brand),
  );
}

function scoreItem(item: Listing, query: string) {
  const title = normalize(item.title);
  const content = itemText(item);
  const normalizedQuery = normalize(query);
  if (!normalizedQuery) return 0;
  const collapsed = collapseRepeated(normalizedQuery);
  let score = 0;

  if (title === normalizedQuery || title === collapsed) score += 100;
  if (title.startsWith(normalizedQuery) || title.startsWith(collapsed)) score += 50;
  if (title.includes(normalizedQuery) || title.includes(collapsed)) score += 30;
  if (content.includes(normalizedQuery) || content.includes(collapsed)) score += 10;

  const terms = Array.from(new Set([
    ...normalizedQuery.split(" "),
    ...collapsed.split(" "),
  ])).filter((term) => term.length >= 2);

  for (const term of terms) {
    if (title.split(" ").some((word) => word.startsWith(term))) score += 12;
    else if (content.split(" ").some((word) => word.startsWith(term))) score += 4;
    else {
      // Direct typo similarity against store title words (e.g., "primrk" -> "Primark")
      const titleWords = title.split(" ");
      const bestSim = Math.max(0, ...titleWords.map((word) => similarity(term, word)));
      if (bestSim >= 0.72) score += Math.round(25 * bestSim);
    }
  }
  return score;
}

export function autocompleteData(listings: Listing[], query: string): SearchPage[] {
  const searchQuery = translateSearchQuery(query);
  const queryWasTranslated = searchQuery !== canonicalizeQueryText(query);
  const normalized = normalize(searchQuery);
  if (!normalized && !resolveIntent(query)) return [];

  const exactMatches = exactTitleMatches(listings, searchQuery);
  if (exactMatches.length) return exactMatches;

  const brand = footwearBrandQuery(searchQuery);
  if (brand !== undefined) return footwearBrandShops(listings, brand);
  if (isFootwearCategoryQuery(searchQuery)) return footwearShops(listings);

  const intent = resolveIntent(searchQuery) ?? resolveIntent(query);
  if (queryWasTranslated && intent) {
    return searchIntentResults(listings, intent, searchQuery).slice(0, 8);
  }

  const collapsed = collapseRepeated(normalized);
  const terms = Array.from(
    new Set([...normalized.split(" "), ...collapsed.split(" ")])
  ).filter((term) => term.length >= 2);

  const ranked = listings
    .map((item) => {
      const title = normalize(item.title);
      const text = itemText(item);
      let score = scoreItem(item, searchQuery);
      if (collapsed !== normalized) {
        score = Math.max(score, scoreItem(item, collapsed));
      }

      if (title.startsWith(normalized) || title.startsWith(collapsed)) score += 200;
      else if (title.includes(normalized) || title.includes(collapsed)) score += 100;

      for (const term of terms) {
        if (term.length < 2) continue;
        if (title.split(" ").some((word) => word.startsWith(term))) score += 30;
        else if (text.includes(term)) score += 12;
        else {
          const titleWords = title.split(" ");
          const bestTitleSim = Math.max(0, ...titleWords.map((word) => similarity(term, word)));
          if (bestTitleSim >= 0.72) {
            score += Math.round(40 * bestTitleSim);
          } else {
            const fuzzyMatch = text
              .split(" ")
              .some((word) => term.length >= 4 && similarity(term, word) >= 0.8);
            if (fuzzyMatch) score += 8;
          }
        }
      }

      return { item, score };
    })
    .filter(({ score }) => score > 0)
    .sort(
      (left, right) =>
        right.score - left.score ||
        left.item.title.localeCompare(right.item.title),
    )
    .slice(0, normalized.length === 1 ? 12 : 8)
    .map(({ item }) => item);

  if (ranked.length) return ranked;

  if (!intent) return [];

  return searchIntentResults(listings, intent, searchQuery).slice(0, 8);
}

export function normalSearch(listings: Listing[], query: string): SearchResponse {
  const searchQuery = translateSearchQuery(query);
  const exactMatches = exactTitleMatches(listings, searchQuery);
  if (exactMatches.length) {
    return {
      query,
      resultCount: exactMatches.length,
      results: exactMatches,
      suggestions: {
        triggered: false,
        correctedQuery: null,
        items: [],
      },
    };
  }

  const brand = footwearBrandQuery(searchQuery);
  const footwearQuery = isFootwearCategoryQuery(searchQuery);
  const intent = resolveIntent(searchQuery) ?? resolveIntent(query);
  let results = brand !== undefined
    ? footwearBrandShops(listings, brand)
    : footwearQuery
      ? footwearShops(listings)
      : intent
        ? smartSearch(listings, query).results
        : listings
          .map((item) => ({ item, score: scoreItem(item, searchQuery) }))
          .filter(({ score }) => score > 0)
          .sort((left, right) => right.score - left.score || left.item.title.localeCompare(right.item.title))
          .map(({ item }) => item);

  // If normal search found 0 results, seamlessly fallback to typo/intent search
  if (!results.length && brand === undefined && !footwearQuery) {
    const smart = smartSearch(listings, query);
    if (smart.results.length) {
      results = smart.results;
    }
  }

  return {
    query,
    resultCount: results.length,
    results,
    suggestions: {
      triggered: false,
      correctedQuery: null,
      items: [],
    },
  };
}

export function smartSearch(listings: Listing[], query: string) {
  const searchQuery = translateSearchQuery(query);
  const normalized = normalize(searchQuery);
  const collapsed = collapseRepeated(normalized);
  const compactQuery = collapsed.replace(/ /g, "");

  const exactMatches = exactTitleMatches(listings, searchQuery);
  if (exactMatches.length) {
    return {
      note: `Showing the shop named “${query.trim()}”.`,
      pending: false,
      results: exactMatches,
    };
  }

  const brand = footwearBrandQuery(searchQuery);
  if (brand !== undefined) {
    return {
      note: `Showing shops with products confirmed to include ${brand}.`,
      pending: false,
      results: footwearBrandShops(listings, brand),
    };
  }
  if (isFootwearCategoryQuery(searchQuery)) {
    return {
      note: `Showing shops that sell footwear.`,
      pending: false,
      results: footwearShops(listings),
    };
  }

  const intent = resolveIntent(searchQuery) ?? resolveIntent(query);
  if (!normalized && !intent) {
    return {
      note: `No matching listings found for “${query.trim()}”.`,
      pending: false,
      results: [],
    };
  }

  if (normalized && compactQuery.length <= 2) {
    const results = listings
      .filter((item) => {
        const title = normalize(item.title);
        return title.split(" ").some((word) => word.startsWith(compactQuery));
      })
      .sort((left, right) => {
        const leftStarts = normalize(left.title).startsWith(compactQuery) ? 0 : 1;
        const rightStarts = normalize(right.title).startsWith(compactQuery) ? 0 : 1;
        return leftStarts - rightStarts || left.title.localeCompare(right.title);
      });
    return { note: `Showing listings whose name starts with "${query.trim()}".`, pending: false, results };
  }

  if (intent) {
    return {
      note: `Showing stores at Livat Hammersmith that offer products related to “${query.trim()}”.`,
      pending: false,
      results: searchIntentResults(listings, intent, searchQuery),
    };
  }

  const queryTerms = Array.from(new Set([
    ...normalized.split(" "),
    ...collapsed.split(" "),
  ])).filter((term) => term.length >= 2);

  const ranked = listings
    .map((item) => {
      const text = itemText(item);
      const words = text.split(" ");
      const score = queryTerms.reduce((total, term) => {
        const best = Math.max(0, ...words.map((word) => similarity(term, word)));
        return total + best;
      }, 0) / Math.max(1, queryTerms.length);
      return { item, score };
    })
    .filter(({ score }) => score >= 0.45)
    .sort((left, right) => right.score - left.score || left.item.title.localeCompare(right.item.title))
    .map(({ item }) => item);

  return { note: `Fuzzy search matched results for “${query.trim()}”.`, pending: false, results: ranked };
}
