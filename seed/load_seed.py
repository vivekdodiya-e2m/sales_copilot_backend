"""Idempotent seed data loader for SalesPilot CRM & MCP Server.

Usage:
    python seed/load_seed.py               # Seed only if workspace/deals not yet populated
    python seed/load_seed.py --force-reset # Wipe CRM records and reload all 25 agency deals
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, timedelta
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy.orm import Session  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.models.orm import (  # noqa: E402
    ActivityEvent,
    AiUsageLog,
    Contact,
    Deal,
    DealNote,
    FollowUp,
    McpToken,
    McpToolConfig,
    PendingConfirmation,
    User,
    Workspace,
    utc_now,
)
from app.services.auth_service import hash_mcp_token, hash_password  # noqa: E402
from app.services.embedding_service import (  # noqa: E402
    build_deal_embedding_text,
    generate_embedding,
)

DEFAULT_WORKSPACE_ID = "ws-northstar-bd"
DEFAULT_USER_ID = "usr-ananya-admin"
MCP_TOOL_NAMES = (
    "search_deals",
    "get_pre_call_brief",
    "log_call_note",
    "list_due_followups",
    "update_deal_stage",
)


def _shift_date(days_delta: int) -> date:
    return date.today() + timedelta(days=days_delta)


def load_sample_json() -> dict:
    sample_path = Path(__file__).resolve().parent / "sample_data.json"
    with sample_path.open("r", encoding="utf-8") as fp:
        return json.load(fp)


def seed_database(db: Session, *, force_reset: bool = False) -> dict:
    """Populate PostgreSQL with realistic B2B agency seed data idempotently."""
    settings = get_settings()

    workspace = db.get(Workspace, DEFAULT_WORKSPACE_ID)
    if workspace is None:
        workspace = Workspace(
            id=DEFAULT_WORKSPACE_ID,
            name="Northstar BD Workspace",
            default_owner="Ananya Menon",
            currency="USD",
            mcp_server_enabled=True,
            require_won_lost_confirmation=True,
            require_note_extraction_confirmation=True,
        )
        db.add(workspace)
        db.flush()

    # Demo admin user (credentials come from env vars, never committed secrets)
    demo_user = db.query(User).filter(User.email == settings.demo_user_email).first()
    if demo_user is None:
        demo_user = User(
            id=DEFAULT_USER_ID,
            workspace_id=workspace.id,
            email=settings.demo_user_email,
            full_name="Ananya Menon",
            title="Head of BD",
            role="admin",
            password_hash=hash_password(settings.demo_user_password),
            is_active=True,
        )
        db.add(demo_user)
        db.flush()

    # Ensure all 4 MCP tool configs exist
    existing_tools = {
        row.tool_name
        for row in db.query(McpToolConfig).filter(McpToolConfig.workspace_id == workspace.id).all()
    }
    for tool_name in MCP_TOOL_NAMES:
        if tool_name not in existing_tools:
            db.add(
                McpToolConfig(
                    id=f"tool-{workspace.id}-{tool_name}",
                    workspace_id=workspace.id,
                    tool_name=tool_name,
                    enabled=True,
                )
            )
        elif force_reset:
            row = (
                db.query(McpToolConfig)
                .filter(
                    McpToolConfig.workspace_id == workspace.id,
                    McpToolConfig.tool_name == tool_name,
                )
                .first()
            )
            if row:
                row.enabled = True

    # Reset MCP tokens on force_reset so repeated CI tests against shared PostgreSQL stay isolated
    if force_reset:
        db.query(McpToken).filter(McpToken.workspace_id == workspace.id).delete()
        db.flush()

    # Ensure at least one active MCP Bearer token exists
    active_token = (
        db.query(McpToken)
        .filter(McpToken.workspace_id == workspace.id, McpToken.is_active.is_(True))
        .first()
    )
    if active_token is None:
        seed_raw = settings.default_mcp_token_seed
        seed_hash = hash_mcp_token(seed_raw)
        existing_seed_tok = (
            db.query(McpToken).filter(McpToken.token_hash == seed_hash).first()
        )
        if existing_seed_tok:
            existing_seed_tok.is_active = True
            existing_seed_tok.revoked_at = None
        else:
            db.add(
                McpToken(
                    id="tok-seed-default",
                    workspace_id=workspace.id,
                    label="Default Demo MCP Token",
                    token_hash=seed_hash,
                    token_prefix=seed_raw[:11],
                    token_last4=seed_raw[-4:],
                    is_active=True,
                    created_by_user_id=demo_user.id,
                )
            )

    existing_deal_count = db.query(Deal).filter(Deal.workspace_id == workspace.id).count()
    if existing_deal_count > 0 and not force_reset:
        db.commit()
        return {
            "seeded": False,
            "reason": "already_populated",
            "deals": existing_deal_count,
        }

    if force_reset:
        db.query(AiUsageLog).filter(AiUsageLog.workspace_id == workspace.id).delete()
        db.query(ActivityEvent).filter(ActivityEvent.workspace_id == workspace.id).delete()
        db.query(PendingConfirmation).filter(
            PendingConfirmation.workspace_id == workspace.id
        ).delete()
        db.query(FollowUp).filter(FollowUp.workspace_id == workspace.id).delete()
        db.query(DealNote).filter(DealNote.workspace_id == workspace.id).delete()
        db.query(Contact).filter(Contact.workspace_id == workspace.id).delete()
        db.query(Deal).filter(Deal.workspace_id == workspace.id).delete()
        workspace.mcp_server_enabled = True
        workspace.name = "Northstar BD Workspace"
        workspace.default_owner = "Ananya Menon"
        db.flush()

    data = load_sample_json()
    raw_deals = data["deals"]
    extra_contacts = data.get("extra_contacts", [])

    extra_by_deal: dict[str, list[dict]] = {}
    for ec in extra_contacts:
        extra_by_deal.setdefault(ec["dealId"], []).append(ec)

    note_counter = 4001
    followup_counter = 3001
    deal_count = 0
    contact_count = 0
    note_count = 0
    followup_count = 0

    # 1) Insert all Deals first and flush so child FKs (contacts, notes, follow-ups, activities)
    #    resolve cleanly under strict PostgreSQL foreign-key enforcement.
    for raw in raw_deals:
        contact_info = raw["contact"]
        deal_extras = extra_by_deal.get(raw["id"], [])
        all_contact_names = [contact_info["name"]] + [c["name"] for c in deal_extras]

        open_dates: list[date] = []
        for f in raw.get("followUps", []):
            if not f.get("completed", False):
                open_dates.append(_shift_date(int(f["dueDelta"])))
        next_fu = min(open_dates) if open_dates else None

        deal_embed_text = build_deal_embedding_text(
            agency_name=raw["agencyName"],
            vertical=raw["vertical"],
            location=raw["location"],
            summary=raw["summary"],
            contact_names=all_contact_names,
        )

        deal = Deal(
            id=raw["id"],
            workspace_id=workspace.id,
            agency_name=raw["agencyName"],
            website=raw["website"],
            vertical=raw["vertical"],
            team_size=raw["teamSize"],
            location=raw["location"],
            value=int(raw["value"]),
            stage=raw["stage"],
            priority=raw["priority"],
            primary_contact_id=contact_info["id"],
            owner=raw["owner"],
            created_at=_shift_date(-int(raw["createdDaysAgo"])),
            last_interaction_date=_shift_date(-int(raw["lastInteractionDaysAgo"])),
            next_followup_date=next_fu,
            summary=raw["summary"],
            closed_reason=raw.get("closedReason"),
            embedding=generate_embedding(deal_embed_text),
        )
        db.add(deal)
        deal_count += 1
    db.flush()

    # 2) Insert all primary + secondary Contacts and flush before FollowUps reference contact_id.
    for raw in raw_deals:
        contact_info = raw["contact"]
        db.add(
            Contact(
                id=contact_info["id"],
                workspace_id=workspace.id,
                deal_id=raw["id"],
                name=contact_info["name"],
                role=contact_info["role"],
                agency_name=raw["agencyName"],
                email=contact_info["email"],
                phone=contact_info["phone"],
                location=contact_info["location"],
                last_interaction_date=_shift_date(-int(raw["lastInteractionDaysAgo"])),
            )
        )
        contact_count += 1

    for ec in extra_contacts:
        db.add(
            Contact(
                id=ec["id"],
                workspace_id=workspace.id,
                deal_id=ec["dealId"],
                name=ec["name"],
                role=ec["role"],
                agency_name=ec["agencyName"],
                email=ec["email"],
                phone=ec["phone"],
                location=ec["location"],
                last_interaction_date=_shift_date(-int(ec.get("lastInteractionDaysAgo", 7))),
            )
        )
        contact_count += 1
    db.flush()

    # 3) Insert DealNotes and flush before FollowUps / ActivityEvents.
    for raw in raw_deals:
        contact_info = raw["contact"]
        for n in raw.get("notes", []):
            note_id = f"NT-{note_counter}"
            note_counter += 1
            extracted_items = [
                {
                    "id": f"{note_id}-EX-{idx + 1}",
                    "description": item["description"],
                    "dueDate": _shift_date(int(item["dueDelta"])).isoformat(),
                    "contactName": contact_info["name"],
                    "assignee": item.get("assignee") or raw["owner"],
                }
                for idx, item in enumerate(n.get("extracted", []))
            ]
            note_embed_text = f"{raw['agencyName']} {contact_info['name']} {n['content']}"
            note = DealNote(
                id=note_id,
                workspace_id=workspace.id,
                deal_id=raw["id"],
                date=_shift_date(-int(n["daysAgo"])),
                time=n.get("time", "09:00"),
                author=n["author"],
                source=n.get("source", "manual"),
                content=n["content"],
                extracted_action_items=extracted_items,
                embedding=generate_embedding(note_embed_text),
            )
            db.add(note)
            note_count += 1
    db.flush()

    # 4) Insert FollowUps (referencing deals + contacts).
    for raw in raw_deals:
        contact_info = raw["contact"]
        for f in raw.get("followUps", []):
            fu_id = f"FU-{followup_counter}"
            followup_counter += 1
            completed = bool(f.get("completed", False))
            completed_at = (
                _shift_date(-int(f["completedDaysAgo"]))
                if completed and f.get("completedDaysAgo") is not None
                else None
            )
            fu = FollowUp(
                id=fu_id,
                workspace_id=workspace.id,
                deal_id=raw["id"],
                contact_id=contact_info["id"],
                agency_name=raw["agencyName"],
                contact_name=contact_info["name"],
                description=f["description"],
                due_date=_shift_date(int(f["dueDelta"])),
                completed=completed,
                completed_at=completed_at,
                owner=raw["owner"],
                source=f.get("source", "manual"),
            )
            db.add(fu)
            followup_count += 1
    db.flush()

    # Seed initial activity events
    now = utc_now()
    seed_activities = [
        ActivityEvent(
            id="ACT-SEED-1",
            workspace_id=workspace.id,
            deal_id="DL-1017",
            title="Follow-up review confirmed via MCP",
            detail="Logged call note & 2 follow-ups for Summit Demand Agency (DL-1017).",
            category="confirmation",
            created_at=now - timedelta(hours=2),
        ),
        ActivityEvent(
            id="ACT-SEED-2",
            workspace_id=workspace.id,
            deal_id="DL-1012",
            title="Pre-call brief requested via MCP",
            detail="Claude Desktop called get_pre_call_brief for BrightWave Agency (DL-1012).",
            category="mcp",
            created_at=now - timedelta(days=1),
        ),
        ActivityEvent(
            id="ACT-SEED-3",
            workspace_id=workspace.id,
            deal_id="DL-1012",
            title="Proposal updated",
            detail="Updated next follow-up for BrightWave Agency (Rahul Mehta, DL-1012).",
            category="crm",
            created_at=now - timedelta(days=2),
        ),
    ]
    db.add_all(seed_activities)
    db.commit()

    return {
        "seeded": True,
        "deals": deal_count,
        "contacts": contact_count,
        "notes": note_count,
        "follow_ups": followup_count,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Load SalesPilot seed dataset into PostgreSQL.")
    parser.add_argument(
        "--force-reset",
        action="store_true",
        help="Wipe existing CRM data and reload the clean 25-deal dataset.",
    )
    args = parser.parse_args()

    db = SessionLocal()
    try:
        result = seed_database(db, force_reset=args.force_reset)
        print(f"Seed result: {json.dumps(result)}")
    finally:
        db.close()


if __name__ == "__main__":
    main()
