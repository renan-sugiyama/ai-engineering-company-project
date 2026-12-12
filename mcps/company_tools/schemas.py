from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


IncidentChannel = Literal["phone", "email", "web_chat"]
IncidentType = Literal[
    "technical_issue",
    "access_account_issue",
    "billing_issue",
    "service_request",
    "information_request",
    "complaint",
    "security_privacy_issue",
]
IncidentSeverity = Literal["critical", "high", "medium", "low"]
IncidentResponsibleArea = Literal[
    "marketing_and_communications",
    "sales_and_business_development",
    "human_resources_internal",
    "talent_selection_operations",
    "corporate_training",
    "customer_support_outsourced",
    "technology_and_infrastructure",
    "executive_direction",
]
IncidentStatus = Literal[
    "open",
    "in_progress",
    "pending_customer",
    "escalated",
    "resolved",
    "closed",
    "reopened",
]


class MCPError(BaseModel):
    code: str
    message: str
    tool: str
    http_status: int
    details: dict | None = None


class IncidentCreateInput(BaseModel):
    title: str = Field(min_length=1)
    description: str = Field(min_length=1)
    channel: IncidentChannel
    type: IncidentType
    severity: IncidentSeverity
    responsible_area: IncidentResponsibleArea
    reporter: str = Field(min_length=1)
    client_account: str | None = None


class IncidentStatusInput(BaseModel):
    incident_id: str = Field(min_length=1)
    status: IncidentStatus
    reason: str | None = None


class IncidentQueryInput(BaseModel):
    incident_id: str = Field(min_length=1)


class InventoryQueryInput(BaseModel):
    action: Literal[
        "list",
        "below_reorder_point",
        "get",
        "create",
        "update",
        "delete",
        "patch",
        "movement",
        "quantity_change",
    ]
    item_id: str | None = None
