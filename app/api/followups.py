from __future__ import annotations

from datetime import date, timedelta

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.orm import FollowUp, User
from app.models.schemas import FollowUpCreateRequest, FollowUpOut, FollowUpUpdateRequest
from app.services.auth_service import get_current_user
from app.services.crm_service import (
    classify_followup_status,
    create_manual_followup,
    serialize_followup,
    update_followup,
)

router = APIRouter(prefix="/v1/followups", tags=["followups"])


@router.get("")
def list_followups(
    status_filter: str = Query(default="all", alias="status"),
    date_range: str = Query(default="all"),
    q: str | None = Query(default=None, max_length=200),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    rows = (
        db.query(FollowUp)
        .filter(FollowUp.workspace_id == current_user.workspace_id)
        .order_by(FollowUp.due_date.asc(), FollowUp.id.asc())
        .all()
    )

    counts = {"open": 0, "overdue": 0, "due_today": 0, "upcoming": 0, "completed": 0}
    for row in rows:
        cat = classify_followup_status(row)
        counts[cat] += 1
        if cat != "completed":
            counts["open"] += 1

    today = date.today()
    filtered: list[FollowUp] = []
    for row in rows:
        cat = classify_followup_status(row)
        st = status_filter.lower().strip()
        if st == "open" and row.completed:
            continue
        if st in ("overdue", "due_today", "upcoming", "completed") and cat != st:
            continue

        dr = date_range.lower().strip()
        if dr == "overdue" and not (row.due_date < today and not row.completed):
            continue
        if dr == "today" and row.due_date != today:
            continue
        if dr == "next_7_days" and not (today <= row.due_date <= today + timedelta(days=7)):
            continue
        if dr == "next_14_days" and not (today <= row.due_date <= today + timedelta(days=14)):
            continue

        if q and q.strip():
            hay = f"{row.description} {row.agency_name} {row.contact_name} {row.deal_id}".lower()
            if q.strip().lower() not in hay:
                continue

        filtered.append(row)

    return {
        "count": len(filtered),
        "summary": counts,
        "followUps": [serialize_followup(f) for f in filtered],
    }


@router.post("", response_model=FollowUpOut, status_code=status.HTTP_201_CREATED)
def add_followup(
    payload: FollowUpCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> FollowUpOut:
    fu = create_manual_followup(
        db,
        workspace_id=current_user.workspace_id,
        payload=payload,
    )
    return serialize_followup(fu)


@router.patch("/{followup_id}", response_model=FollowUpOut)
def patch_followup(
    followup_id: str,
    payload: FollowUpUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> FollowUpOut:
    fu = update_followup(
        db,
        workspace_id=current_user.workspace_id,
        followup_id=followup_id,
        payload=payload,
    )
    return serialize_followup(fu)
