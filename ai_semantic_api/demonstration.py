import json
import sys
from pathlib import Path

# Add project directory to sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi.testclient import TestClient
import main

client = TestClient(main.app)

questions = [
    "What is the average staff salary across departments?",
    "Show me total quantity of items sold grouped by product category",
    "How many registered customers do we have in each city?",
    "Can you forecast our company profit margins for the next five years?",
    "Give me the best data",
]

print("=" * 80)
print("LIVE DEMONSTRATION OF UNSEEN QUESTIONS (ZERO HARDCODED RULES)")
print("=" * 80)

for idx, q in enumerate(questions, 1):
    print(f"\n--- UNSEEN QUESTION {idx}: '{q}' ---")
    response = client.post("/ask", json={"question": q})
    print(f"HTTP Status: {response.status_code}")
    print("Response JSON:")
    print(json.dumps(response.json(), indent=2))
