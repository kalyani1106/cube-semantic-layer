import json
import httpx

BASE_URL = "http://127.0.0.1:8000"

QUESTIONS = [
    "Compare average salaries across departments.",
    "Which city has the most customers?",
    "Show total sales revenue for orders placed between 2026-01-01 and 2026-12-31.",
    "Rank product categories by total revenue.",
    "Compare order counts and revenue by customer city.",
    "Which employees earn above the average salary?",
    "Show monthly revenue trends for the available period."
]

def run_tests():
    client = httpx.Client(base_url=BASE_URL, timeout=120)
    results = []

    print("Running unseen question evaluation against live AI semantic API...")
    for idx, q in enumerate(QUESTIONS, 1):
        print(f"\n[{idx}/{len(QUESTIONS)}] Testing question: {q}")
        try:
            resp = client.post("/ask", json={"question": q})
            status_code = resp.status_code
            try:
                body = resp.json()
            except Exception:
                body = resp.text

            res_record = {
                "question": q,
                "http_status": status_code,
                "body": body
            }
            results.append(res_record)
            print(f"  -> HTTP {status_code}")
            if status_code == 200:
                print(f"  -> Query: {json.dumps(body.get('generated_cube_query'))}")
                print(f"  -> Rows: {body.get('row_count')}")
                print(f"  -> Data sample: {json.dumps(body.get('results')[:2])}")
            else:
                print(f"  -> Detail: {body.get('detail') if isinstance(body, dict) else body}")

        except Exception as exc:
            print(f"  -> Error: {exc}")
            results.append({
                "question": q,
                "http_status": "error",
                "error": str(exc)
            })

    with open("ai_semantic_api/unseen_evaluation_results.json", "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)

    print("\nAll unseen questions evaluated. Saved to ai_semantic_api/unseen_evaluation_results.json")

if __name__ == "__main__":
    run_tests()
