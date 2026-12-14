"""Regression tests for short-prefix and typo-based category search."""
import ast
import re
import unittest
from difflib import get_close_matches
from pathlib import Path

import pandas as pd

APP = Path(__file__).resolve().parents[1] / "app.py"


def load_search_helpers():
    tree = ast.parse(APP.read_text(encoding="utf-8"))
    namespace = {
        "re": re,
        "get_close_matches": get_close_matches,
        "BRAND_CATEGORIES": {},
        "pd": pd,
    }
    wanted = {"norm", "_register_brands", "brand_match", "intent_match", "search_data"}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in wanted:
            exec(compile(ast.Module(body=[node], type_ignores=[]), str(APP), "exec"), namespace)
        elif (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Name)
            and node.value.func.id == "_register_brands"
        ):
            exec(compile(ast.Module(body=[node], type_ignores=[]), str(APP), "exec"), namespace)
    namespace["page_labels"] = lambda row: str(row.get("labels", ""))
    return namespace


class ShortPrefixIntentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ns = load_search_helpers()

    def test_piz_resolves_to_food(self):
        self.assertIn("food", self.ns["intent_match"]("piz")[1])

    def test_typo_pizzzza_resolves_to_food(self):
        self.assertIn("food", self.ns["intent_match"]("pizzzza")[1])

    def test_sh_resolves_to_shops_and_footwear(self):
        terms = self.ns["intent_match"]("sh")[1]
        self.assertIn("shops", terms)
        self.assertIn("shoes", terms)

    def test_sho_resolves_to_footwear(self):
        terms = self.ns["intent_match"]("sho")[1]
        self.assertIn("footwear", terms)

    def test_cofee_typo_resolves_to_coffee(self):
        terms = self.ns["intent_match"]("cofee")[1]
        self.assertIn("coffee", terms)

    def test_short_prefix_search_returns_category_rows(self):
        ns = self.ns
        data = pd.DataFrame([
            {"title": "The Fragrance Shop", "url": "/shops/fragrance", "content": "", "labels": "shops perfumery"},
            {"title": "Clarks", "url": "/shops/clarks", "content": "", "labels": "shops footwear shoes"},
            {"title": "Foot Locker", "url": "/shops/foot-locker", "content": "", "labels": "shops footwear shoes"},
            {"title": "Costa Coffee", "url": "/eat-and-drink/costa", "content": "", "labels": "food drink coffee"},
        ])
        results = ns["search_data"](data, "sh")
        self.assertEqual(set(results["title"]), {"The Fragrance Shop", "Clarks", "Foot Locker"})


if __name__ == "__main__":
    unittest.main()
