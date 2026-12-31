from __future__ import annotations

import sys
from pathlib import Path

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models.orm import ActivityEvent, Contact, Deal, DealNote, FollowUp, User, Workspace
from app.models.schemas import (
    ActivityEventOut,
    AiUsageSummaryOut,
    WorkspaceSettingsOut,
    WorkspaceSettingsUpdateRequest,
)
from app.services.auth_service import get_current_user, require_admin_user
from app.services.crm_service import (
    get_ai_usage_summary,
    serialize_activity,
    serialize_contact,
    serialize_deal,
    serialize_followup,
    serialize_note,
)

router = APIRouter(prefix="/v1/workspace", tags=["workspace"])


def _serialize_settings(ws: Workspace) -> WorkspaceSettingsOut:
    settings = get_settings()
    return WorkspaceSettingsOut(
        workspaceName=ws.name,
        defaultOwner=ws.default_owner,
        currency=ws.currency,
        fastapiBaseUrl=f"{settings.public_api_url.rstrip('/')}/v1",
        requireWonLostConfirmation=ws.require_won_lost_confirmation,
        requireNoteExtractionConfirmation=ws.require_note_extraction_confirmation,
        mcpServerEnabled=ws.mcp_server_enabled,
    )


@router.get("/bootstrap")
def workspace_bootstrap(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Single authenticated bootstrap payload loading workspace CRM state from PostgreSQL."""
    ws = db.get(Workspace, current_user.workspace_id)
    assert ws is not None
    deals = (
        db.query(Deal)
        .filter(Deal.workspace_id == ws.id)
        .order_by(Deal.id.asc())
        .all()
    )
    contacts = (
        db.query(Contact)
        .filter(Contact.workspace_id == ws.id)
        .order_by(Contact.name.asc(), Contact.agency_name.asc())
        .all()
    )
    notes = (
        db.query(DealNote)
        .filter(DealNote.workspace_id == ws.id)
        .order_by(DealNote.date.desc(), DealNote.time.desc())
        .all()
    )
    followups = (
        db.query(FollowUp)
        .filter(FollowUp.workspace_id == ws.id)
        .order_by(FollowUp.due_date.asc(), FollowUp.id.asc())
        .all()
    )
    activities = (
        db.query(ActivityEvent)
        .filter(ActivityEvent.workspace_id == ws.id)
        .order_by(ActivityEvent.created_at.desc())
        .limit(25)
        .all()
    )
    settings = get_settings()
    ai_usage = get_ai_usage_summary(
        db,
        ws.id,
        configured_model=settings.cerebras_model,
        cerebras_configured=bool(settings.cerebras_api_key.strip()),
    )
    return {
        "deals": [serialize_deal(d) for d in deals],
        "contacts": [serialize_contact(c) for c in contacts],
        "notes": [serialize_note(n) for n in notes],
        "followUps": [serialize_followup(f) for f in followups],
        "activities": [serialize_activity(a) for a in activities],
        "settings": _serialize_settings(ws),
        "aiUsage": ai_usage,
    }


@router.get("/settings", response_model=WorkspaceSettingsOut)
def get_workspace_settings(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> WorkspaceSettingsOut:
    ws = db.get(Workspace, current_user.workspace_id)
    assert ws is not None
    return _serialize_settings(ws)


@router.patch("/settings", response_model=WorkspaceSettingsOut)
def update_workspace_settings(
    payload: WorkspaceSettingsUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin_user),
) -> WorkspaceSettingsOut:
    ws = db.get(Workspace, current_user.workspace_id)
    assert ws is not None
    if payload.workspaceName is not None:
        ws.name = payload.workspaceName.strip()
    if payload.defaultOwner is not None:
        ws.default_owner = payload.defaultOwner.strip()
    if payload.currency is not None:
        ws.currency = payload.currency.strip().upper()
    if payload.requireWonLostConfirmation is not None:
        ws.require_won_lost_confirmation = payload.requireWonLostConfirmation
    if payload.requireNoteExtractionConfirmation is not None:
        ws.require_note_extraction_confirmation = payload.requireNoteExtractionConfirmation
    db.commit()
    db.refresh(ws)
    return _serialize_settings(ws)


@router.get("/activities", response_model=list[ActivityEventOut])
def list_activities(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[ActivityEventOut]:
    rows = (
        db.query(ActivityEvent)
        .filter(ActivityEvent.workspace_id == current_user.workspace_id)
        .order_by(ActivityEvent.created_at.desc())
        .limit(30)
        .all()
    )
    return [serialize_activity(r) for r in rows]


@router.get("/ai-usage", response_model=AiUsageSummaryOut)
def get_ai_usage(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> AiUsageSummaryOut:
    settings = get_settings()
    summary = get_ai_usage_summary(
        db,
        current_user.workspace_id,
        configured_model=settings.cerebras_model,
        cerebras_configured=bool(settings.cerebras_api_key.strip()),
    )
    return AiUsageSummaryOut(**summary)


@router.post("/reset-demo")
def reset_demo_data(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin_user),
) -> dict:
    """Admin-only reset restoring all 25 agency deals, contacts, notes, and follow-ups."""
    backend_root = Path(__file__).resolve().parent.parent.parent
    seed_dir = backend_root / "seed"
    if str(seed_dir) not in sys.path:
        sys.path.insert(0, str(seed_dir))
    from load_seed import seed_database  # type: ignore[import-not-found]

    result = seed_database(db, force_reset=True)
    return {"reset": True, **result}
