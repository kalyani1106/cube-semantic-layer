import json
import logging
import re
from typing import Any

from fastapi import HTTPException
from metadata import MetadataCatalog
from models import QueryPlan
from providers import (
    BaseAIProvider,
    GeminiProvider,
    OllamaProvider,
    OpenAIProvider,
    extract_json_from_text,
    get_ai_provider,
)

logger = logging.getLogger(__name__)


class LLMQueryPlanner:
    """Interprets natural language analytical questions into structured Cube query plans.
    
    Supports pluggable providers (Ollama, OpenAI, etc.) configured via environment or initialization.
    """

    def __init__(
        self,
        metadata_catalog: MetadataCatalog,
        provider: BaseAIProvider | None = None,
        gemini_key: str | None = None,
        model_name: str = "gemini-flash-latest",
        timeout: int = 60,
        openai_key: str | None = None,
        ollama_url: str | None = None,
    ):
        self.catalog = metadata_catalog
        self.model_name = model_name
        self.timeout = timeout

        # Initialize provider (defaults to GeminiProvider unless overridden)
        if provider is not None:
            self.provider = provider
        elif ollama_url:
            self.provider = OllamaProvider(
                ollama_url=ollama_url,
                model_name=self.model_name,
                timeout=self.timeout,
            )
        elif openai_key:
            self.provider = OpenAIProvider(
                api_key=openai_key,
                model_name="gpt-4o-mini",
                timeout=self.timeout,
            )
        else:
            self.provider = GeminiProvider(
                api_key=gemini_key,
                model_name=self.model_name,
                timeout=self.timeout,
            )

    @property
    def provider_name(self) -> str:
        return self.provider.provider_name

    def _build_system_prompt(self, question: str, security_context: dict[str, Any] | None = None) -> str:
        catalog_prompt = self.catalog.format_catalog_for_prompt(question, security_context=security_context)
        salary_hint = (
            "; compensation, pay -> emp.average_salary or emp.total_salary"
            if "emp.total_salary" in catalog_prompt or "emp.average_salary" in catalog_prompt
            else ""
        )

        return f"""You are an expert AI Semantic Layer Query Planner for Cube Core.
Your goal is to translate natural language analytical business questions into a structured Cube Core query plan.
You MUST output ONLY a valid JSON object matching the required schema. Never generate SQL.

DATA MODEL CATALOG:
{catalog_prompt}

OUTPUT JSON SCHEMA:
{{
  "status": "ready" | "ambiguous" | "unsupported",
  "intent": "<Concise summary of the analytical intent>",
  "explanation": "<Reasoning for selected members or explanation of why ambiguous/unsupported>",
  "clarification_question": null,
  "measures": ["<exact.measure_name>"],
  "dimensions": ["<exact.dimension_name>"],
  "timeDimensions": [],
  "filters": [
    {{
      "member": "<exact.dimension_name>",
      "operator": "equals",
      "values": ["<target_value>"]
    }}
  ],
  "order": [],
  "limit": null
}}

FIELD INSTRUCTIONS:
- "measures": Array of exact measure names from the catalog. The measure name is strictly the exact identifier specified after "Measure name:" (e.g. `orders.total_revenue`, `orders.total_orders`, `emp.count`). NEVER use the aggregation type (such as `countDistinct`, `sum`, `count`, `avg`) as part of a measure name. Include ONLY the measure(s) directly answering the question asked. Do NOT include extra, redundant, or unrelated measures.
- "dimensions": Array of exact dimension names for grouping/breakdown across ALL categories (e.g. "by department", "in each city"). Leave empty [] if the user does NOT ask to group across categories.
- "timeDimensions": Array of time dimension objects ONLY if the user specifically requests a time-based trend or breakdown (e.g. monthly, yearly). Leave empty [] if no time analysis is asked. NEVER output template placeholders like "YYYY-MM-DD".
- "filters": Array of filter objects ONLY when the user's question explicitly mentions a specific target attribute value. Format: [{{"member": "cube.dimension", "operator": "equals", "values": ["<exact_value_from_user_question>"]}}].
  * CRITICAL: ONLY extract filter values that explicitly appear in the user's question. NEVER fabricate, hallucinate, or insert default filter values if the user did not specify them!
  * If the question does NOT mention a specific filter value, leave "filters": [] as an empty list []!
- "order": Array of sort specifications (e.g. [["orders.total_revenue", "desc"]]). ONLY include if ranking or sorting is explicitly requested by the user (e.g., words like "top", "highest", "lowest", "bottom", "rank", "sort by", "best", "worst"). If no sorting or ranking is requested by the user, leave "order" as an empty list [].
- "limit": Result count limit (e.g. 1, 3, 5, 10) or null.

PLANNING RULES:
1. SEMANTIC MATCHING:
   - Carefully inspect member names, types, and descriptions in the catalog to understand their business meaning.
   - Match synonyms by concept (e.g. sales, turnover, earnings, revenue -> orders.total_revenue; headcount, workforce, staff size -> emp.count; volume, units sold -> orders.total_quantity{salary_hint}).
   - Differentiate similar metrics by their definitions:
     * Total sales revenue, turnover, earnings, and financial performance from transactions always correspond to orders.total_revenue (which calculates quantity * price from customer orders).
     * products.total_price is merely the sum of catalog unit list prices, NOT sales revenue or volume. Never use products.total_price for sales, revenue, or quantity questions.
     * Order count/volume corresponds to orders.total_orders (countDistinct of orders placed).
     * Product quantity, items, or units sold corresponds strictly to orders.total_quantity. Never include products.total_price when answering quantity or volume questions.
2. ONLY CATALOG MEMBERS:
   - Never invent measures, dimensions, or tables. Only use members listed in the catalog.
   - Do NOT concatenate aggregation types to cube names (e.g. `orders.countDistinct` does not exist; the measure name is `orders.total_orders`).
3. RANKING / TOP-N / BOTTOM-N:
   - For "highest", "top N", "best", "most": order descending by the relevant quantitative MEASURE (e.g. [["orders.total_revenue", "desc"]]) and set limit = N (or 1 if top 1).
   - For "lowest", "bottom N", "least", "worst": order ascending by the relevant quantitative MEASURE and set limit = N (or 1).
   - When ranking, always sort by the MEASURE being aggregated, not by a dimension.
4. TIME DIMENSIONS:
   - If the user asks for trends over time, monthly/yearly/daily breakdowns, use a dimension of type 'time' in timeDimensions with the appropriate granularity (e.g. "month", "year", "quarter", "day").
5. FILTERS VS DIMENSIONS:
   - When a user asks about a specific entity or value explicitly mentioned in their question:
     * Add a filter condition to "filters" specifying member, operator "equals", and the specific value in "values".
     * Do NOT add that filtered field to "dimensions" unless grouping across all other values was also requested.
   - When a user asks for a breakdown across all categories (e.g. "by department", "by customer city", "in each city", "for every product category"):
     * Add the dimension to "dimensions".
     * Leave "filters" as empty []! Do NOT fabricate or invent a filter.
6. UNSUPPORTED / MISSING DATA:
   - Cube Core ONLY computes measures explicitly defined in the semantic catalog. It cannot invent business metrics or calculate ratios like churn or retention without an explicit measure defined in Cube.
   - Comparative row-level subquery filtering (such as "employees earning above average salary", "orders higher than median") cannot be computed in a single standard Cube query. If asked, you MUST set status to "unsupported" and explain that cross-row subquery comparisons against dynamic dataset averages require specialized calculated members.
   - If the question asks for data, metrics, calculations, or projections not present in the catalog (such as: customer churn, retention rate, profit, margin, costs/expenses, conversion rate, future forecasts/predictions, weather, web traffic):
     * DO NOT attempt to substitute or approximate it with unrelated measures or placeholder filters.
     * You MUST set status to "unsupported" and empty arrays for measures/dimensions.
7. AMBIGUOUS QUESTIONS:
   - If a question lacks analytical clarity, contains conflicting requests, or misses key context (e.g. "Show me the top performers" without specifying if performance means sales, orders, or salary):
     * Set status to "ambiguous".
     * Provide a helpful clarification_question asking the user to clarify their intent.

OUTPUT STRICTLY VALID JSON ONLY. NO PREAMBLE. NO EXPLANATION TEXT OUTSIDE JSON."""

    def _extract_json(self, raw_text: str) -> dict[str, Any]:
        """Safely extract and parse JSON from model output."""
        return extract_json_from_text(raw_text)

    def plan_query(self, question: str, security_context: dict[str, Any] | None = None) -> QueryPlan:
        """Call configured AI provider to plan the query and return a structured QueryPlan."""
        system_prompt = self._build_system_prompt(question, security_context=security_context)
        return self.provider.plan_query(question, system_prompt)
