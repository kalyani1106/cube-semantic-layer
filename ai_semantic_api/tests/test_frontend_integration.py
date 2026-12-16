import os
import pytest
import pandas as pd
from unittest.mock import MagicMock, patch

from frontend.app import render_audit_viewer, render_visualization, suggest_followups


def test_suggest_followups_for_revenue():
    cube_query = {
        "measures": ["orders.total_revenue"],
        "dimensions": ["products.category"],
    }
    catalog = {
        "cubes": ["orders", "products"],
        "measures": ["orders.total_revenue"],
        "dimensions": ["products.category", "customers.city"],
    }
    suggestions = suggest_followups(cube_query, catalog)
    assert len(suggestions) > 0
    # Should suggest city or time trend since category is already in dimensions
    assert any("city" in s.lower() or "monthly" in s.lower() for s in suggestions)


def test_suggest_followups_for_salary():
    cube_query = {
        "measures": ["emp.total_salary"],
        "dimensions": ["emp.department"],
    }
    catalog = {
        "cubes": ["emp"],
        "measures": ["emp.total_salary", "emp.average_salary"],
        "dimensions": ["emp.department"],
    }
    suggestions = suggest_followups(cube_query, catalog)
    assert len(suggestions) > 0
    assert any("salary" in s.lower() for s in suggestions)


def test_chart_selection_time_series():
    cube_query = {
        "measures": ["orders.total_revenue"],
        "dimensions": ["orders.order_date"],
        "timeDimensions": [{"dimension": "orders.order_date", "granularity": "month"}],
    }
    results = [
        {"orders.order_date.month": "2026-01-01", "orders.total_revenue": "1000"},
        {"orders.order_date.month": "2026-02-01", "orders.total_revenue": "1500"},
    ]
    with patch("streamlit.line_chart") as mock_line:
        render_visualization(cube_query, results)
        assert mock_line.called


def test_chart_selection_categorical_bar():
    cube_query = {
        "measures": ["orders.total_revenue"],
        "dimensions": ["products.category"],
    }
    results = [
        {"products.category": "Electronics", "orders.total_revenue": "71100"},
        {"products.category": "Furniture", "orders.total_revenue": "11500"},
    ]
    with patch("streamlit.bar_chart") as mock_bar:
        render_visualization(cube_query, results)
        assert mock_bar.called


def test_chart_selection_single_kpi_metric():
    cube_query = {
        "measures": ["orders.total_orders"],
        "dimensions": [],
    }
    results = [
        {"orders.total_orders": "5"}
    ]
    with patch("streamlit.metric") as mock_metric:
        render_visualization(cube_query, results)
        assert mock_metric.called


def test_chart_selection_numeric_id_dimension():
    cube_query = {
        "measures": ["store_inventory.total_stock"],
        "dimensions": ["store_inventory.product_id"],
    }
    results = [
        {"store_inventory.product_id": "2", "store_inventory.total_stock": "175"},
        {"store_inventory.product_id": "5", "store_inventory.total_stock": "120"},
    ]
    with patch("streamlit.bar_chart") as mock_bar:
        render_visualization(cube_query, results)
        assert mock_bar.called
        chart_df = mock_bar.call_args[0][0]
        assert list(chart_df.columns) == ["store_inventory.total_stock"]


def test_audit_viewer_blocks_non_admin():
    with patch("streamlit.subheader"), patch("streamlit.error") as mock_err:
        render_audit_viewer("http://127.0.0.1:8000", selected_role="viewer")
        assert mock_err.called
        assert "administrator" in mock_err.call_args[0][0].lower()

