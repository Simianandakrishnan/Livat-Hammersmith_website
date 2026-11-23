"""Clean the combined search CSV (remove expired promotions, flag weak pages).

Can be run directly (``python clean_browser_data.py``) or imported:
``clean_browser_data.run(input_file, output_file)``.
"""

import re
from pathlib import Path

import pandas as pd

# Defaults are anchored to this file's folder, not the current directory.
PROJECT_DIR = Path(__file__).resolve().parent
INPUT_FILE = PROJECT_DIR / "livli_search_data.csv"
OUTPUT_FILE = PROJECT_DIR / "livli_search_data_clean.csv"

# Remove expired Christmas promotions from text fields.
CHRISTMAS_PATTERNS = [
    r"Experience the magic of Christmas at Livat.*?(?=Find out more|$)",
    r"Christmas at Livat!? .*?(?=Find out more|$)",
    r"Livat Christmas Market!? .*?(?=Find out more|$)",
    r"Nov\s+13\s*-\s*Nov\s+30,\s*2025",
    r"\bPast event\b",
]


def run(input_file=INPUT_FILE, output_file=OUTPUT_FILE):
    """Clean ``input_file`` and write ``output_file``. Returns the DataFrame."""
    input_file, output_file = Path(input_file), Path(output_file)

    # Load the combined dataset containing main pages,
    # restaurant pages, and individual shop pages.
    df = pd.read_csv(input_file).fillna("")

    print(f"Input dataset: {input_file.name}")
    print(f"Records before cleaning: {len(df)}")

    # Text columns only. (Works on pandas 2 and 3; 'object' alone is
    # deprecated for string columns in pandas 3.)
    text_columns = [
        column for column in df.columns
        if not pd.api.types.is_numeric_dtype(df[column])
        and not pd.api.types.is_bool_dtype(df[column])
    ]

    for column in text_columns:
        for pattern in CHRISTMAS_PATTERNS:
            df[column] = df[column].apply(
                lambda value: re.sub(
                    pattern,
                    "",
                    str(value),
                    flags=re.IGNORECASE | re.DOTALL,
                )
            )

    # Ensure the content status column exists.
    if "content_status" not in df.columns:
        df["content_status"] = "Available"

    # Mark very short pages for verification.
    if "content" in df.columns:
        short_content = df["content"].astype(str).str.strip().str.len() < 50
        df.loc[short_content, "content_status"] = "Needs content verification"

    # Do not display unverified centre-wide opening hours.
    if "url" in df.columns and "content" in df.columns:
        centre_hours = (
            df["url"].astype(str).str.rstrip("/").str.endswith("/opening-hours")
        )

        df.loc[centre_hours, "content"] = ""
        df.loc[centre_hours, "content_status"] = "Needs content verification"

        # Costa Coffee stays flagged unless its content actually names
        # "Costa Coffee" (e.g. valid browser-scraped content).
        costa = df["url"].astype(str).str.rstrip("/").str.endswith(
            "/eat-and-drink/costa-coffee"
        )
        names_costa = df["content"].astype(str).str.contains(
            r"\bCosta Coffee\b", case=False, regex=True
        )
        df.loc[costa & ~names_costa, "content_status"] = (
            "Needs content verification"
        )

    # Save the cleaned dataset.
    df.to_csv(output_file, index=False)

    print(f"\nCleaned dataset saved: {output_file.name}")
    print(f"Total records: {len(df)}")

    # Report how many individual shop pages are available.
    if "url" in df.columns:
        shop_pages = df["url"].astype(str).str.contains(
            r"/shops/[^/]+/?$", regex=True
        )
        print(f"Individual shop pages: {shop_pages.sum()}")

    # Verify expired Christmas content was removed from the homepage.
    if "url" in df.columns and "content" in df.columns:
        homepage = df["url"].astype(str).str.rstrip("/").str.endswith(
            "/hammersmith/en"
        )
        homepage_text = " ".join(df.loc[homepage, "content"].astype(str))
        print(
            "Old Christmas phrase remains:",
            "Experience the magic of Christmas at Livat" in homepage_text,
        )

    print("\nCleaning completed.")
    return df


if __name__ == "__main__":
    run()
