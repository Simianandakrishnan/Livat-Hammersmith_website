import assert from "node:assert/strict";
import test from "node:test";
import { autocompleteData, smartSearch } from "./search.ts";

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

test("autocomplete and search suggest relevant stores for unlisted products like puma or nike", () => {
  const listings = [
    listing("Foot Locker", "Shops", "shops footwear menswear"),
    listing("JD Sports", "Shops", "shops sport"),
    listing("Costa Coffee", "Food & Drink", "food drink coffee"),
  ];

  const pumaResults = autocompleteData(listings, "puma");
  assert.ok(pumaResults.length > 0);
  assert.ok(pumaResults.some((item) => item.title === "Foot Locker" || item.title === "JD Sports"));

  const smartPuma = smartSearch(listings, "puma").results;
  assert.ok(smartPuma.length > 0);
  assert.ok(smartPuma.some((item) => item.title === "Foot Locker" || item.title === "JD Sports"));
});
