import time
from unittest.mock import MagicMock
import pytest

from cube_client import CubeClient
from metadata import MetadataCatalog


MOCK_CUBE_META = {
    "cubes": [
        {
            "name": "orders",
            "title": "Orders",
            "description": "Order records for sales tracking.",
            "measures": [
                {
                    "name": "orders.total_revenue",
                    "title": "Total Revenue",
                    "description": "Total sales revenue from orders.",
                    "type": "number",
                    "aggType": "sum",
                },
                {
                    "name": "orders.total_orders",
                    "title": "Total Orders",
                    "description": "Distinct count of orders.",
                    "type": "number",
                    "aggType": "countDistinct",
                },
            ],
            "dimensions": [
                {
                    "name": "orders.order_id",
                    "title": "Order ID",
                    "type": "number",
                    "primaryKey": True,
                },
                {
                    "name": "orders.order_date",
                    "title": "Order Date",
                    "description": "Date order was placed.",
                    "type": "time",
                },
            ],
        },
        {
            "name": "products",
            "title": "Products",
            "description": "Product catalog.",
            "measures": [
                {
                    "name": "products.count",
                    "title": "Product Count",
                    "description": "Number of products.",
                    "type": "number",
                    "aggType": "count",
                }
            ],
            "dimensions": [
                {
                    "name": "products.category",
                    "title": "Category",
                    "description": "Product category.",
                    "type": "string",
                }
            ],
        },
    ]
}


def test_metadata_discovery_and_indexing():
    mock_client = MagicMock(spec=CubeClient)
    mock_client.get_metadata.return_value = MOCK_CUBE_META

    catalog = MetadataCatalog(mock_client)
    summary = catalog.metadata_summary()

    assert summary["cubes"] == ["orders", "products"]
    assert "orders.total_revenue" in summary["measures"]
    assert "orders.total_orders" in summary["measures"]
    assert "products.category" in summary["dimensions"]
    assert "orders.order_date" in summary["dimensions"]
    assert summary["measure_count"] == 3
    assert summary["dimension_count"] == 3

    # Check time dimensions
    assert "orders.order_date" in catalog.time_dimensions
    assert catalog.time_dimensions["orders.order_date"]["type"] == "time"


def test_metadata_caching_and_ttl():
    mock_client = MagicMock(spec=CubeClient)
    mock_client.get_metadata.return_value = MOCK_CUBE_META

    catalog = MetadataCatalog(mock_client, ttl_seconds=10)

    # First fetch calls client
    catalog.get_metadata()
    assert mock_client.get_metadata.call_count == 1

    # Second fetch within TTL does NOT call client again
    catalog.get_metadata()
    assert mock_client.get_metadata.call_count == 1

    # Explicit refresh forces reload
    catalog.refresh()
    assert mock_client.get_metadata.call_count == 2


def test_dynamic_metadata_member_addition():
    """Ensure that when a new Cube model/member is added, it is discovered with zero Python code changes."""
    mock_client = MagicMock(spec=CubeClient)
    mock_client.get_metadata.return_value = MOCK_CUBE_META

    catalog = MetadataCatalog(mock_client, ttl_seconds=0)
    summary_before = catalog.metadata_summary()
    assert "shipping" not in summary_before["cubes"]

    # Now Cube exposes a new "shipping" cube dynamically
    updated_meta = {
        "cubes": MOCK_CUBE_META["cubes"] + [
            {
                "name": "shipping",
                "title": "Shipping",
                "description": "Logistics and shipping tracking.",
                "measures": [
                    {
                        "name": "shipping.total_cost",
                        "title": "Total Shipping Cost",
                        "description": "Sum of freight and shipping expenses.",
                        "type": "number",
                        "aggType": "sum",
                    }
                ],
                "dimensions": [
                    {
                        "name": "shipping.status",
                        "title": "Delivery Status",
                        "type": "string",
                    }
                ],
            }
        ]
    }
    mock_client.get_metadata.return_value = updated_meta

    catalog.refresh()
    summary_after = catalog.metadata_summary()

    assert "shipping" in summary_after["cubes"]
    assert "shipping.total_cost" in summary_after["measures"]
    assert "shipping.status" in summary_after["dimensions"]


def test_format_catalog_for_prompt():
    mock_client = MagicMock(spec=CubeClient)
    mock_client.get_metadata.return_value = MOCK_CUBE_META

    catalog = MetadataCatalog(mock_client)
    prompt_text = catalog.format_catalog_for_prompt("show total revenue")

    assert "# CUBE CORE SEMANTIC CATALOG" in prompt_text
    assert "Cube: `orders`" in prompt_text
    assert "orders.total_revenue" in prompt_text
    assert "products.category" in prompt_text
    assert "Time Dimensions" in prompt_text
