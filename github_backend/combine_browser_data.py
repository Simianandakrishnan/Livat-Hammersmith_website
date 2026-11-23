
from pathlib import Path
import re

import pandas as pd


PROJECT_DIR = Path(__file__).parent

MAIN_FILE = PROJECT_DIR / "livli_pages.csv"
RESTAURANT_FILE = PROJECT_DIR / "livli_restaurant_pages_browser.csv"
OUTPUT_FILE = PROJECT_DIR / "livli_search_data_browser.csv"


def clean_text(value):
    """Clean whitespace and remove obvious navigation noise."""
    text = str(value or "")
    text = re.sub(r"\s+", " ", text).strip()

    # Remove common navigation fragments.
    text = re.sub(r"^Home\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"^Eat\s*&\s*Drink\s*", "", text, flags=re.IGNORECASE)

    return text.strip()


def main():
    if not MAIN_FILE.exists():
        raise FileNotFoundError(f"Missing file: {MAIN_FILE}")

    if not RESTAURANT_FILE.exists():
        raise FileNotFoundError(f"Missing file: {RESTAURANT_FILE}")

    main_df = pd.read_csv(MAIN_FILE).fillna("")
    restaurant_df = pd.read_csv(RESTAURANT_FILE).fillna("")

    # Standardize the main-page dataset.
    main_df = main_df[["title", "url", "content"]].copy()
    main_df["title"] = main_df["title"].astype(str).str.strip()
    main_df["url"] = main_df["url"].astype(str).str.strip()
    main_df["content"] = main_df["content"].apply(clean_text)

    # Use browser-rendered content for restaurant pages.
    restaurant_df = restaurant_df[["title", "url", "content"]].copy()
    restaurant_df["title"] = restaurant_df["title"].astype(str).str.strip()
    restaurant_df["url"] = restaurant_df["url"].astype(str).str.strip()
    restaurant_df["content"] = restaurant_df["content"].apply(clean_text)

    # Remove older restaurant records before adding the browser versions.
    restaurant_urls = set(restaurant_df["url"])
    main_df = main_df[~main_df["url"].isin(restaurant_urls)]

    combined = pd.concat(
        [main_df, restaurant_df],
        ignore_index=True
    )

    combined = combined.drop_duplicates(subset=["url"], keep="last")
    combined = combined[combined["url"].str.strip() != ""]

    # Preserve missing descriptions as missing; don't fabricate them.
    combined["content"] = combined["content"].fillna("")

    combined["content_status"] = "Available"
    combined.loc[
        (combined["title"].str.casefold() == "costa coffee")
        & (
            ~combined["content"].str.contains(
                r"\bCosta Coffee\b",
                case=False,
                regex=True,
                na=False
            )
        ),
        "content_status"
    ] = "Needs content verification"

    combined.to_csv(
        OUTPUT_FILE,
        index=False,
        encoding="utf-8-sig"
    )

    print("Combined dataset created successfully.")
    print("Output:", OUTPUT_FILE)
    print("Total pages:", len(combined))
    print("\nContent status:")
    print(combined["content_status"].value_counts().to_string())

    print("\nRestaurant records:")
    mask = combined["title"].str.contains(
        r"Chamber 9|Costa Coffee|IKEA Restaurant|Wasabi",
        case=False,
        regex=True,
        na=False
    )

    print(
        combined.loc[
            mask,
            ["title", "url", "content_status", "content"]
        ].to_string(index=False)
    )


if __name__ == "__main__":
    main()
