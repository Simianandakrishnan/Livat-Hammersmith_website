import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import {
  autocompleteData,
  normalSearch,
  smartSearch,
  translateSearchQuery,
} from "./search.ts";

const catalog = JSON.parse(
  readFileSync(new URL("../data/listings.json", import.meta.url), "utf8"),
);
const shopListings = catalog.filter((item) => item.category === "Shops");

function listing(title, category = "Shops", labels = "shops") {
  return {
    title,
    category,
    url: `https://example.test/${title.toLowerCase().replaceAll(" ", "-")}`,
    description: "",
    content: "",
    imageUrl: "",
    labels,
    active: true,
  };
}

test("single-letter autocomplete returns every matching listing", () => {
  const listings = Array.from({ length: 12 }, (_, index) =>
    listing(`Alpha Store ${index + 1}`),
  );

  assert.equal(autocompleteData(listings, "a").length, 12);
});

test("fuzzy Smart Search matches a pizza typo to food listings only", () => {
  const listings = [
    listing("Chamber 9", "Food & Drink", "food drink food"),
    listing("Costa Coffee", "Food & Drink", "food drink coffee"),
    listing("Wasabi", "Food & Drink", "food drink food"),
    listing("Foot Locker", "Shops", "shops footwear"),
  ];

  const results = smartSearch(listings, "pizaa").results;

  assert.equal(results.length, 3);
  assert.ok(results.every((item) => item.category === "Food & Drink"));
});

test("fuzzy Smart Search matches misspelled coffee to relevant listings", () => {
  const listings = [
    listing("Chamber 9", "Food & Drink", "food drink coffee"),
    listing("Costa Coffee", "Food & Drink", "food drink coffee"),
    listing("Wasabi", "Food & Drink", "food drink food"),
  ];

  const results = smartSearch(listings, "cofee").results;

  assert.deepEqual(results.map((item) => item.title).sort(), ["Chamber 9", "Costa Coffee"]);
});

test("autocomplete searches listing descriptions and arbitrary terms", () => {
  const listings = [
    {
      ...listing("Mobile World"),
      description: "Repairs for phones and mobile devices",
    },
    listing("Pizza Place", "Food & Drink", "pizza italian pasta"),
  ];

  const results = autocompleteData(listings, "mobile repair");

  assert.equal(results[0]?.title, "Mobile World");
});

test("footwear brand search only returns shops whose source data names that brand", () => {
  const titles = (results) => results.map((item) => item.title);

  assert.deepEqual(titles(normalSearch(shopListings, "nIkE").results), ["JD Sports"]);
  assert.deepEqual(titles(smartSearch(shopListings, "ADIDAS").results), ["JD Sports"]);
  assert.deepEqual(titles(autocompleteData(shopListings, "Nike")), ["JD Sports"]);
  assert.deepEqual(titles(normalSearch(shopListings, "Puma").results), []);
  assert.deepEqual(titles(smartSearch(shopListings, "Reebok").results), []);
});

test("shoe and footwear queries return every shop with confirmed footwear offerings", () => {
  const expected = ["Clarks", "Foot Locker", "JD Sports"];

  for (const query of ["Shoes", "Footwear"]) {
    assert.deepEqual(
      normalSearch(shopListings, query).results.map((item) => item.title).sort(),
      expected,
    );
    assert.deepEqual(
      smartSearch(shopListings, query).results.map((item) => item.title).sort(),
      expected,
    );
  }
});

test("specific shop-name search continues to return that shop", () => {
  assert.deepEqual(
    normalSearch(shopListings, "Foot Locker").results.map((item) => item.title),
    ["Foot Locker"],
  );
});

test("Tamil clothing searches return matching clothing shops only", () => {
  for (const query of ["ஆடை கடை", "ஆடம்பாடு கடை"]) {
    const results = smartSearch(shopListings, query).results;

    assert.ok(results.length > 0);
    assert.ok(results.every((item) =>
      item.shopCategories?.some((category) =>
        ["Fashion", "Womenswear", "Menswear", "Childrenswear"].includes(category)
      )
    ), results.map((item) => `${item.title}: ${item.shopCategories?.join(", ")}`).join("; "));
  }
});

test("Tamil food-shop searches return food listings only", () => {
  const listings = [
    listing("Chamber 9", "Food & Drink", "food drink food"),
    listing("Costa Coffee", "Food & Drink", "food drink coffee"),
    listing("Primark", "Shops", "shops fashion clothes"),
  ];

  for (const search of [smartSearch, (items, query) => normalSearch(items, query)]) {
    const results = search(listings, "சாப்பாடு கடை").results;

    assert.deepEqual(results.map((item) => item.title).sort(), ["Chamber 9", "Costa Coffee"]);
  }
});

test("multilingual intent translation supports typed and spoken queries", () => {
  const listings = [
    listing("Chamber 9", "Food & Drink", "food drink coffee"),
    listing("Costa Coffee", "Food & Drink", "food drink coffee"),
    listing("Clarks", "Shops", "shops footwear"),
    listing("Primark", "Shops", "shops fashion clothes"),
  ];

  assert.match(translateSearchQuery("dónde puedo comprar zapatos"), /shoes/);
  assert.match(translateSearchQuery("我想买咖啡"), /coffee/);
  assert.deepEqual(
    smartSearch(listings, "我想买咖啡").results.map((item) => item.title).sort(),
    ["Chamber 9", "Costa Coffee"],
  );
  assert.deepEqual(
    normalSearch(listings, "dónde puedo comprar zapatos").results.map((item) => item.title),
    ["Clarks"],
  );
  assert.deepEqual(
    autocompleteData(listings, "dónde puedo comprar zapatos").map((item) => item.title),
    ["Clarks"],
  );
});

test("natural-language coffee searches exclude unrelated listings", () => {
  const listings = [
    listing("Costa Coffee", "Food & Drink", "food drink coffee"),
    listing("Chamber 9", "Food & Drink", "food drink coffee"),
    {
      ...listing("Wasabi", "Food & Drink", "food drink food"),
      description: "A Japanese fast food chain",
    },
    {
      ...listing("Atelier100", "Shops", "shops fashion"),
      description: "Where can I buy coffee and clothes?",
    },
    {
      ...listing("EE", "Shops", "shops electronic media"),
      description: "Where can I buy coffee with my phone?",
    },
    {
      ...listing("Lidl", "Shops", "shops grocery"),
      description: "Where can I buy coffee and groceries?",
    },
  ];

  assert.deepEqual(
    normalSearch(listings, "Where can I buy coffee").results.map((item) => item.title).sort(),
    ["Chamber 9", "Costa Coffee"],
  );
  assert.deepEqual(
    normalSearch(catalog, "Where can I buy coffee").results.map((item) => item.title).sort(),
    ["Chamber 9", "Costa Coffee"],
  );
});

test("unsupported non-Latin queries do not return every listing", () => {
  assert.deepEqual(smartSearch(shopListings, "こんにちは").results, []);
  assert.deepEqual(normalSearch(shopListings, "こんにちは").results, []);
});

test("autocomplete and smartSearch match repeated letter typos and short prefixes like piz and pizzzz", () => {
  const listings = [
    listing("Chamber 9", "Food & Drink", "food drink coffee"),
    listing("Costa Coffee", "Food & Drink", "food drink coffee"),
    listing("Wasabi", "Food & Drink", "food drink food"),
    listing("Primark", "Shops", "shops fashion clothes"),
  ];

  // Test "piz" and "pizzzz" in autocomplete
  const autoPiz = autocompleteData(listings, "piz");
  assert.ok(autoPiz.length > 0);
  assert.ok(autoPiz.every((item) => item.category === "Food & Drink"));

  const autoPizzzz = autocompleteData(listings, "pizzzz");
  assert.ok(autoPizzzz.length > 0);
  assert.ok(autoPizzzz.every((item) => item.category === "Food & Drink"));

  // Test store name typo in autocomplete
  const autoWasabi = autocompleteData(listings, "wazabi");
  assert.equal(autoWasabi[0]?.title, "Wasabi");

  // Test "pizzzz" in smartSearch
  const smartPizzzz = smartSearch(listings, "pizzzz").results;
  assert.ok(smartPizzzz.length > 0);
  assert.ok(smartPizzzz.every((item) => item.category === "Food & Drink"));
});

test("brand search matches only brands present in the shop's data", () => {
  const listings = [
    listing("Foot Locker", "Shops", "shops footwear menswear"),
    {
      ...listing("JD Sports", "Shops", "shops sport"),
      content: "Stocks Nike and adidas trainers.",
    },
    listing("Costa Coffee", "Food & Drink", "food drink coffee"),
  ];

  const pumaResults = autocompleteData(listings, "puma");
  assert.deepEqual(pumaResults, []);

  const smartPuma = smartSearch(listings, "puma").results;
  assert.deepEqual(smartPuma, []);

  assert.deepEqual(
    normalSearch(listings, "nIkE").results.map((item) => item.title),
    ["JD Sports"],
  );
});

test("shop listings show product categories instead of the broad Shops category", () => {
  const atelier100 = shopListings.find((item) => item.title === "Atelier100");
  const primark = shopListings.find((item) => item.title === "Primark");
  const lidlDuplicate = shopListings.find((item) => item.title === "Lidl-1");
  const clarks = shopListings.find((item) => item.title === "Clarks");
  const footLocker = shopListings.find((item) => item.title === "Foot Locker");
  const jdSports = shopListings.find((item) => item.title === "JD Sports");
  const sook = shopListings.find((item) => item.title === "Sook");
  const three = shopListings.find((item) => item.title === "Three333");

  assert.deepEqual(atelier100.shopCategories, [
    "Accessories & Watches",
    "Womenswear",
    "Menswear",
    "Home & Decor",
    "Other",
  ]);
  assert.deepEqual(primark.shopCategories, [
    "Womenswear",
    "Menswear",
    "Childrenswear",
    "Home & Decor",
  ]);
  assert.deepEqual(lidlDuplicate.shopCategories, ["Grocery"]);
  assert.deepEqual(clarks.shopCategories, ["Footwear"]);
  assert.deepEqual(footLocker.shopCategories, ["Footwear", "Menswear"]);
  assert.deepEqual(jdSports.shopCategories, ["Sport"]);
  assert.deepEqual(sook.shopCategories, ["Other"]);
  assert.deepEqual(three.shopCategories, ["Electronic & Media"]);
  assert.ok(shopListings.every((item) =>
    Array.isArray(item.shopCategories) && !item.shopCategories.includes("Shops")
  ));
});

test("shop descriptions exclude scrape metadata and breadcrumbs", () => {
  for (const item of shopListings) {
    assert.doesNotMatch(item.description, /\bOpening\s+Hours\b/i, item.title);
    assert.doesNotMatch(item.description, /\bLivat\s+Hammersmith\b/i, item.title);
    assert.doesNotMatch(item.description, /\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b/, item.title);
    assert.doesNotMatch(item.description, /\|\s*Home\b/i, item.title);
    assert.doesNotMatch(item.description, /\bwww\./i, item.title);
  }
});
