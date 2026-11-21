
import re
import pandas as pd
from pathlib import Path

INPUT_FILE = Path("livli_search_data.csv")
OUTPUT_FILE = Path("livli_search_data_final.csv")

if not INPUT_FILE.exists():
    raise FileNotFoundError(f"File not found: {INPUT_FILE}")

df = pd.read_csv(INPUT_FILE).fillna("")

# Remove only the specified expired promotional phrases.
expired_phrases = [
    r"Christmas at Livat!.*?(?=Find out more|$)",
    r"Livat Christmas Market!.*?(?=Find out more|$)",
    r"Nov\s+13\s*-\s*Nov\s+30,\s*2025",
    r"\bPast event\b",
]

def clean_content(content):
    text = str(content)

    for phrase in expired_phrases:
        text = re.sub(
            phrase,
            " ",
            text,
            flags=re.IGNORECASE | re.DOTALL
        )

    return re.sub(r"\s+", " ", text).strip()

df["content"] = df["content"].apply(clean_content)

# Exclude unverified opening hours from the search dataset.
# Keep the original data unchanged.
opening_mask = df["url"].str.contains(
    "/opening-hours", case=False, na=False
)
df.loc[opening_mask, "content"] = ""

df.to_csv(OUTPUT_FILE, index=False, encoding="utf-8-sig")

print("=" * 50)
print("CLEANING COMPLETED")
print("=" * 50)
print("Original pages:", len(pd.read_csv(INPUT_FILE)))
print("Cleaned pages:", len(df))
print("Output file:", OUTPUT_FILE.resolve())

# Flag opening hours for manual review.
opening_pages = df[
    df["url"].str.contains("/opening-hours", case=False, na=False)
]

if not opening_pages.empty:
    print("\nOpening-hours page needs verification.")
    print("The script does not invent or update opening hours.")

print("\nOriginal dataset remains unchanged.")
