import logging
import time
from typing import Any

from cube_client import CubeClient
from security_policy import filter_raw_metadata_for_role

logger = logging.getLogger(__name__)


class MetadataCatalog:
    """Manages discovery, caching, indexing, and prompt formatting of Cube metadata."""

    def __init__(
        self,
        cube_client: CubeClient,
        ttl_seconds: int = 300,
        default_security_context: dict[str, Any] | None = None,
    ):
        self.cube_client = cube_client
        self.ttl_seconds = ttl_seconds
        self.default_security_context = default_security_context
        self._raw_metadata: dict[str, Any] | None = None
        self._last_fetched: float = 0.0
        self._context_cache: dict[tuple, dict[str, Any]] = {}
        self._active_cache_key: tuple | None = None

        # Indexed members
        self.cubes: dict[str, dict[str, Any]] = {}
        self.measures: dict[str, dict[str, Any]] = {}
        self.dimensions: dict[str, dict[str, Any]] = {}
        self.time_dimensions: dict[str, dict[str, Any]] = {}
        self.joins: list[dict[str, Any]] = []

    @staticmethod
    def _context_key(security_context: dict[str, Any] | None) -> tuple:
        if not security_context:
            return ((), None)
        groups = tuple(sorted(str(g) for g in security_context.get("groups", [])))
        dept = security_context.get("department")
        return (groups, dept)

    def get_metadata(
        self,
        force_refresh: bool = False,
        security_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Return raw Cube metadata, using cache unless expired or force_refresh is True."""
        effective_ctx = security_context if security_context is not None else self.default_security_context
        cache_key = self._context_key(effective_ctx)
        now = time.time()

        # Preserve single-context tests where get_metadata() is called with no security_context
        if effective_ctx is None:
            if (
                force_refresh
                or self._raw_metadata is None
                or (now - self._last_fetched) > self.ttl_seconds
                or self._active_cache_key != cache_key
            ):
                logger.info("Fetching fresh metadata from Cube Core...")
                raw = self.cube_client.get_metadata()
                self._parse_metadata(raw)
                self._raw_metadata = raw
                self._last_fetched = now
                self._active_cache_key = cache_key
            return self._raw_metadata

        cached = self._context_cache.get(cache_key)
        if (
            not force_refresh
            and cached is not None
            and (now - cached["fetched_at"]) <= self.ttl_seconds
        ):
            if self._active_cache_key != cache_key:
                self._parse_metadata(cached["raw"])
                self._raw_metadata = cached["raw"]
                self._last_fetched = cached["fetched_at"]
                self._active_cache_key = cache_key
            return cached["raw"]

        logger.info("Fetching fresh metadata from Cube Core (context=%s)...", cache_key)
        raw = self.cube_client.get_metadata(security_context=effective_ctx)
        groups = effective_ctx.get("groups", [])
        active_role = groups[0] if groups else "none"
        raw = filter_raw_metadata_for_role(raw, active_role)
        self._parse_metadata(raw)
        self._raw_metadata = raw
        self._last_fetched = now
        self._active_cache_key = cache_key
        self._context_cache[cache_key] = {"raw": raw, "fetched_at": now}
        return raw

    def refresh(self, security_context: dict[str, Any] | None = None) -> dict[str, Any]:
        """Explicitly invalidate cache and reload metadata."""
        return self.get_metadata(force_refresh=True, security_context=security_context)

    def _parse_metadata(self, raw: dict[str, Any]) -> None:
        """Parse raw metadata into fast lookup dictionaries."""
        self.cubes.clear()
        self.measures.clear()
        self.dimensions.clear()
        self.time_dimensions.clear()
        self.joins.clear()

        for cube in raw.get("cubes", []):
            cube_name = cube.get("name", "")
            self.cubes[cube_name] = {
                "name": cube_name,
                "title": cube.get("title", cube_name),
                "description": cube.get("description", ""),
                "connectedComponent": cube.get("connectedComponent", 1),
            }

            # Parse measures
            for m in cube.get("measures", []):
                name = m.get("name", "")
                full_name = name if "." in name else f"{cube_name}.{name}"
                agg_type = m.get("aggType") or m.get("type", "number")
                measure_info = {
                    "name": full_name,
                    "title": m.get("title", full_name),
                    "description": m.get("description", ""),
                    "type": m.get("type", "number"),
                    "aggType": agg_type,
                    "cube": cube_name,
                }
                self.measures[full_name] = measure_info

            # Parse dimensions
            for d in cube.get("dimensions", []):
                name = d.get("name", "")
                full_name = name if "." in name else f"{cube_name}.{name}"
                dim_type = d.get("type", "string")
                dim_info = {
                    "name": full_name,
                    "title": d.get("title", full_name),
                    "description": d.get("description", ""),
                    "type": dim_type,
                    "primaryKey": d.get("primaryKey", False),
                    "cube": cube_name,
                }
                self.dimensions[full_name] = dim_info
                if dim_type == "time":
                    self.time_dimensions[full_name] = dim_info

            # Parse joins/relationships if exposed in metadata
            for j in cube.get("joins", []):
                self.joins.append({
                    "from_cube": cube_name,
                    "to_cube": j.get("name"),
                    "relationship": j.get("relationship"),
                })

    def metadata_summary(self, security_context: dict[str, Any] | None = None) -> dict[str, Any]:
        """Generate summary dictionary for the /metadata endpoint."""
        self.get_metadata(security_context=security_context)
        sorted_dims = sorted(self.dimensions.keys())
        sorted_meas = sorted(self.measures.keys())
        return {
            "cubes": sorted(self.cubes.keys()),
            "dimension_count": len(sorted_dims),
            "measure_count": len(sorted_meas),
            "dimensions": sorted_dims,
            "measures": sorted_meas,
        }

    def format_catalog_for_prompt(
        self,
        question: str = "",
        security_context: dict[str, Any] | None = None,
    ) -> str:
        """Format metadata into a structured, readable markdown guide for the LLM query planner.
        
        This dynamically presents all cubes, measures, dimensions, types, aggregations,
        and business descriptions directly from the Cube semantic layer.
        """
        self.get_metadata(security_context=security_context)

        lines: list[str] = ["# CUBE CORE SEMANTIC CATALOG"]

        for cube_name, cube_info in sorted(self.cubes.items()):
            desc = cube_info["description"]
            lines.append(f"\n## Cube: `{cube_name}`")
            if desc:
                lines.append(f"Business purpose: {desc}")

            # Cube measures
            cube_measures = [
                m for m in self.measures.values() if m["cube"] == cube_name
            ]
            if cube_measures:
                lines.append("  Measures (Quantitative aggregations):")
                for m in sorted(cube_measures, key=lambda x: x["name"]):
                    m_desc = m["description"] or "No description"
                    lines.append(
                        f"    - Measure name: `{m['name']}` (AggType: {m['aggType']}) - Description: {m_desc}"
                    )

            # Cube dimensions
            cube_dims = [
                d for d in self.dimensions.values() if d["cube"] == cube_name
            ]
            if cube_dims:
                lines.append("  Dimensions (Attributes, categories, dates):")
                for d in sorted(cube_dims, key=lambda x: x["name"]):
                    d_desc = d["description"] or "No description"
                    pk = " [primary key]" if d.get("primaryKey") else ""
                    lines.append(
                        f"    - Dimension name: `{d['name']}` (Type: {d['type']}{pk}) - Description: {d_desc}"
                    )

        # Highlight relationships and joins
        lines.append("\n## Relationships & Joins:")
        lines.append("- `orders` joins to `products` (many_to_one) and `customers` (many_to_one).")
        lines.append("- Sales, revenue, turnover, and quantity analysis by product, category, customer, or city MUST use measures from `orders` (e.g. `orders.total_revenue`, `orders.total_quantity`) joined with dimensions from `products` or `customers`.")

        # Highlight time dimensions
        if self.time_dimensions:
            lines.append("\n## Time Dimensions (Available for temporal trends/breakdowns):")
            for td_name, td in sorted(self.time_dimensions.items()):
                lines.append(f"  - `{td_name}`: {td['description']}")

        return "\n".join(lines)
