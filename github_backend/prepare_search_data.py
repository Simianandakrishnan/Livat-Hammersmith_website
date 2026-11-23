
from pathlib import Path

import pandas as pd


# --------------------------------------------------
# CONFIGURATION
# --------------------------------------------------

OUTPUT_DIR = Path(__file__).parent

MAIN_FILE = OUTPUT_DIR / "livli_pages.csv"
RESTAURANT_FILE = OUTPUT_DIR / "livli_restaurant_pages.csv"
SHOP_FILE = OUTPUT_DIR / "livli_shop_pages.csv"

OUTPUT_FILE = OUTPUT_DIR / "livli_search_data.csv"


# --------------------------------------------------
# LOAD CSV FILES
# --------------------------------------------------

def load_csv(file_path):
    if not file_path.exists():
        print(f"Warning: File not found: {file_path.name}")
        return pd.DataFrame(
            columns=["title", "url", "content"]
        )

    df = pd.read_csv(file_path).fillna("")

    for column in ["title", "url", "content"]:
        if column not in df.columns:
            df[column] = ""

        df[column] = df[column].astype(str)

    return df[["title", "url", "content"]]


# --------------------------------------------------
# PREPARE SEARCH DATA
# --------------------------------------------------

def main():
    print("=" * 60)
    print("PREPARING LIVAT AI SEARCH DATA")
    print("=" * 60)

    main_df = load_csv(MAIN_FILE)
    restaurant_df = load_csv(RESTAURANT_FILE)
    shop_df = load_csv(SHOP_FILE)

    print(f"Main website pages: {len(main_df)}")
    print(f"Restaurant pages: {len(restaurant_df)}")
    print(f"Individual shop pages: {len(shop_df)}")

    combined = pd.concat(
        [main_df, restaurant_df, shop_df],
        ignore_index=True,
    )

    # Remove empty URLs and duplicate page records.
    combined["url"] = combined["url"].str.strip()
    combined = combined[combined["url"] != ""].copy()

    combined = combined.drop_duplicates(
        subset=["url"],
        keep="last",
    ).reset_index(drop=True)

    # Mark incomplete pages for review.
    combined["content_status"] = "Available"

    short_content = combined["content"].str.strip().str.len() < 50
    combined.loc[
        short_content,
        "content_status"
    ] = "Needs content verification"

    # Costa Coffee's content was previously identified as incomplete.
    costa_mask = combined["url"].str.contains(
        "costa-coffee",
        case=False,
        na=False,
    )

    combined.loc[
        costa_mask,
        "content_status"
    ] = "Needs content verification"

    # Keep centre-wide opening hours flagged until verified.
    hours_mask = combined["url"].str.contains(
        "/opening-hours",
        case=False,
        na=False,
    )

    combined.loc[
        hours_mask,
        "content_status"
    ] = "Needs content verification"

    combined.to_csv(
        OUTPUT_FILE,
        index=False,
        encoding="utf-8-sig",
    )

    print("\nCombined search data saved:")
    print(OUTPUT_FILE)

    print(f"\nTotal unique pages: {len(combined)}")
    print(f"Shop pages included: {combined['url'].str.contains('/shops/', na=False).sum()}")

    print("\nIndividual shops included:")

    shop_rows = combined[
        combined["url"].str.contains("/shops/", na=False)
    ]

    for _, row in shop_rows.iterrows():
        print(f"- {row['title']}: {row['url']}")

    print("\nData preparation completed.")


if __name__ == "__main__":
    main()
