import json
from unittest.mock import MagicMock, patch
import pytest
from fastapi import HTTPException

from metadata import MetadataCatalog
from planner import LLMQueryPlanner


SAMPLE_META = {
    "cubes": [
        {
            "name": "orders",
            "description": "Sales orders.",
            "measures": [
                {"name": "orders.total_revenue", "type": "number", "aggType": "sum", "description": "Total sales revenue."}
            ],
            "dimensions": [
                {"name": "orders.order_date", "type": "time", "description": "Order placement date."}
            ],
        }
    ]
}


@pytest.fixture
def planner():
    mock_client = MagicMock()
    mock_client.get_metadata.return_value = SAMPLE_META
    catalog = MetadataCatalog(mock_client)
    return LLMQueryPlanner(
        ollama_url="http://mock-ollama:11434",
        model_name="llama3.2:3b",
        metadata_catalog=catalog,
    )


def test_extract_json_clean(planner):
    raw = '{"status": "ready", "measures": ["orders.total_revenue"], "dimensions": []}'
    parsed = planner._extract_json(raw)
    assert parsed["status"] == "ready"
    assert parsed["measures"] == ["orders.total_revenue"]


def test_extract_json_markdown_fences(planner):
    raw = '```json\n{"status": "ready", "measures": ["orders.total_revenue"], "dimensions": []}\n```'
    parsed = planner._extract_json(raw)
    assert parsed["status"] == "ready"
    assert parsed["measures"] == ["orders.total_revenue"]


def test_extract_json_with_surrounding_text(planner):
    raw = 'Here is the query plan:\n{"status": "ready", "measures": ["orders.total_revenue"], "dimensions": []}\nHope that helps!'
    parsed = planner._extract_json(raw)
    assert parsed["status"] == "ready"
    assert parsed["measures"] == ["orders.total_revenue"]


def test_extract_json_malformed_raises_error(planner):
    raw = 'Not a json string at all'
    with pytest.raises(ValueError) as exc:
        planner._extract_json(raw)
    assert "invalid json" in str(exc.value).lower()


@patch("requests.post")
def test_plan_query_success(mock_post, planner):
    mock_response = MagicMock()
    mock_response.ok = True
    mock_response.json.return_value = {
        "message": {
            "content": json.dumps({
                "status": "ready",
                "intent": "Total revenue analysis",
                "explanation": "Selected orders.total_revenue based on user question",
                "measures": ["orders.total_revenue"],
                "dimensions": [],
            })
        }
    }
    mock_post.return_value = mock_response

    plan = planner.plan_query("What is our total revenue?")
    assert plan.status == "ready"
    assert plan.measures == ["orders.total_revenue"]
    assert "orders.total_revenue" in plan.explanation


@patch("requests.post")
def test_plan_query_ollama_failure_raises_502(mock_post, planner):
    mock_response = MagicMock()
    mock_response.ok = False
    mock_response.status_code = 500
    mock_response.text = "Internal Ollama Error"
    mock_post.return_value = mock_response

    with pytest.raises(HTTPException) as exc:
        planner.plan_query("What is our total revenue?")
    assert exc.value.status_code == 502
    assert "Ollama returned HTTP 500" in exc.value.detail
