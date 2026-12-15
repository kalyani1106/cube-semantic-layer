import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.append(str(ROOT / "ai_semantic_api"))

import os
import json
from metadata import MetadataCatalog
from cube_client import CubeClient
from validator import QueryValidator
from models import QueryPlan
from google import genai
from google.genai import types

key = os.getenv("GEMINI_API_KEY")
if not key:
    raise RuntimeError("Set GEMINI_API_KEY in environment before running this script.")
client = genai.Client(api_key=key)

cube_cl = CubeClient("http://localhost:4000", os.getenv("CUBEJS_API_SECRET", ""))
catalog = MetadataCatalog(cube_cl)
validator = QueryValidator(catalog)

test_questions = [
    "How many orders were placed?",
    "Which product category generated the highest revenue?",
    "What is the total employee salary in the IT department?",
    "What was the bitcoin stock price yesterday?"
]

from planner import LLMQueryPlanner
planner_temp = LLMQueryPlanner(metadata_catalog=catalog)

print("--- Testing Gemini Free API Plan Generation ---")
for q in test_questions:
    sys_prompt = planner_temp._build_system_prompt(q)
    full_prompt = f"{sys_prompt}\n\nUser analytical question: {q}"
    
    resp = client.models.generate_content(
        model="gemini-flash-latest",
        contents=full_prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            temperature=0.0
        )
    )
    data = json.loads(resp.text)
    plan = QueryPlan(**data)
    print(f"\nQuestion: {q}")
    print(f"Status:   {plan.status}")
    print(f"Intent:   {plan.intent}")
    print(f"Measures: {plan.measures}")
    print(f"Dims:     {plan.dimensions}")
    print(f"Filters:  {plan.filters}")
    print(f"Order:    {plan.order}")
    print(f"Limit:    {plan.limit}")
    
    if plan.status == "ready":
        cq = validator.validate_plan(plan)
        print(f"Validated Cube Query: {cq}")
        res = cube_cl.load_query(cq)
        print(f"Execution Data from MySQL: {res.get('data')}")
    else:
        print(f"Explanation: {plan.explanation}")
