from __future__ import annotations

import json
import time
import uuid
from datetime import date, timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.models.orm import Contact, FollowUp, McpToolConfig, PendingConfirmation, Workspace
from app.services.ai_service import extract_followups_with_ai, generate_pre_call_talking_points
from app.services.crm_service import (
    build_pre_call_brief_facts,
    classify_followup_status,
    get_deal_or_404,
    move_deal_stage,
    push_activity,
    search_deals_hybrid,
)

MCP_PROTOCOL_VERSION = "2025-03-26"

MCP_TOOL_CATALOG: list[dict[str, Any]] = [
    {
        "name": "search_deals",
        "description": (
            "Search deals by agency, contact, stage, or semantic note/summary keywords using "
            "PostgreSQL + pgvector hybrid search."
        ),
        "classification": "Read",
        "requiresConfirmation": False,
        "parameters": [
            {
                "name": "query",
                "label": "Search query",
                "type": "string",
                "required": False,
                "description": "Free-text or semantic query matched against agency name, vertical, summary, notes, or deal ID.",
                "example": "BrightWave",
            },
            {
                "name": "stage",
                "label": "Stage",
                "type": "enum (lead | qualified | proposal | negotiation | won | lost)",
                "required": False,
                "description": "Filter matching deals by pipeline stage.",
                "example": "proposal",
            },
            {
                "name": "contact",
                "label": "Contact",
                "type": "string",
                "required": False,
                "description": (
                    "Filter by contact name or email. Duplicate names across agencies return distinct "
                    "records with unique deal_id and agency fields."
                ),
                "example": "Rahul Mehta",
            },
        ],
        "inputSchema": {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Search query matching agency name, deal ID, summary, or notes.",
                },
                "stage": {
                    "type": "string",
                    "enum": ["lead", "qualified", "proposal", "negotiation", "won", "lost"],
                    "description": "Optional sales stage filter.",
                },
                "contact": {
                    "type": "string",
                    "description": "Optional contact name or email filter.",
                },
            },
        },
        "exampleResponse": {
            "count": 2,
            "disambiguation_notice": (
                'Identical contact name(s) detected across separate agencies (Rahul Mehta). '
                "Always reference unique deal_id and agency before taking action."
            ),
            "deals": [
                {
                    "deal_id": "DL-1012",
                    "agency": "BrightWave Agency",
                    "stage": "proposal",
                    "value_usd": 64000,
                    "primary_contact": {
                        "contact_id": "CT-2012",
                        "name": "Rahul Mehta",
                        "role": "Managing Director",
                        "email": "rahul.mehta@brightwaveagency.com",
                    },
                },
                {
                    "deal_id": "DL-1007",
                    "agency": "PixelCraft Studio",
                    "stage": "qualified",
                    "value_usd": 46000,
                    "primary_contact": {
                        "contact_id": "CT-2007",
                        "name": "Rahul Mehta",
                        "role": "Co-Founder & Head of Delivery",
                        "email": "rahul@pixelcraftstudio.io",
                    },
                },
            ],
        },
    },
    {
        "name": "get_pre_call_brief",
        "description": (
            "Retrieve a consolidated pre-call brief for a specific deal, including previous notes, "
            "contact details, outstanding follow-ups, and AI-synthesized talking points."
        ),
        "classification": "Read",
        "requiresConfirmation": False,
        "parameters": [
            {
                "name": "deal_id",
                "label": "Deal ID",
                "type": "string",
                "required": True,
                "description": "Unique identifier of the target deal (e.g. DL-1012).",
                "example": "DL-1012",
            }
        ],
        "inputSchema": {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "type": "object",
            "required": ["deal_id"],
            "additionalProperties": False,
            "properties": {
                "deal_id": {
                    "type": "string",
                    "pattern": "^DL-[0-9]+$",
                    "description": "Unique SalesPilot deal identifier.",
                }
            },
        },
        "exampleResponse": {
            "deal_id": "DL-1012",
            "agency": "BrightWave Agency",
            "stage": "proposal",
            "value_usd": 64000,
            "outstanding_followups": [],
            "recent_notes": [],
            "ai_insights": {
                "mode": "groq",
                "executive_summary": "BrightWave Agency is in proposal stage with pricing approved in principle.",
                "talking_points": ["Review MSA redlines", "Confirm MCP token rotation flow"],
                "risk_flags": ["Security & data retention addendum is overdue"],
            },
        },
    },
    {
        "name": "log_call_note",
        "description": (
            "Stage a plain-English call note and extract potential follow-ups and due dates "
            "for explicit human confirmation before saving to PostgreSQL."
        ),
        "classification": "Write",
        "requiresConfirmation": True,
        "parameters": [
            {
                "name": "deal_id",
                "label": "Deal ID",
                "type": "string",
                "required": True,
                "description": "Unique identifier of the deal receiving the call note.",
                "example": "DL-1012",
            },
            {
                "name": "note_content",
                "label": "Note content",
                "type": "string",
                "required": True,
                "description": "Plain-English summary of the sales conversation.",
                "example": (
                    "Spoke with Rahul Mehta at BrightWave Agency. Legal signed off on DPA; "
                    "send final order form tomorrow and check in next Wednesday on kickoff."
                ),
            },
        ],
        "inputSchema": {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "type": "object",
            "required": ["deal_id", "note_content"],
            "additionalProperties": False,
            "properties": {
                "deal_id": {
                    "type": "string",
                    "pattern": "^DL-[0-9]+$",
                    "description": "Unique SalesPilot deal identifier.",
                },
                "note_content": {
                    "type": "string",
                    "minLength": 5,
                    "maxLength": 10000,
                    "description": "Plain-English call notes from the conversation.",
                },
            },
        },
        "exampleResponse": {
            "status": "confirmation_required",
            "persisted": False,
            "confirmation_id": "CNF-9A1B2C3D4E",
            "deal_id": "DL-1012",
            "agency": "BrightWave Agency",
            "extracted_followups": [
                {
                    "description": "Send final order form to Rahul Mehta",
                    "suggested_due_date": "2026-12-31",
                    "associated_contact": "Rahul Mehta (BrightWave Agency)",
                    "owner": "Ananya Menon",
                }
            ],
        },
    },
    {
        "name": "list_due_followups",
        "description": "Retrieve overdue, due-today, upcoming, or completed follow-ups.",
        "classification": "Read",
        "requiresConfirmation": False,
        "parameters": [
            {
                "name": "date_range",
                "label": "Date range",
                "type": "enum (all | overdue | today | next_7_days | next_14_days)",
                "required": False,
                "description": "Time window for filtering due follow-ups.",
                "example": "next_7_days",
            },
            {
                "name": "status",
                "label": "Status",
                "type": "enum (open | overdue | due_today | upcoming | completed)",
                "required": False,
                "description": "Filter follow-ups by completion or urgency status.",
                "example": "overdue",
            },
        ],
        "inputSchema": {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "date_range": {
                    "type": "string",
                    "enum": ["all", "overdue", "today", "next_7_days", "next_14_days"],
                    "default": "all",
                    "description": "Date window filter for returned follow-ups.",
                },
                "status": {
                    "type": "string",
                    "enum": ["open", "overdue", "due_today", "upcoming", "completed"],
                    "default": "open",
                    "description": "Follow-up status filter.",
                },
            },
        },
        "exampleResponse": {
            "count": 1,
            "summary": {"overdue": 1, "due_today": 0, "upcoming": 0},
            "followups": [
                {
                    "followup_id": "FU-3013",
                    "deal_id": "DL-1012",
                    "agency": "BrightWave Agency",
                    "contact": "Rahul Mehta",
                    "description": "Review security & data retention addendum with BrightWave legal",
                    "due_date": "2026-12-27",
                    "status": "overdue",
                }
            ],
        },
    },
    {
        "name": "update_deal_stage",
        "description": (
            "Move a deal to a new pipeline stage. Moving a deal to Won or Lost NEVER persists "
            "immediately — it stages an approval request in SalesPilot for explicit human confirmation."
        ),
        "classification": "Write",
        "requiresConfirmation": True,
        "parameters": [
            {
                "name": "deal_id",
                "label": "Deal ID",
                "type": "string",
                "required": True,
                "description": "Unique identifier of the target deal (e.g. DL-1012).",
                "example": "DL-1012",
            },
            {
                "name": "new_stage",
                "label": "New stage",
                "type": "enum (lead | qualified | proposal | negotiation | won | lost)",
                "required": True,
                "description": "Target pipeline stage. Won and Lost require approval in SalesPilot before updating.",
                "example": "won",
            },
            {
                "name": "reason",
                "label": "Closing summary / loss reason",
                "type": "string",
                "required": False,
                "description": "Optional closing summary (for Won) or loss reason (for Lost).",
                "example": "Signed 18-seat annual agreement after legal sign-off.",
            },
        ],
        "inputSchema": {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "type": "object",
            "required": ["deal_id", "new_stage"],
            "additionalProperties": False,
            "properties": {
                "deal_id": {
                    "type": "string",
                    "pattern": "^DL-[0-9]+$",
                    "description": "Unique SalesPilot deal identifier.",
                },
                "new_stage": {
                    "type": "string",
                    "enum": ["lead", "qualified", "proposal", "negotiation", "won", "lost"],
                    "description": "Target sales stage. Won and Lost stage a pending approval.",
                },
                "reason": {
                    "type": "string",
                    "maxLength": 1000,
                    "description": "Optional closing summary or loss reason.",
                },
            },
        },
        "exampleResponse": {
            "status": "confirmation_required",
            "persisted": False,
            "confirmation_id": "CNF-4D8E1F2A90",
            "deal_id": "DL-1012",
            "agency": "BrightWave Agency",
            "value_usd": 64000,
            "current_stage": "proposal",
            "proposed_stage": "won",
            "reason": "Signed 18-seat annual agreement.",
        },
    },
]

TOOL_BY_NAME = {t["name"]: t for t in MCP_TOOL_CATALOG}


def get_tool_enabled_map(db: Session, workspace_id: str) -> dict[str, bool]:
    rows = db.query(McpToolConfig).filter(McpToolConfig.workspace_id == workspace_id).all()
    enabled_map = {t["name"]: True for t in MCP_TOOL_CATALOG}
    for row in rows:
        enabled_map[row.tool_name] = row.enabled
    return enabled_map


def list_mcp_tools_for_workspace(db: Session, workspace_id: str) -> list[dict[str, Any]]:
    enabled_map = get_tool_enabled_map(db, workspace_id)
    return [
        {**tool, "enabled": enabled_map.get(tool["name"], True)}
        for tool in MCP_TOOL_CATALOG
    ]


async def execute_mcp_tool(
    db: Session,
    *,
    workspace: Workspace,
    tool_name: str,
    raw_arguments: dict[str, Any] | None,
    caller_label: str = "MCP Client",
) -> dict[str, Any]:
    """Execute one of the 5 live MCP tools against PostgreSQL + pgvector + Groq AI."""
    started = time.perf_counter()
    args: dict[str, Any] = {}
    for k, v in (raw_arguments or {}).items():
        if v is not None and str(v).strip() != "" and str(v).strip().lower() != "all":
            args[k] = str(v).strip() if isinstance(v, str) else v

    def finish(
        status_label: str,
        payload: dict[str, Any],
        pending_confirmation: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        latency_ms = max(1, int((time.perf_counter() - started) * 1000))
        out: dict[str, Any] = {
            "tool": tool_name,
            "status": status_label,
            "latencyMs": latency_ms,
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "requestParams": args,
            "response": payload,
        }
        if pending_confirmation is not None:
            out["pendingConfirmation"] = pending_confirmation
        return out

    if not workspace.mcp_server_enabled:
        return finish(
            "error",
            {
                "error": {
                    "code": "MCP_SERVER_DISCONNECTED",
                    "message": (
                        "SalesPilot MCP Server is currently disabled by workspace admin. "
                        "Re-enable it in MCP Admin Console."
                    ),
                }
            },
        )

    if tool_name not in TOOL_BY_NAME:
        return finish(
            "error",
            {
                "error": {
                    "code": "UNKNOWN_TOOL",
                    "message": f'Unknown MCP tool "{tool_name}".',
                }
            },
        )

    enabled_map = get_tool_enabled_map(db, workspace.id)
    if not enabled_map.get(tool_name, True):
        return finish(
            "error",
            {
                "error": {
                    "code": "TOOL_DISABLED",
                    "message": f'Tool "{tool_name}" is currently disabled in MCP Tool Management.',
                }
            },
        )

    if tool_name == "search_deals":
        query = str(args.get("query", "")).strip() or None
        stage = str(args.get("stage", "")).strip().lower() or None
        contact = str(args.get("contact", "")).strip() or None

        valid_stages = {"lead", "qualified", "proposal", "negotiation", "won", "lost", "won_lost"}
        if stage and stage not in valid_stages:
            return finish(
                "error",
                {
                    "error": {
                        "code": "INVALID_ARGUMENT",
                        "message": f'Invalid stage "{stage}". Expected one of: lead, qualified, proposal, negotiation, won, lost.',
                    }
                },
            )

        scored, duplicate_names = search_deals_hybrid(
            db,
            workspace_id=workspace.id,
            query=query,
            stage=stage,
            contact=contact,
            use_semantic=True,
        )
        contact_by_id = {
            c.id: c
            for c in db.query(Contact).filter(Contact.workspace_id == workspace.id).all()
        }

        payload: dict[str, Any] = {
            "count": len(scored),
            "deals": [],
        }
        if duplicate_names:
            payload["disambiguation_notice"] = (
                f"Identical contact name(s) detected across separate agencies "
                f"({', '.join(duplicate_names)}). Always reference unique deal_id and agency before taking action."
            )

        for deal, sim in scored[:12]:
            c = contact_by_id.get(deal.primary_contact_id or "")
            item: dict[str, Any] = {
                "deal_id": deal.id,
                "agency": deal.agency_name,
                "stage": deal.stage,
                "value_usd": deal.value,
                "priority": deal.priority,
                "owner": deal.owner,
                "primary_contact": (
                    {
                        "contact_id": c.id,
                        "name": c.name,
                        "role": c.role,
                        "email": c.email,
                    }
                    if c
                    else None
                ),
                "last_interaction": deal.last_interaction_date.isoformat(),
                "next_followup": deal.next_followup_date.isoformat()
                if deal.next_followup_date
                else None,
            }
            if sim is not None:
                item["relevance_score"] = round(sim, 4)
            payload["deals"].append(item)

        return finish("success", payload)

    if tool_name == "get_pre_call_brief":
        deal_id = str(args.get("deal_id", "")).strip().upper()
        if not deal_id:
            return finish(
                "error",
                {
                    "error": {
                        "code": "INVALID_ARGUMENT",
                        "message": 'Parameter "deal_id" is required (e.g. DL-1012).',
                    }
                },
            )
        try:
            facts = build_pre_call_brief_facts(db, workspace.id, deal_id)
        except Exception:
            return finish(
                "error",
                {
                    "error": {
                        "code": "DEAL_NOT_FOUND",
                        "message": (
                            f'No deal found with deal_id "{deal_id}". '
                            "Use search_deals first to locate a valid deal_id."
                        ),
                    }
                },
            )

        ai_insights = await generate_pre_call_talking_points(
            db,
            workspace_id=workspace.id,
            deal_id=facts["deal_id"],
            brief_facts=facts,
        )
        push_activity(
            db,
            workspace_id=workspace.id,
            deal_id=facts["deal_id"],
            title="Pre-call brief requested via MCP",
            detail=f"{caller_label} called get_pre_call_brief for {facts['agency']} ({facts['deal_id']}).",
            category="mcp",
        )
        db.commit()
        return finish("success", {**facts, "ai_insights": ai_insights})

    if tool_name == "log_call_note":
        deal_id = str(args.get("deal_id", "")).strip().upper()
        note_content = str(args.get("note_content", "")).strip()
        if not deal_id or len(note_content) < 5:
            return finish(
                "error",
                {
                    "error": {
                        "code": "INVALID_ARGUMENT",
                        "message": 'Both "deal_id" and "note_content" (min 5 chars) are required.',
                    }
                },
            )
        if len(note_content) > 10_000:
            return finish(
                "error",
                {
                    "error": {
                        "code": "PAYLOAD_TOO_LARGE",
                        "message": "note_content cannot exceed 10,000 characters.",
                    }
                },
            )

        try:
            facts = build_pre_call_brief_facts(db, workspace.id, deal_id)
        except Exception:
            return finish(
                "error",
                {
                    "error": {
                        "code": "DEAL_NOT_FOUND",
                        "message": f'No deal found with deal_id "{deal_id}".',
                    }
                },
            )

        primary_name = (
            facts["primary_contact"]["name"] if facts.get("primary_contact") else "Primary Contact"
        )
        extraction = await extract_followups_with_ai(
            db,
            workspace_id=workspace.id,
            deal_id=facts["deal_id"],
            agency_name=facts["agency"],
            primary_contact_name=primary_name,
            deal_owner=facts["owner"],
            note_content=note_content,
        )

        confirmation_id = f"CNF-{uuid.uuid4().hex[:10].upper()}"
        extracted_items = [
            {
                "id": f"{confirmation_id}-ITEM-{idx + 1}",
                "description": item.description,
                "dueDate": item.due_date,
                "contactName": item.contact_name,
                "assignee": item.assignee,
                "included": True,
            }
            for idx, item in enumerate(extraction["items"])
        ]

        staged = PendingConfirmation(
            id=confirmation_id,
            workspace_id=workspace.id,
            kind="call_note",
            deal_id=facts["deal_id"],
            source="mcp_claude",
            status="pending",
            extraction_mode=extraction["extraction_mode"],
            created_by=caller_label,
            payload={
                "dealId": facts["deal_id"],
                "agencyName": facts["agency"],
                "noteContent": note_content,
                "extractedItems": extracted_items,
            },
        )
        db.add(staged)
        db.commit()

        response_payload = {
            "status": "confirmation_required",
            "persisted": False,
            "confirmation_id": confirmation_id,
            "extraction_mode": extraction["extraction_mode"],
            "model": extraction["model"],
            "confirmation_policy": (
                "Write guardrail active: extracted follow-ups and note content are staged for "
                "human review and NOT saved until explicitly confirmed."
            ),
            "deal_id": facts["deal_id"],
            "agency": facts["agency"],
            "primary_contact": primary_name,
            "note_preview": note_content,
            "extracted_followups": [
                {
                    "description": item["description"],
                    "suggested_due_date": item["dueDate"],
                    "associated_contact": f"{item['contactName']} ({facts['agency']})",
                    "owner": item["assignee"],
                }
                for item in extracted_items
            ],
        }
        return finish(
            "confirmation_required",
            response_payload,
            pending_confirmation={
                "confirmationId": confirmation_id,
                "dealId": facts["deal_id"],
                "agencyName": facts["agency"],
                "noteContent": note_content,
                "extractionMode": extraction["extraction_mode"],
                "extractedItems": extracted_items,
            },
        )

    if tool_name == "list_due_followups":
        date_range = str((raw_arguments or {}).get("date_range") or "all").strip().lower()
        status_filter = str((raw_arguments or {}).get("status") or "open").strip().lower()
        valid_ranges = {"all", "overdue", "today", "next_7_days", "next_14_days"}
        valid_statuses = {"open", "overdue", "due_today", "upcoming", "completed"}
        if date_range not in valid_ranges:
            return finish(
                "error",
                {
                    "error": {
                        "code": "INVALID_ARGUMENT",
                        "message": f'Invalid date_range "{date_range}".',
                    }
                },
            )
        if status_filter not in valid_statuses:
            return finish(
                "error",
                {
                    "error": {
                        "code": "INVALID_ARGUMENT",
                        "message": f'Invalid status "{status_filter}".',
                    }
                },
            )

        rows = (
            db.query(FollowUp)
            .filter(FollowUp.workspace_id == workspace.id)
            .order_by(FollowUp.due_date.asc(), FollowUp.id.asc())
            .all()
        )
        today = date.today()
        filtered: list[FollowUp] = []
        for f in rows:
            computed = classify_followup_status(f)
            if status_filter == "open" and f.completed:
                continue
            if status_filter != "open" and computed != status_filter:
                continue

            if date_range == "overdue" and not (f.due_date < today and not f.completed):
                continue
            if date_range == "today" and f.due_date != today:
                continue
            if date_range == "next_7_days" and not (today <= f.due_date <= today + timedelta(days=7)):
                continue
            if date_range == "next_14_days" and not (
                today <= f.due_date <= today + timedelta(days=14)
            ):
                continue
            filtered.append(f)

        summary = {
            "overdue": sum(1 for f in filtered if classify_followup_status(f) == "overdue"),
            "due_today": sum(1 for f in filtered if classify_followup_status(f) == "due_today"),
            "upcoming": sum(1 for f in filtered if classify_followup_status(f) == "upcoming"),
        }
        return finish(
            "success",
            {
                "count": len(filtered),
                "summary": summary,
                "followups": [
                    {
                        "followup_id": f.id,
                        "deal_id": f.deal_id,
                        "agency": f.agency_name,
                        "contact_id": f.contact_id,
                        "contact": f.contact_name,
                        "description": f.description,
                        "due_date": f.due_date.isoformat(),
                        "status": classify_followup_status(f),
                        "owner": f.owner,
                    }
                    for f in filtered
                ],
            },
        )

    if tool_name == "update_deal_stage":
        deal_id = str(args.get("deal_id", "")).strip().upper()
        new_stage = str(args.get("new_stage", "")).strip().lower()
        reason = str(args.get("reason", "")).strip()
        valid_stages = {"lead", "qualified", "proposal", "negotiation", "won", "lost"}

        if not deal_id or new_stage not in valid_stages:
            return finish(
                "error",
                {
                    "error": {
                        "code": "INVALID_ARGUMENT",
                        "message": (
                            'Both "deal_id" (e.g. DL-1012) and "new_stage" '
                            "(lead | qualified | proposal | negotiation | won | lost) are required."
                        ),
                    }
                },
            )
        if len(reason) > 1000:
            return finish(
                "error",
                {
                    "error": {
                        "code": "PAYLOAD_TOO_LARGE",
                        "message": '"reason" cannot exceed 1,000 characters.',
                    }
                },
            )

        try:
            deal = get_deal_or_404(db, workspace.id, deal_id)
        except Exception:
            return finish(
                "error",
                {
                    "error": {
                        "code": "DEAL_NOT_FOUND",
                        "message": f'No deal found with deal_id "{deal_id}".',
                    }
                },
            )

        if deal.stage == new_stage:
            return finish(
                "success",
                {
                    "status": "no_change",
                    "persisted": False,
                    "deal_id": deal.id,
                    "agency": deal.agency_name,
                    "stage": deal.stage,
                    "message": f"{deal.agency_name} ({deal.id}) is already in {deal.stage} stage.",
                },
            )

        # Won / Lost closing guardrail: stage in pending_confirmations instead of persisting directly
        if new_stage in ("won", "lost") and workspace.require_won_lost_confirmation:
            confirmation_id = f"CNF-{uuid.uuid4().hex[:10].upper()}"
            staged = PendingConfirmation(
                id=confirmation_id,
                workspace_id=workspace.id,
                kind="stage_change",
                deal_id=deal.id,
                source="mcp_claude",
                status="pending",
                extraction_mode="none",
                created_by=caller_label,
                payload={
                    "dealId": deal.id,
                    "agencyName": deal.agency_name,
                    "currentStage": deal.stage,
                    "proposedStage": new_stage,
                    "dealValue": deal.value,
                    "closedReason": reason,
                },
            )
            db.add(staged)
            db.commit()

            return finish(
                "confirmation_required",
                {
                    "status": "confirmation_required",
                    "persisted": False,
                    "confirmation_id": confirmation_id,
                    "deal_id": deal.id,
                    "agency": deal.agency_name,
                    "value_usd": deal.value,
                    "current_stage": deal.stage,
                    "proposed_stage": new_stage,
                    "reason": reason or None,
                    "confirmation_policy": (
                        f"Closing guardrail active: moving {deal.agency_name} ({deal.id}) to "
                        f"{new_stage.upper()} requires human approval in SalesPilot (ID {confirmation_id}) "
                        "before the stage is changed."
                    ),
                },
            )

        # Non-closed stage move applies immediately and records an audit event
        old_stage = deal.stage
        updated = move_deal_stage(
            db,
            workspace=workspace,
            deal_id=deal.id,
            new_stage=new_stage,  # type: ignore[arg-type]
            closed_reason=reason or None,
            confirmed=True,
            via_mcp=True,
        )
        return finish(
            "success",
            {
                "status": "updated",
                "persisted": True,
                "deal_id": updated.id,
                "agency": updated.agency_name,
                "previous_stage": old_stage,
                "stage": updated.stage,
                "value_usd": updated.value,
            },
        )

    return finish(
        "error",
        {"error": {"code": "INTERNAL_ERROR", "message": "Unhandled MCP tool."}},
    )


async def handle_mcp_jsonrpc(
    db: Session,
    *,
    workspace: Workspace,
    body: dict[str, Any],
    caller_label: str = "Claude Desktop (MCP)",
) -> tuple[int, dict[str, Any] | None]:
    """Process an MCP Streamable HTTP JSON-RPC 2.0 request envelope."""
    if not isinstance(body, dict) or body.get("jsonrpc") != "2.0" or "method" not in body:
        return 400, {
            "jsonrpc": "2.0",
            "id": body.get("id") if isinstance(body, dict) else None,
            "error": {"code": -32600, "message": "Invalid JSON-RPC 2.0 request."},
        }

    req_id = body.get("id")
    method = str(body.get("method", ""))
    params = body.get("params") if isinstance(body.get("params"), dict) else {}

    if method == "notifications/initialized":
        return 202, None

    if method == "ping":
        return 200, {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "initialize":
        return 200, {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {
                    "tools": {"listChanged": False},
                },
                "serverInfo": {
                    "name": "SalesPilot MCP Server",
                    "version": "1.0.0",
                },
            },
        }

    if method == "tools/list":
        if not workspace.mcp_server_enabled:
            return 200, {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {
                    "code": -32001,
                    "message": "SalesPilot MCP Server is disabled by workspace administrator.",
                },
            }
        tools = list_mcp_tools_for_workspace(db, workspace.id)
        exposed = [
            {
                "name": t["name"],
                "description": t["description"],
                "inputSchema": t["inputSchema"],
            }
            for t in tools
            if t["enabled"]
        ]
        return 200, {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"tools": exposed},
        }

    if method == "tools/call":
        tool_name = str(params.get("name", "")).strip()
        tool_args = params.get("arguments")
        if tool_args is not None and not isinstance(tool_args, dict):
            return 200, {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": '"arguments" must be a JSON object.'},
            }
        execution = await execute_mcp_tool(
            db,
            workspace=workspace,
            tool_name=tool_name,
            raw_arguments=tool_args,
            caller_label=caller_label,
        )
        is_error = execution["status"] == "error"
        return 200, {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(execution["response"], indent=2),
                    }
                ],
                "structuredContent": execution["response"],
                "isError": is_error,
            },
        }

    return 200, {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f'Method "{method}" not found.'},
    }
