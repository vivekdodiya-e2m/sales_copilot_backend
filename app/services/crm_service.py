from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.orm import (
    ActivityEvent,
    AiUsageLog,
    Contact,
    Deal,
    DealNote,
    FollowUp,
    PendingConfirmation,
    Workspace,
    utc_now,
)
from app.models.schemas import (
    ActivityEventOut,
    ConfirmFollowUpInput,
    ContactCreateRequest,
    ContactOut,
    DealCreateRequest,
    DealNoteOut,
    DealOut,
    DealStage,
    DealUpdateRequest,
    FollowUpCreateRequest,
    FollowUpOut,
    FollowUpUpdateRequest,
)
from app.services.embedding_service import (
    build_deal_embedding_text,
    cosine_similarity,
    generate_embedding,
)


def classify_followup_status(item: FollowUp) -> str:
    if item.completed:
        return "completed"
    today = date.today()
    if item.due_date < today:
        return "overdue"
    if item.due_date == today:
        return "due_today"
    return "upcoming"


def format_activity_timestamp(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    now = utc_now()
    delta_days = (now.date() - dt.date()).days
    hm = dt.strftime("%H:%M")
    if delta_days == 0:
        return f"Today, {hm}"
    if delta_days == 1:
        return f"Yesterday, {hm}"
    if delta_days < 7:
        return f"{delta_days} days ago"
    return dt.strftime("%Y-%m-%d")


def serialize_deal(deal: Deal, similarity_score: float | None = None) -> DealOut:
    return DealOut(
        id=deal.id,
        agencyName=deal.agency_name,
        website=deal.website,
        vertical=deal.vertical,
        teamSize=deal.team_size,
        location=deal.location,
        value=deal.value,
        stage=deal.stage,  # type: ignore[arg-type]
        priority=deal.priority,  # type: ignore[arg-type]
        primaryContactId=deal.primary_contact_id or "",
        owner=deal.owner,
        createdAt=deal.created_at.isoformat(),
        lastInteractionDate=deal.last_interaction_date.isoformat(),
        nextFollowUpDate=deal.next_followup_date.isoformat() if deal.next_followup_date else None,
        summary=deal.summary,
        closedReason=deal.closed_reason,
        similarityScore=round(similarity_score, 4) if similarity_score is not None else None,
    )


def serialize_contact(c: Contact) -> ContactOut:
    return ContactOut(
        id=c.id,
        name=c.name,
        role=c.role,
        agencyName=c.agency_name,
        email=c.email,
        phone=c.phone,
        dealId=c.deal_id,
        lastInteractionDate=c.last_interaction_date.isoformat(),
        location=c.location,
    )


def serialize_note(n: DealNote) -> DealNoteOut:
    return DealNoteOut(
        id=n.id,
        dealId=n.deal_id,
        date=n.date.isoformat(),
        time=n.time,
        author=n.author,
        source=n.source,  # type: ignore[arg-type]
        content=n.content,
        extractedActionItems=n.extracted_action_items or [],
    )


def serialize_followup(f: FollowUp) -> FollowUpOut:
    return FollowUpOut(
        id=f.id,
        dealId=f.deal_id,
        agencyName=f.agency_name,
        contactId=f.contact_id or "",
        contactName=f.contact_name,
        description=f.description,
        dueDate=f.due_date.isoformat(),
        completed=f.completed,
        completedAt=f.completed_at.isoformat() if f.completed_at else None,
        owner=f.owner,
        sourceNoteId=f.source_note_id,
        source=f.source,  # type: ignore[arg-type]
    )


def serialize_activity(ev: ActivityEvent) -> ActivityEventOut:
    return ActivityEventOut(
        id=ev.id,
        timestamp=format_activity_timestamp(ev.created_at),
        title=ev.title,
        detail=ev.detail,
        dealId=ev.deal_id,
        category=ev.category,  # type: ignore[arg-type]
    )


def next_prefixed_id(db: Session, model: type, prefix: str, start: int) -> str:
    rows = db.query(model.id).filter(model.id.like(f"{prefix}-%")).all()
    max_num = start - 1
    for (rid,) in rows:
        tail = rid.removeprefix(f"{prefix}-")
        if tail.isdigit():
            max_num = max(max_num, int(tail))
    return f"{prefix}-{max_num + 1}"


def push_activity(
    db: Session,
    *,
    workspace_id: str,
    title: str,
    detail: str,
    category: str = "crm",
    deal_id: str | None = None,
) -> ActivityEvent:
    ev = ActivityEvent(
        id=f"ACT-{uuid.uuid4().hex[:10].upper()}",
        workspace_id=workspace_id,
        deal_id=deal_id,
        title=title[:200],
        detail=detail,
        category=category,
    )
    db.add(ev)
    return ev


def recalc_next_followup(db: Session, deal_id: str) -> date | None:
    earliest = (
        db.query(func.min(FollowUp.due_date))
        .filter(FollowUp.deal_id == deal_id, FollowUp.completed.is_(False))
        .scalar()
    )
    deal = db.get(Deal, deal_id)
    if deal:
        deal.next_followup_date = earliest
    return earliest


def get_deal_or_404(db: Session, workspace_id: str, deal_id: str) -> Deal:
    cleaned = deal_id.strip().upper()
    deal = (
        db.query(Deal)
        .filter(Deal.workspace_id == workspace_id, Deal.id == cleaned)
        .first()
    )
    if not deal:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Deal '{deal_id}' not found.",
        )
    return deal


def search_deals_hybrid(
    db: Session,
    *,
    workspace_id: str,
    query: str | None = None,
    stage: str | None = None,
    priority: str | None = None,
    contact: str | None = None,
    use_semantic: bool = True,
) -> tuple[list[tuple[Deal, float | None]], list[str]]:
    """
    Search deals combining exact/lexical filtering with pgvector cosine similarity
    (deals + deal_notes embeddings) and duplicate contact name detection.
    """
    q_deals = db.query(Deal).filter(Deal.workspace_id == workspace_id)

    if stage and stage.lower() != "all":
        stage_lower = stage.lower().strip()
        if stage_lower == "won_lost":
            q_deals = q_deals.filter(Deal.stage.in_(["won", "lost"]))
        else:
            q_deals = q_deals.filter(Deal.stage == stage_lower)

    if priority and priority.lower() != "all":
        q_deals = q_deals.filter(Deal.priority == priority.lower().strip())

    deals = q_deals.order_by(Deal.id.asc()).all()
    contacts = db.query(Contact).filter(Contact.workspace_id == workspace_id).all()
    contacts_by_deal: dict[str, list[Contact]] = {}
    contact_by_id: dict[str, Contact] = {}
    for c in contacts:
        contacts_by_deal.setdefault(c.deal_id, []).append(c)
        contact_by_id[c.id] = c

    # Contact filter (strictly scoped by deal)
    if contact and contact.strip():
        c_term = contact.strip().lower()
        deals = [
            d
            for d in deals
            if any(
                c_term in c.name.lower() or c_term in c.email.lower()
                for c in contacts_by_deal.get(d.id, [])
            )
        ]

    query_clean = (query or "").strip()
    scored_results: list[tuple[Deal, float | None]] = []

    if query_clean:
        q_lower = query_clean.lower()
        query_vec = generate_embedding(query_clean) if use_semantic else None

        # Compute pgvector similarity via SQL on Postgres, or Python cosine on SQLite tests
        vector_scores: dict[str, float] = {}
        if use_semantic and query_vec is not None and deals:
            dialect = db.bind.dialect.name if db.bind else "sqlite"
            deal_ids = [d.id for d in deals]
            if dialect == "postgresql":
                deal_rows = (
                    db.query(
                        Deal.id,
                        (1 - Deal.embedding.cosine_distance(query_vec)).label("sim"),
                    )
                    .filter(Deal.id.in_(deal_ids), Deal.embedding.is_not(None))
                    .all()
                )
                for did, sim in deal_rows:
                    if sim is not None:
                        vector_scores[did] = max(vector_scores.get(did, 0.0), float(sim))

                note_rows = (
                    db.query(
                        DealNote.deal_id,
                        func.max(1 - DealNote.embedding.cosine_distance(query_vec)).label("sim"),
                    )
                    .filter(DealNote.deal_id.in_(deal_ids), DealNote.embedding.is_not(None))
                    .group_by(DealNote.deal_id)
                    .all()
                )
                for did, sim in note_rows:
                    if sim is not None:
                        vector_scores[did] = max(vector_scores.get(did, 0.0), float(sim))
            else:
                notes_by_deal: dict[str, list[DealNote]] = {}
                for n in (
                    db.query(DealNote)
                    .filter(DealNote.deal_id.in_(deal_ids))
                    .all()
                ):
                    notes_by_deal.setdefault(n.deal_id, []).append(n)
                for d in deals:
                    best = cosine_similarity(d.embedding, query_vec)
                    for n in notes_by_deal.get(d.id, []):
                        best = max(best, cosine_similarity(n.embedding, query_vec))
                    vector_scores[d.id] = best

        for deal in deals:
            deal_contacts = contacts_by_deal.get(deal.id, [])
            haystack = " ".join(
                [
                    deal.id,
                    deal.agency_name,
                    deal.vertical,
                    deal.location,
                    deal.owner,
                    deal.summary,
                    " ".join(f"{c.name} {c.email}" for c in deal_contacts),
                ]
            ).lower()
            lexical_hit = q_lower in haystack
            sim_score = vector_scores.get(deal.id, 0.0)

            if lexical_hit:
                # Boost lexical hits above pure semantic matches
                scored_results.append((deal, max(sim_score, 0.85)))
            elif use_semantic and sim_score >= 0.20:
                scored_results.append((deal, sim_score))

        scored_results.sort(key=lambda pair: (-(pair[1] or 0.0), pair[0].id))
    else:
        scored_results = [(d, None) for d in deals]

    # Detect duplicate primary contact names across returned deals for disambiguation
    name_counts: dict[str, int] = {}
    for deal, _ in scored_results:
        pc = contact_by_id.get(deal.primary_contact_id or "")
        if pc:
            name_counts[pc.name] = name_counts.get(pc.name, 0) + 1
    duplicate_names = sorted(name for name, count in name_counts.items() if count > 1)

    return scored_results, duplicate_names


def create_deal(
    db: Session,
    *,
    workspace: Workspace,
    payload: DealCreateRequest,
    created_by: str,
) -> tuple[Deal, Contact]:
    today = date.today()
    deal_id = next_prefixed_id(db, Deal, "DL", 1001)
    contact_id = next_prefixed_id(db, Contact, "CT", 2001)
    owner = (payload.owner or workspace.default_owner).strip()

    embed_text = build_deal_embedding_text(
        agency_name=payload.agencyName,
        vertical=payload.vertical,
        location=payload.location,
        summary=payload.summary,
        contact_names=[payload.contactName],
    )
    deal = Deal(
        id=deal_id,
        workspace_id=workspace.id,
        agency_name=payload.agencyName.strip(),
        website=payload.website.strip(),
        vertical=payload.vertical.strip(),
        team_size=payload.teamSize.strip(),
        location=payload.location.strip(),
        value=payload.value,
        stage=payload.stage,
        priority=payload.priority,
        primary_contact_id=contact_id,
        owner=owner,
        created_at=today,
        last_interaction_date=today,
        next_followup_date=None,
        summary=payload.summary.strip(),
        embedding=generate_embedding(embed_text),
    )
    db.add(deal)
    db.flush()

    contact = Contact(
        id=contact_id,
        workspace_id=workspace.id,
        deal_id=deal.id,
        name=payload.contactName.strip(),
        role=payload.contactRole.strip(),
        agency_name=deal.agency_name,
        email=str(payload.contactEmail).lower(),
        phone=payload.contactPhone.strip(),
        location=deal.location,
        last_interaction_date=today,
    )
    db.add(contact)

    push_activity(
        db,
        workspace_id=workspace.id,
        deal_id=deal.id,
        title=f"Created deal {deal.agency_name}",
        detail=f"{created_by} added {deal.agency_name} ({deal.id}) in {deal.stage} stage (${deal.value:,}).",
        category="crm",
    )
    db.commit()
    db.refresh(deal)
    db.refresh(contact)
    return deal, contact


def update_deal(
    db: Session,
    *,
    workspace_id: str,
    deal_id: str,
    payload: DealUpdateRequest,
) -> Deal:
    deal = get_deal_or_404(db, workspace_id, deal_id)
    data = payload.model_dump(exclude_unset=True)

    field_map = {
        "agencyName": "agency_name",
        "website": "website",
        "vertical": "vertical",
        "teamSize": "team_size",
        "location": "location",
        "value": "value",
        "priority": "priority",
        "owner": "owner",
        "nextFollowUpDate": "next_followup_date",
        "summary": "summary",
    }
    for api_key, orm_key in field_map.items():
        if api_key in data:
            val = data[api_key]
            if isinstance(val, str):
                val = val.strip()
            setattr(deal, orm_key, val)

    if "agencyName" in data and data["agencyName"]:
        new_agency = data["agencyName"].strip()
        db.query(Contact).filter(Contact.deal_id == deal.id).update({"agency_name": new_agency})
        db.query(FollowUp).filter(FollowUp.deal_id == deal.id).update({"agency_name": new_agency})

    contact_names = [
        c.name for c in db.query(Contact).filter(Contact.deal_id == deal.id).all()
    ]
    deal.embedding = generate_embedding(
        build_deal_embedding_text(
            agency_name=deal.agency_name,
            vertical=deal.vertical,
            location=deal.location,
            summary=deal.summary,
            contact_names=contact_names,
        )
    )
    db.commit()
    db.refresh(deal)
    return deal


def move_deal_stage(
    db: Session,
    *,
    workspace: Workspace,
    deal_id: str,
    new_stage: DealStage,
    closed_reason: str | None = None,
    confirmed: bool = False,
    via_mcp: bool = False,
) -> Deal:
    deal = get_deal_or_404(db, workspace.id, deal_id)
    old_stage = deal.stage

    if (
        new_stage in ("won", "lost")
        and workspace.require_won_lost_confirmation
        and not confirmed
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "CONFIRMATION_REQUIRED",
                "message": (
                    f"Closing deal {deal.id} ({deal.agency_name}) as {new_stage.upper()} "
                    "requires explicit confirmation (confirmed=true)."
                ),
                "dealId": deal.id,
                "agencyName": deal.agency_name,
                "currentStage": old_stage,
                "proposedStage": new_stage,
            },
        )

    deal.stage = new_stage
    deal.last_interaction_date = date.today()
    if new_stage in ("won", "lost"):
        deal.closed_reason = (closed_reason or "").strip() or deal.closed_reason
    else:
        deal.closed_reason = None

    title = (
        f"Confirmed MCP stage change ({new_stage.upper()})"
        if via_mcp
        else f"Deal moved to {new_stage.capitalize()}"
    )
    push_activity(
        db,
        workspace_id=workspace.id,
        deal_id=deal.id,
        title=title,
        detail=f"{deal.agency_name} ({deal.id}) moved from {old_stage} to {new_stage}.",
        category="confirmation" if new_stage in ("won", "lost") else "crm",
    )
    db.commit()
    db.refresh(deal)
    return deal


def confirm_and_save_note(
    db: Session,
    *,
    workspace: Workspace,
    deal_id: str,
    content: str,
    author: str | None,
    source: str,
    confirmed_followups: list[ConfirmFollowUpInput],
    confirmation_id: str | None = None,
) -> tuple[DealNote, list[FollowUp], int, Deal]:
    """
    Atomically persist a human-confirmed call note (with pgvector embedding) and
    its confirmed follow-ups, deduplicating identical open tasks.
    """
    deal = get_deal_or_404(db, workspace.id, deal_id)
    primary_contact = (
        db.get(Contact, deal.primary_contact_id) if deal.primary_contact_id else None
    )
    today = date.today()
    now = utc_now()
    note_id = next_prefixed_id(db, DealNote, "NT", 4001)

    included_inputs = [
        item for item in confirmed_followups if item.included and item.description.strip()
    ]

    extracted_snapshot: list[dict[str, Any]] = []
    for idx, item in enumerate(included_inputs):
        extracted_snapshot.append(
            {
                "id": f"{note_id}-EX-{idx + 1}",
                "description": " ".join(item.description.strip().split()),
                "dueDate": item.dueDate,
                "contactName": (item.contactName.strip() or (primary_contact.name if primary_contact else "Primary Contact")),
                "assignee": (item.assignee.strip() or deal.owner or workspace.default_owner),
            }
        )

    note_embed_text = f"{deal.agency_name} {primary_contact.name if primary_contact else ''} {content}"
    note = DealNote(
        id=note_id,
        workspace_id=workspace.id,
        deal_id=deal.id,
        date=today,
        time=now.strftime("%H:%M"),
        author=(author or workspace.default_owner).strip(),
        source=source,
        content=content.strip(),
        extracted_action_items=extracted_snapshot,
        embedding=generate_embedding(note_embed_text),
    )
    db.add(note)
    db.flush()

    existing_open_keys = {
        (f.description.strip().lower(), f.due_date.isoformat())
        for f in db.query(FollowUp)
        .filter(FollowUp.deal_id == deal.id, FollowUp.completed.is_(False))
        .all()
    }

    created_followups: list[FollowUp] = []
    skipped_duplicates = 0
    for item in extracted_snapshot:
        key = (item["description"].lower(), item["dueDate"])
        if key in existing_open_keys:
            skipped_duplicates += 1
            continue
        existing_open_keys.add(key)

        fu_id = next_prefixed_id(db, FollowUp, "FU", 3001)
        try:
            due_d = date.fromisoformat(item["dueDate"])
        except ValueError:
            due_d = today

        fu = FollowUp(
            id=fu_id,
            workspace_id=workspace.id,
            deal_id=deal.id,
            contact_id=primary_contact.id if primary_contact else None,
            agency_name=deal.agency_name,
            contact_name=item["contactName"],
            description=item["description"],
            due_date=due_d,
            completed=False,
            owner=item["assignee"],
            source_note_id=note.id,
            source="mcp_claude" if source == "mcp_claude" else "ai_extracted",
        )
        db.add(fu)
        db.flush()
        created_followups.append(fu)

    deal.last_interaction_date = today
    if primary_contact:
        primary_contact.last_interaction_date = today
    recalc_next_followup(db, deal.id)

    if confirmation_id:
        pending = (
            db.query(PendingConfirmation)
            .filter(
                PendingConfirmation.id == confirmation_id,
                PendingConfirmation.workspace_id == workspace.id,
            )
            .first()
        )
        if pending and pending.status == "pending":
            pending.status = "confirmed"
            pending.resolved_at = utc_now()

    push_activity(
        db,
        workspace_id=workspace.id,
        deal_id=deal.id,
        title=(
            "Confirmed call note via Claude MCP"
            if source == "mcp_claude"
            else "Saved call note & confirmed follow-ups"
        ),
        detail=(
            f"{deal.agency_name} ({deal.id}): saved {note.id} with "
            f"{len(created_followups)} follow-up(s)."
        ),
        category="confirmation",
    )

    db.commit()
    db.refresh(note)
    db.refresh(deal)
    for fu in created_followups:
        db.refresh(fu)
    return note, created_followups, skipped_duplicates, deal


def create_contact(
    db: Session,
    *,
    workspace_id: str,
    payload: ContactCreateRequest,
) -> Contact:
    deal = get_deal_or_404(db, workspace_id, payload.dealId)
    existing = (
        db.query(Contact)
        .filter(
            Contact.workspace_id == workspace_id,
            Contact.deal_id == deal.id,
            func.lower(Contact.email) == str(payload.email).lower(),
        )
        .first()
    )
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Contact with email {payload.email} already exists on deal {deal.id}.",
        )

    contact = Contact(
        id=next_prefixed_id(db, Contact, "CT", 2001),
        workspace_id=workspace_id,
        deal_id=deal.id,
        name=payload.name,
        role=payload.role,
        agency_name=deal.agency_name,
        email=str(payload.email).lower(),
        phone=payload.phone,
        location=payload.location or deal.location,
        last_interaction_date=date.today(),
    )
    db.add(contact)
    db.commit()
    db.refresh(contact)
    return contact


def create_manual_followup(
    db: Session,
    *,
    workspace_id: str,
    payload: FollowUpCreateRequest,
) -> FollowUp:
    deal = get_deal_or_404(db, workspace_id, payload.dealId)
    contact = db.get(Contact, deal.primary_contact_id) if deal.primary_contact_id else None

    duplicate = (
        db.query(FollowUp)
        .filter(
            FollowUp.deal_id == deal.id,
            FollowUp.completed.is_(False),
            FollowUp.due_date == payload.dueDate,
            func.lower(FollowUp.description) == payload.description.lower(),
        )
        .first()
    )
    if duplicate:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An identical open follow-up already exists for this deal and due date.",
        )

    fu = FollowUp(
        id=next_prefixed_id(db, FollowUp, "FU", 3001),
        workspace_id=workspace_id,
        deal_id=deal.id,
        contact_id=contact.id if contact else None,
        agency_name=deal.agency_name,
        contact_name=contact.name if contact else "Primary Contact",
        description=payload.description,
        due_date=payload.dueDate,
        completed=False,
        owner=(payload.owner or deal.owner).strip(),
        source="manual",
    )
    db.add(fu)
    db.flush()
    recalc_next_followup(db, deal.id)
    db.commit()
    db.refresh(fu)
    return fu


def update_followup(
    db: Session,
    *,
    workspace_id: str,
    followup_id: str,
    payload: FollowUpUpdateRequest,
) -> FollowUp:
    fu = (
        db.query(FollowUp)
        .filter(FollowUp.workspace_id == workspace_id, FollowUp.id == followup_id)
        .first()
    )
    if not fu:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Follow-up '{followup_id}' not found.",
        )

    if payload.completed is not None:
        fu.completed = payload.completed
        fu.completed_at = date.today() if payload.completed else None
    if payload.description is not None:
        fu.description = " ".join(payload.description.strip().split())
    if payload.dueDate is not None:
        fu.due_date = payload.dueDate

    db.flush()
    recalc_next_followup(db, fu.deal_id)
    db.commit()
    db.refresh(fu)
    return fu


def build_pre_call_brief_facts(db: Session, workspace_id: str, deal_id: str) -> dict[str, Any]:
    """Deterministic CRM assembly for pre-call briefs (zero hallucination possible)."""
    deal = get_deal_or_404(db, workspace_id, deal_id)
    primary_contact = (
        db.get(Contact, deal.primary_contact_id) if deal.primary_contact_id else None
    )
    recent_notes = (
        db.query(DealNote)
        .filter(DealNote.deal_id == deal.id)
        .order_by(DealNote.date.desc(), DealNote.time.desc())
        .limit(5)
        .all()
    )
    open_followups = (
        db.query(FollowUp)
        .filter(FollowUp.deal_id == deal.id, FollowUp.completed.is_(False))
        .order_by(FollowUp.due_date.asc())
        .all()
    )

    return {
        "deal_id": deal.id,
        "agency": deal.agency_name,
        "vertical": deal.vertical,
        "location": deal.location,
        "stage": deal.stage,
        "value_usd": deal.value,
        "priority": deal.priority,
        "owner": deal.owner,
        "summary": deal.summary,
        "primary_contact": (
            {
                "contact_id": primary_contact.id,
                "name": primary_contact.name,
                "role": primary_contact.role,
                "email": primary_contact.email,
                "phone": primary_contact.phone,
            }
            if primary_contact
            else None
        ),
        "outstanding_followups": [
            {
                "followup_id": f.id,
                "description": f.description,
                "due_date": f.due_date.isoformat(),
                "status": classify_followup_status(f),
            }
            for f in open_followups
        ],
        "recent_notes": [
            {
                "note_id": n.id,
                "date": n.date.isoformat(),
                "author": n.author,
                "source": n.source,
                "content": n.content,
            }
            for n in recent_notes
        ],
    }


def get_ai_usage_summary(db: Session, workspace_id: str, configured_model: str, cerebras_configured: bool) -> dict[str, Any]:
    rows = db.query(AiUsageLog).filter(AiUsageLog.workspace_id == workspace_id).all()
    total_calls = len(rows)
    cerebras_calls = sum(1 for r in rows if r.provider == "cerebras")
    fallback_calls = sum(1 for r in rows if r.provider == "fallback")
    total_tokens = sum(r.total_tokens for r in rows)
    total_cost = round(sum(r.estimated_cost_usd for r in rows), 6)
    avg_latency = int(sum(r.latency_ms for r in rows) / total_calls) if total_calls else 0
    return {
        "totalCalls": total_calls,
        "cerebrasCalls": cerebras_calls,
        "fallbackCalls": fallback_calls,
        "totalTokens": total_tokens,
        "totalEstimatedCostUsd": total_cost,
        "avgLatencyMs": avg_latency,
        "configuredModel": configured_model,
        "cerebrasConfigured": cerebras_configured,
    }
