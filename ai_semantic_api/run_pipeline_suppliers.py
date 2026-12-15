import sys
import time
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from schema_generator import SchemaDiscoverer, SemanticMetadataGenerator, CubeModelGenerator, ModelLifecycleManager
from cube_client import CubeClient
from metadata import MetadataCatalog

ROOT = Path(__file__).resolve().parent.parent
env_file = ROOT / ".env"
env = {}
for line in env_file.read_text(encoding="utf-8-sig").splitlines():
    if "=" in line and not line.startswith("#"):
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip().strip('"').strip("'")

# 1. Discover Schema
discoverer = SchemaDiscoverer(
    host="127.0.0.1",
    port=int(env.get("CUBEJS_DB_PORT", 5432)),
    dbname=env.get("CUBEJS_DB_NAME", "dremio_demo"),
    user=env.get("CUBEJS_DB_USER", "postgres"),
    password=env.get("CUBEJS_DB_PASS", "")
)
schema = discoverer.discover_schema("public")
assert "suppliers" in schema.tables, "suppliers table was not discovered!"
print("Step 1 [Discovery]: Discovered 'suppliers' table with columns:")
for col in schema.tables["suppliers"].columns:
    print(f"  - {col.name} ({col.data_type}, pk={col.is_primary_key})")

# 2. Generate Semantic Model Candidate
generator = SemanticMetadataGenerator()
ai_descriptions = {
    "suppliers": "Suppliers delivering hardware and electronic components.",
    "suppliers.rating": "Performance score of the supplier on a 1-5 scale.",
    "suppliers.country": "Country where the supplier headquarters is located."
}
candidate = generator.generate_candidate(
    schema.tables["suppliers"],
    ai_descriptions=ai_descriptions
)
print("\nStep 2 [Semantic Suggestions]:")
print("Candidate Measures:", [m.name for m in candidate.measures])
print("Candidate Dimensions:", [d.name for d in candidate.dimensions])
print("Provenance breakdown:", candidate.provenance_summary)

# 3. Model Staging & Validation
lifecycle = ModelLifecycleManager(
    staging_dir=ROOT / "staged_models",
    cubes_dir=ROOT / "model" / "cubes"
)
staged_path = lifecycle.stage_model(candidate)
print(f"\nStep 3 [Staging]: Staged to {staged_path}")

yaml_content = staged_path.read_text(encoding="utf-8")
is_valid, errors = CubeModelGenerator.validate_cube_yaml(yaml_content)
print(f"Step 4 [Validation]: Valid={is_valid}, Errors={errors}")
assert is_valid, f"Validation failed: {errors}"

# 4. Deployment
deployed_path = lifecycle.deploy_model("suppliers")
print(f"Step 5 [Deployment]: Deployed model to {deployed_path}")

# 5. Live Metadata Verification via Cube API
print("\nStep 6 [Live Verification]: Waiting 2 seconds for Cube Core hot-reload...")
time.sleep(2)

cube_client = CubeClient(cube_url="http://localhost:4000", api_secret=env.get("CUBEJS_API_SECRET", ""))
catalog = MetadataCatalog(cube_client=cube_client, ttl_seconds=1)
raw_meta = catalog.refresh()

discovered_cubes = list(catalog.cubes.keys())
print("Live Cubes in Cube Core:", discovered_cubes)
assert "suppliers" in catalog.cubes, "Cube Core did not register 'suppliers' model!"

print("\nDiscovered measures for 'suppliers':")
for m_name, m_info in catalog.measures.items():
    if m_info["cube"] == "suppliers":
        print(f"  - {m_name} (aggType={m_info['aggType']}, desc='{m_info['description']}')")

print("\nDiscovered dimensions for 'suppliers':")
for d_name, d_info in catalog.dimensions.items():
    if d_info["cube"] == "suppliers":
        print(f"  - {d_name} (type={d_info['type']}, pk={d_info['primaryKey']})")

print("\n[SUCCESS] Task 1 End-to-End Pipeline Verified!")
