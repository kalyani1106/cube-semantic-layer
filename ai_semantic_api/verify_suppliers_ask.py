import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ai_semantic_api"))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from cube_client import CubeClient
from metadata import MetadataCatalog
from validator import QueryValidator
from models import QueryPlan

client = CubeClient("http://localhost:4000", "local-development-secret-change-me")
catalog = MetadataCatalog(client, ttl_seconds=1)
catalog.refresh()

validator = QueryValidator(catalog)

# Simulate AI planning "Count of suppliers and average rating by country"
raw_plan = QueryPlan(
    status="ready",
    intent="Count of suppliers and average rating by country",
    measures=["suppliers.count", "suppliers.average_rating"],
    dimensions=["suppliers.country"],
    order=[["suppliers.count", "desc"]],
    limit=10
)

validated_cube_query = validator.validate_plan(raw_plan)
print("Validated Cube Query:", validated_cube_query)

res = client.load_query(validated_cube_query)
data = res.get("data", [])
print(f"Cube Query returned {len(data)} rows:")
for row in data:
    print(" ", row)

assert len(data) == 3
print("\n[SUCCESS] Generated semantic model 'suppliers' successfully executed and returned live results!")
