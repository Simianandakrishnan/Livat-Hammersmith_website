
import pandas as pd

evaluation_data = [
    {
        "query": "Where can I park my car?",
        "expected_page": "Get to us",
    },
    {
        "query": "What are the opening hours?",
        "expected_page": "Opening hours",
    },
    {
        "query": "Which shops are available?",
        "expected_page": "Shops",
    },
    {
        "query": "Where can I get coffee?",
        "expected_page": "Costa Coffee",
    },
    {
        "query": "Where can I eat lunch?",
        "expected_page": "Eat & Drink",
    },
    {
        "query": "How can I reach Livat by tube?",
        "expected_page": "Get to us",
    },
]

df = pd.DataFrame(evaluation_data)

output_file = "search_evaluation.csv"
df.to_csv(output_file, index=False)

print("Evaluation dataset created successfully.")
print(f"Total test queries: {len(df)}")
print(f"Saved to: {output_file}")
print()
print(df.to_string(index=False))
