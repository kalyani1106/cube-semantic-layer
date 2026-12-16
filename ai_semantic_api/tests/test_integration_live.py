import os
import pytest
import requests
from fastapi.testclient import TestClient

import main

CUBE_URL = os.getenv("CUBE_URL", "http://localhost:4000")


def is_live_environment_ready() -> bool:
    """Check if Cube Core service is reachable with configured JWT auth."""
    try:
        meta = main.cube_client.get_metadata(timeout=3, security_context={"groups": ["admin"]})
        return isinstance(meta, dict) and len(meta.get("cubes", [])) > 0
    except Exception:
        return False


pytestmark = pytest.mark.skipif(
    not is_live_environment_ready(),
    reason="Live Cube Core service must be running for live integration tests",
)


@pytest.fixture(scope="module")
def live_client():
    return TestClient(main.app)


def test_live_count_of_orders(live_client):
    """End-to-end test: 'how many total orders were placed?' against live Cube & Gemini Free API."""
    response = live_client.post("/ask", json={"question": "how many total orders were placed?"})
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "success"
    assert (
        "orders.total_orders" in data["generated_cube_query"]["measures"]
        or "orders.count" in data["generated_cube_query"]["measures"]
    )
    assert len(data["results"]) > 0
    assert data["row_count"] >= 1


def test_live_category_highest_revenue(live_client):
    """End-to-end test: 'which product category generated the most revenue?' against live Cube & Gemini Free API."""
    response = live_client.post("/ask", json={"question": "which product category generated the most revenue?"})
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "success"
    assert "orders.total_revenue" in data["generated_cube_query"]["measures"]
    assert "products.category" in data["generated_cube_query"]["dimensions"]
    assert len(data["results"]) > 0


def test_live_it_department_salary(live_client):
    """End-to-end test: Filtered query for total employee salary in IT department against live Cube & Gemini."""
    response = live_client.post("/ask", json={"question": "What is the total employee salary in the IT department?"})
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "success"
    assert "emp.total_salary" in data["generated_cube_query"]["measures"]
    filters = data["generated_cube_query"].get("filters", [])
    assert any(f.get("member") == "emp.department" for f in filters)
    assert len(data["results"]) > 0
    assert float(data["results"][0]["emp.total_salary"]) == 70000.00


def test_live_unsupported_question(live_client):
    """End-to-end test: Unsupported analytical calculation returns 422 explaining missing data."""
    response = live_client.post("/ask", json={"question": "what was the bitcoin stock price yesterday?"})
    assert response.status_code == 422
    assert "unsupported" in response.json()["detail"].lower()


def test_live_stores_count_and_square_feet(live_client):
    """End-to-end test: 'How many stores are in the mall and what is the total square feet?' against stores cube."""
    response = live_client.post("/ask", json={"question": "How many stores are in the mall and what is the total square feet?"})
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "success"
    measures = data["generated_cube_query"]["measures"]
    assert any("stores.total_stores" in m or "stores.count" in m for m in measures)
    assert len(data["results"]) > 0


def test_live_store_inventory_total_stock(live_client):
    """End-to-end test: 'What is the total stock quantity for each product?' against store_inventory cube."""
    response = live_client.post("/ask", json={"question": "What is the total stock quantity for each product?"})
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "success"
    assert "store_inventory.total_stock" in data["generated_cube_query"]["measures"]
    assert len(data["results"]) > 0


def test_live_customer_reviews_average_rating(live_client):
    """End-to-end test: 'What is the average customer rating for each product?' against customer_reviews cube."""
    response = live_client.post("/ask", json={"question": "What is the average customer rating for each product?"})
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "success"
    assert "customer_reviews.average_rating" in data["generated_cube_query"]["measures"]
    assert len(data["results"]) > 0


def test_live_direct_cube_cls_blocks_viewer_restricted_columns():
    """Direct Cube API query by viewer on restricted customer_name must be rejected with HTTP 403."""
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc:
        main.cube_client.load_query(
            {"dimensions": ["customers.customer_name"], "measures": ["customers.count"], "limit": 5},
            security_context={"groups": ["viewer"], "department": "Sales"},
        )
    assert exc.value.status_code == 403


def test_live_analyst_dynamic_masking_end_to_end(live_client):
    """End-to-end test: Analyst querying employee count by employee name receives server-side masked names."""
    response = live_client.post(
        "/ask",
        json={
            "question": "Show employee headcount by employee name",
            "role": "analyst",
            "department": "HR",
        },
    )
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "success"
    assert data["masking_status"] == "masked"
    assert any("emp.employee_name:partial" in p for p in data.get("masking_policies", []))
    assert len(data["results"]) > 0
    for row in data["results"]:
        val = row.get("emp.employee_name")
        if val is not None:
            assert str(val).endswith("*****")


def test_live_audit_logs_auth_hardening(live_client):
    """End-to-end test: /audit/logs rejects unauthenticated/spoofed requests (401) and non-admin JWT (403)."""
    from auth import create_access_token

    assert live_client.get("/audit/logs?role=admin").status_code == 401

    analyst_token = create_access_token(user_id="live-analyst", role="analyst", department="HR")
    assert (
        live_client.get(
            "/audit/logs?role=admin",
            headers={"Authorization": f"Bearer {analyst_token}", "X-User-Role": "admin"},
        ).status_code
        == 403
    )

    secret = os.getenv("ADMIN_ACCESS_SECRET") or os.getenv("CUBEJS_API_SECRET", "")
    token_resp = live_client.post("/auth/token", json={"role": "admin", "admin_secret": secret})
    assert token_resp.status_code == 200
    admin_token = token_resp.json()["access_token"]

    audit_resp = live_client.get(
        "/audit/logs?limit=5",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert audit_resp.status_code == 200
    assert "logs" in audit_resp.json()

