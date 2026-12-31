from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

DealStage = Literal["lead", "qualified", "proposal", "negotiation", "won", "lost"]
DealPriority = Literal["high", "medium", "low"]
NoteSource = Literal["manual", "mcp_claude"]
FollowUpSource = Literal["manual", "ai_extracted", "mcp_claude"]
McpToolName = Literal[
    "search_deals",
    "get_pre_call_brief",
    "log_call_note",
    "list_due_followups",
    "update_deal_stage",
]


# ---------------------------------------------------------------------------
# Auth Schemas
# ---------------------------------------------------------------------------
class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)


class UserProfile(BaseModel):
    id: str
    email: str
    fullName: str
    title: str
    role: str
    workspaceId: str


class LoginResponse(BaseModel):
    accessToken: str
    tokenType: str = "bearer"
    expiresAt: datetime
    user: UserProfile


# ---------------------------------------------------------------------------
# AI Structured Output Validation Schemas
# ---------------------------------------------------------------------------
class AiExtractedFollowUpItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str = Field(min_length=5, max_length=180)
    due_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    contact_name: str = Field(min_length=1, max_length=120)
    assignee: str = Field(min_length=1, max_length=120)

    @field_validator("description", "contact_name", "assignee")
    @classmethod
    def strip_text(cls, v: str) -> str:
        cleaned = " ".join(v.strip().split())
        if not cleaned:
            raise ValueError("Field cannot be blank")
        return cleaned


class AiFollowUpExtractionPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[AiExtractedFollowUpItem] = Field(default_factory=list, max_length=6)


class AiPreCallBriefPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    executive_summary: str = Field(min_length=10, max_length=600)
    talking_points: list[str] = Field(min_length=1, max_length=5)
    risk_flags: list[str] = Field(default_factory=list, max_length=4)


# ---------------------------------------------------------------------------
# CRM Schemas
# ---------------------------------------------------------------------------
class ExtractedActionItemOut(BaseModel):
    id: str
    description: str
    dueDate: str
    contactName: str
    assignee: str
    included: bool = True


class ContactOut(BaseModel):
    id: str
    name: str
    role: str
    agencyName: str
    email: str
    phone: str
    dealId: str
    lastInteractionDate: str
    location: str


class ContactCreateRequest(BaseModel):
    dealId: str = Field(min_length=3, max_length=32)
    name: str = Field(min_length=2, max_length=160)
    role: str = Field(default="", max_length=160)
    email: EmailStr
    phone: str = Field(default="", max_length=64)
    location: str = Field(default="", max_length=160)

    @field_validator("name", "role", "phone", "location")
    @classmethod
    def trim_strings(cls, v: str) -> str:
        return v.strip()


class DealNoteOut(BaseModel):
    id: str
    dealId: str
    date: str
    time: str
    author: str
    source: NoteSource
    content: str
    extractedActionItems: list[dict[str, Any]] = Field(default_factory=list)


class FollowUpOut(BaseModel):
    id: str
    dealId: str
    agencyName: str
    contactId: str
    contactName: str
    description: str
    dueDate: str
    completed: bool
    completedAt: str | None = None
    owner: str
    sourceNoteId: str | None = None
    source: FollowUpSource


class FollowUpCreateRequest(BaseModel):
    dealId: str = Field(min_length=3, max_length=32)
    description: str = Field(min_length=3, max_length=500)
    dueDate: date
    owner: str | None = Field(default=None, max_length=120)

    @field_validator("description")
    @classmethod
    def clean_description(cls, v: str) -> str:
        cleaned = " ".join(v.strip().split())
        if len(cleaned) < 3:
            raise ValueError("Follow-up description must be at least 3 characters.")
        return cleaned


class FollowUpUpdateRequest(BaseModel):
    completed: bool | None = None
    description: str | None = Field(default=None, min_length=3, max_length=500)
    dueDate: date | None = None


class DealOut(BaseModel):
    id: str
    agencyName: str
    website: str
    vertical: str
    teamSize: str
    location: str
    value: int
    stage: DealStage
    priority: DealPriority
    primaryContactId: str
    owner: str
    createdAt: str
    lastInteractionDate: str
    nextFollowUpDate: str | None = None
    summary: str
    closedReason: str | None = None
    similarityScore: float | None = None


class DealCreateRequest(BaseModel):
    agencyName: str = Field(min_length=2, max_length=200)
    website: str = Field(default="", max_length=255)
    vertical: str = Field(default="Digital Agency", max_length=160)
    teamSize: str = Field(default="10-50 people", max_length=80)
    location: str = Field(default="Remote", max_length=160)
    value: int = Field(ge=0, le=50_000_000)
    stage: DealStage = "lead"
    priority: DealPriority = "medium"
    owner: str | None = Field(default=None, max_length=120)
    summary: str = Field(default="", max_length=2000)
    contactName: str = Field(min_length=2, max_length=160)
    contactRole: str = Field(default="Decision Maker", max_length=160)
    contactEmail: EmailStr
    contactPhone: str = Field(default="", max_length=64)


class DealUpdateRequest(BaseModel):
    agencyName: str | None = Field(default=None, min_length=2, max_length=200)
    website: str | None = Field(default=None, max_length=255)
    vertical: str | None = Field(default=None, max_length=160)
    teamSize: str | None = Field(default=None, max_length=80)
    location: str | None = Field(default=None, max_length=160)
    value: int | None = Field(default=None, ge=0, le=50_000_000)
    priority: DealPriority | None = None
    owner: str | None = Field(default=None, min_length=1, max_length=120)
    nextFollowUpDate: date | None = None
    summary: str | None = Field(default=None, max_length=2000)


class DealStageUpdateRequest(BaseModel):
    stage: DealStage
    closedReason: str | None = Field(default=None, max_length=1000)
    confirmed: bool = False
    viaMcp: bool = False


class ExtractNoteRequest(BaseModel):
    noteContent: str = Field(min_length=5, max_length=10_000)
    source: NoteSource = "manual"

    @field_validator("noteContent")
    @classmethod
    def validate_note(cls, v: str) -> str:
        cleaned = v.strip()
        if len(cleaned) < 5:
            raise ValueError("Call note must contain at least 5 non-whitespace characters.")
        return cleaned


class ExtractNoteResponse(BaseModel):
    confirmationId: str
    dealId: str
    agencyName: str
    persisted: bool = False
    extractionMode: Literal["groq", "fallback"]
    model: str
    promptVersion: str
    latencyMs: int
    estimatedCostUsd: float
    warning: str | None = None
    extractedItems: list[ExtractedActionItemOut]


class ConfirmFollowUpInput(BaseModel):
    id: str | None = None
    description: str = Field(max_length=500)
    dueDate: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    contactName: str = Field(default="", max_length=160)
    assignee: str = Field(default="", max_length=120)
    included: bool = True


class ConfirmNoteRequest(BaseModel):
    content: str = Field(min_length=5, max_length=10_000)
    author: str | None = Field(default=None, max_length=120)
    source: NoteSource = "manual"
    confirmationId: str | None = None
    confirmedFollowUps: list[ConfirmFollowUpInput] = Field(default_factory=list)


class ConfirmNoteResponse(BaseModel):
    note: DealNoteOut
    createdFollowUps: list[FollowUpOut]
    skippedDuplicates: int = 0
    deal: DealOut


class DealDetailResponse(BaseModel):
    deal: DealOut
    contacts: list[ContactOut]
    notes: list[DealNoteOut]
    followUps: list[FollowUpOut]


# ---------------------------------------------------------------------------
# Workspace, Activity & AI Usage Schemas
# ---------------------------------------------------------------------------
class WorkspaceSettingsOut(BaseModel):
    workspaceName: str
    defaultOwner: str
    currency: str
    fastapiBaseUrl: str
    requireWonLostConfirmation: bool
    requireNoteExtractionConfirmation: bool
    mcpServerEnabled: bool


class WorkspaceSettingsUpdateRequest(BaseModel):
    workspaceName: str | None = Field(default=None, min_length=2, max_length=160)
    defaultOwner: str | None = Field(default=None, min_length=2, max_length=120)
    currency: str | None = Field(default=None, min_length=3, max_length=10)
    requireWonLostConfirmation: bool | None = None
    requireNoteExtractionConfirmation: bool | None = None


class ActivityEventOut(BaseModel):
    id: str
    timestamp: str
    title: str
    detail: str
    dealId: str | None = None
    category: Literal["crm", "mcp", "confirmation"]


class AiUsageSummaryOut(BaseModel):
    totalCalls: int
    groqCalls: int
    fallbackCalls: int
    totalTokens: int
    totalEstimatedCostUsd: float
    avgLatencyMs: int
    configuredModel: str
    groqConfigured: bool


# ---------------------------------------------------------------------------
# MCP Admin & Confirmation Schemas
# ---------------------------------------------------------------------------
class McpToolParameterOut(BaseModel):
    name: str
    label: str
    type: str
    required: bool
    description: str
    example: str


class McpToolDefinitionOut(BaseModel):
    name: McpToolName
    description: str
    classification: Literal["Read", "Write"]
    requiresConfirmation: bool
    enabled: bool
    parameters: list[McpToolParameterOut]
    inputSchema: dict[str, Any]
    exampleResponse: dict[str, Any]


class McpConfigOut(BaseModel):
    serverName: str
    status: Literal["connected", "disconnected"]
    protocol: str
    transport: str
    authMethod: str
    endpointUrl: str
    tokenMasked: str
    hasActiveToken: bool
    tokenCreatedAt: str
    tokenLastUsedAt: str | None = None
    activeTokenCount: int
    pendingConfirmationsCount: int


class McpTokenCreateResponse(BaseModel):
    id: str
    label: str
    rawToken: str
    tokenMasked: str
    createdAt: str
    warning: str


class McpServerStatusUpdateRequest(BaseModel):
    enabled: bool


class McpToolToggleRequest(BaseModel):
    enabled: bool


class McpToolTestRequest(BaseModel):
    toolName: McpToolName
    arguments: dict[str, Any] = Field(default_factory=dict)


class PendingConfirmationOut(BaseModel):
    id: str
    kind: Literal["call_note", "stage_change"]
    dealId: str
    agencyName: str
    source: str
    status: str
    extractionMode: str
    payload: dict[str, Any]
    createdBy: str
    createdAt: str


class ConfirmStageChangeRequest(BaseModel):
    stage: DealStage | None = None
    closedReason: str | None = Field(default=None, max_length=1000)


class ConfirmStageChangeResponse(BaseModel):
    confirmationId: str
    deal: DealOut
