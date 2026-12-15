import pytest
from pathlib import Path
from unittest.mock import MagicMock, patch

from schema_generator import (
    ColumnInfo,
    CubeModelGenerator,
    DiscoveredSchema,
    ModelLifecycleManager,
    SchemaDiscoverer,
    SemanticMetadataGenerator,
    SemanticModelCandidate,
    TableInfo,
)


def test_column_info_and_discovered_schema():
    cols = [
        ColumnInfo(name="id", data_type="integer", is_nullable=False, is_primary_key=True),
        ColumnInfo(name="name", data_type="varchar", is_nullable=True),
        ColumnInfo(name="dept_id", data_type="integer", is_nullable=True, is_foreign_key=True, foreign_table="departments", foreign_column="id"),
    ]
    tbl = TableInfo(
        schema="public",
        name="staff",
        columns=cols,
        primary_keys=["id"],
        foreign_keys=[{"column": "dept_id", "foreign_table": "departments", "foreign_column": "id"}],
    )
    schema = DiscoveredSchema(tables={"staff": tbl})
    d = schema.to_dict()
    assert "staff" in d
    assert d["staff"]["primary_keys"] == ["id"]
    assert len(d["staff"]["columns"]) == 3


def test_semantic_metadata_candidate_generation():
    generator = SemanticMetadataGenerator()
    cols = [
        ColumnInfo(name="product_id", data_type="integer", is_nullable=False, is_primary_key=True),
        ColumnInfo(name="product_name", data_type="varchar", is_nullable=False),
        ColumnInfo(name="price", data_type="numeric", is_nullable=False),
        ColumnInfo(name="created_at", data_type="timestamp", is_nullable=False),
    ]
    tbl = TableInfo(schema="public", name="items", columns=cols, primary_keys=["product_id"])
    candidate = generator.generate_candidate(tbl)

    assert candidate.cube_name == "items"
    assert candidate.sql_table == "public.items"

    # Dimensions check
    dim_names = {d.name: d.type for d in candidate.dimensions}
    assert dim_names["product_id"] == "number"
    assert dim_names["product_name"] == "string"
    assert dim_names["price"] == "number"
    assert dim_names["created_at"] == "time"

    # Measures check
    m_names = {m.name: m.type for m in candidate.measures}
    assert "count" in m_names
    assert m_names["count"] == "count"
    assert "total_price" in m_names
    assert m_names["total_price"] == "sum"
    assert "average_price" in m_names
    assert m_names["average_price"] == "avg"
    assert "unique_items" in m_names
    assert m_names["unique_items"] == "countDistinct"


def test_foreign_key_to_join_detection():
    generator = SemanticMetadataGenerator()
    cols = [
        ColumnInfo(name="order_id", data_type="integer", is_nullable=False, is_primary_key=True),
        ColumnInfo(name="customer_id", data_type="integer", is_nullable=False, is_foreign_key=True, foreign_table="customers", foreign_column="customer_id"),
    ]
    fks = [{"column": "customer_id", "foreign_table": "customers", "foreign_column": "customer_id"}]
    tbl = TableInfo(schema="public", name="orders", columns=cols, primary_keys=["order_id"], foreign_keys=fks)
    candidate = generator.generate_candidate(tbl)

    assert len(candidate.joins) == 1
    join = candidate.joins[0]
    assert join.name == "customers"
    assert join.relationship == "many_to_one"
    assert join.sql == "{CUBE}.customer_id = {customers}.customer_id"
    assert join.provenance == "schema_fact"


def test_provenance_tracking():
    generator = SemanticMetadataGenerator()
    cols = [
        ColumnInfo(name="id", data_type="integer", is_nullable=False, is_primary_key=True),
        ColumnInfo(name="score", data_type="numeric", is_nullable=False),
    ]
    tbl = TableInfo(schema="public", name="tests", columns=cols, primary_keys=["id"])
    candidate = generator.generate_candidate(tbl, ai_descriptions={"tests.score": "AI suggested score description"})

    prov = {m.name: m.provenance for m in candidate.measures}
    assert prov["count"] == "schema_fact"

    dim_prov = {d.name: d.provenance for d in candidate.dimensions}
    assert dim_prov["score"] == "ai_suggestion"
    assert dim_prov["id"] == "schema_fact"


def test_cube_yaml_validation():
    # 1. Valid candidate
    generator = SemanticMetadataGenerator()
    cols = [ColumnInfo(name="id", data_type="integer", is_nullable=False, is_primary_key=True)]
    tbl = TableInfo(schema="public", name="simple", columns=cols, primary_keys=["id"])
    cand = generator.generate_candidate(tbl)
    yaml_str = CubeModelGenerator.generate_yaml(cand)

    valid, errs = CubeModelGenerator.validate_cube_yaml(yaml_str)
    assert valid is True
    assert len(errs) == 0

    # 2. Invalid YAML missing primary key
    invalid_yaml = """
cubes:
  - name: broken
    sql_table: public.broken
    dimensions:
      - name: note
        type: string
    measures:
      - name: count
        type: count
"""
    valid, errs = CubeModelGenerator.validate_cube_yaml(invalid_yaml)
    assert valid is False
    assert any("primary_key" in e for e in errs)

    # 3. Invalid measure type
    invalid_measure = """
cubes:
  - name: bad_measure
    sql_table: public.bad_measure
    dimensions:
      - name: id
        type: number
        primary_key: true
    measures:
      - name: weird
        type: imaginary_agg
"""
    valid, errs = CubeModelGenerator.validate_cube_yaml(invalid_measure)
    assert valid is False
    assert any("invalid type" in e for e in errs)


def test_lifecycle_staging_deploy_rollback(tmp_path: Path):
    staging_dir = tmp_path / "staged"
    cubes_dir = tmp_path / "cubes"
    lifecycle = ModelLifecycleManager(staging_dir=staging_dir, cubes_dir=cubes_dir)

    generator = SemanticMetadataGenerator()
    cols = [ColumnInfo(name="id", data_type="integer", is_nullable=False, is_primary_key=True)]
    tbl = TableInfo(schema="public", name="lifecycle_test", columns=cols, primary_keys=["id"])
    cand = generator.generate_candidate(tbl)

    # 1. Stage
    staged = lifecycle.stage_model(cand)
    assert staged.exists()
    assert staged.name == "lifecycle_test.yml"

    # 2. Deploy
    deployed = lifecycle.deploy_model("lifecycle_test")
    assert deployed.exists()
    assert (cubes_dir / "lifecycle_test.yml").read_text(encoding="utf-8") == staged.read_text(encoding="utf-8")

    # 3. Modify and re-deploy to test backup
    staged.write_text("cubes:\n  - name: lifecycle_test\n    sql_table: public.lifecycle_test\n    dimensions:\n      - name: id\n        type: number\n        primary_key: true\n    measures:\n      - name: count\n        type: count\n      - name: count2\n        type: count\n", encoding="utf-8")
    lifecycle.deploy_model("lifecycle_test")
    assert (cubes_dir / "lifecycle_test.yml.bak").exists()

    # 4. Rollback
    res = lifecycle.rollback_model("lifecycle_test")
    assert res is True
    assert "count2" not in (cubes_dir / "lifecycle_test.yml").read_text(encoding="utf-8")
