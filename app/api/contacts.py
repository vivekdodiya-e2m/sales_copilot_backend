from __future__ import annotations

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.orm import Contact, User
from app.models.schemas import ContactCreateRequest, ContactOut
from app.services.auth_service import get_current_user
from app.services.crm_service import create_contact, serialize_contact

router = APIRouter(prefix="/v1/contacts", tags=["contacts"])


@router.get("")
def list_contacts(
    q: str | None = Query(default=None, max_length=200),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    rows = (
        db.query(Contact)
        .filter(Contact.workspace_id == current_user.workspace_id)
        .order_by(Contact.name.asc(), Contact.agency_name.asc())
        .all()
    )

    name_counts: dict[str, int] = {}
    for c in rows:
        key = c.name.strip().lower()
        name_counts[key] = name_counts.get(key, 0) + 1

    if q and q.strip():
        needle = q.strip().lower()
        rows = [
            c
            for c in rows
            if (
                needle in c.name.lower()
                or needle in c.agency_name.lower()
                or needle in c.email.lower()
                or needle in c.phone.lower()
                or needle in c.deal_id.lower()
            )
        ]

    duplicate_names = sorted({c.name for c in rows if name_counts.get(c.name.strip().lower(), 0) > 1})
    return {
        "count": len(rows),
        "duplicateNames": duplicate_names,
        "contacts": [serialize_contact(c) for c in rows],
    }


@router.post("", response_model=ContactOut, status_code=status.HTTP_201_CREATED)
def add_contact(
    payload: ContactCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ContactOut:
    contact = create_contact(
        db,
        workspace_id=current_user.workspace_id,
        payload=payload,
    )
    return serialize_contact(contact)
