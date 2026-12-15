from pathlib import Path
from schema_generator import SchemaDiscoverer, SemanticMetadataGenerator, CubeModelGenerator, ModelLifecycleManager

ROOT = Path(__file__).resolve().parent.parent
env_file = ROOT / ".env"
env = {}
for line in env_file.read_text(encoding="utf-8-sig").splitlines():
    if "=" in line and not line.startswith("#"):
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip().strip('"').strip("'")

discoverer = SchemaDiscoverer(
    host="127.0.0.1",
    port=int(env.get("CUBEJS_DB_PORT", 5432)),
    dbname=env.get("CUBEJS_DB_NAME", "dremio_demo"),
    user=env.get("CUBEJS_DB_USER", "postgres"),
    password=env.get("CUBEJS_DB_PASS", "")
)

schema = discoverer.discover_schema("public")
print(f"Discovered {len(schema.tables)} Tables: {list(schema.tables.keys())}")

generator = SemanticMetadataGenerator()
lifecycle = ModelLifecycleManager(
    staging_dir=ROOT / "model" / "staged_cubes",
    cubes_dir=ROOT / "model" / "cubes",
)

for tbl_name, tbl_info in schema.tables.items():
    candidate = generator.generate_candidate(tbl_info)
    yaml_str = CubeModelGenerator.generate_yaml(candidate)
    valid, errs = CubeModelGenerator.validate_cube_yaml(yaml_str)
    print(f"\n--- Table: {tbl_name} ---")
    print(f"Valid Cube YAML: {valid} (Errors: {errs})")
    print(f"Measures ({len(candidate.measures)}): {[m.name for m in candidate.measures]}")
    print(f"Dimensions ({len(candidate.dimensions)}): {[d.name for d in candidate.dimensions]}")
    print(f"Joins ({len(candidate.joins)}): {[j.name for j in candidate.joins]}")
    print(f"Provenance: {candidate.provenance_summary}")

    # Test staging
    staged_path = lifecycle.stage_model(candidate)
    print(f"Staged at: {staged_path.name}")
