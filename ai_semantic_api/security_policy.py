from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException

from audit_logger import ALLOWED_DEPARTMENTS, ALLOWED_ROLES


@dataclass(frozen=True)
class ColumnRule:
    """Column-level access and masking rule for a given role."""

    access: str  # "allow" | "deny"
    mask_strategy: str | None = None  # None | "full" | "partial" | "email" | "phone" | "numeric_band" | "numeric_redacted"


# Centralized Role -> Column Permission & Masking Matrix.
# Any member not listed defaults to allow (unmasked) for authenticated roles,
# subject to Cube RBAC/RLS policies.
COLUMN_POLICY_MATRIX: dict[str, dict[str, ColumnRule]] = {
    "emp.employee_name": {
        "admin": ColumnRule("allow", None),
        "analyst": ColumnRule("allow", "partial"),
        "manager": ColumnRule("allow", "partial"),
        "viewer": ColumnRule("deny", None),
    },
    "emp.salary": {
        "admin": ColumnRule("allow", None),
        "analyst": ColumnRule("deny", None),
        "manager": ColumnRule("deny", None),
        "viewer": ColumnRule("deny", None),
    },
    "emp.total_salary": {
        "admin": ColumnRule("allow", None),
        "analyst": ColumnRule("deny", None),
        "manager": ColumnRule("deny", None),
        "viewer": ColumnRule("deny", None),
    },
    "emp.average_salary": {
        "admin": ColumnRule("allow", None),
        "analyst": ColumnRule("deny", None),
        "manager": ColumnRule("deny", None),
        "viewer": ColumnRule("deny", None),
    },
    "customers.customer_name": {
        "admin": ColumnRule("allow", None),
        "analyst": ColumnRule("allow", "partial"),
        "manager": ColumnRule("allow", "partial"),
        "viewer": ColumnRule("deny", None),
    },
    "customers.age": {
        "admin": ColumnRule("allow", None),
        "analyst": ColumnRule("allow", "numeric_band"),
        "manager": ColumnRule("allow", "numeric_band"),
        "viewer": ColumnRule("deny", None),
    },
    "regions.manager_name": {
        "admin": ColumnRule("allow", None),
        "analyst": ColumnRule("allow", "partial"),
        "manager": ColumnRule("allow", "partial"),
        "viewer": ColumnRule("deny", None),
    },
    "stores.monthly_rent": {
        "admin": ColumnRule("allow", None),
        "analyst": ColumnRule("allow", None),
        "manager": ColumnRule("allow", None),
        "viewer": ColumnRule("allow", "numeric_redacted"),
    },
    "stores.total_monthly_rent": {
        "admin": ColumnRule("allow", None),
        "analyst": ColumnRule("allow", None),
        "manager": ColumnRule("allow", None),
        "viewer": ColumnRule("allow", "numeric_redacted"),
    },
    "stores.average_monthly_rent": {
        "admin": ColumnRule("allow", None),
        "analyst": ColumnRule("allow", None),
        "manager": ColumnRule("allow", None),
        "viewer": ColumnRule("allow", "numeric_redacted"),
    },
}

# Semantic concept hints mapping protected column suffixes/concepts to member names
# so denied natural-language requests on restricted roles still yield accurate 403 responses.
RESTRICTED_CONCEPT_HINTS: dict[str, list[str]] = {
    "emp.total_salary": ["salary", "compensation", "payroll", "wage", "pay"],
    "emp.employee_name": ["employee name", "staff name", "worker name"],
    "customers.customer_name": ["customer name", "client name"],
    "customers.age": ["customer age", "age of customer"],
    "regions.manager_name": ["manager name", "regional manager"],
}


def get_column_rule(member: str, role: str) -> ColumnRule:
    """Resolve the effective ColumnRule for a member and role."""
    clean_role = (role or "none").strip()
    if clean_role == "none" or clean_role not in ALLOWED_ROLES:
        return ColumnRule("deny", None)
    member_rules = COLUMN_POLICY_MATRIX.get(member)
    if not member_rules:
        return ColumnRule("allow", None)
    return member_rules.get(clean_role, ColumnRule("deny", None))


def is_member_allowed(member: str, role: str) -> bool:
    """Return True if role has access (masked or unmasked) to the given member."""
    return get_column_rule(member, role).access == "allow"


def enforce_role_and_department(role: str, department: str | None) -> None:
    """Validate role and department requirements; raises 401/403 with exact HTTP status codes."""
    clean_role = (role or "none").strip()
    if clean_role == "none":
        raise HTTPException(
            status_code=401,
            detail="Authentication required: unauthenticated role 'none' cannot access semantic resources.",
        )
    if clean_role not in ALLOWED_ROLES:
        raise HTTPException(
            status_code=403,
            detail=f"Invalid role '{clean_role}'. Allowed roles: {sorted(ALLOWED_ROLES)}.",
        )
    if department is not None and department not in ALLOWED_DEPARTMENTS:
        raise HTTPException(
            status_code=403,
            detail=f"Invalid department '{department}'. Allowed departments: {sorted(ALLOWED_DEPARTMENTS)}.",
        )


def enforce_department_for_query(role: str, department: str | None) -> None:
    """Enforce Cube department RLS requirement before query execution."""
    if role == "admin":
        return
    if not department or department not in ALLOWED_DEPARTMENTS:
        raise HTTPException(
            status_code=403,
            detail="Access denied: valid department required (Sales, HR, or Finance).",
        )


def filter_raw_metadata_for_role(raw_meta: dict[str, Any], role: str) -> dict[str, Any]:
    """Strip CLS-denied measures and dimensions from raw Cube metadata."""
    filtered_cubes: list[dict[str, Any]] = []
    for cube in raw_meta.get("cubes", []):
        cube_name = cube.get("name", "")
        allowed_measures = []
        for m in cube.get("measures", []):
            name = m.get("name", "")
            full_name = name if "." in name else f"{cube_name}.{name}"
            if is_member_allowed(full_name, role):
                allowed_measures.append(m)

        allowed_dims = []
        for d in cube.get("dimensions", []):
            name = d.get("name", "")
            full_name = name if "." in name else f"{cube_name}.{name}"
            if is_member_allowed(full_name, role):
                allowed_dims.append(d)

        cube_copy = dict(cube)
        cube_copy["measures"] = allowed_measures
        cube_copy["dimensions"] = allowed_dims
        filtered_cubes.append(cube_copy)

    meta_copy = dict(raw_meta)
    meta_copy["cubes"] = filtered_cubes
    return meta_copy


def validate_query_cls(cube_query: dict[str, Any], role: str) -> None:
    """Enforce Column-Level Security and anti-inference rules on a Cube query.

    Checks measures, dimensions, timeDimensions, filters, and order clauses.
    Raises HTTP 403 on unauthorized column access or prohibited filtering/sorting on masked columns.
    """
    measures = cube_query.get("measures") or []
    dimensions = cube_query.get("dimensions") or []
    time_dims = [td.get("dimension") for td in (cube_query.get("timeDimensions") or []) if td.get("dimension")]

    # 1. Check direct member access (measures, dimensions, timeDimensions)
    denied_members: list[str] = []
    for member in list(measures) + list(dimensions) + list(time_dims):
        rule = get_column_rule(member, role)
        if rule.access != "allow":
            denied_members.append(member)

    if denied_members:
        raise HTTPException(
            status_code=403,
            detail=f"Access denied: role '{role}' is not authorized to access column(s): {', '.join(denied_members)}.",
        )

    # 2. Prevent inference attacks via filters on denied or masked columns
    for f in cube_query.get("filters") or []:
        member = f.get("member", "")
        if not member:
            continue
        rule = get_column_rule(member, role)
        if rule.access != "allow":
            raise HTTPException(
                status_code=403,
                detail=f"Access denied: role '{role}' is not authorized to filter on column '{member}'.",
            )
        if rule.mask_strategy is not None:
            raise HTTPException(
                status_code=403,
                detail=f"Access denied: filtering on masked column '{member}' is prohibited by data masking policy.",
            )

    # 3. Prevent inference attacks via sorting/ordering on denied or masked columns
    for item in cube_query.get("order") or []:
        member = item[0] if isinstance(item, (list, tuple)) and item else None
        if not member:
            continue
        rule = get_column_rule(member, role)
        if rule.access != "allow":
            raise HTTPException(
                status_code=403,
                detail=f"Access denied: role '{role}' is not authorized to sort by column '{member}'.",
            )
        if rule.mask_strategy is not None:
            raise HTTPException(
                status_code=403,
                detail=f"Access denied: sorting on masked column '{member}' is prohibited by data masking policy.",
            )


def _extract_order_members(raw_order: Any) -> list[str]:
    """Extract member identifiers from list, dict, or tuple order clauses."""
    members: list[str] = []
    items = [[k, v] for k, v in raw_order.items()] if isinstance(raw_order, dict) else (raw_order if isinstance(raw_order, list) else [])
    for item in items:
        if isinstance(item, (list, tuple)) and item and isinstance(item[0], str):
            members.append(item[0].strip())
        elif isinstance(item, dict):
            member = (
                item.get("member")
                or item.get("measure")
                or item.get("dimension")
                or item.get("id")
                or item.get("name")
            )
            if not member:
                for k in item:
                    if k not in ("direction", "order"):
                        member = k
                        break
            if isinstance(member, str) and member.strip():
                members.append(member.strip())
    return members


def validate_plan_anti_inference(plan: Any, role: str) -> None:
    """Block filters or sorting on masked columns on the raw plan before query normalization."""
    if role == "admin":
        return

    for f in getattr(plan, "filters", None) or []:
        member = (getattr(f, "member", "") or "").strip()
        if not member:
            continue
        rule = get_column_rule(member, role)
        if rule.access == "allow" and rule.mask_strategy is not None:
            raise HTTPException(
                status_code=403,
                detail=f"Access denied: filtering on masked column '{member}' is prohibited by data masking policy.",
            )

    for member in _extract_order_members(getattr(plan, "order", None)):
        rule = get_column_rule(member, role)
        if rule.access == "allow" and rule.mask_strategy is not None:
            raise HTTPException(
                status_code=403,
                detail=f"Access denied: sorting on masked column '{member}' is prohibited by data masking policy.",
            )


def find_denied_members_for_plan(plan: Any, role: str, error_detail: str = "") -> list[str]:
    """Identify CLS-denied members referenced directly or conceptually by a QueryPlan."""
    if role == "admin":
        return []

    denied: list[str] = []
    requested = list(plan.measures or []) + list(plan.dimensions or []) + [
        td.dimension for td in (plan.timeDimensions or []) if getattr(td, "dimension", None)
    ] + [
        f.member for f in (plan.filters or []) if getattr(f, "member", None)
    ] + _extract_order_members(getattr(plan, "order", None))

    for member in requested:
        if member and not is_member_allowed(member, role) and member not in denied:
            denied.append(member)

    if not denied and getattr(plan, "status", "") == "unsupported":
        text = f"{getattr(plan, 'intent', '')} {getattr(plan, 'explanation', '')} {error_detail}".lower()
        for member, keywords in RESTRICTED_CONCEPT_HINTS.items():
            if not is_member_allowed(member, role) and any(kw in text for kw in keywords):
                denied.append(member)

    return denied


# ---------------------------------------------------------------------------
# Dynamic Data Masking Engine
# ---------------------------------------------------------------------------

def mask_value(value: Any, strategy: str) -> Any:
    """Apply the specified deterministic masking transformation to a single field value."""
    if value is None:
        return None

    if strategy == "full":
        return "XXXXXXXX"

    if strategy == "partial":
        s = str(value).strip()
        if not s:
            return "XXXXXXXX"
        return f"{s[0]}*****"

    if strategy == "email":
        s = str(value).strip()
        if "@" in s:
            local, domain = s.split("@", 1)
            prefix = local[0] if local else "*"
            return f"{prefix}****@{domain}"
        return f"{s[0]}*****" if s else "XXXXXXXX"

    if strategy == "phone":
        digits = "".join(ch for ch in str(value) if ch.isdigit())
        if len(digits) >= 4:
            return f"******{digits[-4:]}"
        return "XXXXXXXX"

    if strategy == "numeric_band":
        try:
            num = int(float(value))
            low = (num // 10) * 10
            return f"{low}-{low + 9}"
        except (ValueError, TypeError):
            return "REDACTED"

    if strategy == "numeric_redacted":
        return "***"

    return "XXXXXXXX"


def apply_dynamic_masking(
    rows: list[dict[str, Any]],
    role: str,
) -> tuple[list[dict[str, Any]], list[str], str]:
    """Mask protected column values in query result rows according to active role policy.

    Returns:
        (masked_rows, applied_policy_names, response_masking_status)
    """
    if not rows:
        return [], [], "unmasked"

    applied_policies: list[str] = []
    masked_rows: list[dict[str, Any]] = []

    for row in rows:
        new_row = dict(row)
        for col_name, raw_val in row.items():
            rule = get_column_rule(col_name, role)
            if rule.access != "allow":
                new_row[col_name] = "RESTRICTED"
                if "cls_redacted" not in applied_policies:
                    applied_policies.append("cls_redacted")
            elif rule.mask_strategy is not None:
                new_row[col_name] = mask_value(raw_val, rule.mask_strategy)
                tag = f"{col_name}:{rule.mask_strategy}"
                if tag not in applied_policies:
                    applied_policies.append(tag)
        masked_rows.append(new_row)

    status = "masked" if applied_policies else "unmasked"
    return masked_rows, applied_policies, status
