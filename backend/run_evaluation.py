
from pathlib import Path

import pandas as pd
from sentence_transformers import SentenceTransformer
from sklearn.metrics.pairwise import cosine_similarity


BASE_DIR = Path(__file__).parent
DATA_FILE = BASE_DIR / "livli_search_data_clean.csv"
EVALUATION_FILE = BASE_DIR / "search_evaluation.csv"

MODEL_NAME = "all-MiniLM-L6-v2"
TOP_K = 3


def load_data():
    if not DATA_FILE.exists():
        raise FileNotFoundError(
            f"Search data file not found: {DATA_FILE}"
        )

    if not EVALUATION_FILE.exists():
        raise FileNotFoundError(
            f"Evaluation file not found: {EVALUATION_FILE}"
        )

    pages = pd.read_csv(DATA_FILE)
    tests = pd.read_csv(EVALUATION_FILE)

    required = {"title", "url", "content"}
    if not required.issubset(pages.columns):
        raise ValueError(
            "livli_search_data_clean.csv must contain title, url, content."
        )

    if not {"query", "expected_page"}.issubset(tests.columns):
        raise ValueError(
            "search_evaluation.csv must contain query and expected_page."
        )

    pages = pages.dropna(subset=["url"]).copy()
    pages["title"] = pages["title"].fillna("").astype(str)
    pages["url"] = pages["url"].fillna("").astype(str)
    pages["content"] = pages["content"].fillna("").astype(str)

    pages = pages.drop_duplicates("url").reset_index(drop=True)

    pages["search_text"] = (
        pages["title"] + ". " + pages["content"]
    )

    return pages, tests


def get_ranked_results(query, pages, model, embeddings):
    query_embedding = model.encode(
        [query],
        convert_to_numpy=True,
        show_progress_bar=False,
    )

    scores = cosine_similarity(query_embedding, embeddings)[0]
    ranking_scores = scores.copy()

    query_words = set(
        __import__("re").findall(r"[a-z0-9]+", query.lower())
    )

    stop_words = {
        "a", "an", "the", "is", "are", "was", "were",
        "where", "what", "when", "which", "who", "how",
        "do", "does", "did", "can", "could", "would",
        "i", "me", "my", "we", "our", "you", "your",
        "to", "for", "of", "in", "on", "at", "and",
        "or", "please", "tell", "show", "find", "about",
        "get", "with", "from", "there", "near",
    }

    keywords = query_words - stop_words

    for i, row in pages.iterrows():
        title = row["title"].lower()
        content = row["content"].lower()

        title_matches = sum(word in title for word in keywords)
        content_matches = sum(word in content for word in keywords)

        ranking_scores[i] += min(title_matches * 0.08, 0.40)
        ranking_scores[i] += min(content_matches * 0.015, 0.15)

    parking_keywords = {
        "parking", "park", "car", "cars", "vehicle",
        "vehicles", "transport", "directions", "travel",
        "spaces", "space", "charger", "chargers",
        "charging", "charge", "electric", "ev",
        "disabled", "bays", "rates", "height",
        "restriction", "restrictions", "fee", "fees",
        "cost", "ticket", "tickets",
    }

    opening_keywords = {
        "opening", "hours", "open", "closed",
        "closing", "timings", "timing",
    }

    shop_keywords = {
        "shop", "shops", "store", "stores", "shopping", "retail",
    }

    restaurant_keywords = {
        "restaurant", "restaurants", "food", "eat", "drink",
        "dining", "lunch", "dinner", "breakfast", "cafe", "coffee",
    }

    if query_words & parking_keywords:
        for i, title in enumerate(pages["title"]):
            if "get to us" in title.lower():
                ranking_scores[i] += 1.00

    if query_words & opening_keywords:
        for i, title in enumerate(pages["title"]):
            if "opening hours" in title.lower():
                ranking_scores[i] += 0.70

    if query_words & shop_keywords:
        for i, title in enumerate(pages["title"]):
            if title.lower().strip().startswith("shops"):
                ranking_scores[i] += 0.35

    if query_words & restaurant_keywords:
        for i, title in enumerate(pages["title"]):
            title_lower = title.lower()

            if any(
                name in title_lower
                for name in [
                    "eat & drink",
                    "restaurant",
                    "costa coffee",
                    "chamber 9",
                    "wasabi",
                ]
            ):
                ranking_scores[i] += 0.20

    ranked_indices = ranking_scores.argsort()[::-1]

    results = []

    for i in ranked_indices:
        title_lower = pages.iloc[i]["title"].lower()

        boosted_page = (
            (
                bool(query_words & parking_keywords)
                and "get to us" in title_lower
            )
            or (
                bool(query_words & opening_keywords)
                and "opening hours" in title_lower
            )
        )

        if scores[i] < 0.15 and not boosted_page:
            continue

        results.append({
            "title": pages.iloc[i]["title"],
            "url": pages.iloc[i]["url"],
            "semantic_score": float(scores[i]),
            "ranking_score": float(ranking_scores[i]),
        })

        if len(results) >= TOP_K:
            break

    return results


def main():
    pages, tests = load_data()

    print("Loading AI model...")
    model = SentenceTransformer(MODEL_NAME)

    print("Creating embeddings...")
    embeddings = model.encode(
        pages["search_text"].tolist(),
        convert_to_numpy=True,
        show_progress_bar=True,
    )

    evaluation_results = []

    for _, test in tests.iterrows():
        query = str(test["query"])
        expected = str(test["expected_page"])

        results = get_ranked_results(
            query, pages, model, embeddings
        )

        titles = [result["title"] for result in results]

        top1_match = (
            bool(titles)
            and expected.casefold() in titles[0].casefold()
        )

        top3_match = any(
            expected.casefold() in title.casefold()
            for title in titles[:TOP_K]
        )

        evaluation_results.append({
            "query": query,
            "expected_page": expected,
            "top_1_result": titles[0] if titles else "No result",
            "top_3_results": " | ".join(titles),
            "top_1_correct": top1_match,
            "top_3_correct": top3_match,
        })

    results_df = pd.DataFrame(evaluation_results)

    top1_accuracy = results_df["top_1_correct"].mean() * 100
    top3_accuracy = results_df["top_3_correct"].mean() * 100

    output_file = BASE_DIR / "evaluation_results.csv"
    results_df.to_csv(output_file, index=False)

    print("\nEVALUATION RESULTS")
    print("=" * 60)
    print(results_df.to_string(index=False))

    print("\nSUMMARY")
    print(f"Total test queries: {len(results_df)}")
    print(f"Top-1 Accuracy: {top1_accuracy:.2f}%")
    print(f"Top-3 Accuracy: {top3_accuracy:.2f}%")
    print(f"Detailed results saved to: {output_file}")


if __name__ == "__main__":
    main()
