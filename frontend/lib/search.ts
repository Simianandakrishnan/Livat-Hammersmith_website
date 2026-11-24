export type Listing = {
  title: string;
  category: string;
  url: string;
  description: string;
  content: string;
  imageUrl: string;
  labels: string;
  active: boolean;
  location?: string;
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
};

const INTENTS: SearchIntent[] = [
  {
    categories: ["Food & Drink"],
    aliases: ["pizza", "pizzas", "italian", "pasta"],
    terms: ["pizza", "italian", "pasta", "restaurant", "food"],
  },
  {
    categories: ["Food & Drink"],
    aliases: ["sushi", "japanese", "asian", "ramen", "noodles"],
    terms: ["sushi", "japanese", "asian", "ramen", "noodles", "wasabi"],
  },
  {
    categories: ["Food & Drink"],
    aliases: ["coffee", "cafe", "cafes", "espresso", "latte", "tea", "chai"],
    terms: ["coffee", "cafe", "espresso", "latte", "tea", "chai"],
  },
  {
    categories: ["Food & Drink"],
    aliases: ["burger", "burgers", "restaurant", "restaurants", "food", "eat", "eating", "lunch", "dinner", "breakfast", "brunch", "dessert", "cake", "sandwich", "chicken", "steak"],
    terms: ["food", "restaurant", "eat", "dining", "burger", "pizza"],
  },
  {
    categories: ["Shops"],
    aliases: ["trainers", "sneakers", "shoes", "footwear", "boots", "sandals"],
    terms: ["footwear", "shoes", "trainers", "sport"],
  },
  {
    categories: ["Shops"],
    aliases: ["sportswear", "sport", "sports", "gym", "fitness", "football", "running", "yoga"],
    terms: ["sport", "sports", "trainers", "sportswear"],
  },
  {
    categories: ["Shops"],
    aliases: ["clothes", "clothing", "fashion", "apparel", "dress", "jeans", "shirt", "jacket"],
    terms: ["fashion", "clothes", "womenswear", "menswear"],
  },
  {
    categories: ["Shops"],
    aliases: ["phone", "mobile", "electronics", "laptop", "headphones", "charger"],
    terms: ["phone", "mobile", "electronics"],
  },
  {
    categories: ["Shops"],
    aliases: ["bank", "banks", "banking", "atm", "money", "mortgage", "savings"],
    terms: ["bank", "banking"],
  },
  {
    categories: ["Shops"],
    aliases: ["grocery", "groceries", "supermarket", "vegetables", "fruit", "milk", "bread"],
    terms: ["grocery", "supermarket"],
  },
  {
    categories: ["Shops"],
    aliases: ["pharmacy", "chemist", "medicine", "optician", "glasses", "eyewear"],
    terms: ["pharmacy", "optician", "glasses"],
  },
  {
    categories: ["Shops"],
    aliases: ["perfume", "fragrance", "aftershave", "cologne"],
    terms: ["perfumery", "perfume", "fragrance"],
  },
  {
    categories: ["Shops"],
    aliases: ["furniture", "sofa", "kitchen", "homeware", "decor", "lamp"],
    terms: ["home", "decor", "furniture"],
  },
  {
    categories: ["Services"],
    aliases: ["service", "services", "help"],
    terms: ["services"],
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
  const normalized = normalize(query);
  const tokens = normalized.split(" ").filter(Boolean);

  for (const intent of INTENTS) {
    if (intent.aliases.some((alias) => normalized === normalize(alias))) {
      return intent;
    }
  }

  let best: { intent: SearchIntent; score: number } | undefined;
  for (const token of tokens) {
    if (token.length < 4) continue;
    for (const intent of INTENTS) {
      for (const alias of intent.aliases) {
        const normalizedAlias = normalize(alias);
        if (normalizedAlias.includes(" ")) continue;
        const score = similarity(token, normalizedAlias);
        if (score >= 0.8 && (!best || score > best.score)) {
          best = { intent, score };
        }
      }
    }
  }
  return best?.intent;
}

function itemText(item: Listing) {
  return normalize(
    `${item.title} ${item.category} ${item.labels} ${item.description} ${item.content}`,
  );
}

function containsTerm(text: string, term: string) {
  const normalizedTerm = normalize(term);
  if (!normalizedTerm) return false;
  return ` ${text} `.includes(` ${normalizedTerm} `);
}

function scoreItem(item: Listing, query: string) {
  const title = normalize(item.title);
  const content = itemText(item);
  const normalizedQuery = normalize(query);
  let score = 0;

  if (title === normalizedQuery) score += 100;
  if (title.startsWith(normalizedQuery)) score += 50;
  if (title.includes(normalizedQuery)) score += 30;
  if (content.includes(normalizedQuery)) score += 10;

  for (const term of normalizedQuery.split(" ")) {
    if (term.length < 2) continue;
    if (title.split(" ").some((word) => word.startsWith(term))) score += 12;
    else if (content.split(" ").some((word) => word.startsWith(term))) score += 4;
  }
  return score;
}

export function autocompleteData(listings: Listing[], query: string): SearchPage[] {
  const normalized = normalize(query);
  if (!normalized) return [];

  const terms = normalized.split(" ");
  const ranked = listings
    .map((item) => {
      const title = normalize(item.title);
      const text = itemText(item);
      let score = scoreItem(item, normalized);

      if (title.startsWith(normalized)) score += 200;
      else if (title.includes(normalized)) score += 100;

      for (const term of terms) {
        if (term.length < 2) continue;
        if (title.split(" ").some((word) => word.startsWith(term))) score += 30;
        else if (text.includes(term)) score += 12;
        else {
          const fuzzyMatch = text
            .split(" ")
            .some((word) => term.length >= 4 && similarity(term, word) >= 0.82);
          if (fuzzyMatch) score += 8;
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

  const intent = resolveIntent(query);
  if (!intent) return [];

  return listings
    .filter((item) => intent.categories.includes(item.category))
    .sort((left, right) => left.title.localeCompare(right.title))
    .slice(0, 8);
}

export function normalSearch(listings: Listing[], query: string): SearchResponse {
  const results = listings
    .map((item) => ({ item, score: scoreItem(item, query) }))
    .filter(({ score }) => score > 0)
    .sort((left, right) => right.score - left.score || left.item.title.localeCompare(right.item.title))
    .map(({ item }) => item);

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
  const normalized = normalize(query);
  const compactQuery = normalized.replace(/ /g, "");
  if (compactQuery.length <= 2) {
    const results = listings
      .filter((item) => {
        const title = normalize(item.title);
        return title.split(" ").some((word) => word.startsWith(normalized));
      })
      .sort((left, right) => {
        const leftStarts = normalize(left.title).startsWith(normalized) ? 0 : 1;
        const rightStarts = normalize(right.title).startsWith(normalized) ? 0 : 1;
        return leftStarts - rightStarts || left.title.localeCompare(right.title);
      });
    return { note: `Showing listings whose name starts with "${query.trim()}".`, pending: false, results };
  }

  const intent = resolveIntent(query);
  if (intent) {
    const candidates = listings.filter((item) => intent.categories.includes(item.category));
    const results = candidates
      .map((item) => {
        const text = itemText(item);
        const directMatch = intent.terms.filter((term) =>
          containsTerm(text, term),
        ).length;
        return {
          item,
          score: directMatch * 20 + scoreItem(item, query),
        };
      })
      .filter(({ score }) => score > 0)
      .sort((left, right) => right.score - left.score || left.item.title.localeCompare(right.item.title))
      .map(({ item }) => item);
    return {
      note: `Fuzzy search focused on ${intent.categories.join(" and ")} listings.`,
      pending: false,
      results,
    };
  }

  const queryTerms = normalized.split(" ").filter((term) => term.length >= 2);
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

  return { note: "Fuzzy search matched listing names and descriptions.", pending: false, results: ranked };
}
