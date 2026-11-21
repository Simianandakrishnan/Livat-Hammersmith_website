
import pandas as pd
import re

# Load scraped website pages
df = pd.read_csv("livli_pages.csv")

# Find the Eat & Drink page
pages = df[
    df["title"].str.contains("Eat & Drink", case=False, na=False)
]

if pages.empty:
    print("Eat & Drink page not found.")
else:
    content = " ".join(pages["content"].fillna(""))

    # Extract restaurant names and categories
    patterns = [
        (
            r"Chamber\s+9\s+Café",
            "Chamber 9",
            "Café"
        ),
        (
            r"IKEA\s+Restaurant\s+Restaurant,\s*Lunch,\s*Dinner,\s*Snacks,\s*Breakfast,\s*Café",
            "IKEA Restaurant",
            "Restaurant, Lunch, Dinner, Snacks, Breakfast, Café"
        ),
        (
            r"Wasabi\s+Lunch",
            "Wasabi",
            "Lunch"
        )
    ]

    restaurants = []

    for pattern, name, categories in patterns:
        if re.search(pattern, content, flags=re.IGNORECASE):
            restaurants.append({
                "name": name,
                "categories": categories,
                "source_page": "Eat & Drink"
            })

    results = pd.DataFrame(
        restaurants,
        columns=["name", "categories", "source_page"]
    )

    results.to_csv(
        "livli_restaurants.csv",
        index=False,
        encoding="utf-8-sig"
    )

    print("Restaurant extraction completed!")
    print(results.to_string(index=False))
    print("\nSaved to livli_restaurants.csv")
