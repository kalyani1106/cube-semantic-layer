import logging
from typing import Any

from fastapi import HTTPException
from metadata import MetadataCatalog
from models import QueryFilter, QueryPlan, QueryTimeDimension
from security_policy import find_denied_members_for_plan, validate_plan_anti_inference, validate_query_cls

logger = logging.getLogger(__name__)

VALID_OPERATORS = {
    "equals",
    "notEquals",
    "contains",
    "notContains",
    "startsWith",
    "endsWith",
    "gt",
    "gte",
    "lt",
    "lte",
    "set",
    "notSet",
    "inDateRange",
    "notInDateRange",
}

OPERATOR_ALIASES = {
    "between": "inDateRange",
    "in": "equals",
    "==": "equals",
    "=": "equals",
    "!=": "notEquals",
    ">": "gt",
    ">=": "gte",
    "<": "lt",
    "<=": "lte",
}

VALID_GRANULARITIES = {
    "second": "second",
    "minute": "minute",
    "hour": "hour",
    "hourly": "hour",
    "day": "day",
    "daily": "day",
    "week": "week",
    "weekly": "week",
    "month": "month",
    "monthly": "month",
    "quarter": "quarter",
    "quarterly": "quarter",
    "year": "year",
    "yearly": "year",
}

MAX_QUERY_LIMIT = 500
DEFAULT_QUERY_LIMIT = 100


class QueryValidator:
    """Validates AI-generated query plans against live Cube metadata and security rules."""

    def __init__(self, metadata_catalog: MetadataCatalog):
        self.catalog = metadata_catalog

    def validate_plan(
        self,
        plan: QueryPlan,
        security_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Validate a QueryPlan against Cube metadata and produce a secure, sanitized Cube query."""
        # Ensure metadata is populated for this security context
        self.catalog.get_metadata(security_context=security_context)

        active_role = "admin"
        if security_context is not None:
            groups = security_context.get("groups", [])
            active_role = groups[0] if groups else "none"

        # Enforce Column-Level Security and anti-inference before unsupported/unknown-member
        # or order-rewriting checks so unauthorized attempts return HTTP 403 Forbidden.
        cls_denied = find_denied_members_for_plan(plan, active_role)
        if cls_denied:
            raise HTTPException(
                status_code=403,
                detail=f"Access denied: role '{active_role}' is not authorized to access column(s): {', '.join(cls_denied)}.",
            )
        validate_plan_anti_inference(plan, active_role)

        # Handle unsupported calculations
        if plan.status == "unsupported":
            msg = plan.explanation or "This calculation is not supported by existing Cube semantic models."
            raise HTTPException(
                status_code=422,
                detail=f"Unsupported calculation: {msg} A new semantic measure or model definition would be required.",
            )

        # Handle ambiguous requests
        if plan.status == "ambiguous":
            msg = plan.explanation or "The request cannot be unambiguously mapped to the data model."
            clarification = f" Clarification: {plan.clarification_question}" if plan.clarification_question else ""
            raise HTTPException(
                status_code=422,
                detail=f"Ambiguous request: {msg}{clarification}",
            )

        # Validate and route measures vs dimensions with bidirectional self-healing
        raw_measures = [m.strip() for m in plan.measures if isinstance(m, str) and m.strip()]
        raw_dimensions = [d.strip() for d in plan.dimensions if isinstance(d, str) and d.strip()]

        selected_measures: list[str] = []
        selected_dimensions: list[str] = []

        # Route measures (self-healing: move misclassified dimensions to dimensions)
        for m in raw_measures:
            if m in self.catalog.cubes:
                continue
            if m in self.catalog.dimensions:
                if m not in selected_dimensions and m not in raw_dimensions:
                    selected_dimensions.append(m)
                continue
            if m not in self.catalog.measures:
                raise HTTPException(
                    status_code=422,
                    detail=f"The AI query planner selected an unknown measure '{m}'. If this calculation is not supported by existing Cube models, it should be defined as a new semantic measure in the Cube data model.",
                )
            if m not in selected_measures:
                selected_measures.append(m)

        # Route dimensions (self-healing: move misclassified measures to measures)
        for d in raw_dimensions:
            if d in self.catalog.cubes:
                continue
            if d in self.catalog.measures:
                if d not in selected_measures:
                    selected_measures.append(d)
                continue
            if d not in self.catalog.dimensions:
                raise HTTPException(
                    status_code=422,
                    detail=f"The AI query planner selected an unknown dimension '{d}'. If this attribute is not supported by existing Cube models, it should be defined as a new dimension in the Cube data model.",
                )
            if d not in selected_dimensions:
                selected_dimensions.append(d)

        # If ordering specifies a valid measure omitted from measures, include it
        raw_order_list = plan.order if isinstance(plan.order, list) else []
        for item in raw_order_list:
            order_member = None
            if isinstance(item, (list, tuple)) and len(item) == 2:
                order_member = item[0]
            elif isinstance(item, dict):
                order_member = item.get("member") or item.get("measure")
            if order_member and order_member in self.catalog.measures and order_member not in selected_measures:
                selected_measures.append(order_member)

        # Semantic disambiguation: products.total_price is catalog list price sum, not sales revenue or order metrics
        order_metrics = {"orders.total_revenue", "orders.total_quantity", "orders.total_orders", "orders.average_order_value"}
        if any(om in selected_measures for om in order_metrics) and "products.total_price" in selected_measures:
            selected_measures.remove("products.total_price")

        # Validate time dimensions
        selected_time_dims: list[dict[str, Any]] = []
        for td in plan.timeDimensions:
            if not td.dimension:
                continue
            td_dim = td.dimension.strip()
            if td_dim in self.catalog.cubes:
                continue
            if td_dim not in self.catalog.dimensions:
                raise HTTPException(
                    status_code=422,
                    detail=f"Unknown time dimension '{td_dim}'.",
                )
            dim_type = self.catalog.dimensions[td_dim].get("type")
            if dim_type != "time":
                raise HTTPException(
                    status_code=422,
                    detail=f"Dimension '{td_dim}' is not a time dimension (type: {dim_type}).",
                )

            td_obj: dict[str, Any] = {"dimension": td_dim}
            if td.granularity:
                gran = td.granularity.strip().lower()
                if gran not in VALID_GRANULARITIES:
                    raise HTTPException(
                        status_code=422,
                        detail=f"Invalid time granularity '{gran}'. Must be one of {sorted(set(VALID_GRANULARITIES.values()))}.",
                    )
                td_obj["granularity"] = VALID_GRANULARITIES[gran]

            if td.dateRange:
                # Strip placeholder dates from LLM prompt templates
                dr_str = str(td.dateRange)
                if "YYYY" not in dr_str and "Invalid" not in dr_str and "<" not in dr_str:
                    td_obj["dateRange"] = td.dateRange

            selected_time_dims.append(td_obj)

        # Ensure query has at least one valid measure or dimension
        if not selected_measures and not selected_dimensions and not selected_time_dims:
            raise HTTPException(
                status_code=422,
                detail="The AI query planner did not select any valid measures, dimensions, or time dimensions.",
            )

        # Validate filters
        validated_filters: list[dict[str, Any]] = []
        for f in plan.filters:
            if not f.member:
                continue
            member = f.member.strip()
            # If model supplied a cube name as filter member, ignore
            if member in self.catalog.cubes:
                continue
            if member not in self.catalog.dimensions and member not in self.catalog.measures:
                raise HTTPException(
                    status_code=422,
                    detail=f"Filter references unknown member '{member}'.",
                )

            op = f.operator.strip() if f.operator else "equals"
            if op in OPERATOR_ALIASES:
                op = OPERATOR_ALIASES[op]
            if op not in VALID_OPERATORS:
                raise HTTPException(
                    status_code=422,
                    detail=f"Unsupported filter operator '{op}'. Allowed operators: {sorted(VALID_OPERATORS)}.",
                )

            values = f.values if isinstance(f.values, list) else [f.values]
            # Convert values to strings or basic types safely
            clean_values = [str(v) if not isinstance(v, (int, float, bool)) else v for v in values if v is not None]
            # Discard placeholder values or non-filtering tokens like "all", "none", "null", "*"
            if any(str(v).strip().lower() in (member.lower(), "<value>", "<product_id>", "all", "any", "none", "null", "*", "") for v in clean_values):
                continue

            validated_filters.append({
                "member": member,
                "operator": op,
                "values": clean_values,
            })

        # Validate order
        safe_order: list[list[str]] = []
        raw_order = plan.order
        if isinstance(raw_order, dict):
            raw_order = [[k, v] for k, v in raw_order.items()]
        elif not isinstance(raw_order, list):
            raw_order = []

        for item in raw_order:
            if isinstance(item, (list, tuple)) and len(item) == 2:
                member, direction = item[0], item[1]
            elif isinstance(item, dict):
                member = (
                    item.get("member")
                    or item.get("measure")
                    or item.get("dimension")
                    or item.get("id")
                    or item.get("name")
                )
                direction = item.get("direction") or item.get("order") or "desc"
                if not member:
                    for k, v in item.items():
                        if k not in ("direction", "order"):
                            member, direction = k, v
                            break
            else:
                continue

            if not isinstance(member, str) or not isinstance(direction, str):
                continue
            member = member.strip()
            direction = direction.strip().lower()

            if member not in self.catalog.measures and member not in self.catalog.dimensions:
                continue
            if direction not in ("asc", "desc"):
                continue

            safe_order.append([member, direction])

        # Filter safe_order so only members selected in the query are sorted by
        valid_query_members = set(selected_measures) | set(selected_dimensions)
        final_order: list[list[str]] = []
        for member, direction in safe_order:
            if member in valid_query_members and [member, direction] not in final_order:
                final_order.append([member, direction])

        # If order was intended but target was discarded or not in query, default sort by the primary measure
        if not final_order and safe_order and selected_measures:
            direction = safe_order[0][1]
            final_order.append([selected_measures[0], direction])

        # If ranking by measure was intended but model sorted by dimension, rectify order
        if selected_measures and final_order:
            order_member = final_order[0][0]
            if order_member in selected_dimensions and len(selected_measures) == 1:
                final_order[0][0] = selected_measures[0]

        safe_order = final_order

        # Validate and clamp limit
        raw_limit = plan.limit
        if raw_limit is None or not isinstance(raw_limit, int) or raw_limit <= 0:
            limit = DEFAULT_QUERY_LIMIT
        else:
            limit = min(raw_limit, MAX_QUERY_LIMIT)

        # Build clean Cube query
        cube_query: dict[str, Any] = {
            "measures": selected_measures,
            "dimensions": selected_dimensions,
            "limit": limit,
        }

        if selected_time_dims:
            cube_query["timeDimensions"] = selected_time_dims

        if validated_filters:
            cube_query["filters"] = validated_filters

        if safe_order:
            cube_query["order"] = safe_order

        # Final CLS and anti-inference enforcement across measures, dimensions, filters, and order
        validate_query_cls(cube_query, active_role)

        return cube_query
