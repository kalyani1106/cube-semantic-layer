import pytest
from unittest.mock import MagicMock

from cube_client import CubeClient
from metadata import MetadataCatalog
from validator import QueryValidator
from models import QueryPlan


@pytest.fixture
def cube_client():
    return CubeClient(cube_url="http://localhost:4000", api_secret="local-development-secret-change-me")


@pytest.fixture
def catalog(cube_client):
    cat = MetadataCatalog(cube_client=cube_client, ttl_seconds=1)
    cat.refresh()
    return cat


def test_secondary_cube_metadata_registered(catalog):
    """Verifies that support_tickets and marketing_campaigns from MySQL are discoverable."""
    assert "support_tickets" in catalog.cubes
    assert "marketing_campaigns" in catalog.cubes

    # Verify measures
    measures = catalog.measures
    assert "support_tickets.count" in measures
    assert "support_tickets.average_satisfaction" in measures
    assert "support_tickets.average_resolution_time" in measures
    assert "marketing_campaigns.total_spend" in measures
    assert "marketing_campaigns.total_conversions" in measures

    # Verify dimensions
    dims = catalog.dimensions
    assert "support_tickets.channel" in dims
    assert "support_tickets.priority" in dims
    assert "support_tickets.device_category" in dims
    assert "marketing_campaigns.channel" in dims


def test_secondary_cube_query_execution(cube_client):
    """Executes a live query against support_tickets in MySQL."""
    query = {
        "measures": ["support_tickets.count", "support_tickets.average_satisfaction"],
        "dimensions": ["support_tickets.channel"],
        "order": [["support_tickets.count", "desc"]],
    }
    res = cube_client.load_query(query)
    data = res.get("data", [])
    assert len(data) > 0
    assert any("support_tickets.channel" in row for row in data)
    assert any("support_tickets.average_satisfaction" in row for row in data)


def test_secondary_cube_json_telemetry_query(cube_client):
    """Verifies querying semi-structured JSON document telemetry in MySQL."""
    query = {
        "measures": ["support_tickets.count"],
        "dimensions": ["support_tickets.device_category"],
        "order": [["support_tickets.count", "desc"]],
    }
    res = cube_client.load_query(query)
    data = res.get("data", [])
    assert len(data) > 0
    categories = [row.get("support_tickets.device_category") for row in data]
    assert "web" in categories or "iOS" in categories


def test_primary_postgres_queries_unaffected(cube_client):
    """Verifies that PostgreSQL queries continue executing without regression."""
    query = {
        "measures": ["orders.total_revenue"],
        "dimensions": ["products.category"],
    }
    res = cube_client.load_query(query)
    data = res.get("data", [])
    assert len(data) >= 2
    cats = [row.get("products.category") for row in data]
    assert "Electronics" in cats
    assert "Furniture" in cats
