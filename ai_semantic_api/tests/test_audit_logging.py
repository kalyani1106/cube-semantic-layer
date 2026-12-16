import json
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import main
from audit_logger import AuditEvent, AuditLogger, sanitize_audit_text
from auth import create_access_token
from models import QueryPlan


@pytest.fixture
def client():
    return TestClient(main.app)


@pytest.fixture
def captured_audit_events(monkeypatch):
    """Capture all AuditEvent objects emitted by main.audit_logger.log_event."""
    events: list[AuditEvent] = []

    def _capture(event: AuditEvent) -> bool:
        events.append(event)
        return True

    monkeypatch.setattr(main.audit_logger, "log_event", _capture)
    return events


ADMIN_META = {
    "cubes": [
        {
            "name": "orders",
            "title": "Orders",
            "description": "Order transactions",
            "measures": [
                {"name": "orders.total_revenue", "type": "number", "aggType": "sum"},
                {"name": "orders.total_orders", "type": "number", "aggType": "countDistinct"},
            ],
            "dimensions": [
                {"name": "orders.department", "type": "string"},
            ],
        },
        {
            "name": "products",
            "title": "Products",
            "description": "Product catalog",
            "measures": [{"name": "products.count", "type": "number", "aggType": "count"}],
            "dimensions": [{"name": "products.category", "type": "string"}],
        },
        {
            "name": "emp",
            "title": "Employees",
            "description": "Employee records",
            "measures": [
                {"name": "emp.count", "type": "number", "aggType": "count"},
                {"name": "emp.total_salary", "type": "number", "aggType": "sum", "description": "Total employee salary"},
            ],
            "dimensions": [
                {"name": "emp.department", "type": "string"},
            ],
        },
    ]
}

VIEWER_META = {
    "cubes": [
        ADMIN_META["cubes"][0],
        ADMIN_META["cubes"][1],
        {
            "name": "emp",
            "title": "Employees",
            "description": "Employee records",
            "measures": [{"name": "emp.count", "type": "number", "aggType": "count"}],
            "dimensions": [{"name": "emp.department", "type": "string"}],
        },
    ]
}


def _mock_get_metadata(force_refresh=False, security_context=None):
    groups = (security_context or {}).get("groups", [])
    raw = ADMIN_META if "admin" in groups else VIEWER_META
    main.metadata_catalog._parse_metadata(raw)
    return raw


# ---------------------------------------------------------------------------
# 1. Successful admin query logging
# ---------------------------------------------------------------------------
def test_successful_admin_query_logging(client, captured_audit_events, monkeypatch):
    monkeypatch.setattr(main.metadata_catalog, "get_metadata", _mock_get_metadata)
    with patch(
        "main.query_planner.plan_query",
        return_value=QueryPlan(
            status="ready",
            intent="Revenue by category",
            measures=["orders.total_revenue"],
            dimensions=["products.category"],
        ),
    ), patch(
        "main.cube_client.load_query",
        return_value={"data": [{"products.category": "Electronics", "orders.total_revenue": "71100.00"}]},
    ):
        resp = client.post(
            "/ask",
            json={"question": "Show revenue by category", "role": "admin"},
            headers={"X-User-Id": "alice_admin"},
        )

    assert resp.status_code == 200
    assert len(captured_audit_events) == 1
    ev = captured_audit_events[0]
    assert ev.user_id == "alice_admin"
    assert ev.role == "admin"
    assert ev.department is None
    assert ev.event_type == "query_execution"
    assert ev.requested_metrics == ["orders.total_revenue"]
    assert ev.requested_dimensions == ["products.category"]
    assert ev.authorization_status == "allowed"
    assert ev.execution_status == "success"
    assert ev.denial_reason is None
    assert ev.endpoint == "POST /ask"
    assert ev.execution_duration >= 0.0


# ---------------------------------------------------------------------------
# 2. Successful manager query logging with department context
# ---------------------------------------------------------------------------
def test_successful_manager_query_logging_with_department(client, captured_audit_events, monkeypatch):
    monkeypatch.setattr(main.metadata_catalog, "get_metadata", _mock_get_metadata)
    with patch(
        "main.query_planner.plan_query",
        return_value=QueryPlan(
            status="ready",
            intent="Orders count",
            measures=["orders.total_orders"],
            dimensions=[],
        ),
    ), patch(
        "main.cube_client.load_query",
        return_value={"data": [{"orders.total_orders": "2"}]},
    ):
        resp = client.post(
            "/ask",
            json={"question": "How many orders?", "role": "manager", "department": "Sales"},
        )

    assert resp.status_code == 200
    assert len(captured_audit_events) == 1
    ev = captured_audit_events[0]
    assert ev.user_id is None  # Do not invent user_id when not provided
    assert ev.role == "manager"
    assert ev.department == "Sales"
    assert ev.event_type == "query_execution"
    assert ev.requested_metrics == ["orders.total_orders"]
    assert ev.authorization_status == "allowed"
    assert ev.execution_status == "success"


# ---------------------------------------------------------------------------
# 3. Unauthorized viewer query logging (hidden salary member & unsupported RBAC)
# ---------------------------------------------------------------------------
def test_unauthorized_viewer_query_logging_hidden_metric(client, captured_audit_events, monkeypatch):
    monkeypatch.setattr(main.metadata_catalog, "get_metadata", _mock_get_metadata)
    with patch(
        "main.query_planner.plan_query",
        return_value=QueryPlan(
            status="ready",
            intent="Total salary",
            measures=["emp.total_salary"],
            dimensions=[],
        ),
    ):
        resp = client.post(
            "/ask",
            json={"question": "What is the total salary?", "role": "viewer", "department": "Sales"},
        )

    assert resp.status_code == 403
    assert len(captured_audit_events) == 1
    ev = captured_audit_events[0]
    assert ev.role == "viewer"
    assert ev.department == "Sales"
    assert ev.event_type == "authorization"
    assert ev.requested_metrics == ["emp.total_salary"]
    assert ev.denied_columns == ["emp.total_salary"]
    assert ev.authorization_status == "denied"
    assert ev.execution_status == "failure"
    assert ev.denial_reason is not None


def test_unauthorized_viewer_query_logging_unsupported_hidden_concept(client, captured_audit_events, monkeypatch):
    monkeypatch.setattr(main.metadata_catalog, "get_metadata", _mock_get_metadata)
    with patch(
        "main.query_planner.plan_query",
        return_value=QueryPlan(
            status="unsupported",
            intent="Calculate total salary in IT",
            explanation="The semantic catalog does not contain any salary measures in emp.",
        ),
    ):
        resp = client.post(
            "/ask",
            json={"question": "What is the total salary in IT?", "role": "viewer", "department": "Sales"},
        )

    assert resp.status_code == 403
    assert len(captured_audit_events) == 1
    ev = captured_audit_events[0]
    assert ev.event_type == "authorization"
    assert ev.authorization_status == "denied"
    assert ev.execution_status == "failure"
    assert "emp.total_salary" in ev.denied_columns


# ---------------------------------------------------------------------------
# 4. Missing department rejection & invalid role/department logging
# ---------------------------------------------------------------------------
def test_missing_department_rejection_logging(client, captured_audit_events, monkeypatch):
    monkeypatch.setattr(main.metadata_catalog, "get_metadata", _mock_get_metadata)
    resp = client.post("/ask", json={"question": "How many orders?", "role": "viewer"})

    assert resp.status_code == 403
    assert len(captured_audit_events) == 1
    ev = captured_audit_events[0]
    assert ev.role == "viewer"
    assert ev.department is None
    assert ev.event_type == "authorization"
    assert ev.authorization_status == "denied"
    assert ev.execution_status == "failure"
    assert "valid department required" in (ev.denial_reason or "").lower()


def test_invalid_role_and_invalid_department_logging(client, captured_audit_events):
    r1 = client.post("/ask", json={"question": "How many orders?", "role": "superhacker"})
    assert r1.status_code == 403
    r2 = client.post("/ask", json={"question": "How many orders?", "role": "analyst", "department": "Engineering"})
    assert r2.status_code == 403

    assert len(captured_audit_events) == 2
    assert captured_audit_events[0].event_type == "authorization"
    assert captured_audit_events[0].authorization_status == "denied"
    assert "Invalid role" in (captured_audit_events[0].denial_reason or "")
    assert captured_audit_events[1].event_type == "authorization"
    assert captured_audit_events[1].authorization_status == "denied"
    assert "Invalid department" in (captured_audit_events[1].denial_reason or "")


# ---------------------------------------------------------------------------
# 5. Metadata access & refresh logging
# ---------------------------------------------------------------------------
def test_metadata_access_and_refresh_logging(client, captured_audit_events, monkeypatch):
    monkeypatch.setattr(main.metadata_catalog, "get_metadata", _mock_get_metadata)
    r_get = client.get("/metadata", params={"role": "analyst", "department": "HR"})
    assert r_get.status_code == 200

    with patch.object(main.metadata_catalog, "refresh", return_value=VIEWER_META):
        r_ref = client.post("/metadata/refresh", params={"role": "analyst", "department": "HR"})
        assert r_ref.status_code == 200

    assert len(captured_audit_events) == 2
    assert captured_audit_events[0].event_type == "metadata_access"
    assert captured_audit_events[0].endpoint == "GET /metadata"
    assert captured_audit_events[0].role == "analyst"
    assert captured_audit_events[0].department == "HR"
    assert captured_audit_events[0].authorization_status == "allowed"
    assert captured_audit_events[0].execution_status == "success"

    assert captured_audit_events[1].event_type == "metadata_refresh"
    assert captured_audit_events[1].endpoint == "POST /metadata/refresh"
    assert captured_audit_events[1].execution_status == "success"


# ---------------------------------------------------------------------------
# 6. Query execution failure logging
# ---------------------------------------------------------------------------
def test_query_execution_failure_logging(client, captured_audit_events, monkeypatch):
    monkeypatch.setattr(main.metadata_catalog, "get_metadata", _mock_get_metadata)
    with patch(
        "main.query_planner.plan_query",
        return_value=QueryPlan(
            status="ready",
            intent="Orders",
            measures=["orders.total_orders"],
            dimensions=[],
        ),
    ), patch(
        "main.cube_client.load_query",
        side_effect=HTTPException(status_code=502, detail="Cube connection refused"),
    ):
        resp = client.post("/ask", json={"question": "How many orders?", "role": "admin"})

    assert resp.status_code == 502
    assert len(captured_audit_events) == 1
    ev = captured_audit_events[0]
    assert ev.event_type == "query_execution"
    assert ev.authorization_status == "allowed"
    assert ev.execution_status == "failure"
    assert "Cube connection refused" in (ev.denial_reason or "")


# ---------------------------------------------------------------------------
# 7. Audit storage failure handling (never breaks normal queries or leaks secrets)
# ---------------------------------------------------------------------------
def test_audit_storage_failure_does_not_break_ask_or_leak_secrets(client, monkeypatch):
    monkeypatch.setattr(main.metadata_catalog, "get_metadata", _mock_get_metadata)
    broken_logger = AuditLogger(host="127.0.0.1", port=3306, dbname="Mall_Database", user="root", password="SuperSecretPassword123!")

    with patch.object(broken_logger, "_connect", side_effect=RuntimeError("DB down password=SuperSecretPassword123!")):
        result = broken_logger.log_event(
            AuditEvent(
                role="admin",
                event_type="query_execution",
                authorization_status="allowed",
                execution_status="success",
                endpoint="POST /ask",
            )
        )
        assert result is False

    monkeypatch.setattr(main.audit_logger, "_connect", MagicMock(side_effect=RuntimeError("MySQL offline")))
    monkeypatch.setattr(main.audit_logger, "_schema_initialized", False)
    with patch(
        "main.query_planner.plan_query",
        return_value=QueryPlan(status="ready", measures=["orders.total_orders"], dimensions=[]),
    ), patch(
        "main.cube_client.load_query",
        return_value={"data": [{"orders.total_orders": "5"}]},
    ):
        resp = client.post("/ask", json={"question": "How many orders?", "role": "admin"})
        assert resp.status_code == 200
        assert resp.json()["results"][0]["orders.total_orders"] == "5"

    # Admin GET /audit/logs with valid signed JWT returns sanitized 503 when audit DB is down
    admin_jwt = create_access_token(role="admin", user_id="admin_tester")
    audit_resp = client.get("/audit/logs", headers={"Authorization": f"Bearer {admin_jwt}"})
    assert audit_resp.status_code == 503
    assert "SuperSecretPassword" not in audit_resp.text
    assert "Kalyani" not in audit_resp.text


# ---------------------------------------------------------------------------
# 8. Audit record access restrictions (JWT-authenticated admin-only & append-only)
# ---------------------------------------------------------------------------
def test_audit_log_access_restrictions(client, captured_audit_events):
    # Unauthenticated (missing JWT, even with ?role=admin query/header spoofing) -> 401
    r_no_jwt = client.get("/audit/logs")
    assert r_no_jwt.status_code == 401

    r_param_spoof = client.get("/audit/logs", params={"role": "admin"}, headers={"X-User-Role": "admin"})
    assert r_param_spoof.status_code == 401

    # Invalid / expired JWT -> 401
    r_bad_jwt = client.get("/audit/logs", headers={"Authorization": "Bearer invalid.jwt.token"})
    assert r_bad_jwt.status_code == 401

    expired_jwt = create_access_token(role="admin", expires_seconds=-10)
    r_expired = client.get("/audit/logs", headers={"Authorization": f"Bearer {expired_jwt}"})
    assert r_expired.status_code == 401

    # Valid non-admin JWT (even when attempting ?role=admin spoofing) -> 403
    for non_admin in ("viewer", "analyst", "manager"):
        non_admin_jwt = create_access_token(role=non_admin, department="Sales")
        r_denied = client.get(
            "/audit/logs",
            params={"role": "admin"},
            headers={"Authorization": f"Bearer {non_admin_jwt}", "X-User-Role": "admin"},
        )
        assert r_denied.status_code == 403

    # Ensure denied attempts were audited
    assert all(ev.authorization_status == "denied" for ev in captured_audit_events)

    # Admin access with valid signed JWT succeeds
    admin_jwt = create_access_token(role="admin", user_id="sec_admin")
    mock_rows = [
        {
            "event_id": "evt-1",
            "timestamp": "2026-12-16T07:30:00",
            "user_id": "sec_admin",
            "role": "manager",
            "department": "Sales",
            "event_type": "query_execution",
            "requested_metrics": ["orders.total_orders"],
            "requested_dimensions": [],
            "authorization_status": "allowed",
            "execution_status": "success",
            "denial_reason": None,
            "masking_applied": None,
            "response_masking_status": "unmasked",
            "denied_columns": [],
            "execution_duration": 0.123,
            "endpoint": "POST /ask",
        }
    ]
    with patch.object(main.audit_logger, "query_logs", return_value=mock_rows) as mock_query:
        r_ok = client.get(
            "/audit/logs",
            params={"filter_role": "manager", "only_denied_or_failed": False},
            headers={"Authorization": f"Bearer {admin_jwt}"},
        )
        assert r_ok.status_code == 200
        assert r_ok.json()["total_returned"] == 1
        assert mock_query.called

    # Ensure no PUT/PATCH/DELETE modification endpoints exist on /audit/logs
    assert client.delete("/audit/logs").status_code == 405
    assert client.put("/audit/logs").status_code == 405
    assert client.patch("/audit/logs").status_code == 405
    assert not hasattr(AuditLogger, "delete_logs")
    assert not hasattr(AuditLogger, "update_log")


# ---------------------------------------------------------------------------
# 9. Sensitive information exclusion & SQL injection protection
# ---------------------------------------------------------------------------
def test_sensitive_information_exclusion():
    dirty = (
        "Failed auth: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.abc.def "
        "api_key=AIzaSyDummySecretKey1234567890 AQ.Ab8RN6DummySecretKey1234567890 "
        "password=MySecretPass99 sk-proj-abcdef1234567890abcdef"
    )
    cleaned = sanitize_audit_text(dirty)
    assert "eyJ" not in cleaned
    assert "AIzaSy" not in cleaned
    assert "AQ.Ab8RN6" not in cleaned
    assert "MySecretPass99" not in cleaned
    assert "sk-proj-" not in cleaned
    assert "[REDACTED]" in cleaned

    # Verify AuditEvent contains no prompt or query result fields
    ev = AuditEvent(
        role="admin",
        event_type="query_execution",
        authorization_status="allowed",
        execution_status="success",
        endpoint="POST /ask",
    ).to_dict()
    assert "question" not in ev
    assert "prompt" not in ev
    assert "results" not in ev
    assert "jwt" not in ev


def test_audit_logger_uses_parameterized_queries_for_sql_injection_safety():
    logger_inst = AuditLogger()
    logger_inst._schema_initialized = True
    mock_cursor = MagicMock()
    mock_cursor.fetchall.return_value = []
    mock_conn = MagicMock()
    mock_conn.cursor.return_value.__enter__.return_value = mock_cursor

    with patch.object(logger_inst, "_connect", return_value=mock_conn):
        malicious_role = "admin' OR '1'='1; DROP TABLE audit_logs;--"
        logger_inst.query_logs(filter_role=malicious_role, start_date="2026-01-01' --")
        sql_sent, params_sent = mock_cursor.execute.call_args[0]
        assert "DROP TABLE" not in sql_sent
        assert malicious_role in params_sent
        assert "%s" in sql_sent
