
import pandas as pd
import re

INPUT_FILE = "livli_search_data.csv"
OUTPUT_FILE = "livli_search_data_clean.csv"

# Load the newly combined dataset containing main pages,
# restaurant pages, and individual shop pages.
df = pd.read_csv(INPUT_FILE).fillna("")

print(f"Input dataset: {INPUT_FILE}")
print(f"Records before cleaning: {len(df)}")

# Remove expired Christmas promotions from text fields.
christmas_patterns = [
    r"Experience the magic of Christmas at Livat.*?(?=Find out more|$)",
    r"Christmas at Livat!? .*?(?=Find out more|$)",
    r"Livat Christmas Market!? .*?(?=Find out more|$)",
    r"Nov\s+13\s*-\s*Nov\s+30,\s*2025",
    r"\bPast event\b",
]

for column in df.select_dtypes(include=["object"]).columns:
    for pattern in christmas_patterns:
        df[column] = df[column].apply(
            lambda value: re.sub(
                pattern,
                "",
                str(value),
                flags=re.IGNORECASE | re.DOTALL
            )
        )

# Ensure the content status column exists.
if "content_status" not in df.columns:
    df["content_status"] = "Available"

# Mark very short pages for verification.
if "content" in df.columns:
    short_content = df["content"].astype(str).str.strip().str.len() < 50
    df.loc[short_content, "content_status"] = (
        "Needs content verification"
    )

# Do not display unverified centre-wide opening hours.
if "url" in df.columns and "content" in df.columns:
    centre_hours = (
        df["url"].astype(str).str.rstrip("/").str.endswith("/opening-hours")
    )

    df.loc[centre_hours, "content"] = ""
    df.loc[centre_hours, "content_status"] = (
        "Needs content verification"
    )

    # Costa Coffee content needs verification.
    costa = df["url"].astype(str).str.rstrip("/").str.endswith(
        "/eat-and-drink/costa-coffee"
    )
    df.loc[costa, "content_status"] = "Needs content verification"

# Save the cleaned dataset.
df.to_csv(OUTPUT_FILE, index=False)

print(f"\nCleaned dataset saved: {OUTPUT_FILE}")
print(f"Total records: {len(df)}")

# Report how many individual shop pages are available.
if "url" in df.columns:
    shop_pages = df["url"].astype(str).str.contains(
        r"/shops/[^/]+/?$",
        regex=True
    )
    print(f"Individual shop pages: {shop_pages.sum()}")

    print("\nShop pages found:")
    for url in df.loc[shop_pages, "url"]:
        print(url)

# Verify expired Christmas content was removed from the homepage.
if "url" in df.columns and "content" in df.columns:
    homepage = df["url"].astype(str).str.rstrip("/").str.endswith(
        "/hammersmith/en"
    )
    homepage_text = " ".join(
        df.loc[homepage, "content"].astype(str)
    )

    print(
        "\nOld Christmas phrase remains:",
        "Experience the magic of Christmas at Livat" in homepage_text
    )

print("\nCleaning completed.")
