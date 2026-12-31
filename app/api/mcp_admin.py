from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models.orm import (
    McpToken,
    McpToolConfig,
    PendingConfirmation,
    User,
    Workspace,
    utc_now,
)
from app.models.schemas import (
    ConfirmNoteRequest,
    ConfirmNoteResponse,
    ConfirmStageChangeRequest,
    ConfirmStageChangeResponse,
    McpConfigOut,
    McpServerStatusUpdateRequest,
    McpTokenCreateResponse,
    McpToolDefinitionOut,
    McpToolTestRequest,
    McpToolToggleRequest,
    PendingConfirmationOut,
)
from app.services.auth_service import (
    generate_mcp_bearer_token,
    get_current_user,
    hash_mcp_token,
    mask_mcp_token_parts,
    require_admin_user,
)
from app.services.crm_service import (
    confirm_and_save_note,
    move_deal_stage,
    push_activity,
    serialize_deal,
    serialize_followup,
    serialize_note,
)
from app.services.mcp_service import (
    MCP_PROTOCOL_VERSION,
    TOOL_BY_NAME,
    execute_mcp_tool,
    list_mcp_tools_for_workspace,
)

router = APIRouter(prefix="/v1/mcp", tags=["mcp-admin"])


def _build_mcp_config(db: Session, ws: Workspace) -> McpConfigOut:
    settings = get_settings()
    active_tokens = (
        db.query(McpToken)
        .filter(McpToken.workspace_id == ws.id, McpToken.is_active.is_(True))
        .order_by(McpToken.created_at.desc())
        .all()
    )
    latest = active_tokens[0] if active_tokens else None
    pending_count = (
        db.query(PendingConfirmation)
        .filter(
            PendingConfirmation.workspace_id == ws.id,
            PendingConfirmation.status == "pending",
        )
        .count()
    )

    return McpConfigOut(
        serverName="SalesPilot MCP Server",
        status="connected" if ws.mcp_server_enabled else "disconnected",
        protocol=f"Model Context Protocol ({MCP_PROTOCOL_VERSION})",
        transport="Streamable HTTP",
        authMethod="Bearer token (SHA-256 hashed)",
        endpointUrl=f"{settings.public_api_url.rstrip('/')}/mcp",
        tokenMasked=(
            mask_mcp_token_parts(latest.token_prefix, latest.token_last4)
            if latest
            else "No active token"
        ),
        hasActiveToken=latest is not None,
        tokenCreatedAt=latest.created_at.date().isoformat() if latest else "",
        tokenLastUsedAt=latest.last_used_at.isoformat() if latest and latest.last_used_at else None,
        activeTokenCount=len(active_tokens),
        pendingConfirmationsCount=pending_count,
    )


@router.get("/config", response_model=McpConfigOut)
def get_mcp_config(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> McpConfigOut:
    ws = db.get(Workspace, current_user.workspace_id)
    assert ws is not None
    return _build_mcp_config(db, ws)


@router.patch("/status", response_model=McpConfigOut)
def update_mcp_status(
    payload: McpServerStatusUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin_user),
) -> McpConfigOut:
    ws = db.get(Workspace, current_user.workspace_id)
    assert ws is not None
    ws.mcp_server_enabled = payload.enabled
    push_activity(
        db,
        workspace_id=ws.id,
        title=f"MCP server set to {'Connected' if payload.enabled else 'Disconnected'}",
        detail=f"{current_user.full_name} updated live SalesPilot MCP Server status.",
        category="mcp",
    )
    db.commit()
    db.refresh(ws)
    return _build_mcp_config(db, ws)


@router.post("/tokens", response_model=McpTokenCreateResponse, status_code=status.HTTP_201_CREATED)
def generate_new_mcp_token(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin_user),
) -> McpTokenCreateResponse:
    raw_token = generate_mcp_bearer_token()
    token_row = McpToken(
        id=f"tok-{uuid.uuid4().hex[:10]}",
        workspace_id=current_user.workspace_id,
        label=f"MCP Token ({current_user.full_name})",
        token_hash=hash_mcp_token(raw_token),
        token_prefix=raw_token[:11],
        token_last4=raw_token[-4:],
        is_active=True,
        created_by_user_id=current_user.id,
    )
    db.add(token_row)
    push_activity(
        db,
        workspace_id=current_user.workspace_id,
        title="Generated new MCP API token",
        detail=f"{current_user.full_name} issued a new SHA-256 hashed Bearer token.",
        category="mcp",
    )
    db.commit()
    db.refresh(token_row)
    return McpTokenCreateResponse(
        id=token_row.id,
        label=token_row.label,
        rawToken=raw_token,
        tokenMasked=mask_mcp_token_parts(token_row.token_prefix, token_row.token_last4),
        createdAt=token_row.created_at.date().isoformat(),
        warning="Copy this Bearer token now. Only its SHA-256 hash is stored in PostgreSQL.",
    )


@router.post("/tokens/regenerate", response_model=McpTokenCreateResponse)
def regenerate_mcp_token(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin_user),
) -> McpTokenCreateResponse:
    """Revoke all previous active MCP Bearer tokens immediately and issue a fresh token."""
    now = utc_now()
    db.query(McpToken).filter(
        McpToken.workspace_id == current_user.workspace_id,
        McpToken.is_active.is_(True),
    ).update({"is_active": False, "revoked_at": now})

    raw_token = generate_mcp_bearer_token()
    token_row = McpToken(
        id=f"tok-{uuid.uuid4().hex[:10]}",
        workspace_id=current_user.workspace_id,
        label=f"Rotated MCP Token ({current_user.full_name})",
        token_hash=hash_mcp_token(raw_token),
        token_prefix=raw_token[:11],
        token_last4=raw_token[-4:],
        is_active=True,
        created_by_user_id=current_user.id,
    )
    db.add(token_row)
    push_activity(
        db,
        workspace_id=current_user.workspace_id,
        title="Regenerated MCP API token",
        detail="All previous MCP Bearer tokens were revoked; update Claude Desktop configuration.",
        category="mcp",
    )
    db.commit()
    db.refresh(token_row)
    return McpTokenCreateResponse(
        id=token_row.id,
        label=token_row.label,
        rawToken=raw_token,
        tokenMasked=mask_mcp_token_parts(token_row.token_prefix, token_row.token_last4),
        createdAt=token_row.created_at.date().isoformat(),
        warning="Previous tokens have been invalidated. Copy this new token now.",
    )


@router.get("/tools", response_model=list[McpToolDefinitionOut])
def get_mcp_tools(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[McpToolDefinitionOut]:
    tools = list_mcp_tools_for_workspace(db, current_user.workspace_id)
    return [McpToolDefinitionOut(**t) for t in tools]


@router.patch("/tools/{tool_name}", response_model=McpToolDefinitionOut)
def toggle_mcp_tool(
    tool_name: str,
    payload: McpToolToggleRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin_user),
) -> McpToolDefinitionOut:
    if tool_name not in TOOL_BY_NAME:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f'Unknown MCP tool "{tool_name}".',
        )
    row = (
        db.query(McpToolConfig)
        .filter(
            McpToolConfig.workspace_id == current_user.workspace_id,
            McpToolConfig.tool_name == tool_name,
        )
        .first()
    )
    if row is None:
        row = McpToolConfig(
            id=f"tool-{current_user.workspace_id}-{tool_name}",
            workspace_id=current_user.workspace_id,
            tool_name=tool_name,
            enabled=payload.enabled,
        )
        db.add(row)
    else:
        row.enabled = payload.enabled
    db.commit()

    return McpToolDefinitionOut(**{**TOOL_BY_NAME[tool_name], "enabled": payload.enabled})


@router.post("/tools/test")
async def test_mcp_tool(
    payload: McpToolTestRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Execute a live MCP tool call through the real server-side MCP dispatcher."""
    ws = db.get(Workspace, current_user.workspace_id)
    assert ws is not None
    return await execute_mcp_tool(
        db,
        workspace=ws,
        tool_name=payload.toolName,
        raw_arguments=payload.arguments,
        caller_label=f"MCP Admin Console ({current_user.full_name})",
    )


@router.get("/confirmations", response_model=list[PendingConfirmationOut])
def list_pending_confirmations(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[PendingConfirmationOut]:
    rows = (
        db.query(PendingConfirmation)
        .filter(
            PendingConfirmation.workspace_id == current_user.workspace_id,
            PendingConfirmation.status == "pending",
        )
        .order_by(PendingConfirmation.created_at.desc())
        .limit(20)
        .all()
    )
    return [
        PendingConfirmationOut(
            id=r.id,
            kind=r.kind,  # type: ignore[arg-type]
            dealId=r.deal_id,
            agencyName=str(r.payload.get("agencyName", "")),
            source=r.source,
            status=r.status,
            extractionMode=r.extraction_mode,
            payload=r.payload,
            createdBy=r.created_by,
            createdAt=r.created_at.isoformat(),
        )
        for r in rows
    ]


@router.post("/confirmations/{confirmation_id}/confirm", response_model=ConfirmNoteResponse)
def confirm_pending_note(
    confirmation_id: str,
    payload: ConfirmNoteRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ConfirmNoteResponse:
    pending = (
        db.query(PendingConfirmation)
        .filter(
            PendingConfirmation.id == confirmation_id,
            PendingConfirmation.workspace_id == current_user.workspace_id,
        )
        .first()
    )
    if not pending:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Pending confirmation '{confirmation_id}' not found.",
        )
    if pending.status != "pending":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Confirmation '{confirmation_id}' is already {pending.status}.",
        )
    if pending.kind != "call_note":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Confirmation '{confirmation_id}' is of kind '{pending.kind}', not 'call_note'.",
        )

    ws = db.get(Workspace, current_user.workspace_id)
    assert ws is not None
    note, created_fus, skipped_dups, deal = confirm_and_save_note(
        db,
        workspace=ws,
        deal_id=pending.deal_id,
        content=payload.content,
        author=payload.author or current_user.full_name,
        source=payload.source or pending.source,
        confirmed_followups=payload.confirmedFollowUps,
        confirmation_id=pending.id,
    )
    return ConfirmNoteResponse(
        note=serialize_note(note),
        createdFollowUps=[serialize_followup(f) for f in created_fus],
        skippedDuplicates=skipped_dups,
        deal=serialize_deal(deal),
    )


@router.post(
    "/confirmations/{confirmation_id}/confirm-stage",
    response_model=ConfirmStageChangeResponse,
)
def confirm_pending_stage_change(
    confirmation_id: str,
    payload: ConfirmStageChangeRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ConfirmStageChangeResponse:
    """Approve a staged MCP Won/Lost stage change and update the deal in PostgreSQL."""
    pending = (
        db.query(PendingConfirmation)
        .filter(
            PendingConfirmation.id == confirmation_id,
            PendingConfirmation.workspace_id == current_user.workspace_id,
        )
        .first()
    )
    if not pending:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Pending confirmation '{confirmation_id}' not found.",
        )
    if pending.status != "pending":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Confirmation '{confirmation_id}' is already {pending.status}.",
        )
    if pending.kind != "stage_change":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Confirmation '{confirmation_id}' is of kind '{pending.kind}', not 'stage_change'.",
        )

    proposed = payload.stage or pending.payload.get("proposedStage")
    if proposed not in ("lead", "qualified", "proposal", "negotiation", "won", "lost"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Staged confirmation does not contain a valid target stage.",
        )

    reason = (
        payload.closedReason
        if payload.closedReason is not None
        else str(pending.payload.get("closedReason") or "")
    )

    ws = db.get(Workspace, current_user.workspace_id)
    assert ws is not None
    deal = move_deal_stage(
        db,
        workspace=ws,
        deal_id=pending.deal_id,
        new_stage=proposed,  # type: ignore[arg-type]
        closed_reason=reason,
        confirmed=True,
        via_mcp=True,
    )
    pending.status = "confirmed"
    pending.resolved_at = utc_now()
    db.commit()
    db.refresh(deal)

    return ConfirmStageChangeResponse(
        confirmationId=pending.id,
        deal=serialize_deal(deal),
    )


@router.post("/confirmations/{confirmation_id}/cancel")
def cancel_pending_confirmation(
    confirmation_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    pending = (
        db.query(PendingConfirmation)
        .filter(
            PendingConfirmation.id == confirmation_id,
            PendingConfirmation.workspace_id == current_user.workspace_id,
        )
        .first()
    )
    if not pending:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Pending confirmation '{confirmation_id}' not found.",
        )
    pending.status = "cancelled"
    pending.resolved_at = utc_now()
    db.commit()
    return {"id": pending.id, "status": "cancelled", "persisted": False}
