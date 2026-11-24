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
