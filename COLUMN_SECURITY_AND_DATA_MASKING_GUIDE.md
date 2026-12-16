# Column-Level Security, Dynamic Data Masking, and Audit Security Hardening Guide

## 1. Existing Architecture

The AI-powered Semantic Layer protects business data stored in MySQL (`Mall_Database`) across five layered services with zero direct SQL execution from clients or the LLM:

```
Streamlit UI (localhost:8501)
   │  Role / Department Context + Admin Bearer JWT
   ▼
FastAPI Backend (127.0.0.1:8000)
   ├── auth.py              -> HS256 JWT token issuance (/auth/token) & verification
   ├── security_policy.py   -> Centralized CLS matrix, anti-inference checks & dynamic masking
   ├── metadata.py          -> Role/department-isolated metadata cache + CLS filtering
   ├── planner.py           -> Gemini Free API prompt builder (receives role-filtered catalog only)
   ├── validator.py         -> Plan validation, CLS enforcement & anti-inference guards
   └── audit_logger.py      -> Persistent MySQL audit_logs recorder (Mall_Database.audit_logs)
   │  Signed Cube Security Context JWT (groups + department)
   ▼
Cube Core (localhost:4000)
   ├── cube.js              -> contextToGroups + queryRewrite department RLS
   └── model/cubes/*.yml    -> Declarative access_policy (RBAC/CLS/RLS)
   │  Compiled SQL queries (read-only)
   ▼
MySQL Server (localhost:3306 / Mall_Database)
```

- **Authentication & RBAC/RLS preserved:** Existing roles (`admin`, `analyst`, `viewer`, `manager`, `none`) and departments (`Sales`, `HR`, `Finance`), `contextToGroups`, `queryRewrite`, signed Cube JWTs, and metadata cache isolation by `(groups, department)` remain intact.
- **No original business table modification:** All masking occurs server-side in memory; MySQL business tables are never altered.

---

## 2. Column-Level Security (CLS) Design

Column-Level Security enforces least-privilege access at three defense layers so restricted columns cannot be leaked through metadata, LLM prompts, API queries, or direct Cube API calls:

1. **Centralized Backend Policy (`ai_semantic_api/security_policy.py`):**
   `COLUMN_POLICY_MATRIX` maps protected semantic members to per-role `ColumnRule(access, mask_strategy)`.
2. **Metadata & LLM Prompt Filtering (`ai_semantic_api/metadata.py`, `ai_semantic_api/planner.py`):**
   - `MetadataCatalog.get_metadata()` invokes `filter_raw_metadata_for_role(raw_meta, role)` before indexing or caching per `(groups, department)`.
   - `LLMQueryPlanner._build_system_prompt()` builds prompts solely from the role-filtered catalog and omits compensation hints when salary members are excluded.
3. **Validator & Cube Core `access_policy` Enforcement (`ai_semantic_api/validator.py`, `model/cubes/*.yml`):**
   - `find_denied_members_for_plan()` checks measures, dimensions, timeDimensions, filters, order fields, and restricted concept hints (e.g., `"salary"`, `"customer name"`), raising **HTTP 403** before fallback `422` checks.
   - `validate_query_cls()` re-validates normalized Cube queries.
   - `model/cubes/emp.yml`, `model/cubes/customers.yml`, and `model/cubes/regions.yml` enforce `access_policy` inside Cube Core itself so direct Cube `/v1/load` queries cannot bypass backend CLS.

---

## 3. Role-Column Permission Matrix

Actual schema inspection across `Mall_Database` confirmed the protected members below (note: employee email and phone columns do not exist in the current `Mall_Database` schema; those masking strategies are supported in `mask_value()` for future columns):

| Protected Member | Admin | Analyst | Manager | Viewer | Notes |
|---|---|---|---|---|---|
| `emp.employee_id` | Allow (Unmasked) | Allow (Unmasked) | Allow (Unmasked) | Allow (Unmasked) | Non-PII identifier |
| `emp.department` | Allow (Unmasked) | Allow (Unmasked) | Allow (Unmasked) | Allow (Unmasked) | Organizational attribute |
| `emp.employee_name` | Allow (Unmasked) | Allow (`partial`) | Allow (`partial`) | **Deny** | Blocked in FastAPI + Cube `emp.yml` for `viewer` |
| `emp.salary` | Allow (Unmasked) | **Deny** | **Deny** | **Deny** | Blocked in FastAPI + Cube `emp.yml` |
| `emp.total_salary` | Allow (Unmasked) | **Deny** | **Deny** | **Deny** | Blocked in FastAPI + Cube `emp.yml` |
| `emp.average_salary` | Allow (Unmasked) | **Deny** | **Deny** | **Deny** | Blocked in FastAPI + Cube `emp.yml` |
| `customers.customer_name` | Allow (Unmasked) | Allow (`partial`) | Allow (`partial`) | **Deny** | Blocked in FastAPI + Cube `customers.yml` for `viewer` |
| `customers.age` | Allow (Unmasked) | Allow (`numeric_band`) | Allow (`numeric_band`) | **Deny** | Blocked in FastAPI + Cube `customers.yml` for `viewer` |
| `regions.manager_name` | Allow (Unmasked) | Allow (`partial`) | Allow (`partial`) | **Deny** | Blocked in FastAPI + Cube `regions.yml` for `viewer` |
| `stores.monthly_rent` | Allow (Unmasked) | Allow (Unmasked) | Allow (Unmasked) | Allow (`numeric_redacted`) | Financial masking for `viewer` |
| `stores.total_monthly_rent` | Allow (Unmasked) | Allow (Unmasked) | Allow (Unmasked) | Allow (`numeric_redacted`) | Financial masking for `viewer` |
| `stores.average_monthly_rent` | Allow (Unmasked) | Allow (Unmasked) | Allow (Unmasked) | Allow (`numeric_redacted`) | Financial masking for `viewer` |
| Role `none` (unauthenticated) | **401** | **401** | **401** | **401** | Rejected prior to metadata/query access |

---

## 4. Dynamic Data Masking Architecture

Dynamic masking is implemented purely server-side in `ai_semantic_api/security_policy.py` (`mask_value` and `apply_dynamic_masking`) and invoked inside `POST /ask` immediately after Cube returns rows:

- **Authorization vs. Masking separation:** `ColumnRule.access` controls visibility (`allow`/`deny`), while `ColumnRule.mask_strategy` defines output transformation when allowed.
- **Anti-Inference Protection:** `validate_plan_anti_inference()` and `validate_query_cls()` reject any `filters` or `order` clause referencing a masked column (e.g., filtering `emp.employee_name = "Vijay"` as `analyst` or sorting by `customers.age` as `manager`), returning **HTTP 403** so attackers cannot binary-search or reconstruct hidden values via predicates or sort rankings.
- **LLM & Audit Isolation:** Gemini never receives query result rows, and `audit_logger.py` stores only `masking_applied`, `response_masking_status`, and `denied_columns`—never raw PII or query result payloads.
- **Frontend Transparency:** `AskResponse` exposes `masking_status` (`"masked"` / `"unmasked"`) and `masking_policies`, and `frontend/app.py` displays a clear status pill alongside masked table values.

---

## 5. Masking Policies and Examples

Supported deterministic masking strategies in `mask_value(value, strategy)`:

| Strategy | Transformation Rule | Raw Input Example | Masked Output |
|---|---|---|---|
| `full` | Fixed redaction token | `Secret Value` | `XXXXXXXX` |
| `partial` | First character + `*****` | `Ananya` | `A*****` |
| `email` | First local character + `****@domain` | `kiran@example.com` | `k****@example.com` |
| `phone` | Keep last 4 digits only | `+91-9876541234` | `******1234` |
| `numeric_band` | 10-year / 10-unit bucket (`[n//10*10]-[+9]`) | `34` | `30-39` |
| `numeric_redacted` | Fixed numeric suppression | `85000.00` | `***` |

**Verified live `/ask` response for `role="analyst"`, `department="HR"` (`"Show employee headcount by employee name"`):**

```json
{
  "masking_status": "masked",
  "masking_policies": ["emp.employee_name:partial"],
  "results": [
    {
      "emp.employee_name": "A*****",
      "emp.count": "1"
    }
  ]
}
```

For `role="admin"`, the exact same member returns unmasked values with `"masking_status": "unmasked"`.

---

## 6. Authentication Hardening

Previously, `GET /audit/logs` trusted client-supplied `?role=admin` query parameters. Hardening implemented in `ai_semantic_api/auth.py` and `ai_semantic_api/main.py` eliminates role/header spoofing:

- **Token Issuance (`POST /auth/token`):** Issues signed HS256 JWTs (`iss: "ai-semantic-layer"`, default 3600s TTL) using `AUTH_JWT_SECRET` / `CUBEJS_API_SECRET`. Obtaining an `admin` token requires constant-time verification (`hmac.compare_digest`) of `admin_secret` against `ADMIN_ACCESS_SECRET` / `CUBEJS_API_SECRET`.
- **Mandatory Bearer Verification on `GET /audit/logs`:** `_resolve_and_authorize(..., require_jwt=True)` strictly verifies `Authorization: Bearer <token>` via `verify_bearer_token()`. Query parameters (`?role=admin`) and custom headers (`X-User-Role: admin`) are never trusted as administrator proof:
  - Missing, malformed, tampered, or expired JWT -> **HTTP 401**.
  - Valid JWT belonging to a non-admin role (even with `?role=admin` or `X-User-Role: admin`) -> **HTTP 403**.
  - Verified `admin` JWT -> **HTTP 200**.
- **Streamlit Integration (`frontend/app.py`):** Includes a sidebar **Admin JWT Authentication** panel that exchanges the admin credential cleanly for an in-session Bearer token without embedding secrets in code or logs.

---

## 7. HTTP Status Code Corrections

Authorization, authentication, validation, and upstream error handling across `main.py`, `security_policy.py`, `validator.py`, and `cube_client.py` now conform strictly to semantic HTTP codes:

| Scenario | HTTP Status | Source Module |
|---|---|---|
| Successful request | `200` | `main.py` |
| Missing, invalid, expired, or unauthenticated (`none`) credentials | `401` | `auth.py`, `security_policy.py`, `cube_client.py` |
| Invalid role, invalid department, missing required department, unauthorized column/metric, anti-inference filter/sort, or non-admin audit access | `403` | `security_policy.py`, `validator.py`, `cube_client.py`, `main.py` |
| Unsupported calculation, ambiguous prompt, unknown field, invalid filter operator, empty query, invalid request payload | `422` | `validator.py`, FastAPI request validation |
| Upstream Cube connection failure / AI provider failure | `502` / `503` / `504` | `cube_client.py`, `providers.py` |
| Unexpected internal server exception (sanitized message, no traceback/secrets leaked) | `500` | `main.py` |

Authorization errors from Cube (`HTTP 403` or `"valid department required"` / `"access denied"` / `"hidden member"`) are mapped to **HTTP 403** rather than `502 Bad Gateway`.

---

## 8. Audit Integration

`ai_semantic_api/audit_logger.py` and MySQL table `Mall_Database.audit_logs` were extended cleanly via idempotent schema migration (`ALTER TABLE audit_logs ADD COLUMN ...`) without exposing PII or credentials:

- `masking_applied` (`VARCHAR(255)`): Comma-separated masking policies applied (e.g., `emp.employee_name:partial`).
- `response_masking_status` (`VARCHAR(32)`): `"unmasked"`, `"masked"`, or `"denied"`.
- `denied_columns` (`TEXT`): JSON list of CLS-blocked columns on denied requests (e.g., `["emp.total_salary"]`).

**Verified live non-PII records retrieved via `GET /audit/logs`:**

```json
[
  {
    "event_id": "9297b9dd-3017-4bbf-a97a-73da930ca0b3",
    "timestamp": "2026-12-16T08:50:43.227193",
    "user_id": null,
    "role": "analyst",
    "department": "HR",
    "event_type": "query_execution",
    "requested_metrics": ["emp.count"],
    "requested_dimensions": ["emp.employee_name"],
    "authorization_status": "allowed",
    "execution_status": "success",
    "denial_reason": null,
    "masking_applied": "emp.employee_name:partial",
    "response_masking_status": "masked",
    "denied_columns": [],
    "execution_duration": 23.287393,
    "endpoint": "POST /ask"
  },
  {
    "event_id": "844c2937-1660-4602-ae9e-60d7182a664c",
    "timestamp": "2026-12-16T08:50:19.902072",
    "user_id": null,
    "role": "analyst",
    "department": "HR",
    "event_type": "audit_access",
    "requested_metrics": [],
    "requested_dimensions": [],
    "authorization_status": "denied",
    "execution_status": "failure",
    "denial_reason": "Access denied: Administrator privileges required to access audit logs.",
    "masking_applied": null,
    "response_masking_status": "denied",
    "denied_columns": [],
    "execution_duration": 0.000282,
    "endpoint": "GET /audit/logs"
  }
]
```

---

## 9. Testing Methodology

Verification combined two complementary execution scopes without weakening or removing existing assertions:

1. **Offline Unit & Mocked Security Suites:** Tested JWT signing/expiry/tampering, HTTP status code semantics (`401`/`403`/`422`/`500`), CLS metadata & LLM prompt filtering, anti-inference filtering/sorting rejection, deterministic masking rules, audit logging parameterization, metadata caching, query validator, providers, schema generator/API, and Streamlit helpers.
2. **Mocked API + Live Cube/Gemini/MySQL Integration Suites:** Executed `test_api_mocked.py` (with real Cube metadata + MySQL audit logger and mocked LLM responses) and `test_integration_live.py` end-to-end against live **Cube Core**, **Google Gemini Free API**, and **MySQL `Mall_Database`**, including direct Cube API `viewer` CLS rejection (`403`), live `analyst` masked employee query (`200` with `A*****`), and live `/audit/logs` JWT spoofing rejection (`401`/`403`/`200`).

---

## 10. Actual Test Results

All test suites ran after the final code edits and passed completely (`100 passed, 0 failed, 0 skipped` across 11 test files):

| Suite / Scope | Command Execution Mode | Result | Coverage Summary |
|---|---|---|---|
| `test_audit_logging.py` | Offline / Mocked + SQL Safety | **12 passed** | Query, metadata, denial, error, failure tolerance, access restriction, SQL injection & PII exclusion |
| `test_column_security_and_masking.py` | Offline / Mocked API | **8 passed** | Admin `/auth/token`, tampered/expired JWT `401`, HTTP `401`/`403`/`422`, CLS prompt/metadata isolation, CLS `403`, masking strategies, anti-inference |
| `test_metadata.py` | Offline Unit | **4 passed** | Discovery, TTL caching, dynamic member additions, prompt formatting |
| `test_validator.py` | Offline Unit | **11 passed** | Member routing, time dimensions, operator sanitization, limit clamping |
| `test_planner.py` | Offline Unit | **6 passed** | JSON extraction & planner invocation |
| `test_providers.py` | Offline Unit | **16 passed** | Gemini/OpenAI/Ollama providers, fallback, rate-limit, timeout |
| `test_frontend_integration.py` | Offline Frontend Unit | **7 passed** | Chart selection, follow-up suggestions, non-admin audit viewer block |
| `test_schema_api.py` & `test_schema_generator.py` | Offline Schema/API Unit | **11 passed** | Provider check, schema discovery, YAML generation & lifecycle (4 + 7) |
| **Subtotal (Offline Sandbox Run)** | `pytest` (sandboxed) | **75 passed, 0 failed** | Duration: `10.20s` |
| `test_api_mocked.py` | Live Cube Metadata + Mocked LLM | **15 passed** | Synonyms, filters, rankings, date ranges, prompt injection, RBAC/CLS metadata scoping |
| `test_integration_live.py` | Live Cube Core + Gemini + MySQL | **10 passed** | Live NL-to-Cube queries, direct Cube CLS `403`, live `analyst` partial masking (`*****`), live JWT `/audit/logs` hardening |
| **Subtotal (Live Cube+Gemini+MySQL Run)** | `pytest` (host network) | **25 passed, 0 failed** | Duration: `145.53s` |
| **Total Across All Suites** | | **100 passed, 0 failed** | Zero skipped or relaxed assertions |

---

## 11. Setup and Execution Instructions

Run the following commands in **Windows PowerShell** from `C:\Users\varshini\OneDrive\文件\Segmento Internship\cube-postgres-demo`:

### 1. Ensure Cube Core and MySQL Are Running

```powershell
# Restart Cube Core if YAML access_policy files were modified
C:\Users\varshini\AppData\Local\Programs\DockerDesktop\resources\bin\docker.exe restart cube-local
```

Verify `.env` defines your local values (never commit or print `.env`):
- `CUBEJS_API_SECRET` (also used as default fallback if `AUTH_JWT_SECRET` / `ADMIN_ACCESS_SECRET` are omitted)
- `AUTH_JWT_SECRET` (optional dedicated API JWT signing secret)
- `ADMIN_ACCESS_SECRET` (optional dedicated credential for `POST /auth/token` admin login)

### 2. Start the FastAPI Backend (`http://127.0.0.1:8000`)

```powershell
.\ai_semantic_api\.venv\Scripts\python.exe -m uvicorn main:app --app-dir ./ai_semantic_api --host 127.0.0.1 --port 8000
```

### 3. Start the Streamlit Frontend (`http://localhost:8501`)

Open a second terminal:

```powershell
.\ai_semantic_api\.venv\Scripts\python.exe -m streamlit run frontend/app.py --server.port 8501 --server.headless true
```

### 4. Run All Verification Tests

```powershell
.\ai_semantic_api\.venv\Scripts\python.exe -m pytest ai_semantic_api/tests -v
```
