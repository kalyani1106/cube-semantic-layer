import os
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

import main
from auth import create_access_token, verify_bearer_token
from models import QueryFilter, QueryPlan
from security_policy import (
    apply_dynamic_masking,
    filter_raw_metadata_for_role,
    mask_value,
)


@pytest.fixture
def client():
    return TestClient(main.app)


@pytest.fixture
def captured_audit_events(monkeypatch):
    events = []

    def _capture(ev):
        events.append(ev)
        return True

    monkeypatch.setattr(main.audit_logger, "log_event", _capture)
    return events


FULL_META = {
    "cubes": [
        {
            "name": "emp",
            "title": "Employees",
            "description": "Employee records",
            "measures": [
                {"name": "emp.count", "type": "number", "aggType": "count"},
                {"name": "emp.total_salary", "type": "number", "aggType": "sum"},
                {"name": "emp.average_salary", "type": "number", "aggType": "avg"},
            ],
            "dimensions": [
                {"name": "emp.employee_id", "type": "number", "primaryKey": True},
                {"name": "emp.employee_name", "type": "string"},
                {"name": "emp.department", "type": "string"},
                {"name": "emp.salary", "type": "number"},
            ],
        },
        {
            "name": "customers",
            "title": "Customers",
            "description": "Customers",
            "measures": [{"name": "customers.count", "type": "number", "aggType": "count"}],
            "dimensions": [
                {"name": "customers.customer_id", "type": "number", "primaryKey": True},
                {"name": "customers.customer_name", "type": "string"},
                {"name": "customers.city", "type": "string"},
                {"name": "customers.age", "type": "number"},
                {"name": "customers.department", "type": "string"},
            ],
        },
        {
            "name": "regions",
            "title": "Regions",
            "description": "Regions",
            "measures": [{"name": "regions.count", "type": "number", "aggType": "count"}],
            "dimensions": [
                {"name": "regions.region_id", "type": "number", "primaryKey": True},
                {"name": "regions.region_name", "type": "string"},
                {"name": "regions.manager_name", "type": "string"},
            ],
        },
        {
            "name": "stores",
            "title": "Stores",
            "description": "Mall stores",
            "measures": [
                {"name": "stores.count", "type": "number", "aggType": "count"},
                {"name": "stores.total_monthly_rent", "type": "number", "aggType": "sum"},
            ],
            "dimensions": [
                {"name": "stores.store_id", "type": "number", "primaryKey": True},
                {"name": "stores.store_name", "type": "string"},
                {"name": "stores.monthly_rent", "type": "number"},
            ],
        },
    ]
}


def _mock_get_metadata_with_cls(force_refresh=False, security_context=None):
    groups = (security_context or {}).get("groups", [])
    role = groups[0] if groups else "none"
    filtered = filter_raw_metadata_for_role(FULL_META, role)
    main.metadata_catalog._parse_metadata(filtered)
    return filtered


# ---------------------------------------------------------------------------
# 1. Authentication & Admin Token Issuance
# ---------------------------------------------------------------------------
def test_auth_token_endpoint_requires_admin_secret(client, captured_audit_events):
    r_bad = client.post(
        "/auth/token",
        json={"role": "admin", "admin_secret": "wrong-secret"},
    )
    assert r_bad.status_code == 401

    secret = os.getenv("ADMIN_ACCESS_SECRET") or os.getenv("CUBEJS_API_SECRET")
    r_ok = client.post(
        "/auth/token",
        json={"role": "admin", "user_id": "root_admin", "admin_secret": secret},
    )
    assert r_ok.status_code == 200
    token = r_ok.json()["access_token"]
    identity = verify_bearer_token(f"Bearer {token}")
    assert identity.role == "admin"
    assert identity.user_id == "root_admin"


def test_tampered_and_expired_jwt_rejected_with_401(client, captured_audit_events):
    valid_token = create_access_token(role="admin", user_id="admin1")
    tampered = valid_token[:-4] + "XXXX"
    assert client.get("/audit/logs", headers={"Authorization": f"Bearer {tampered}"}).status_code == 401

    expired = create_access_token(role="admin", expires_seconds=-30)
    assert client.get("/audit/logs", headers={"Authorization": f"Bearer {expired}"}).status_code == 401

    # Tampered Bearer header on /ask or /metadata also returns 401
    assert client.post(
        "/ask",
        json={"question": "How many stores?", "role": "admin"},
        headers={"Authorization": f"Bearer {tampered}"},
    ).status_code == 401


# ---------------------------------------------------------------------------
# 2. HTTP Status Codes Matrix (200, 401, 403, 422)
# ---------------------------------------------------------------------------
def test_http_status_code_semantics(client, captured_audit_events, monkeypatch):
    monkeypatch.setattr(main.metadata_catalog, "get_metadata", _mock_get_metadata_with_cls)

    # 401 Unauthenticated role 'none'
    assert client.post("/ask", json={"question": "How many stores?", "role": "none"}).status_code == 401
    assert client.get("/metadata", params={"role": "none"}).status_code == 401

    # 403 Invalid role
    assert client.post("/ask", json={"question": "How many stores?", "role": "superuser"}).status_code == 403

    # 403 Missing required department for non-admin
    assert client.post("/ask", json={"question": "How many stores?", "role": "analyst"}).status_code == 403
    assert client.post("/ask", json={"question": "How many stores?", "role": "viewer"}).status_code == 403
    assert client.post("/ask", json={"question": "How many stores?", "role": "manager"}).status_code == 403

    # 422 Invalid request payload (question too short)
    assert client.post("/ask", json={"question": "hi", "role": "admin"}).status_code == 422


# ---------------------------------------------------------------------------
# 3. Column-Level Security (Metadata + Query Validation + LLM Prompt)
# ---------------------------------------------------------------------------
def test_cls_metadata_filters_unauthorized_columns_and_llm_prompt(client, captured_audit_events, monkeypatch):
    monkeypatch.setattr(main.metadata_catalog, "get_metadata", _mock_get_metadata_with_cls)

    admin_meta = client.get("/metadata", params={"role": "admin"}).json()
    analyst_meta = client.get("/metadata", params={"role": "analyst", "department": "Sales"}).json()
    viewer_meta = client.get("/metadata", params={"role": "viewer", "department": "Sales"}).json()

    # Admin sees all columns and salary metrics
    assert "emp.total_salary" in admin_meta["measures"]
    assert "emp.employee_name" in admin_meta["dimensions"]
    assert "customers.customer_name" in admin_meta["dimensions"]
    assert "customers.age" in admin_meta["dimensions"]
    assert "regions.manager_name" in admin_meta["dimensions"]

    # Analyst cannot see salary metrics, can see masked PII columns
    assert "emp.total_salary" not in analyst_meta["measures"]
    assert "emp.salary" not in analyst_meta["dimensions"]
    assert "emp.employee_name" in analyst_meta["dimensions"]
    assert "customers.customer_name" in analyst_meta["dimensions"]

    # Viewer cannot see salary OR PII columns (employee_name, customer_name, age, manager_name)
    for denied_dim in ("emp.employee_name", "emp.salary", "customers.customer_name", "customers.age", "regions.manager_name"):
        assert denied_dim not in viewer_meta["dimensions"]
    assert "emp.total_salary" not in viewer_meta["measures"]
    assert "emp.count" in viewer_meta["measures"]
    assert "customers.city" in viewer_meta["dimensions"]

    # Prompt sent to LLM for viewer never lists denied columns
    viewer_prompt = main.query_planner._build_system_prompt(
        "List employee names", security_context={"groups": ["viewer"], "department": "Sales"}
    )
    assert "emp.employee_name" not in viewer_prompt
    assert "emp.total_salary" not in viewer_prompt
    assert "customers.customer_name" not in viewer_prompt


def test_cls_blocks_unauthorized_column_queries_with_403(client, captured_audit_events, monkeypatch):
    monkeypatch.setattr(main.metadata_catalog, "get_metadata", _mock_get_metadata_with_cls)

    # Viewer attempting to query customers.customer_name -> 403
    with patch(
        "main.query_planner.plan_query",
        return_value=QueryPlan(
            status="ready",
            intent="Customer names",
            measures=["customers.count"],
            dimensions=["customers.customer_name"],
        ),
    ):
        resp_v = client.post(
            "/ask",
            json={"question": "Show customer names", "role": "viewer", "department": "Sales"},
        )
    assert resp_v.status_code == 403
    assert "customers.customer_name" in resp_v.json()["detail"]
    assert captured_audit_events[-1].authorization_status == "denied"
    assert "customers.customer_name" in captured_audit_events[-1].denied_columns

    # Analyst attempting to query emp.average_salary -> 403
    with patch(
        "main.query_planner.plan_query",
        return_value=QueryPlan(
            status="ready",
            intent="Average salary",
            measures=["emp.average_salary"],
            dimensions=["emp.department"],
        ),
    ):
        resp_a = client.post(
            "/ask",
            json={"question": "What is average salary?", "role": "analyst", "department": "HR"},
        )
    assert resp_a.status_code == 403
    assert "emp.average_salary" in resp_a.json()["detail"]


# ---------------------------------------------------------------------------
# 4. Dynamic Data Masking & Anti-Inference Protections
# ---------------------------------------------------------------------------
def test_masking_strategies():
    assert mask_value("Kalyani", "partial") == "K*****"
    assert mask_value("SecretValue", "full") == "XXXXXXXX"
    assert mask_value("kalyani@example.com", "email") == "k****@example.com"
    assert mask_value("+91-9876541234", "phone") == "******1234"
    assert mask_value(28, "numeric_band") == "20-29"
    assert mask_value("25000.00", "numeric_redacted") == "***"


def test_server_side_masking_applied_per_role_and_audited(client, captured_audit_events, monkeypatch):
    monkeypatch.setattr(main.metadata_catalog, "get_metadata", _mock_get_metadata_with_cls)

    raw_customer_rows = [
        {"customers.customer_name": "Rahul", "customers.age": "28", "customers.city": "Hyderabad"}
    ]

    # Admin receives unmasked data
    with patch(
        "main.query_planner.plan_query",
        return_value=QueryPlan(
            status="ready",
            measures=[],
            dimensions=["customers.customer_name", "customers.age", "customers.city"],
        ),
    ), patch("main.cube_client.load_query", return_value={"data": raw_customer_rows}):
        res_admin = client.post("/ask", json={"question": "List customers", "role": "admin"})

    assert res_admin.status_code == 200
    body_admin = res_admin.json()
    assert body_admin["masking_status"] == "unmasked"
    assert body_admin["results"][0]["customers.customer_name"] == "Rahul"
    assert body_admin["results"][0]["customers.age"] == "28"
    assert captured_audit_events[-1].response_masking_status == "unmasked"

    # Analyst receives masked customer_name & banded age; raw PII excluded from response & audit log
    with patch(
        "main.query_planner.plan_query",
        return_value=QueryPlan(
            status="ready",
            measures=[],
            dimensions=["customers.customer_name", "customers.age", "customers.city"],
        ),
    ), patch("main.cube_client.load_query", return_value={"data": raw_customer_rows}):
        res_analyst = client.post(
            "/ask",
            json={"question": "List customers", "role": "analyst", "department": "Sales"},
        )

    assert res_analyst.status_code == 200
    body_analyst = res_analyst.json()
    assert body_analyst["masking_status"] == "masked"
    assert body_analyst["results"][0]["customers.customer_name"] == "R*****"
    assert body_analyst["results"][0]["customers.age"] == "20-29"
    assert body_analyst["results"][0]["customers.city"] == "Hyderabad"
    assert "Rahul" not in res_analyst.text
    assert captured_audit_events[-1].response_masking_status == "masked"
    assert "customers.customer_name:partial" in (captured_audit_events[-1].masking_applied or "")
    assert "Rahul" not in str(captured_audit_events[-1].to_dict())

    # Viewer querying stores.monthly_rent receives redacted numeric value
    with patch(
        "main.query_planner.plan_query",
        return_value=QueryPlan(
            status="ready",
            measures=["stores.total_monthly_rent"],
            dimensions=["stores.store_name"],
        ),
    ), patch(
        "main.cube_client.load_query",
        return_value={"data": [{"stores.store_name": "Apple Store", "stores.total_monthly_rent": "25000.00"}]},
    ):
        res_viewer = client.post(
            "/ask",
            json={"question": "Monthly rent per store", "role": "viewer", "department": "Sales"},
        )

    assert res_viewer.status_code == 200
    assert res_viewer.json()["masking_status"] == "masked"
    assert res_viewer.json()["results"][0]["stores.total_monthly_rent"] == "***"
    assert "25000" not in res_viewer.text


def test_anti_inference_blocks_filtering_and_sorting_on_masked_columns(client, captured_audit_events, monkeypatch):
    monkeypatch.setattr(main.metadata_catalog, "get_metadata", _mock_get_metadata_with_cls)

    # Analyst cannot filter on masked emp.employee_name to probe raw value -> 403
    with patch(
        "main.query_planner.plan_query",
        return_value=QueryPlan(
            status="ready",
            measures=["emp.count"],
            dimensions=["emp.department"],
            filters=[QueryFilter(member="emp.employee_name", operator="equals", values=["Vijay"])],
        ),
    ):
        resp_filter = client.post(
            "/ask",
            json={"question": "Count employees named Vijay", "role": "analyst", "department": "HR"},
        )
    assert resp_filter.status_code == 403
    assert "prohibited by data masking policy" in resp_filter.json()["detail"].lower()

    # Manager cannot sort on masked customers.age to infer ordering -> 403
    with patch(
        "main.query_planner.plan_query",
        return_value=QueryPlan(
            status="ready",
            measures=["customers.count"],
            dimensions=["customers.city"],
            order=[["customers.age", "desc"]],
        ),
    ):
        resp_sort = client.post(
            "/ask",
            json={"question": "Sort cities by customer age", "role": "manager", "department": "Sales"},
        )
    assert resp_sort.status_code == 403
    assert "prohibited by data masking policy" in resp_sort.json()["detail"].lower()
