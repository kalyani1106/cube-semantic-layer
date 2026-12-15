import pytest
from starlette.testclient import TestClient

from main import app


@pytest.fixture
def client():
    return TestClient(app)


def test_provider_endpoint(client):
    response = client.get("/provider")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert "ai_provider" in data


def test_schema_discover_api(client):
    response = client.get("/schema/discover?schema_name=public")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "success"
    assert "tables" in data
    assert "orders" in data["tables"]
    assert "customers" in data["tables"]


def test_generate_candidate_api(client):
    response = client.post("/schema/generate-candidate/products?schema_name=public")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "success"
    assert "candidate" in data
    assert data["validation"]["is_valid"] is True
    assert "generated_yaml" in data


def test_generate_candidate_nonexistent_table_returns_404(client):
    response = client.post("/schema/generate-candidate/non_existent_table_xyz")
    assert response.status_code == 404
