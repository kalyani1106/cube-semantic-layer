from unittest.mock import MagicMock
import pytest
from fastapi import HTTPException

from metadata import MetadataCatalog
from models import QueryFilter, QueryPlan, QueryTimeDimension
from validator import QueryValidator, MAX_QUERY_LIMIT


SAMPLE_META = {
    "cubes": [
        {
            "name": "orders",
            "measures": [
                {"name": "orders.total_revenue", "type": "number", "aggType": "sum"},
                {"name": "orders.total_quantity", "type": "number", "aggType": "sum"},
                {"name": "orders.total_orders", "type": "number", "aggType": "countDistinct"},
            ],
            "dimensions": [
                {"name": "orders.order_id", "type": "number", "primaryKey": True},
                {"name": "orders.order_date", "type": "time"},
            ],
        },
        {
            "name": "products",
            "measures": [
                {"name": "products.count", "type": "number", "aggType": "count"},
            ],
            "dimensions": [
                {"name": "products.category", "type": "string"},
                {"name": "products.product_name", "type": "string"},
            ],
        },
    ]
}


@pytest.fixture
def validator():
    mock_client = MagicMock()
    mock_client.get_metadata.return_value = SAMPLE_META
    catalog = MetadataCatalog(mock_client)
    return QueryValidator(catalog)


def test_validate_valid_plan(validator):
    plan = QueryPlan(
        status="ready",
        intent="Category revenue ranking",
        measures=["orders.total_revenue"],
        dimensions=["products.category"],
        order=[["orders.total_revenue", "desc"]],
        limit=5,
    )
    cube_query = validator.validate_plan(plan)

    assert cube_query["measures"] == ["orders.total_revenue"]
    assert cube_query["dimensions"] == ["products.category"]
    assert cube_query["order"] == [["orders.total_revenue", "desc"]]
    assert cube_query["limit"] == 5


def test_validate_time_dimensions_and_filters(validator):
    plan = QueryPlan(
        status="ready",
        intent="Monthly revenue for Electronics",
        measures=["orders.total_revenue"],
        timeDimensions=[
            QueryTimeDimension(
                dimension="orders.order_date",
                granularity="month",
                dateRange=["2026-01-01", "2026-12-31"],
            )
        ],
        filters=[
            QueryFilter(
                member="products.category",
                operator="equals",
                values=["Electronics"],
            )
        ],
    )
    cube_query = validator.validate_plan(plan)

    assert len(cube_query["timeDimensions"]) == 1
    assert cube_query["timeDimensions"][0]["dimension"] == "orders.order_date"
    assert cube_query["timeDimensions"][0]["granularity"] == "month"
    assert len(cube_query["filters"]) == 1
    assert cube_query["filters"][0]["member"] == "products.category"
    assert cube_query["filters"][0]["operator"] == "equals"
    assert cube_query["filters"][0]["values"] == ["Electronics"]


def test_reject_unknown_measure(validator):
    plan = QueryPlan(
        status="ready",
        measures=["orders.non_existent_metric"],
        dimensions=["products.category"],
    )
    with pytest.raises(HTTPException) as exc_info:
        validator.validate_plan(plan)
    assert exc_info.value.status_code == 422
    assert "unknown measure" in exc_info.value.detail.lower()


def test_reject_unknown_dimension(validator):
    plan = QueryPlan(
        status="ready",
        measures=["orders.total_revenue"],
        dimensions=["products.unknown_dimension"],
    )
    with pytest.raises(HTTPException) as exc_info:
        validator.validate_plan(plan)
    assert exc_info.value.status_code == 422
    assert "unknown dimension" in exc_info.value.detail.lower()


def test_reject_non_time_dimension_in_time_dimensions(validator):
    plan = QueryPlan(
        status="ready",
        measures=["orders.total_revenue"],
        timeDimensions=[
            QueryTimeDimension(dimension="products.category", granularity="month")
        ],
    )
    with pytest.raises(HTTPException) as exc_info:
        validator.validate_plan(plan)
    assert exc_info.value.status_code == 422
    assert "not a time dimension" in exc_info.value.detail.lower()


def test_reject_invalid_granularity(validator):
    plan = QueryPlan(
        status="ready",
        measures=["orders.total_revenue"],
        timeDimensions=[
            QueryTimeDimension(dimension="orders.order_date", granularity="decades")
        ],
    )
    with pytest.raises(HTTPException) as exc_info:
        validator.validate_plan(plan)
    assert exc_info.value.status_code == 422
    assert "invalid time granularity" in exc_info.value.detail.lower()


def test_reject_invalid_filter_operator(validator):
    plan = QueryPlan(
        status="ready",
        measures=["orders.total_revenue"],
        filters=[
            QueryFilter(
                member="products.category",
                operator="DROP_TABLE",
                values=["Electronics"],
            )
        ],
    )
    with pytest.raises(HTTPException) as exc_info:
        validator.validate_plan(plan)
    assert exc_info.value.status_code == 422
    assert "unsupported filter operator" in exc_info.value.detail.lower()


def test_reject_empty_query(validator):
    plan = QueryPlan(
        status="ready",
        measures=[],
        dimensions=[],
        timeDimensions=[],
    )
    with pytest.raises(HTTPException) as exc_info:
        validator.validate_plan(plan)
    assert exc_info.value.status_code == 422
    assert "did not select any valid measures" in exc_info.value.detail.lower()


def test_handle_unsupported_status(validator):
    plan = QueryPlan(
        status="unsupported",
        explanation="Customer churn rate cannot be calculated as no churn measure exists in Cube.",
    )
    with pytest.raises(HTTPException) as exc_info:
        validator.validate_plan(plan)
    assert exc_info.value.status_code == 422
    assert "unsupported calculation" in exc_info.value.detail.lower()
    assert "new semantic measure" in exc_info.value.detail.lower()


def test_handle_ambiguous_status(validator):
    plan = QueryPlan(
        status="ambiguous",
        explanation="The user simply said 'show best'",
        clarification_question="Which business metric (revenue, volume, salary) and dimension would you like to rank by?",
    )
    with pytest.raises(HTTPException) as exc_info:
        validator.validate_plan(plan)
    assert exc_info.value.status_code == 422
    assert "ambiguous request" in exc_info.value.detail.lower()
    assert "Clarification:" in exc_info.value.detail


def test_limit_clamping(validator):
    # Overly large limit clamped
    plan_large = QueryPlan(
        status="ready",
        measures=["orders.total_revenue"],
        limit=999999,
    )
    res_large = validator.validate_plan(plan_large)
    assert res_large["limit"] == MAX_QUERY_LIMIT

    # Negative limit defaults to standard limit
    plan_neg = QueryPlan(
        status="ready",
        measures=["orders.total_revenue"],
        limit=-5,
    )
    res_neg = validator.validate_plan(plan_neg)
    assert res_neg["limit"] == 100
