from typing import Any
from pydantic import BaseModel, Field, model_validator


class TokenRequest(BaseModel):
    role: str = Field(default="viewer", description="Requested role: admin, analyst, viewer, manager")
    department: str | None = Field(default=None, description="Department context: Sales, HR, Finance")
    user_id: str | None = Field(default=None, max_length=128)
    admin_secret: str | None = Field(default=None, description="Required when requesting an admin token")


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    role: str
    department: str | None = None
    user_id: str | None = None


class AskRequest(BaseModel):
    question: str = Field(min_length=3, max_length=1000)
    role: str | None = Field(
        default="admin",
        description="Cube RBAC group (admin, analyst, viewer, manager, or none)",
    )
    department: str | None = Field(
        default=None,
        description="Department claim for Cube row-level security (Sales, HR, Finance)",
    )
    user_id: str | None = Field(
        default=None,
        max_length=128,
        description="Optional authenticated user identifier if provided by caller",
    )


class QueryFilter(BaseModel):
    member: str = ""
    name: str | None = None
    operator: str = "equals"
    values: list[Any] = Field(default_factory=list)

    @model_validator(mode="after")
    def resolve_member_name(self):
        if not self.member and self.name:
            self.member = self.name
        return self


class QueryTimeDimension(BaseModel):
    dimension: str = ""
    name: str | None = None
    granularity: str | None = None
    dateRange: str | list[str] | None = None

    @model_validator(mode="before")
    @classmethod
    def coerce_from_str(cls, data: Any):
        if isinstance(data, str):
            return {"dimension": data}
        return data

    @model_validator(mode="after")
    def resolve_dimension_name(self):
        if not self.dimension and self.name:
            self.dimension = self.name
        return self


class QueryPlan(BaseModel):
    status: str = Field(default="ready", description="Status: ready, ambiguous, or unsupported")
    intent: str = Field(default="", description="Interpreted analytical intent")
    explanation: str = Field(default="", description="Reasoning for query members or why unsupported")
    clarification_question: str | None = Field(default=None, description="Question to ask if ambiguous")
    measures: list[str] = Field(default_factory=list)
    dimensions: list[str] = Field(default_factory=list)
    timeDimensions: list[QueryTimeDimension] = Field(default_factory=list)
    filters: list[QueryFilter] = Field(default_factory=list)
    order: list[Any] | dict[str, Any] = Field(default_factory=list)
    limit: int | None = Field(default=None)


class AskResponse(BaseModel):
    question: str
    status: str = "success"
    intent: str = ""
    explanation: str = ""
    generated_cube_query: dict[str, Any]
    results: list[dict[str, Any]]
    row_count: int
    masking_status: str = "unmasked"
    masking_policies: list[str] = Field(default_factory=list)


class MetadataResponse(BaseModel):
    cubes: list[str]
    dimension_count: int
    measure_count: int
    dimensions: list[str]
    measures: list[str]


class AuditLogEntry(BaseModel):
    event_id: str
    timestamp: str
    user_id: str | None = None
    role: str
    department: str | None = None
    event_type: str
    requested_metrics: list[str] = Field(default_factory=list)
    requested_dimensions: list[str] = Field(default_factory=list)
    authorization_status: str
    execution_status: str
    denial_reason: str | None = None
    masking_applied: str | None = None
    response_masking_status: str = "unmasked"
    denied_columns: list[str] = Field(default_factory=list)
    execution_duration: float
    endpoint: str


class AuditLogsResponse(BaseModel):
    status: str = "success"
    total_returned: int
    logs: list[AuditLogEntry]
