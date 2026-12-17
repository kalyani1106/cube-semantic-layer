import logging
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

_API_DIR = str(Path(__file__).resolve().parent)
if _API_DIR not in sys.path:
    sys.path.insert(0, _API_DIR)

from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware

from audit_logger import ALLOWED_DEPARTMENTS, ALLOWED_ROLES, AuditEvent, AuditLogger
from auth import (
    create_access_token,
    verify_admin_credential,
    verify_bearer_token,
)
from cube_client import CubeClient
from metadata import MetadataCatalog
from models import (
    AskRequest,
    AskResponse,
    AuditLogsResponse,
    MetadataResponse,
    TokenRequest,
    TokenResponse,
)
from planner import LLMQueryPlanner
from providers import get_ai_provider
from schema_generator import (
    CubeModelGenerator,
    ModelLifecycleManager,
    SchemaDiscoverer,
    SemanticMetadataGenerator,
)
from security_policy import (
    apply_dynamic_masking,
    enforce_department_for_query,
    enforce_role_and_department,
    find_denied_members_for_plan,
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
_raw_cube_url = os.getenv("CUBE_URL", "http://localhost:4000").strip()
if _raw_cube_url and not _raw_cube_url.startswith(("http://", "https://")):
    _raw_cube_url = f"http://{_raw_cube_url}"
CUBE_URL = _raw_cube_url.rstrip("/")
CUBE_API_SECRET = os.getenv("CUBEJS_API_SECRET", "")

# AI Provider Configuration (Default: Google Gemini Free API Tier)
AI_PROVIDER_TYPE = os.getenv("AI_PROVIDER", "gemini")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "llama3.2:3b")

# Database Discovery Configuration (Default: MySQL Mall_Database)
DB_TYPE = os.getenv("CUBEJS_DB_TYPE", "mysql")
DB_HOST = os.getenv("CUBEJS_DB_HOST") or os.getenv("MYSQLHOST") or "127.0.0.1"
if DB_HOST == "host.docker.internal":
    DB_HOST = "127.0.0.1"
DB_PORT = int(os.getenv("CUBEJS_DB_PORT") or os.getenv("MYSQLPORT") or 3306)
DB_NAME = os.getenv("CUBEJS_DB_NAME") or os.getenv("MYSQLDATABASE") or "Mall_Database"
DB_USER = os.getenv("CUBEJS_DB_USER") or os.getenv("MYSQLUSER") or "root"
DB_PASS = os.getenv("CUBEJS_DB_PASS") or os.getenv("MYSQLPASSWORD") or ""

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
audit_logger = AuditLogger(
    host=DB_HOST,
    port=DB_PORT,
    dbname=DB_NAME,
    user=DB_USER,
    password=DB_PASS,
)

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
_temp_root = Path(tempfile.gettempdir())
lifecycle_manager = ModelLifecycleManager(
    staging_dir=Path(os.getenv("STAGED_MODELS_DIR") or (_temp_root / "staged_models")),
    cubes_dir=Path(os.getenv("CUBES_DIR") or (_temp_root / "model" / "cubes")),
)

app = FastAPI(
    title="AI Semantic Layer API",
    description="Metadata-driven AI semantic query system with multi-database support and pluggable AI providers.",
    version="0.3.0",
)

_cors_origins_raw = os.getenv("CORS_ORIGINS", "*").strip()
_cors_origins = ["*"] if _cors_origins_raw == "*" else [o.strip() for o in _cors_origins_raw.split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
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


def _normalize_role_and_department(
    role: str | None,
    department: str | None,
) -> tuple[str, str | None]:
    """Normalize role and department inputs cleanly."""
    clean_role = (role or "").strip()
    if not clean_role or clean_role.lower() in ("none", "guest", "anonymous"):
        norm_role = "none"
    else:
        norm_role = clean_role

    norm_dept: str | None = None
    if department and department.strip() and department.strip().lower() not in ("none", "all"):
        norm_dept = department.strip()
    return norm_role, norm_dept


def _validate_role_and_department(
    role: str | None,
    department: str | None,
    endpoint: str,
    user_id: str | None = None,
) -> tuple[str, str | None]:
    """Enforce valid roles and departments and record denied authorization attempts."""
    norm_role, norm_dept = _normalize_role_and_department(role, department)

    if norm_role not in ALLOWED_ROLES:
        reason = f"Invalid role '{norm_role}'. Allowed roles: {sorted(ALLOWED_ROLES)}."
        audit_logger.log_event(
            AuditEvent(
                user_id=user_id,
                role=norm_role,
                department=norm_dept,
                event_type="authorization",
                authorization_status="denied",
                execution_status="failure",
                denial_reason=reason,
                execution_duration=0.0,
                endpoint=endpoint,
            )
        )
        raise HTTPException(status_code=403, detail=reason)

    if norm_dept is not None and norm_dept not in ALLOWED_DEPARTMENTS:
        reason = f"Invalid department '{norm_dept}'. Allowed departments: {sorted(ALLOWED_DEPARTMENTS)}."
        audit_logger.log_event(
            AuditEvent(
                user_id=user_id,
                role=norm_role,
                department=norm_dept,
                event_type="authorization",
                authorization_status="denied",
                execution_status="failure",
                denial_reason=reason,
                execution_duration=0.0,
                endpoint=endpoint,
            )
        )
        raise HTTPException(status_code=403, detail=reason)

    return norm_role, norm_dept


def _is_rbac_hidden_denial(
    norm_role: str,
    plan: Any,
    error_detail: str,
    security_context: dict[str, Any],
) -> bool:
    """Detect when a 422 validation failure is caused by role-hidden semantic members."""
    if norm_role == "admin":
        return False
    try:
        role_raw = metadata_catalog.get_metadata(security_context=security_context)
        admin_raw = metadata_catalog.get_metadata(security_context={"groups": ["admin"]})
        role_members = {
            m.get("name")
            for c in role_raw.get("cubes", [])
            for m in c.get("measures", []) + c.get("dimensions", [])
        }
        admin_members = {
            m.get("name")
            for c in admin_raw.get("cubes", [])
            for m in c.get("measures", []) + c.get("dimensions", [])
        }
        hidden_members = {m for m in (admin_members - role_members) if m}
        if not hidden_members:
            return False

        requested = set(plan.measures or []) | set(plan.dimensions or [])
        if requested & hidden_members:
            return True

        if plan.status == "unsupported":
            plan_text = f"{plan.intent} {plan.explanation} {error_detail}".lower()
            for member in hidden_members:
                short_name = member.split(".")[-1]
                tokens = [tok for tok in short_name.split("_") if len(tok) >= 4]
                if any(tok in plan_text for tok in tokens):
                    return True
    except Exception:
        pass
    return False


def _resolve_and_authorize(
    authorization: str | None,
    role: str | None,
    department: str | None,
    user_id: str | None,
    endpoint: str,
    require_jwt: bool = False,
) -> tuple[str, str | None, str | None]:
    """Resolve identity from trusted JWT (if provided/required) and enforce role/department rules."""
    if require_jwt or authorization:
        try:
            identity = verify_bearer_token(authorization)
        except HTTPException as exc:
            norm_role, norm_dept = _normalize_role_and_department(role, department)
            audit_logger.log_event(
                AuditEvent(
                    user_id=user_id,
                    role=norm_role,
                    department=norm_dept,
                    event_type="authorization",
                    authorization_status="denied",
                    execution_status="failure",
                    denial_reason=str(exc.detail),
                    response_masking_status="denied",
                    execution_duration=0.0,
                    endpoint=endpoint,
                )
            )
            raise
        norm_role, norm_dept = _normalize_role_and_department(identity.role, identity.department)
        effective_user = identity.user_id or user_id
    else:
        norm_role, norm_dept = _normalize_role_and_department(role, department)
        effective_user = user_id

    try:
        enforce_role_and_department(norm_role, norm_dept)
    except HTTPException as exc:
        audit_logger.log_event(
            AuditEvent(
                user_id=effective_user,
                role=norm_role,
                department=norm_dept,
                event_type="authorization",
                authorization_status="denied",
                execution_status="failure",
                denial_reason=str(exc.detail),
                response_masking_status="denied",
                execution_duration=0.0,
                endpoint=endpoint,
            )
        )
        raise

    return norm_role, norm_dept, effective_user


@app.post("/auth/token", response_model=TokenResponse)
def issue_auth_token(request: TokenRequest) -> dict[str, Any]:
    """Issue a signed HS256 JWT identity token. Administrator tokens require verified admin credentials."""
    start = time.perf_counter()
    norm_role, norm_dept = _normalize_role_and_department(request.role, request.department)

    if norm_role not in ALLOWED_ROLES or norm_role == "none":
        reason = f"Invalid role '{norm_role}' for token issuance."
        audit_logger.log_event(
            AuditEvent(
                user_id=request.user_id,
                role=norm_role,
                department=norm_dept,
                event_type="authorization",
                authorization_status="denied",
                execution_status="failure",
                denial_reason=reason,
                response_masking_status="denied",
                execution_duration=time.perf_counter() - start,
                endpoint="POST /auth/token",
            )
        )
        raise HTTPException(status_code=403, detail=reason)

    if norm_dept is not None and norm_dept not in ALLOWED_DEPARTMENTS:
        reason = f"Invalid department '{norm_dept}'. Allowed departments: {sorted(ALLOWED_DEPARTMENTS)}."
        audit_logger.log_event(
            AuditEvent(
                user_id=request.user_id,
                role=norm_role,
                department=norm_dept,
                event_type="authorization",
                authorization_status="denied",
                execution_status="failure",
                denial_reason=reason,
                response_masking_status="denied",
                execution_duration=time.perf_counter() - start,
                endpoint="POST /auth/token",
            )
        )
        raise HTTPException(status_code=403, detail=reason)

    if norm_role == "admin" and not verify_admin_credential(request.admin_secret):
        reason = "Authentication failed: invalid administrator credential."
        audit_logger.log_event(
            AuditEvent(
                user_id=request.user_id,
                role=norm_role,
                department=norm_dept,
                event_type="authorization",
                authorization_status="denied",
                execution_status="failure",
                denial_reason=reason,
                response_masking_status="denied",
                execution_duration=time.perf_counter() - start,
                endpoint="POST /auth/token",
            )
        )
        raise HTTPException(status_code=401, detail=reason)

    token = create_access_token(
        role=norm_role,
        department=norm_dept,
        user_id=request.user_id,
    )
    audit_logger.log_event(
        AuditEvent(
            user_id=request.user_id,
            role=norm_role,
            department=norm_dept,
            event_type="authorization",
            authorization_status="allowed",
            execution_status="success",
            execution_duration=time.perf_counter() - start,
            endpoint="POST /auth/token",
        )
    )
    return {
        "access_token": token,
        "token_type": "bearer",
        "role": norm_role,
        "department": norm_dept,
        "user_id": request.user_id,
    }


@app.get("/metadata", response_model=MetadataResponse)
def get_metadata_endpoint(
    role: str | None = "admin",
    department: str | None = None,
    authorization: str | None = Header(default=None, alias="Authorization"),
    x_user_id: str | None = Header(default=None, alias="X-User-Id"),
) -> dict[str, Any]:
    """Return available cubes, dimensions, and measures discovered from Cube Core for the requested role."""
    start = time.perf_counter()
    norm_role, norm_dept, effective_user = _resolve_and_authorize(
        authorization, role, department, x_user_id, "GET /metadata", require_jwt=False
    )
    security_context = build_security_context(role=norm_role, department=norm_dept)
    try:
        summary = metadata_catalog.metadata_summary(security_context=security_context)
        audit_logger.log_event(
            AuditEvent(
                user_id=effective_user,
                role=norm_role,
                department=norm_dept,
                event_type="metadata_access",
                authorization_status="allowed",
                execution_status="success",
                execution_duration=time.perf_counter() - start,
                endpoint="GET /metadata",
            )
        )
        return summary
    except HTTPException as exc:
        audit_logger.log_event(
            AuditEvent(
                user_id=effective_user,
                role=norm_role,
                department=norm_dept,
                event_type="metadata_access",
                authorization_status="allowed",
                execution_status="failure",
                denial_reason=str(exc.detail),
                execution_duration=time.perf_counter() - start,
                endpoint="GET /metadata",
            )
        )
        raise


@app.post("/metadata/refresh", response_model=MetadataResponse)
def refresh_metadata_endpoint(
    role: str | None = "admin",
    department: str | None = None,
    authorization: str | None = Header(default=None, alias="Authorization"),
    x_user_id: str | None = Header(default=None, alias="X-User-Id"),
) -> dict[str, Any]:
    """Invalidate cache and reload data model metadata from Cube Core for the requested role."""
    start = time.perf_counter()
    norm_role, norm_dept, effective_user = _resolve_and_authorize(
        authorization, role, department, x_user_id, "POST /metadata/refresh", require_jwt=False
    )
    security_context = build_security_context(role=norm_role, department=norm_dept)
    try:
        metadata_catalog.refresh(security_context=security_context)
        summary = metadata_catalog.metadata_summary(security_context=security_context)
        audit_logger.log_event(
            AuditEvent(
                user_id=effective_user,
                role=norm_role,
                department=norm_dept,
                event_type="metadata_refresh",
                authorization_status="allowed",
                execution_status="success",
                execution_duration=time.perf_counter() - start,
                endpoint="POST /metadata/refresh",
            )
        )
        return summary
    except HTTPException as exc:
        audit_logger.log_event(
            AuditEvent(
                user_id=effective_user,
                role=norm_role,
                department=norm_dept,
                event_type="metadata_refresh",
                authorization_status="allowed",
                execution_status="failure",
                denial_reason=str(exc.detail),
                execution_duration=time.perf_counter() - start,
                endpoint="POST /metadata/refresh",
            )
        )
        raise


@app.post("/ask", response_model=AskResponse)
def ask(
    request: AskRequest,
    authorization: str | None = Header(default=None, alias="Authorization"),
    x_user_id: str | None = Header(default=None, alias="X-User-Id"),
) -> dict[str, Any]:
    """Translate natural-language analytical question into Cube query and execute it."""
    start = time.perf_counter()
    caller_user_id = request.user_id if request.user_id is not None else x_user_id
    norm_role, norm_dept, effective_user_id = _resolve_and_authorize(
        authorization, request.role, request.department, caller_user_id, "POST /ask", require_jwt=False
    )

    try:
        enforce_department_for_query(norm_role, norm_dept)
    except HTTPException as exc:
        audit_logger.log_event(
            AuditEvent(
                user_id=effective_user_id,
                role=norm_role,
                department=norm_dept,
                event_type="authorization",
                authorization_status="denied",
                execution_status="failure",
                denial_reason=str(exc.detail),
                response_masking_status="denied",
                execution_duration=time.perf_counter() - start,
                endpoint="POST /ask",
            )
        )
        raise

    security_context = build_security_context(role=norm_role, department=norm_dept)
    logger.info(
        "Received analytical question (Provider: %s, Context: %s)",
        query_planner.provider_name,
        security_context,
    )

    # 1. Dynamic query planning via configured AI Provider using role-scoped & CLS-filtered catalog
    try:
        plan = query_planner.plan_query(request.question, security_context=security_context)
    except HTTPException as exc:
        audit_logger.log_event(
            AuditEvent(
                user_id=effective_user_id,
                role=norm_role,
                department=norm_dept,
                event_type="query_execution",
                authorization_status="allowed",
                execution_status="failure",
                denial_reason=str(exc.detail),
                execution_duration=time.perf_counter() - start,
                endpoint="POST /ask",
            )
        )
        raise

    logger.info("AI generated plan: status=%s, intent=%s", plan.status, plan.intent)
    planned_metrics = list(plan.measures or [])
    planned_dims = list(plan.dimensions or []) + [
        td.dimension for td in (plan.timeDimensions or []) if getattr(td, "dimension", None)
    ]

    # 2. Schema validation, Column-Level Security (CLS), and anti-inference enforcement
    try:
        cube_query = query_validator.validate_plan(plan, security_context=security_context)
    except HTTPException as exc:
        denied_cols = find_denied_members_for_plan(plan, norm_role, str(exc.detail))
        is_denied = exc.status_code == 403 or bool(denied_cols) or _is_rbac_hidden_denial(
            norm_role, plan, str(exc.detail), security_context
        )
        audit_logger.log_event(
            AuditEvent(
                user_id=effective_user_id,
                role=norm_role,
                department=norm_dept,
                event_type="authorization" if is_denied else "query_execution",
                requested_metrics=planned_metrics,
                requested_dimensions=planned_dims,
                authorization_status="denied" if is_denied else "allowed",
                execution_status="failure",
                denial_reason=str(exc.detail),
                response_masking_status="denied" if is_denied else "unmasked",
                denied_columns=denied_cols,
                execution_duration=time.perf_counter() - start,
                endpoint="POST /ask",
            )
        )
        raise

    logger.info("Validated Cube query: %s", cube_query)
    req_metrics = list(cube_query.get("measures", []))
    req_dims = list(cube_query.get("dimensions", [])) + [
        td.get("dimension") for td in cube_query.get("timeDimensions", []) if td.get("dimension")
    ]

    # 3. Secure execution via Cube Core REST API with securityContext JWT
    try:
        cube_response = cube_client.load_query(cube_query, security_context=security_context)
    except HTTPException as exc:
        detail_str = str(exc.detail)
        is_access_denied = exc.status_code in (401, 403) or "access denied" in detail_str.lower()
        audit_logger.log_event(
            AuditEvent(
                user_id=effective_user_id,
                role=norm_role,
                department=norm_dept,
                event_type="authorization" if is_access_denied else "query_execution",
                requested_metrics=req_metrics,
                requested_dimensions=req_dims,
                authorization_status="denied" if is_access_denied else "allowed",
                execution_status="failure",
                denial_reason=detail_str,
                response_masking_status="denied" if is_access_denied else "unmasked",
                execution_duration=time.perf_counter() - start,
                endpoint="POST /ask",
            )
        )
        raise
    except Exception as exc:
        logger.error("Unexpected Cube execution failure: %s", exc)
        audit_logger.log_event(
            AuditEvent(
                user_id=effective_user_id,
                role=norm_role,
                department=norm_dept,
                event_type="query_execution",
                requested_metrics=req_metrics,
                requested_dimensions=req_dims,
                authorization_status="allowed",
                execution_status="failure",
                denial_reason=f"Cube execution request failed: {exc}",
                execution_duration=time.perf_counter() - start,
                endpoint="POST /ask",
            )
        )
        raise HTTPException(
            status_code=500,
            detail="Internal server error during query execution.",
        ) from exc

    # 4. Server-side Dynamic Data Masking (applied before response leaves backend)
    raw_rows = cube_response.get("data", [])
    masked_rows, applied_policies, masking_status = apply_dynamic_masking(raw_rows, norm_role)

    audit_logger.log_event(
        AuditEvent(
            user_id=effective_user_id,
            role=norm_role,
            department=norm_dept,
            event_type="query_execution",
            requested_metrics=req_metrics,
            requested_dimensions=req_dims,
            authorization_status="allowed",
            execution_status="success",
            denial_reason=None,
            masking_applied=", ".join(applied_policies) if applied_policies else None,
            response_masking_status=masking_status,
            denied_columns=[],
            execution_duration=time.perf_counter() - start,
            endpoint="POST /ask",
        )
    )

    return {
        "question": request.question,
        "status": "success",
        "intent": plan.intent,
        "explanation": plan.explanation,
        "generated_cube_query": cube_query,
        "results": masked_rows,
        "row_count": len(masked_rows),
        "masking_status": masking_status,
        "masking_policies": applied_policies,
    }


@app.get("/audit/logs", response_model=AuditLogsResponse)
def get_audit_logs_endpoint(
    role: str | None = None,
    department: str | None = None,
    filter_role: str | None = None,
    filter_department: str | None = None,
    event_type: str | None = None,
    authorization_status: str | None = None,
    execution_status: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    only_denied_or_failed: bool = False,
    limit: int = 100,
    authorization: str | None = Header(default=None, alias="Authorization"),
    x_user_role: str | None = Header(default=None, alias="X-User-Role"),
    x_user_id: str | None = Header(default=None, alias="X-User-Id"),
) -> dict[str, Any]:
    """Return security audit logs strictly for JWT-authenticated administrators.

    Client-supplied role query parameters or X-User-Role headers are never trusted
    as proof of administrator identity.
    """
    start = time.perf_counter()
    norm_role, norm_dept, effective_user = _resolve_and_authorize(
        authorization=authorization,
        role=None,
        department=department,
        user_id=x_user_id,
        endpoint="GET /audit/logs",
        require_jwt=True,
    )

    if norm_role != "admin":
        reason = "Access denied: Administrator privileges required to access audit logs."
        audit_logger.log_event(
            AuditEvent(
                user_id=effective_user,
                role=norm_role,
                department=norm_dept,
                event_type="audit_access",
                authorization_status="denied",
                execution_status="failure",
                denial_reason=reason,
                response_masking_status="denied",
                execution_duration=time.perf_counter() - start,
                endpoint="GET /audit/logs",
            )
        )
        raise HTTPException(status_code=403, detail=reason)

    try:
        logs = audit_logger.query_logs(
            filter_role=filter_role,
            filter_department=filter_department,
            event_type=event_type,
            authorization_status=authorization_status,
            execution_status=execution_status,
            start_date=start_date,
            end_date=end_date,
            only_denied_or_failed=only_denied_or_failed,
            limit=limit,
        )
    except Exception as exc:
        logger.warning("Audit log query failed (%s).", type(exc).__name__)
        raise HTTPException(
            status_code=503,
            detail="Audit log storage is currently unavailable.",
        ) from exc

    audit_logger.log_event(
        AuditEvent(
            user_id=effective_user,
            role=norm_role,
            department=norm_dept,
            event_type="audit_access",
            authorization_status="allowed",
            execution_status="success",
            execution_duration=time.perf_counter() - start,
            endpoint="GET /audit/logs",
        )
    )
    return {
        "status": "success",
        "total_returned": len(logs),
        "logs": logs,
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
