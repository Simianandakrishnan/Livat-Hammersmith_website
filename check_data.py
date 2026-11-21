
import pandas as pd
from pathlib import Path

# Load the scraped website data
file_path = Path("livli_search_data.csv")

if not file_path.exists():
    print(f"Error: {file_path} was not found.")
    print("Run this script from your ai_ml_search project folder.")
    raise SystemExit(1)

df = pd.read_csv(file_path).fillna("")

print("=" * 60)
print("LIVAT WEBSITE DATA QUALITY CHECK")
print("=" * 60)

# 1. Basic dataset information
print(f"\nTotal pages: {len(df)}")
print(f"Columns: {list(df.columns)}")

# 2. Check missing titles and content
missing_titles = df["title"].astype(str).str.strip().eq("").sum()
missing_content = df["content"].astype(str).str.strip().eq("").sum()

print("\n--- Missing Data ---")
print(f"Pages with missing titles: {missing_titles}")
print(f"Pages with missing content: {missing_content}")

# 3. Check duplicate URLs
duplicate_urls = df[
    df["url"].astype(str).duplicated(keep=False)
].sort_values("url")

print("\n--- Duplicate URLs ---")
if duplicate_urls.empty:
    print("No duplicate URLs found.")
else:
    print(duplicate_urls[["title", "url"]].to_string(index=False))

# 4. Find pages with very little extracted content
df["content_length"] = df["content"].astype(str).str.len()

short_pages = df[df["content_length"] < 100]

print("\n--- Pages With Less Than 100 Characters ---")
if short_pages.empty:
    print("No very short pages found.")
else:
    print(
        short_pages[["title", "url", "content_length"]]
        .to_string(index=False)
    )

# 5. Flag possible outdated content for manual review
outdated_terms = [
    "christmas",
    "boxing day",
    "new years eve",
    "2025",
    "past event",
]

print("\n--- Possible Outdated Content (Review Required) ---")

found_outdated = False

for _, row in df.iterrows():
    content = str(row["content"]).lower()
    title = str(row["title"]).lower()

    matches = [
        term
        for term in outdated_terms
        if term in content or term in title
    ]

    if matches:
        found_outdated = True
        print(f"\nTitle: {row['title']}")
        print(f"URL: {row['url']}")
        print(f"Possible outdated terms: {', '.join(matches)}")

        # Print a short preview for inspection
        print(f"Content preview: {str(row['content'])[:250]}")

if not found_outdated:
    print("No matching outdated terms found.")

print("\n" + "=" * 60)
print("DATA QUALITY CHECK COMPLETED")
print("=" * 60)


