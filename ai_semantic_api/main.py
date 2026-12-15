import logging
import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException

from cube_client import CubeClient
from metadata import MetadataCatalog
from models import AskRequest, AskResponse, MetadataResponse
from planner import LLMQueryPlanner
from providers import get_ai_provider
from schema_generator import (
    CubeModelGenerator,
    ModelLifecycleManager,
    SchemaDiscoverer,
    SemanticMetadataGenerator,
)
from validator import QueryValidator

# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"


def load_env_file() -> None:
    """Read missing environment variables from the project's .env file."""
    if not ENV_FILE.exists():
        return

    for line in ENV_FILE.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()

        if not line or line.startswith("#") or "=" not in line:
            continue

        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")

        if key and value:
            os.environ.setdefault(key, value)


load_env_file()

# Core Configuration
CUBE_URL = os.getenv("CUBE_URL", "http://localhost:4000")
CUBE_API_SECRET = os.getenv("CUBEJS_API_SECRET", "")

# AI Provider Configuration (Default: Google Gemini Free API Tier)
AI_PROVIDER_TYPE = os.getenv("AI_PROVIDER", "gemini")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-flash-latest")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "llama3.2:3b")

# Database Discovery Configuration (Default: MySQL Mall_Database)
DB_TYPE = os.getenv("CUBEJS_DB_TYPE", "mysql")
DB_HOST = os.getenv("CUBEJS_DB_HOST", "127.0.0.1")
if DB_HOST == "host.docker.internal":
    DB_HOST = "127.0.0.1"
DB_PORT = int(os.getenv("CUBEJS_DB_PORT", 3306))
DB_NAME = os.getenv("CUBEJS_DB_NAME", "Mall_Database")
DB_USER = os.getenv("CUBEJS_DB_USER", "root")
DB_PASS = os.getenv("CUBEJS_DB_PASS", "")

def build_security_context(
    role: str | None = "admin",
    department: str | None = None,
) -> dict[str, Any]:
    """Build Cube JWT securityContext claims from role and department inputs."""
    clean_role = (role or "").strip()
    if not clean_role or clean_role.lower() in ("none", "guest", "anonymous"):
        groups: list[str] = []
    else:
        groups = [clean_role]

    ctx: dict[str, Any] = {"groups": groups}
    if department and department.strip() and department.strip().lower() not in ("none", "all"):
        ctx["department"] = department.strip()
    return ctx


# Initialize core services
cube_client = CubeClient(cube_url=CUBE_URL, api_secret=CUBE_API_SECRET)
metadata_catalog = MetadataCatalog(
    cube_client=cube_client,
    ttl_seconds=300,
    default_security_context=build_security_context(
        role=os.getenv("CUBEJS_DEFAULT_ROLE", "admin"),
        department=os.getenv("CUBEJS_DEFAULT_DEPARTMENT") or None,
    ),
)
query_validator = QueryValidator(metadata_catalog=metadata_catalog)

# Initialize Selected AI Provider
ai_provider = get_ai_provider(
    provider_name=AI_PROVIDER_TYPE,
    gemini_key=GEMINI_API_KEY,
    gemini_model=GEMINI_MODEL,
    openai_key=OPENAI_API_KEY,
    openai_model=OPENAI_MODEL,
    ollama_url=OLLAMA_URL,
    ollama_model=OLLAMA_MODEL,
)

query_planner = LLMQueryPlanner(
    metadata_catalog=metadata_catalog,
    provider=ai_provider,
    model_name=GEMINI_MODEL if AI_PROVIDER_TYPE == "gemini" else OPENAI_MODEL,
)

# Initialize Schema Discovery & Model Lifecycle Managers
schema_discoverer = SchemaDiscoverer(
    host=DB_HOST,
    port=DB_PORT,
    dbname=DB_NAME,
    user=DB_USER,
    password=DB_PASS,
    dbtype=DB_TYPE,
)
semantic_generator = SemanticMetadataGenerator()
lifecycle_manager = ModelLifecycleManager(
    staging_dir=ROOT / "staged_models",
    cubes_dir=ROOT / "model" / "cubes",
)

app = FastAPI(
    title="AI Semantic Layer API",
    description="Metadata-driven AI semantic query system with multi-database support and pluggable AI providers.",
    version="0.3.0",
)


@app.get("/health")
def health() -> dict[str, str]:
    """Health check endpoint."""
    return {"status": "ok"}


@app.get("/provider")
def provider_endpoint() -> dict[str, str]:
    """Returns active AI provider details."""
    return {
        "status": "ok",
        "ai_provider": query_planner.provider_name,
    }


@app.get("/metadata", response_model=MetadataResponse)
def get_metadata_endpoint(role: str | None = "admin", department: str | None = None) -> dict[str, Any]:
    """Return available cubes, dimensions, and measures discovered from Cube Core for the requested role."""
    security_context = build_security_context(role=role, department=department)
    return metadata_catalog.metadata_summary(security_context=security_context)


@app.post("/metadata/refresh", response_model=MetadataResponse)
def refresh_metadata_endpoint(role: str | None = "admin", department: str | None = None) -> dict[str, Any]:
    """Invalidate cache and reload data model metadata from Cube Core for the requested role."""
    security_context = build_security_context(role=role, department=department)
    metadata_catalog.refresh(security_context=security_context)
    return metadata_catalog.metadata_summary(security_context=security_context)


@app.post("/ask", response_model=AskResponse)
def ask(request: AskRequest) -> dict[str, Any]:
    """Translate natural-language analytical question into Cube query and execute it.
    
    Architecture:
    User Question -> Intent Interpretation (Selected AI Provider) -> Metadata Retrieval 
    -> Dynamic Query Planning -> Common Validator -> Cube Execution -> Result Formatting -> Response
    """
    security_context = build_security_context(role=request.role, department=request.department)
    logger.info(
        "Received analytical question: %s (Provider: %s, Context: %s)",
        request.question,
        query_planner.provider_name,
        security_context,
    )

    # 1. Dynamic query planning via configured AI Provider using role-scoped Cube metadata catalog
    plan = query_planner.plan_query(request.question, security_context=security_context)
    logger.info("AI generated plan: status=%s, intent=%s", plan.status, plan.intent)

    # 2. Schema and metadata validation + security sanitization
    cube_query = query_validator.validate_plan(plan, security_context=security_context)
    logger.info("Validated Cube query: %s", cube_query)

    # 3. Secure execution via Cube Core REST API with securityContext JWT
    try:
        cube_response = cube_client.load_query(cube_query, security_context=security_context)
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Unexpected Cube execution failure: %s", exc)
        raise HTTPException(
            status_code=502,
            detail=f"Cube execution request failed: {exc}",
        ) from exc
    rows = cube_response.get("data", [])

    return {
        "question": request.question,
        "status": "success",
        "intent": plan.intent,
        "explanation": plan.explanation,
        "generated_cube_query": cube_query,
        "results": rows,
        "row_count": len(rows),
    }


# ---------------------------------------------------------------------------
# Schema Discovery & Model Lifecycle Endpoints (Task 1)
# ---------------------------------------------------------------------------

def _normalize_schema(schema_name: str | None) -> str:
    if not schema_name or schema_name.lower() in ("public", "default"):
        return DB_NAME
    return schema_name


@app.get("/schema/discover")
def discover_schema_endpoint(schema_name: str | None = None) -> dict[str, Any]:
    """Inspects database schema and returns discovered tables, columns, PKs, and FKs."""
    target_schema = _normalize_schema(schema_name)
    try:
        discovered = schema_discoverer.discover_schema(target_schema)
        return {"status": "success", "tables": discovered.to_dict()}
    except Exception as e:
        logger.error("Schema discovery failed: %s", e)
        raise HTTPException(status_code=500, detail=f"Database discovery failed: {e}")


@app.post("/schema/generate-candidate/{table_name}")
def generate_candidate_endpoint(table_name: str, schema_name: str | None = None) -> dict[str, Any]:
    """Generates a candidate Cube semantic model for a discovered table with provenance tracking."""
    target_schema = _normalize_schema(schema_name)
    discovered = schema_discoverer.discover_schema(target_schema)
    if table_name not in discovered.tables:
        raise HTTPException(status_code=404, detail=f"Table '{table_name}' not found in schema '{target_schema}'.")

    tbl_info = discovered.tables[table_name]
    candidate = semantic_generator.generate_candidate(tbl_info)
    yaml_content = CubeModelGenerator.generate_yaml(candidate)
    is_valid, errors = CubeModelGenerator.validate_cube_yaml(yaml_content)

    return {
        "status": "success",
        "candidate": candidate.to_dict(),
        "generated_yaml": yaml_content,
        "validation": {"is_valid": is_valid, "errors": errors},
    }


@app.post("/schema/stage-model/{table_name}")
def stage_model_endpoint(table_name: str, schema_name: str | None = None) -> dict[str, Any]:
    """Stages a generated semantic model into staged_models/ directory for human review."""
    target_schema = _normalize_schema(schema_name)
    discovered = schema_discoverer.discover_schema(target_schema)
    if table_name not in discovered.tables:
        raise HTTPException(status_code=404, detail=f"Table '{table_name}' not found.")

    tbl_info = discovered.tables[table_name]
    candidate = semantic_generator.generate_candidate(tbl_info)
    staged_path = lifecycle_manager.stage_model(candidate)

    return {
        "status": "success",
        "model_name": table_name,
        "staged_path": str(staged_path),
        "message": f"Model '{table_name}' staged successfully. Ready for review or deployment.",
    }


@app.post("/schema/deploy-model/{table_name}")
def deploy_model_endpoint(table_name: str, force: bool = False) -> dict[str, Any]:
    """Promotes a staged model to production model/cubes/ directory and refreshes metadata cache."""
    try:
        deployed_path = lifecycle_manager.deploy_model(table_name, force=force)
        metadata_catalog.refresh()
        return {
            "status": "success",
            "model_name": table_name,
            "deployed_path": str(deployed_path),
            "message": f"Model '{table_name}' deployed to production. Cube metadata refreshed.",
        }
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/schema/rollback-model/{table_name}")
def rollback_model_endpoint(table_name: str) -> dict[str, Any]:
    """Restores a previous backup of a deployed model."""
    success = lifecycle_manager.rollback_model(table_name)
    if not success:
        raise HTTPException(status_code=404, detail=f"No backup found to roll back for model '{table_name}'.")
    metadata_catalog.refresh()
    return {"status": "success", "message": f"Successfully rolled back model '{table_name}'."}