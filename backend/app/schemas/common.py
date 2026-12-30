"""Strict Pydantic v2 schemas for auth, orgs, datasets, dashboards, query specs, and sharing."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field


# =============================================================================
# Auth & Organization Schemas
# =============================================================================

class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    full_name: str = Field(min_length=1, max_length=160)
    organization_name: str | None = Field(default=None, max_length=160)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=16)


class VerifyEmailRequest(BaseModel):
    token: str = Field(min_length=16)


class PasswordResetRequest(BaseModel):
    email: EmailStr


class PasswordResetConfirmRequest(BaseModel):
    token: str = Field(min_length=16)
    new_password: str = Field(min_length=8, max_length=128)


class UpdateProfileRequest(BaseModel):
    full_name: str = Field(min_length=1, max_length=160)


class SwitchOrgRequest(BaseModel):
    organization_id: uuid.UUID


class CreateOrgRequest(BaseModel):
    name: str = Field(min_length=2, max_length=160)


class InviteMemberRequest(BaseModel):
    email: EmailStr
    role: Literal["admin", "analyst", "viewer"] = "analyst"


class UpdateMemberRoleRequest(BaseModel):
    role: Literal["admin", "analyst", "viewer"]


class CreateAPIKeyRequest(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    scopes: list[str] = Field(default_factory=lambda: ["read:dashboards", "read:datasets"])
    expires_days: int | None = Field(default=90, ge=1, le=365)


class OrgSummary(BaseModel):
    id: uuid.UUID
    name: str
    slug: str
    plan_tier: str
    role: str
    workspace_id: uuid.UUID | None = None


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    email: str
    full_name: str
    email_verified: bool
    is_active: bool
    created_at: datetime
    active_organization_id: uuid.UUID | None = None
    active_role: str | None = None
    organizations: list[OrgSummary] = Field(default_factory=list)


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_at: datetime
    user: UserResponse
    dev_verification_token: str | None = None


# =============================================================================
# Strict Analytical QuerySpec (NEVER accepts raw SQL!)
# =============================================================================

AggFn = Literal["sum", "avg", "mean", "min", "max", "count", "count_distinct", "median", "std"]
TimeGrain = Literal["day", "week", "month", "quarter", "year"]
FilterOp = Literal["eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains", "between", "is_null", "not_null"]
WidgetType = Literal["kpi", "bar", "line", "area", "pie", "donut", "scatter", "histogram", "table", "heatmap", "geo", "insight", "quality"]


class FilterCondition(BaseModel):
    column: str = Field(min_length=1, max_length=255)
    op: FilterOp
    value: Any = None


class QuerySpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["kpi", "aggregate", "timeseries", "scatter", "histogram", "table", "heatmap", "geo", "meta"] = "aggregate"
    dimension: str | None = Field(default=None, max_length=255)
    secondary_dimension: str | None = Field(default=None, max_length=255)
    metric: str | None = Field(default=None, max_length=255)
    secondary_metric: str | None = Field(default=None, max_length=255)
    aggregation: AggFn = "sum"
    time_grain: TimeGrain | None = None
    sort_dir: Literal["asc", "desc"] = "desc"
    sort_by: Literal["metric", "dimension"] = "metric"
    limit: int = Field(default=20, ge=1, le=500)
    bins: int = Field(default=16, ge=5, le=60)
    columns: list[str] = Field(default_factory=list, max_length=40)
    filters: list[FilterCondition] = Field(default_factory=list, max_length=25)
    compare_previous: bool = False
    value_format: Literal["number", "currency", "percent", "compact", "duration"] = "number"


class WidgetCreateRequest(BaseModel):
    widget_type: WidgetType
    title: str = Field(min_length=1, max_length=200)
    subtitle: str | None = Field(default=None, max_length=300)
    query_spec: QuerySpec
    chart_config: dict[str, Any] = Field(default_factory=dict)
    widget_filters: list[FilterCondition] = Field(default_factory=list)
    grid_x: int = Field(default=0, ge=0, le=12)
    grid_y: int = Field(default=0, ge=0, le=200)
    grid_w: int = Field(default=6, ge=1, le=12)
    grid_h: int = Field(default=4, ge=1, le=16)


class WidgetUpdateRequest(BaseModel):
    widget_type: WidgetType | None = None
    title: str | None = Field(default=None, min_length=1, max_length=200)
    subtitle: str | None = Field(default=None, max_length=300)
    query_spec: QuerySpec | None = None
    chart_config: dict[str, Any] | None = None
    widget_filters: list[FilterCondition] | None = None
    grid_x: int | None = Field(default=None, ge=0, le=12)
    grid_y: int | None = Field(default=None, ge=0, le=200)
    grid_w: int | None = Field(default=None, ge=1, le=12)
    grid_h: int | None = Field(default=None, ge=1, le=16)
    sort_order: int | None = None


class WidgetLayoutItem(BaseModel):
    id: uuid.UUID
    grid_x: int = Field(ge=0, le=12)
    grid_y: int = Field(ge=0, le=200)
    grid_w: int = Field(ge=1, le=12)
    grid_h: int = Field(ge=1, le=16)
    sort_order: int = 0


class DashboardCreateRequest(BaseModel):
    dataset_id: uuid.UUID
    title: str = Field(min_length=1, max_length=240)
    description: str | None = Field(default=None, max_length=1000)
    category: str = Field(default="Custom Dataset Dashboard", max_length=80)
    theme: Literal["light", "dark", "slate"] = "dark"


class DashboardUpdateRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=240)
    description: str | None = Field(default=None, max_length=1000)
    theme: Literal["light", "dark", "slate"] | None = None
    layout_config: dict[str, Any] | None = None
    widget_layouts: list[WidgetLayoutItem] | None = None
    change_summary: str | None = Field(default="Updated dashboard", max_length=300)


class WidgetDataRequest(BaseModel):
    global_filters: list[FilterCondition] = Field(default_factory=list, max_length=25)
    date_column: str | None = None
    date_start: str | None = None
    date_end: str | None = None
    drill_column: str | None = None
    drill_value: Any = None


class ShareLinkCreateRequest(BaseModel):
    visibility: Literal["private", "org", "public_link"] = "public_link"
    allow_export: bool = False
    expose_sensitive_columns: bool = False
    expires_hours: int | None = Field(default=168, ge=1, le=8760)


class NLQueryRequest(BaseModel):
    question: str = Field(min_length=2, max_length=600)
    dataset_id: uuid.UUID
    dashboard_id: uuid.UUID | None = None


class SQLConnectorCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    dialect: Literal["postgresql", "mysql", "sqlite"]
    connection_url: str = Field(min_length=5, max_length=1000)
    table_name: str = Field(min_length=1, max_length=128)
    row_limit: int = Field(default=50000, ge=1, le=100000)


class RestConnectorCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    url: str = Field(min_length=8, max_length=1000)
    method: Literal["GET"] = "GET"
    headers: dict[str, str] = Field(default_factory=dict)
    json_path: str | None = Field(default=None, max_length=200)
