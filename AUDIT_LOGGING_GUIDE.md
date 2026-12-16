# Centralized Security & Query Audit Logging Guide

## 1. Architecture Overview

The AI Semantic Layer integrates a centralized, append-only audit logging mechanism inside [`ai_semantic_api/audit_logger.py`](ai_semantic_api/audit_logger.py) backed by a dedicated `audit_logs` table in MySQL (`Mall_Database`). Audit logging wraps authorization, metadata introspection, query validation, Cube execution, and audit-log access without changing RBAC/RLS rules or interfering with normal analytical execution.

```mermaid
flowchart TD
    UI["Streamlit UI (:8501)\n• Semantic Explorer\n• Admin-Only Audit Viewer"]
    API["FastAPI Backend (:8000)\n(ai_semantic_api/main.py)"]
    RBAC["Role & Dept Validator\n(_validate_role_and_department)"]
    Planner["Gemini Query Planner\n(planner.py)"]
    Validator["Query Validator\n(validator.py)"]
    Cube["Cube Core (:4000)\ncontextToGroups + queryRewrite"]
    Audit["AuditLogger\n(ai_semantic_api/audit_logger.py)"]
    MySQLBiz[("MySQL Mall_Database\nBusiness Tables")]
    MySQLAudit[("MySQL Mall_Database\naudit_logs (Append-Only)")]

    UI -->|POST /ask, GET /metadata, GET /audit/logs| API
    API --> RBAC
    RBAC -->|Invalid Role / Dept (403)| Audit
    RBAC -->|Valid Role| Planner
    Planner -->|Role-Scoped Catalog| Validator
    Validator -->|Hidden Member / Invalid Plan (422)| Audit
    Validator -->|Validated Query| Cube
    Cube -->|Access Denied / Error| Audit
    Cube -->|SQL Query| MySQLBiz
    Cube -->|Success| Audit
    API -->|Admin Audit Query| Audit
    Audit -->|Parameterized INSERT / SELECT| MySQLAudit
```

---

## 2. Database Storage Design (`Mall_Database.audit_logs`)

- **Isolation:** `audit_logs` is stored in MySQL `Mall_Database` as a standalone table. No existing business tables (`orders`, `customers`, `products`, `emp`, `regions`, `suppliers`, `stores`, `store_inventory`, `customer_reviews`, `customer_department_mapping`) were altered.
- **No Cube Exposure:** No Cube `.yml` semantic model exists for `audit_logs`, ensuring Cube Core and Gemini cannot query or infer audit history through `/ask`.
- **Append-Only Implementation:** [`AuditLogger`](ai_semantic_api/audit_logger.py) provides only `ensure_schema()`, `log_event()` (`INSERT`), and `query_logs()` (`SELECT`). There are no `UPDATE` or `DELETE` methods or API routes.

### DDL Schema

```sql
CREATE TABLE IF NOT EXISTS audit_logs (
    event_id CHAR(36) PRIMARY KEY,
    timestamp DATETIME(6) NOT NULL,
    user_id VARCHAR(128) NULL,
    role VARCHAR(64) NOT NULL,
    department VARCHAR(64) NULL,
    event_type VARCHAR(64) NOT NULL,
    requested_metrics JSON NULL,
    requested_dimensions JSON NULL,
    authorization_status VARCHAR(32) NOT NULL,
    execution_status VARCHAR(32) NOT NULL,
    denial_reason VARCHAR(512) NULL,
    execution_duration DOUBLE NOT NULL,
    endpoint VARCHAR(128) NOT NULL,
    INDEX idx_audit_timestamp (timestamp),
    INDEX idx_audit_role (role),
    INDEX idx_audit_event_type (event_type),
    INDEX idx_audit_auth_status (authorization_status)
);
```

---

## 3. Event Schema

Every captured `AuditEvent` records the following 13 fields:

| Field | Type | Description |
|---|---|---|
| `event_id` | `CHAR(36)` | Unique UUIDv4 identifier per event. |
| `timestamp` | `DATETIME(6)` | UTC timestamp of event creation. |
| `user_id` | `VARCHAR(128) NULL` | Caller-provided identifier (`AskRequest.user_id` or `X-User-Id` header); strictly `NULL` when omitted (never invented). |
| `role` | `VARCHAR(64)` | Active user role (`admin`, `analyst`, `viewer`, `manager`, `none`, or rejected role string). |
| `department` | `VARCHAR(64) NULL` | Active department context (`Sales`, `HR`, `Finance`, or `NULL`). |
| `event_type` | `VARCHAR(64)` | Event category: `query_execution`, `authorization`, `metadata_access`, `metadata_refresh`, `audit_access`. |
| `requested_metrics` | `JSON` | List of Cube measure names planned/requested (e.g., `["orders.total_revenue"]`). |
| `requested_dimensions` | `JSON` | List of Cube dimensions and time dimensions planned/requested. |
| `authorization_status` | `VARCHAR(32)` | `"allowed"` or `"denied"`. |
| `execution_status` | `VARCHAR(32)` | `"success"` or `"failure"`. |
| `denial_reason` | `VARCHAR(512) NULL` | Sanitized authorization denial or failure reason (scrubbed by `sanitize_audit_text`). |
| `execution_duration` | `DOUBLE` | Endpoint execution duration in seconds. |
| `endpoint` | `VARCHAR(128)` | FastAPI route involved (`POST /ask`, `GET /metadata`, `POST /metadata/refresh`, `GET /audit/logs`). |

---

## 4. Integration Points in FastAPI

1. **Role & Department Validation (`_validate_role_and_department` in `ai_semantic_api/main.py`):**
   - Rejects unrecognized roles (`ALLOWED_ROLES = {"admin", "analyst", "viewer", "manager", "none"}`) or invalid departments (`ALLOWED_DEPARTMENTS = {"Sales", "HR", "Finance"}`) with HTTP `403` and logs `event_type="authorization"`, `authorization_status="denied"`.
2. **Metadata Endpoints (`GET /metadata`, `POST /metadata/refresh`):**
   - Logs `metadata_access` and `metadata_refresh` events with `role`, `department`, `execution_duration`, and success/failure status.
3. **Analytical Query Pipeline (`POST /ask`):**
   - Records AI planning failures (502/503/504/429).
   - Records 422 validation rejections; uses `_is_rbac_hidden_denial` to classify RBAC-hidden member attempts (e.g., `viewer` requesting salary metrics) as `event_type="authorization"`, `authorization_status="denied"`.
   - Records Cube RLS rejections (e.g., missing department for non-admin returning `"Access denied: valid department required"`) as `event_type="authorization"`, `authorization_status="denied"`, `execution_status="failure"`.
   - Records Cube execution failures and successful executions with exact `requested_metrics`, `requested_dimensions`, and `execution_duration`.
4. **Admin Audit Endpoint (`GET /audit/logs`):**
   - Requires explicit `role="admin"` (and rejects `X-User-Role` header spoofing/mismatch).
   - Non-admin or unauthenticated calls receive HTTP `403` and emit an `audit_access` / `denied` audit record.
   - Supports filtering by `filter_role`, `filter_department`, `event_type`, `authorization_status`, `execution_status`, `start_date`, `end_date`, `only_denied_or_failed`, and `limit` (clamped `1..500`).

---

## 5. Security, Privacy & Fault-Tolerance Controls

- **Zero Secret Leakage:** `sanitize_audit_text` scrubs Bearer/JWT tokens (`eyJ...`), Gemini keys (`AQ....`, `AIza...`), OpenAI keys (`sk-...`), and password/secret key-value pairs before persistence.
- **No Raw Prompts or Data Rows:** Audit events never store the user's raw `question` text or the returned SQL/Cube result rows.
- **SQL Injection Prevention:** All `INSERT` and filtered `SELECT` queries use PyMySQL `%s` parameterized placeholders.
- **Non-Blocking Resilience:** If MySQL audit storage is unavailable during `log_event()`, the exception is caught and logged as a sanitized warning without exposing credentials or disrupting `/ask` or `/metadata`. If `GET /audit/logs` cannot reach MySQL, it returns HTTP `503` without DB details.
- **Streamlit Admin Isolation:** `render_audit_viewer` in [`frontend/app.py`](frontend/app.py) is shown in navigation only when `selected_role == "admin"` and explicitly blocks non-admin roles.

---

## 6. Test Results & Verification Summary

### Automated Test Suites (Run After Final Code Edits)

| Suite | Environment | Result | Notes |
|---|---|---|---|
| `test_audit_logging.py` | Sandbox | **12 passed** | Covers admin/manager/viewer queries, missing/invalid role & department rejections, metadata access, execution failure, audit DB outage resilience, admin-only `/audit/logs` + HTTP 405 on PUT/PATCH/DELETE, secret scrubbing, SQLi safety. |
| Offline unit suites (`test_audit_logging.py`, `test_frontend_integration.py`, `test_metadata.py`, `test_validator.py`, `test_planner.py`, `test_providers.py`, `test_schema_api.py`, `test_schema_generator.py`) | Sandbox | **67 passed** | Includes new `test_audit_viewer_blocks_non_admin` in `test_frontend_integration.py`. |
| `test_api_mocked.py` | Host (`BypassSandbox`) | **15 passed** | Full FastAPI RBAC/RLS + mocked planner/Cube regression suite. |
| `test_integration_live.py` | Host (`BypassSandbox`) | **7 passed** | Live Gemini Free API + Cube Core + MySQL `Mall_Database` end-to-end tests. |

### Sample Persisted Audit Records (Observed Live in `Mall_Database.audit_logs`)

```json
[
  {
    "event_id": "458d97ca-3909-4ae0-a5c8-51d1c22d34f3",
    "timestamp": "2026-12-16T08:14:20.258579",
    "user_id": null,
    "role": "admin",
    "department": null,
    "event_type": "query_execution",
    "requested_metrics": ["orders.total_orders"],
    "requested_dimensions": [],
    "authorization_status": "allowed",
    "execution_status": "success",
    "denial_reason": null,
    "execution_duration": 13.251424,
    "endpoint": "POST /ask"
  },
  {
    "event_id": "ae50d94b-fc14-4654-b08c-092c2b554805",
    "timestamp": "2026-12-16T08:14:27.612118",
    "user_id": null,
    "role": "manager",
    "department": "Sales",
    "event_type": "query_execution",
    "requested_metrics": ["orders.total_orders"],
    "requested_dimensions": [],
    "authorization_status": "allowed",
    "execution_status": "success",
    "denial_reason": null,
    "execution_duration": 7.26144,
    "endpoint": "POST /ask"
  },
  {
    "event_id": "4920138b-2722-4d68-a399-016043759ed6",
    "timestamp": "2026-12-16T08:14:54.316243",
    "user_id": null,
    "role": "viewer",
    "department": null,
    "event_type": "authorization",
    "requested_metrics": ["orders.total_orders"],
    "requested_dimensions": [],
    "authorization_status": "denied",
    "execution_status": "failure",
    "denial_reason": "Cube execution failed (HTTP 500): {\"error\":\"Error: Access denied: valid department required\"}",
    "execution_duration": 19.287088,
    "endpoint": "POST /ask"
  },
  {
    "event_id": "37e5c5ca-d16c-44c6-b585-5d3e225e120a",
    "timestamp": "2026-12-16T08:14:54.415193",
    "user_id": null,
    "role": "viewer",
    "department": null,
    "event_type": "audit_access",
    "requested_metrics": [],
    "requested_dimensions": [],
    "authorization_status": "denied",
    "execution_status": "failure",
    "denial_reason": "Access denied: Administrator privileges required to access audit logs.",
    "execution_duration": 0.000006,
    "endpoint": "GET /audit/logs"
  }
]
```

---

## 7. Running & Demonstrating the Feature

```powershell
# 1. Start FastAPI Backend
.\ai_semantic_api\.venv\Scripts\python.exe -m uvicorn main:app --app-dir ./ai_semantic_api --host 127.0.0.1 --port 8000

# 2. Start Streamlit UI (or refresh existing http://localhost:8501)
.\ai_semantic_api\.venv\Scripts\python.exe -m streamlit run frontend/app.py --server.port 8501

# 3. Run Audit Logging & Offline Unit Tests
.\ai_semantic_api\.venv\Scripts\python.exe -m pytest ai_semantic_api/tests/test_audit_logging.py ai_semantic_api/tests/test_frontend_integration.py ai_semantic_api/tests/test_metadata.py ai_semantic_api/tests/test_validator.py ai_semantic_api/tests/test_planner.py ai_semantic_api/tests/test_providers.py ai_semantic_api/tests/test_schema_api.py ai_semantic_api/tests/test_schema_generator.py -v

# 4. Run Mocked & Live End-to-End Suites (requires Cube Core & MySQL)
.\ai_semantic_api\.venv\Scripts\python.exe -m pytest ai_semantic_api/tests/test_api_mocked.py ai_semantic_api/tests/test_integration_live.py -v
```

In the Streamlit UI (`http://localhost:8501`):
1. Run queries as `admin`, `manager` (`Sales`), and `viewer` (`None` or `Sales`) to generate diverse audit events.
2. Select **`admin`** in **User Role (`group`)**, switch **Navigation** to **`🛡️ Security Audit Logs`**, and filter by role, department, event type, authorization status, date range, or **Only Denied / Failed**.
3. Switch **User Role** to `viewer`, `analyst`, or `manager` and observe that audit log access is hidden in the UI and rejected with HTTP `403` on `GET /audit/logs`.
