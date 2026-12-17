
import logging
import os
import shutil
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import psycopg2
import yaml

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Data Structures
# ---------------------------------------------------------------------------

@dataclass
class ColumnInfo:
    name: str
    data_type: str
    is_nullable: bool
    is_primary_key: bool = False
    is_foreign_key: bool = False
    foreign_table: str | None = None
    foreign_column: str | None = None


@dataclass
class TableInfo:
    schema: str
    name: str
    columns: list[ColumnInfo] = field(default_factory=list)
    primary_keys: list[str] = field(default_factory=list)
    foreign_keys: list[dict[str, str]] = field(default_factory=list)


@dataclass
class DiscoveredSchema:
    tables: dict[str, TableInfo] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        result = {}
        for tbl_name, tbl_info in self.tables.items():
            result[tbl_name] = {
                "schema": tbl_info.schema,
                "name": tbl_info.name,
                "primary_keys": tbl_info.primary_keys,
                "foreign_keys": tbl_info.foreign_keys,
                "columns": [asdict(c) for c in tbl_info.columns],
            }
        return result


@dataclass
class SemanticMember:
    name: str
    type: str
    sql: str | None = None
    description: str = ""
    primary_key: bool = False
    provenance: str = "schema_fact"


@dataclass
class SemanticJoin:
    name: str
    relationship: str
    sql: str
    provenance: str = "schema_fact"


@dataclass
class SemanticModelCandidate:
    cube_name: str
    sql_table: str
    data_source: str = "default"
    description: str = ""
    dimensions: list[SemanticMember] = field(default_factory=list)
    measures: list[SemanticMember] = field(default_factory=list)
    joins: list[SemanticJoin] = field(default_factory=list)
    provenance_summary: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "cube_name": self.cube_name,
            "sql_table": self.sql_table,
            "data_source": self.data_source,
            "description": self.description,
            "dimensions": [asdict(d) for d in self.dimensions],
            "measures": [asdict(m) for m in self.measures],
            "joins": [asdict(j) for j in self.joins],
            "provenance_summary": self.provenance_summary,
        }


# ---------------------------------------------------------------------------
# 1. Database Schema Discovery
# ---------------------------------------------------------------------------

class SchemaDiscoverer:
    """Discovers relational tables, columns, types, primary keys, and foreign keys."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 3306,
        dbname: str = "Mall_Database",
        user: str = "root",
        password: str = "",
        dbtype: str = "mysql",
    ):
        self.host = host
        self.port = port
        self.dbname = dbname
        self.user = user
        self.password = password
        self.dbtype = dbtype.lower()

    def connect(self):
        if self.dbtype == "mysql":
            import pymysql

            return pymysql.connect(
                host=self.host,
                port=self.port,
                user=self.user,
                password=self.password,
                database=self.dbname,
            )

        return psycopg2.connect(
            host=self.host,
            port=self.port,
            dbname=self.dbname,
            user=self.user,
            password=self.password,
        )

    def discover_schema(self, target_schema: str | None = None) -> DiscoveredSchema:
        """Inspects information_schema to extract physical schema information."""

        if self.dbtype == "mysql":
            target_schema = target_schema or self.dbname
        else:
            target_schema = target_schema or "public"

        discovered = DiscoveredSchema()

        conn = self.connect()

        try:
            with conn.cursor() as cur:

                # 1. Discover tables
                cur.execute(
                    """
                    SELECT table_schema, table_name
                    FROM information_schema.tables
                    WHERE table_schema = %s AND table_type = 'BASE TABLE'
                    ORDER BY table_name;
                    """,
                    (target_schema,),
                )

                tables = cur.fetchall()

                # 2. Discover Primary Keys
                cur.execute(
                    """
                    SELECT tc.table_name, kcu.column_name
                    FROM information_schema.table_constraints tc
                    JOIN information_schema.key_column_usage kcu
                      ON tc.constraint_name = kcu.constraint_name
                      AND tc.table_schema = kcu.table_schema
                    WHERE tc.table_schema = %s
                      AND tc.constraint_type = 'PRIMARY KEY';
                    """,
                    (target_schema,),
                )

                pks_by_table: dict[str, list[str]] = {}

                for tbl, col in cur.fetchall():
                    pks_by_table.setdefault(tbl, []).append(col)

                # 3. Discover Foreign Keys
                fks_by_table: dict[str, list[dict[str, str]]] = {}

                if self.dbtype == "mysql":
                    cur.execute(
                        """
                        SELECT
                            table_name,
                            column_name,
                            referenced_table_name AS foreign_table_name,
                            referenced_column_name AS foreign_column_name
                        FROM information_schema.key_column_usage
                        WHERE table_schema = %s
                          AND referenced_table_name IS NOT NULL;
                        """,
                        (target_schema,),
                    )

                else:
                    cur.execute(
                        """
                        SELECT
                            tc.table_name,
                            kcu.column_name,
                            ccu.table_name AS foreign_table_name,
                            ccu.column_name AS foreign_column_name
                        FROM information_schema.table_constraints AS tc
                        JOIN information_schema.key_column_usage AS kcu
                          ON tc.constraint_name = kcu.constraint_name
                          AND tc.table_schema = kcu.table_schema
                        JOIN information_schema.constraint_column_usage AS ccu
                          ON ccu.constraint_name = tc.constraint_name
                          AND ccu.table_schema = tc.table_schema
                        WHERE tc.table_schema = %s
                          AND tc.constraint_type = 'FOREIGN KEY';
                        """,
                        (target_schema,),
                    )

                for tbl, col, ftbl, fcol in cur.fetchall():
                    fks_by_table.setdefault(tbl, []).append({
                        "column": col,
                        "foreign_table": ftbl,
                        "foreign_column": fcol,
                    })

                # 4. Discover Columns
                for schema_name, tbl_name in tables:
                    cur.execute(
                        """
                        SELECT column_name, data_type, is_nullable
                        FROM information_schema.columns
                        WHERE table_schema = %s AND table_name = %s
                        ORDER BY ordinal_position;
                        """,
                        (schema_name, tbl_name),
                    )

                    cols_data = cur.fetchall()

                    pks = pks_by_table.get(tbl_name, [])
                    fks = fks_by_table.get(tbl_name, [])

                    col_objects = []

                    for col_name, data_type, is_nullable in cols_data:
                        is_pk = col_name in pks

                        fk_info = next(
                            (f for f in fks if f["column"] == col_name),
                            None,
                        )

                        col_objects.append(
                            ColumnInfo(
                                name=col_name,
                                data_type=data_type.lower(),
                                is_nullable=(is_nullable.upper() == "YES"),
                                is_primary_key=is_pk,
                                is_foreign_key=(fk_info is not None),
                                foreign_table=(
                                    fk_info["foreign_table"] if fk_info else None
                                ),
                                foreign_column=(
                                    fk_info["foreign_column"] if fk_info else None
                                ),
                            )
                        )

                    discovered.tables[tbl_name] = TableInfo(
                        schema=schema_name,
                        name=tbl_name,
                        columns=col_objects,
                        primary_keys=pks,
                        foreign_keys=fks,
                    )

        finally:
            conn.close()

        logger.info(
            f"Discovered {len(discovered.tables)} tables "
            f"in schema '{target_schema}'"
        )

        return discovered


# ---------------------------------------------------------------------------
# 2. Semantic Metadata Candidate Generation
# ---------------------------------------------------------------------------

class SemanticMetadataGenerator:
    """Converts physical schema information into candidate semantic models."""

    TYPE_MAPPING = {
        "character varying": "string",
        "varchar": "string",
        "text": "string",
        "char": "string",
        "character": "string",
        "integer": "number",
        "int": "number",
        "int4": "number",
        "int8": "number",
        "bigint": "number",
        "smallint": "number",
        "numeric": "number",
        "decimal": "number",
        "real": "number",
        "double precision": "number",
        "float": "number",
        "date": "time",
        "timestamp without time zone": "time",
        "timestamp with time zone": "time",
        "timestamp": "time",
        "timestamptz": "time",
        "boolean": "boolean",
        "bool": "boolean",
    }

    METRIC_KEYWORDS = {
        "salary", "price", "amount", "cost", "revenue", "quantity",
        "total", "rating", "balance", "discount", "fee", "tax", "budget"
    }

    def generate_candidate(
        self,
        table_info: TableInfo,
        data_source: str = "default",
        ai_descriptions: dict[str, str] | None = None,
    ) -> SemanticModelCandidate:

        ai_descriptions = ai_descriptions or {}

        cube_name = table_info.name

        table_desc = ai_descriptions.get(
            cube_name,
            f"Semantic model for {table_info.name} entity "
            f"derived from {table_info.schema}.{table_info.name}.",
        )

        dimensions: list[SemanticMember] = []
        measures: list[SemanticMember] = []
        joins: list[SemanticJoin] = []

        provenance_counts = {
            "schema_fact": 0,
            "heuristic_suggestion": 0,
            "ai_suggestion": 0,
        }

        # 1. Primary Record Count Measure
        measures.append(
            SemanticMember(
                name="count",
                type="count",
                description=f"Total count of {cube_name} records.",
                provenance="schema_fact",
            )
        )

        provenance_counts["schema_fact"] += 1

        # 2. Inspect Columns
        for col in table_info.columns:

            cube_type = self.TYPE_MAPPING.get(col.data_type, "string")

            col_desc = ai_descriptions.get(
                f"{cube_name}.{col.name}",
                f"Field {col.name} from {table_info.name}.",
            )

            col_prov = (
                "ai_suggestion"
                if f"{cube_name}.{col.name}" in ai_descriptions
                else "schema_fact"
            )

            dimensions.append(
                SemanticMember(
                    name=col.name,
                    type=cube_type,
                    sql=col.name,
                    primary_key=col.is_primary_key,
                    description=col_desc,
                    provenance=col_prov,
                )
            )

            provenance_counts[col_prov] += 1

            # Candidate Measures
            if (
                cube_type == "number"
                and not col.is_primary_key
                and not col.is_foreign_key
            ):

                col_lower = col.name.lower()

                is_metric = any(
                    keyword in col_lower
                    for keyword in self.METRIC_KEYWORDS
                )

                if is_metric:

                    measures.append(
                        SemanticMember(
                            name=f"total_{col.name}",
                            type="sum",
                            sql=col.name,
                            description=f"Total sum of {col.name} across {cube_name}.",
                            provenance="heuristic_suggestion",
                        )
                    )

                    provenance_counts["heuristic_suggestion"] += 1

                    measures.append(
                        SemanticMember(
                            name=f"average_{col.name}",
                            type="avg",
                            sql=col.name,
                            description=f"Average of {col.name} across {cube_name}.",
                            provenance="heuristic_suggestion",
                        )
                    )

                    provenance_counts["heuristic_suggestion"] += 1

            # Candidate countDistinct
            if col.is_primary_key:

                measures.append(
                    SemanticMember(
                        name=f"unique_{cube_name}",
                        type="countDistinct",
                        sql=col.name,
                        description=(
                            f"Count of distinct {cube_name} records "
                            f"by {col.name}."
                        ),
                        provenance="heuristic_suggestion",
                    )
                )

                provenance_counts["heuristic_suggestion"] += 1

        # 3. Detect Relationships
        for fk in table_info.foreign_keys:

            target_table = fk["foreign_table"]
            col_name = fk["column"]
            target_col = fk["foreign_column"]

            joins.append(
                SemanticJoin(
                    name=target_table,
                    relationship="many_to_one",
                    sql=f"{{CUBE}}.{col_name} = {{{target_table}}}.{target_col}",
                    provenance="schema_fact",
                )
            )

            provenance_counts["schema_fact"] += 1

        return SemanticModelCandidate(
            cube_name=cube_name,
            sql_table=f"{table_info.schema}.{table_info.name}",
            data_source=data_source,
            description=table_desc,
            dimensions=dimensions,
            measures=measures,
            joins=joins,
            provenance_summary=provenance_counts,
        )


# ---------------------------------------------------------------------------
# 3. Cube Model Generation
# ---------------------------------------------------------------------------

class CubeModelGenerator:
    """Generates Cube Core YAML files and validates their structure."""

    @staticmethod
    def generate_yaml(candidate: SemanticModelCandidate) -> str:

        cube_dict: dict[str, Any] = {
            "name": candidate.cube_name,
            "description": candidate.description,
            "sql_table": candidate.sql_table,
            "data_source": candidate.data_source,
            "joins": [
                {
                    "name": j.name,
                    "relationship": j.relationship,
                    "sql": j.sql,
                }
                for j in candidate.joins
            ],
            "dimensions": [
                {
                    "name": d.name,
                    "sql": d.sql or d.name,
                    "type": d.type,
                    **({"primary_key": True} if d.primary_key else {}),
                    "description": d.description,
                }
                for d in candidate.dimensions
            ],
            "measures": [
                {
                    "name": m.name,
                    "type": m.type,
                    **({"sql": m.sql} if m.sql else {}),
                    "description": m.description,
                }
                for m in candidate.measures
            ],
            "pre_aggregations": [],
        }

        doc = {"cubes": [cube_dict]}

        return yaml.dump(doc, sort_keys=False, indent=2)

    @staticmethod
    def validate_cube_yaml(yaml_str: str) -> tuple[bool, list[str]]:

        errors = []

        try:
            data = yaml.safe_load(yaml_str)

        except Exception as e:
            return False, [f"YAML parse error: {e}"]

        if not isinstance(data, dict) or "cubes" not in data:
            return False, ["Root must contain 'cubes' list"]

        cubes = data["cubes"]

        if not isinstance(cubes, list) or len(cubes) == 0:
            return False, ["'cubes' must be a non-empty list"]

        for cube in cubes:

            name = cube.get("name")

            if not name or not isinstance(name, str):
                errors.append("Cube missing valid string 'name'")

            if "sql_table" not in cube and "sql" not in cube:
                errors.append(
                    f"Cube '{name}' missing 'sql_table' or 'sql'"
                )

            dims = cube.get("dimensions", [])

            has_pk = any(
                d.get("primary_key") is True
                for d in dims
                if isinstance(d, dict)
            )

            if not has_pk:
                errors.append(
                    f"Cube '{name}' must define at least one primary_key dimension"
                )

            valid_dim_types = {
                "string", "number", "time", "boolean", "geo"
            }

            for d in dims:

                dtype = d.get("type")

                if dtype not in valid_dim_types:
                    errors.append(
                        f"Dimension '{d.get('name')}' in cube '{name}' "
                        f"has invalid type '{dtype}'"
                    )

            valid_measure_types = {
                "count", "countDistinct", "sum", "avg", "min", "max",
                "number", "runningTotal"
            }

            measures = cube.get("measures", [])

            for m in measures:

                mtype = m.get("type")

                if mtype not in valid_measure_types:
                    errors.append(
                        f"Measure '{m.get('name')}' in cube '{name}' "
                        f"has invalid type '{mtype}'"
                    )

            joins = cube.get("joins", [])

            valid_relations = {
                "many_to_one", "one_to_many", "one_to_one"
            }

            for j in joins:

                rel = j.get("relationship")

                if rel not in valid_relations:
                    errors.append(
                        f"Join '{j.get('name')}' in cube '{name}' "
                        f"has invalid relationship '{rel}'"
                    )

                if "sql" not in j or not j["sql"]:
                    errors.append(
                        f"Join '{j.get('name')}' in cube '{name}' "
                        f"missing sql join condition"
                    )

        return len(errors) == 0, errors


# ---------------------------------------------------------------------------
# 4. Safe Lifecycle Manager
# ---------------------------------------------------------------------------

class ModelLifecycleManager:
    """
    Manages the safe lifecycle:
    discover -> stage -> validate -> review/deploy -> verify.

    On Vercel, use /tmp because the deployed application filesystem
    is read-only. Files written to /tmp are temporary.
    """

    def __init__(
        self,
        staging_dir: Path | str | None = None,
        cubes_dir: Path | str | None = None,
    ):

        is_vercel = os.getenv("VERCEL") == "1"

        if is_vercel:
            # Vercel serverless writable temporary directories
            staging_dir = staging_dir or "/tmp/staged_models"
            cubes_dir = cubes_dir or "/tmp/model/cubes"

        else:
            # Normal local development directories
            staging_dir = staging_dir or "staged_models"
            cubes_dir = cubes_dir or "model/cubes"

        self.staging_dir = Path(staging_dir)
        self.cubes_dir = Path(cubes_dir)

        self.staging_dir.mkdir(parents=True, exist_ok=True)
        self.cubes_dir.mkdir(parents=True, exist_ok=True)

        logger.info("Model staging directory: %s", self.staging_dir)
        logger.info("Cube models directory: %s", self.cubes_dir)

    def stage_model(self, candidate: SemanticModelCandidate) -> Path:
        """Generates YAML and saves it for review."""

        yaml_content = CubeModelGenerator.generate_yaml(candidate)

        is_valid, errors = CubeModelGenerator.validate_cube_yaml(
            yaml_content
        )

        if not is_valid:
            raise ValueError(
                f"Generated candidate failed validation: {', '.join(errors)}"
            )

        staged_path = self.staging_dir / f"{candidate.cube_name}.yml"

        staged_path.write_text(
            yaml_content,
            encoding="utf-8",
        )

        logger.info(
            "Model '%s' staged successfully at %s",
            candidate.cube_name,
            staged_path,
        )

        return staged_path

    def deploy_model(self, model_name: str, force: bool = False) -> Path:
        """
        Deploys a staged model into the configured cubes directory.

        On Vercel, this destination is temporary and is NOT a persistent
        Cube deployment. Use an external persistent deployment workflow
        for production model updates.
        """

        staged_path = self.staging_dir / f"{model_name}.yml"

        if not staged_path.exists():
            raise FileNotFoundError(
                f"Staged model not found: {staged_path}"
            )

        yaml_content = staged_path.read_text(encoding="utf-8")

        is_valid, errors = CubeModelGenerator.validate_cube_yaml(
            yaml_content
        )

        if not is_valid and not force:
            raise ValueError(
                f"Cannot deploy invalid model: {', '.join(errors)}"
            )

        target_path = self.cubes_dir / f"{model_name}.yml"

        # Safe backup
        if target_path.exists():

            backup_path = self.cubes_dir / f"{model_name}.yml.bak"

            shutil.copy2(target_path, backup_path)

            logger.info(
                "Created backup of existing model at %s",
                backup_path,
            )

        shutil.copy2(staged_path, target_path)

        logger.info(
            "Successfully deployed %s to %s",
            staged_path,
            target_path,
        )

        return target_path

    def rollback_model(self, model_name: str) -> bool:
        """Restores a previous backup if deployment caused regressions."""

        target_path = self.cubes_dir / f"{model_name}.yml"
        backup_path = self.cubes_dir / f"{model_name}.yml.bak"

        if backup_path.exists():

            shutil.copy2(backup_path, target_path)

            logger.info(
                "Rolled back %s from backup",
                model_name,
            )

            return True

        return False
