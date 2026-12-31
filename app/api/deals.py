from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.orm import Contact, DealNote, FollowUp, PendingConfirmation, User, Workspace
from app.models.schemas import (
    ConfirmNoteRequest,
    ConfirmNoteResponse,
    DealCreateRequest,
    DealDetailResponse,
    DealOut,
    DealStageUpdateRequest,
    DealUpdateRequest,
    ExtractedActionItemOut,
    ExtractNoteRequest,
    ExtractNoteResponse,
)
from app.services.ai_service import extract_followups_with_ai, generate_pre_call_talking_points
from app.services.auth_service import get_current_user
from app.services.crm_service import (
    build_pre_call_brief_facts,
    confirm_and_save_note,
    create_deal,
    get_deal_or_404,
    move_deal_stage,
    search_deals_hybrid,
    serialize_contact,
    serialize_deal,
    serialize_followup,
    serialize_note,
    update_deal,
)

router = APIRouter(prefix="/v1/deals", tags=["deals"])


@router.get("")
def list_deals(
    q: str | None = Query(default=None, max_length=200),
    stage: str | None = Query(default=None),
    priority: str | None = Query(default=None),
    contact: str | None = Query(default=None, max_length=160),
    semantic: bool = Query(default=True),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    results, duplicate_names = search_deals_hybrid(
        db,
        workspace_id=current_user.workspace_id,
        query=q,
        stage=stage,
        priority=priority,
        contact=contact,
        use_semantic=semantic,
    )
    items = [serialize_deal(deal, score) for deal, score in results]
    return {
        "count": len(items),
        "duplicateContactNames": duplicate_names,
        "deals": items,
    }


@router.post("", status_code=status.HTTP_201_CREATED)
def create_new_deal(
    payload: DealCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    workspace = db.get(Workspace, current_user.workspace_id)
    assert workspace is not None
    deal, contact = create_deal(
        db,
        workspace=workspace,
        payload=payload,
        created_by=current_user.full_name,
    )
    return {
        "deal": serialize_deal(deal),
        "primaryContact": serialize_contact(contact),
    }


@router.get("/{deal_id}", response_model=DealDetailResponse)
def get_deal_detail(
    deal_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> DealDetailResponse:
    deal = get_deal_or_404(db, current_user.workspace_id, deal_id)
    contacts = (
        db.query(Contact)
        .filter(Contact.deal_id == deal.id)
        .order_by(Contact.id.asc())
        .all()
    )
    notes = (
        db.query(DealNote)
        .filter(DealNote.deal_id == deal.id)
        .order_by(DealNote.date.desc(), DealNote.time.desc())
        .all()
    )
    followups = (
        db.query(FollowUp)
        .filter(FollowUp.deal_id == deal.id)
        .order_by(FollowUp.completed.asc(), FollowUp.due_date.asc())
        .all()
    )
    return DealDetailResponse(
        deal=serialize_deal(deal),
        contacts=[serialize_contact(c) for c in contacts],
        notes=[serialize_note(n) for n in notes],
        followUps=[serialize_followup(f) for f in followups],
    )


@router.patch("/{deal_id}", response_model=DealOut)
def patch_deal(
    deal_id: str,
    payload: DealUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> DealOut:
    deal = update_deal(
        db,
        workspace_id=current_user.workspace_id,
        deal_id=deal_id,
        payload=payload,
    )
    return serialize_deal(deal)


@router.patch("/{deal_id}/stage", response_model=DealOut)
def update_deal_stage(
    deal_id: str,
    payload: DealStageUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> DealOut:
    workspace = db.get(Workspace, current_user.workspace_id)
    assert workspace is not None
    deal = move_deal_stage(
        db,
        workspace=workspace,
        deal_id=deal_id,
        new_stage=payload.stage,
        closed_reason=payload.closedReason,
        confirmed=payload.confirmed,
        via_mcp=payload.viaMcp,
    )
    return serialize_deal(deal)


@router.post("/{deal_id}/notes/extract", response_model=ExtractNoteResponse)
async def extract_note_followups(
    deal_id: str,
    payload: ExtractNoteRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ExtractNoteResponse:
    deal = get_deal_or_404(db, current_user.workspace_id, deal_id)
    primary_contact = (
        db.get(Contact, deal.primary_contact_id) if deal.primary_contact_id else None
    )
    primary_name = primary_contact.name if primary_contact else "Primary Contact"

    result = await extract_followups_with_ai(
        db,
        workspace_id=current_user.workspace_id,
        deal_id=deal.id,
        agency_name=deal.agency_name,
        primary_contact_name=primary_name,
        deal_owner=deal.owner,
        note_content=payload.noteContent,
    )

    confirmation_id = f"CNF-{uuid.uuid4().hex[:10].upper()}"
    draft_items = [
        ExtractedActionItemOut(
            id=f"{confirmation_id}-ITEM-{idx + 1}",
            description=item.description,
            dueDate=item.due_date,
            contactName=item.contact_name,
            assignee=item.assignee,
            included=True,
        )
        for idx, item in enumerate(result["items"])
    ]

    staged = PendingConfirmation(
        id=confirmation_id,
        workspace_id=current_user.workspace_id,
        kind="call_note",
        deal_id=deal.id,
        source=payload.source,
        status="pending",
        extraction_mode=result["extraction_mode"],
        created_by=current_user.full_name,
        payload={
            "dealId": deal.id,
            "agencyName": deal.agency_name,
            "noteContent": payload.noteContent,
            "extractedItems": [item.model_dump() for item in draft_items],
        },
    )
    db.add(staged)
    db.commit()

    return ExtractNoteResponse(
        confirmationId=confirmation_id,
        dealId=deal.id,
        agencyName=deal.agency_name,
        persisted=False,
        extractionMode=result["extraction_mode"],
        model=result["model"],
        promptVersion=result["prompt_version"],
        latencyMs=result["latency_ms"],
        estimatedCostUsd=result["estimated_cost_usd"],
        warning=result["warning"],
        extractedItems=draft_items,
    )


@router.post("/{deal_id}/notes", response_model=ConfirmNoteResponse, status_code=status.HTTP_201_CREATED)
def confirm_save_deal_note(
    deal_id: str,
    payload: ConfirmNoteRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ConfirmNoteResponse:
    workspace = db.get(Workspace, current_user.workspace_id)
    assert workspace is not None
    note, created_fus, skipped_dups, deal = confirm_and_save_note(
        db,
        workspace=workspace,
        deal_id=deal_id,
        content=payload.content,
        author=payload.author or current_user.full_name,
        source=payload.source,
        confirmed_followups=payload.confirmedFollowUps,
        confirmation_id=payload.confirmationId,
    )
    return ConfirmNoteResponse(
        note=serialize_note(note),
        createdFollowUps=[serialize_followup(f) for f in created_fus],
        skippedDuplicates=skipped_dups,
        deal=serialize_deal(deal),
    )


@router.post("/{deal_id}/pre-call-brief")
async def generate_deal_pre_call_brief(
    deal_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    facts = build_pre_call_brief_facts(db, current_user.workspace_id, deal_id)
    ai_insights = await generate_pre_call_talking_points(
        db,
        workspace_id=current_user.workspace_id,
        deal_id=facts["deal_id"],
        brief_facts=facts,
    )
    return {**facts, "ai_insights": ai_insights}
