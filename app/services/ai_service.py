from __future__ import annotations

import json
import logging
import re
import time
import uuid
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from groq import APIError, APITimeoutError, AsyncGroq, BadRequestError, RateLimitError
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.orm import AiUsageLog
from app.models.schemas import (
    AiExtractedFollowUpItem,
    AiFollowUpExtractionPayload,
    AiPreCallBriefPayload,
)

logger = logging.getLogger(__name__)

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"

FOLLOWUP_EXTRACTION_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "description": {"type": "string"},
                    "due_date": {"type": "string"},
                    "contact_name": {"type": "string"},
                    "assignee": {"type": "string"},
                },
                "required": ["description", "due_date", "contact_name", "assignee"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["items"],
    "additionalProperties": False,
}

PRE_CALL_BRIEF_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "executive_summary": {"type": "string"},
        "talking_points": {
            "type": "array",
            "items": {"type": "string"},
        },
        "risk_flags": {
            "type": "array",
            "items": {"type": "string"},
        },
    },
    "required": ["executive_summary", "talking_points", "risk_flags"],
    "additionalProperties": False,
}

DAY_NAMES = [
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
]

ACTION_VERBS = (
    "send",
    "share",
    "follow up",
    "followup",
    "schedule",
    "book",
    "prepare",
    "draft",
    "review",
    "confirm",
    "deliver",
    "call",
    "check in",
    "circulate",
    "update",
    "finalize",
    "introduce",
    "walk through",
    "provide",
    "verify",
    "set up",
)

MONTH_ABBRS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]


def load_prompt_file(filename: str) -> tuple[str, str]:
    """Load versioned prompt text from backend/app/prompts/ and extract version tag."""
    path = PROMPTS_DIR / filename
    raw = path.read_text(encoding="utf-8")
    version = filename.removesuffix(".md")
    if raw.startswith("---"):
        parts = raw.split("---", 2)
        if len(parts) == 3:
            for line in parts[1].splitlines():
                if line.strip().startswith("version:"):
                    version = line.split(":", 1)[1].strip()
            return version, parts[2].strip()
    return version, raw.strip()


def _strip_model_wrapping(raw_text: str) -> str:
    """Strip <think>...</think> blocks or markdown fences that LLMs occasionally emit."""
    cleaned = re.sub(r"<think>[\s\S]*?</think>", "", raw_text, flags=re.IGNORECASE).strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def _clamp_iso_date(date_str: str, fallback_days: int = 3) -> str:
    today = date.today()
    min_date = today - timedelta(days=7)
    max_date = today + timedelta(days=365)
    try:
        parsed = date.fromisoformat(date_str)
        if parsed < min_date:
            return today.isoformat()
        if parsed > max_date:
            return (today + timedelta(days=fallback_days)).isoformat()
        return parsed.isoformat()
    except ValueError:
        return (today + timedelta(days=fallback_days)).isoformat()


def _parse_relative_date(clause: str, fallback_days: int = 3) -> str:
    today = date.today()
    lower = clause.lower()

    if re.search(r"\b(today|eod|end of day|this afternoon|tonight)\b", lower):
        return today.isoformat()
    if re.search(r"\btomorrow\b", lower):
        return (today + timedelta(days=1)).isoformat()

    in_days = re.search(r"\bin\s+(\d{1,2})\s+days?\b", lower)
    if in_days:
        n = max(1, min(int(in_days.group(1)), 60))
        return (today + timedelta(days=n)).isoformat()

    if re.search(r"\b(end of week|this week|eow)\b", lower):
        days_to_fri = max(4 - today.weekday(), 1) if today.weekday() <= 4 else 5
        return (today + timedelta(days=days_to_fri)).isoformat()

    if re.search(r"\bnext week\b", lower):
        return (today + timedelta(days=7)).isoformat()

    if re.search(r"\b(in two weeks|2 weeks)\b", lower):
        return (today + timedelta(days=14)).isoformat()

    for idx, day_name in enumerate(DAY_NAMES):
        match = re.search(rf"\b(next\s+)?{day_name}\b", lower)
        if match:
            diff = (idx - today.weekday() + 7) % 7
            if diff == 0 or match.group(1):
                diff += 7
            return (today + timedelta(days=diff)).isoformat()

    month_match = re.search(
        r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
        r"jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
        r"\s+(\d{1,2})\b",
        lower,
    )
    if month_match:
        m_idx = MONTH_ABBRS.index(month_match.group(1)[:3]) + 1
        d_num = int(month_match.group(2))
        if 1 <= d_num <= 31:
            year = today.year
            try:
                candidate = date(year, m_idx, d_num)
                if candidate < today - timedelta(days=30):
                    candidate = date(year + 1, m_idx, d_num)
                return candidate.isoformat()
            except ValueError:
                pass

    return (today + timedelta(days=fallback_days)).isoformat()


def _clean_action_description(raw: str) -> str:
    cleaned = raw.strip()
    cleaned = re.sub(r"^[-•*]\s*", "", cleaned)
    cleaned = re.sub(
        r"^(we need to|need to|should|will|i'll|we'll|to|please|action item:|next step:)\s+",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = " ".join(cleaned.split()).rstrip(".").strip()
    if not cleaned:
        return ""
    return cleaned[0].upper() + cleaned[1:]


def deterministic_extract_followups(
    *,
    note_content: str,
    agency_name: str,
    primary_contact_name: str,
    deal_owner: str,
) -> list[AiExtractedFollowUpItem]:
    """Deterministic fallback extractor used when GROQ_API_KEY is unset or API fails."""
    text = note_content.strip()
    if not text:
        return []

    verb_pattern = "|".join(re.escape(v) for v in ACTION_VERBS)
    split_re = re.compile(rf"\s+and\s+(?=(?:{verb_pattern})\b)", flags=re.IGNORECASE)
    raw_segments: list[str] = []
    for chunk in re.split(r"(?<=[.!?])\s+|\n+|;\s*", text):
        for sub in split_re.split(chunk):
            stripped = sub.strip()
            if len(stripped) >= 8:
                raw_segments.append(stripped)

    items: list[AiExtractedFollowUpItem] = []
    seen: set[str] = set()

    for idx, segment in enumerate(raw_segments):
        lower = segment.lower()
        has_verb = any(re.search(rf"\b{re.escape(v)}\b", lower) for v in ACTION_VERBS)
        has_cue = bool(
            re.search(
                r"\b(need to|next step|follow-?up|promised|asked us to|requested|will send|"
                r"by\s+(?:monday|tuesday|wednesday|thursday|friday|tomorrow|eod|next week))\b",
                lower,
            )
        )
        if not has_verb and not has_cue:
            continue

        candidate = segment
        cue_match = re.search(
            r"(?:need to|next step(?:s)?\s*(?:is|are|:)?|asked (?:us |me )?to|"
            r"will|we'll|i'll|should|promised to)\s+(.+)",
            segment,
            flags=re.IGNORECASE,
        )
        if cue_match and len(cue_match.group(1).strip()) >= 8:
            candidate = cue_match.group(1)

        desc = _clean_action_description(candidate)
        if len(desc) < 6:
            continue
        if len(desc) > 140:
            desc = desc[:137] + "..."

        key = desc.lower()
        if key in seen:
            continue
        seen.add(key)

        items.append(
            AiExtractedFollowUpItem(
                description=desc,
                due_date=_parse_relative_date(segment, fallback_days=2 if idx == 0 else 4),
                contact_name=primary_contact_name,
                assignee=deal_owner,
            )
        )

    if not items:
        items.append(
            AiExtractedFollowUpItem(
                description=(
                    f"Follow up with {primary_contact_name} at {agency_name} on next steps "
                    "from today's conversation"
                )[:140],
                due_date=_parse_relative_date(text, fallback_days=3),
                contact_name=primary_contact_name,
                assignee=deal_owner,
            )
        )

    return items[:4]


def _estimate_cost_usd(prompt_tokens: int, completion_tokens: int) -> float:
    settings = get_settings()
    in_cost = (prompt_tokens / 1_000_000.0) * settings.groq_input_cost_per_1m_usd
    out_cost = (completion_tokens / 1_000_000.0) * settings.groq_output_cost_per_1m_usd
    return round(in_cost + out_cost, 6)


def _record_usage(
    db: Session,
    *,
    workspace_id: str,
    deal_id: str | None,
    operation: str,
    provider: str,
    model: str,
    prompt_version: str,
    prompt_tokens: int,
    completion_tokens: int,
    latency_ms: int,
    status: str,
    error_message: str | None = None,
) -> float:
    cost = _estimate_cost_usd(prompt_tokens, completion_tokens) if provider == "groq" else 0.0
    log = AiUsageLog(
        id=f"AI-{uuid.uuid4().hex[:12]}",
        workspace_id=workspace_id,
        deal_id=deal_id,
        operation=operation,
        provider=provider,
        model=model,
        prompt_version=prompt_version,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=prompt_tokens + completion_tokens,
        estimated_cost_usd=cost,
        latency_ms=latency_ms,
        status=status,
        error_message=error_message,
    )
    db.add(log)
    db.commit()
    return cost


async def _call_groq_structured(
    *,
    system_prompt: str,
    user_prompt: str,
    schema_name: str,
    json_schema: dict[str, Any],
) -> tuple[str, int, int]:
    """
    Call Groq Python SDK asynchronously with strict JSON schema & bounded retries.
    Automatically downgrades to `json_object` mode if the configured Groq model does
    not support strict `json_schema` constrained decoding.
    """
    settings = get_settings()
    client = AsyncGroq(
        api_key=settings.groq_api_key,
        timeout=settings.ai_request_timeout_seconds,
    )

    last_error: Exception | None = None
    attempts = max(1, settings.ai_max_retries)
    use_json_schema = True

    for attempt in range(attempts):
        response_format: dict[str, Any] = (
            {
                "type": "json_schema",
                "json_schema": {
                    "name": schema_name,
                    "strict": True,
                    "schema": json_schema,
                },
            }
            if use_json_schema
            else {"type": "json_object"}
        )
        try:
            response = await client.chat.completions.create(
                model=settings.groq_model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0.1,
                max_completion_tokens=800,
                response_format=response_format,
            )
            content = response.choices[0].message.content or "{}"
            usage = getattr(response, "usage", None)
            prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
            completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
            return _strip_model_wrapping(content), prompt_tokens, completion_tokens
        except BadRequestError as exc:
            # Models like llama-3.3-70b-versatile may reject json_schema; retry immediately with json_object
            if use_json_schema and (
                "json_schema" in str(exc).lower() or "response_format" in str(exc).lower()
            ):
                logger.info(
                    "Model %s does not support strict json_schema on Groq; retrying with json_object.",
                    settings.groq_model,
                )
                use_json_schema = False
                try:
                    response = await client.chat.completions.create(
                        model=settings.groq_model,
                        messages=[
                            {"role": "system", "content": system_prompt},
                            {"role": "user", "content": user_prompt},
                        ],
                        temperature=0.1,
                        max_completion_tokens=800,
                        response_format={"type": "json_object"},
                    )
                    content = response.choices[0].message.content or "{}"
                    usage = getattr(response, "usage", None)
                    prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
                    completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
                    return _strip_model_wrapping(content), prompt_tokens, completion_tokens
                except Exception as retry_exc:
                    last_error = retry_exc
                    logger.warning(
                        "Groq json_object retry failed (%s): %s",
                        type(retry_exc).__name__,
                        retry_exc,
                    )
                    continue
            last_error = exc
            logger.warning(
                "Groq inference attempt %d/%d bad request (%s): %s",
                attempt + 1,
                attempts,
                type(exc).__name__,
                exc,
            )
        except (APITimeoutError, RateLimitError, APIError, Exception) as exc:
            last_error = exc
            logger.warning(
                "Groq inference attempt %d/%d failed (%s): %s",
                attempt + 1,
                attempts,
                type(exc).__name__,
                exc,
            )

    raise RuntimeError(f"Groq inference failed after {attempts} attempts: {last_error}")


async def extract_followups_with_ai(
    db: Session,
    *,
    workspace_id: str,
    deal_id: str,
    agency_name: str,
    primary_contact_name: str,
    deal_owner: str,
    note_content: str,
) -> dict[str, Any]:
    """
    Extract follow-ups from plain-English call notes using Groq (default: openai/gpt-oss-20b)
    with Pydantic schema validation, deduplication, date clamping, and deterministic fallback.
    """
    settings = get_settings()
    prompt_version, template = load_prompt_file("extract_followups_v1.md")
    today = date.today()
    system_prompt = template.format(
        today_iso=today.isoformat(),
        today_weekday=today.strftime("%A"),
        primary_contact_name=primary_contact_name,
        deal_owner=deal_owner,
    )
    user_prompt = (
        f"Deal ID: {deal_id}\n"
        f"Agency: {agency_name}\n"
        f"Primary Contact: {primary_contact_name}\n"
        f"Deal Owner: {deal_owner}\n\n"
        f"Call Note:\n{note_content.strip()}"
    )

    started = time.perf_counter()
    warning: str | None = None

    if settings.groq_api_key.strip():
        try:
            raw_json, prompt_tokens, completion_tokens = await _call_groq_structured(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                schema_name="followup_extraction",
                json_schema=FOLLOWUP_EXTRACTION_JSON_SCHEMA,
            )
            parsed = AiFollowUpExtractionPayload.model_validate_json(raw_json)

            # Post-AI deterministic validation: clamp dates & deduplicate
            validated: list[AiExtractedFollowUpItem] = []
            seen: set[str] = set()
            for idx, item in enumerate(parsed.items[:4]):
                key = item.description.lower()
                if key in seen:
                    continue
                seen.add(key)
                validated.append(
                    AiExtractedFollowUpItem(
                        description=item.description[:140],
                        due_date=_clamp_iso_date(item.due_date, fallback_days=2 + idx),
                        contact_name=item.contact_name or primary_contact_name,
                        assignee=item.assignee or deal_owner,
                    )
                )

            latency_ms = max(1, int((time.perf_counter() - started) * 1000))
            cost_usd = _record_usage(
                db,
                workspace_id=workspace_id,
                deal_id=deal_id,
                operation="extract_followups",
                provider="groq",
                model=settings.groq_model,
                prompt_version=prompt_version,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                latency_ms=latency_ms,
                status="success",
            )
            return {
                "items": validated,
                "extraction_mode": "groq",
                "model": settings.groq_model,
                "prompt_version": prompt_version,
                "latency_ms": latency_ms,
                "estimated_cost_usd": cost_usd,
                "warning": None,
            }
        except (ValidationError, json.JSONDecodeError, RuntimeError, Exception) as exc:
            warning = (
                "Groq AI extraction was unavailable or returned invalid schema; "
                "used validated rule-based fallback extractor."
            )
            logger.warning("Falling back to deterministic extractor: %s", exc)
            err_msg = str(exc)[:400]
        else:
            err_msg = None
    else:
        warning = (
            "GROQ_API_KEY is not configured; using deterministic fallback extractor. "
            f"Set GROQ_API_KEY in .env to enable live {settings.groq_model} extraction."
        )
        err_msg = "GROQ_API_KEY not configured"

    fallback_items = deterministic_extract_followups(
        note_content=note_content,
        agency_name=agency_name,
        primary_contact_name=primary_contact_name,
        deal_owner=deal_owner,
    )
    latency_ms = max(1, int((time.perf_counter() - started) * 1000))
    _record_usage(
        db,
        workspace_id=workspace_id,
        deal_id=deal_id,
        operation="extract_followups",
        provider="fallback",
        model="deterministic-rule-extractor-v1",
        prompt_version=prompt_version,
        prompt_tokens=0,
        completion_tokens=0,
        latency_ms=latency_ms,
        status="fallback",
        error_message=err_msg,
    )
    return {
        "items": fallback_items,
        "extraction_mode": "fallback",
        "model": "deterministic-rule-extractor-v1",
        "prompt_version": prompt_version,
        "latency_ms": latency_ms,
        "estimated_cost_usd": 0.0,
        "warning": warning,
    }


async def generate_pre_call_talking_points(
    db: Session,
    *,
    workspace_id: str,
    deal_id: str,
    brief_facts: dict[str, Any],
) -> dict[str, Any]:
    """
    Generate concise AI talking points grounded ONLY in verified PostgreSQL CRM facts.
    Falls back to deterministic structured talking points if Groq is unset or unavailable.
    """
    settings = get_settings()
    prompt_version, system_prompt = load_prompt_file("pre_call_brief_v1.md")
    started = time.perf_counter()

    if settings.groq_api_key.strip():
        try:
            raw_json, prompt_tokens, completion_tokens = await _call_groq_structured(
                system_prompt=system_prompt,
                user_prompt=f"Verified CRM Facts:\n{json.dumps(brief_facts, indent=2)}",
                schema_name="pre_call_brief",
                json_schema=PRE_CALL_BRIEF_JSON_SCHEMA,
            )
            parsed = AiPreCallBriefPayload.model_validate_json(raw_json)
            latency_ms = max(1, int((time.perf_counter() - started) * 1000))
            cost_usd = _record_usage(
                db,
                workspace_id=workspace_id,
                deal_id=deal_id,
                operation="pre_call_brief",
                provider="groq",
                model=settings.groq_model,
                prompt_version=prompt_version,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                latency_ms=latency_ms,
                status="success",
            )
            return {
                "mode": "groq",
                "model": settings.groq_model,
                "prompt_version": prompt_version,
                "estimated_cost_usd": cost_usd,
                "executive_summary": parsed.executive_summary,
                "talking_points": parsed.talking_points,
                "risk_flags": parsed.risk_flags,
            }
        except Exception as exc:
            logger.warning("Pre-call brief AI failed, using deterministic synthesis: %s", exc)
            err_msg = str(exc)[:400]
    else:
        err_msg = "GROQ_API_KEY not configured"

    # Deterministic fallback grounded directly in brief_facts
    agency = brief_facts.get("agency", "the agency")
    stage = brief_facts.get("stage", "active")
    value = brief_facts.get("value_usd", 0)
    followups = brief_facts.get("outstanding_followups", [])
    notes = brief_facts.get("recent_notes", [])
    overdue = [f for f in followups if f.get("status") == "overdue"]

    talking_points: list[str] = []
    if overdue:
        talking_points.append(
            f"Address overdue commitment immediately: {overdue[0]['description']} (due {overdue[0]['due_date']})."
        )
    if followups and not overdue:
        talking_points.append(
            f"Confirm timeline on open follow-up: {followups[0]['description']} (due {followups[0]['due_date']})."
        )
    if notes:
        talking_points.append(
            f"Recap last conversation ({notes[0]['date']}): {notes[0]['content'][:115]}..."
        )
    talking_points.append(
        f"Align on concrete exit criteria to advance {agency} (${value:,}) beyond {stage} stage."
    )

    risk_flags = [
        f"{len(overdue)} overdue follow-up(s) pending for {agency}."
    ] if overdue else []

    latency_ms = max(1, int((time.perf_counter() - started) * 1000))
    _record_usage(
        db,
        workspace_id=workspace_id,
        deal_id=deal_id,
        operation="pre_call_brief",
        provider="fallback",
        model="deterministic-brief-synthesizer-v1",
        prompt_version=prompt_version,
        prompt_tokens=0,
        completion_tokens=0,
        latency_ms=latency_ms,
        status="fallback",
        error_message=err_msg,
    )
    return {
        "mode": "fallback",
        "model": "deterministic-brief-synthesizer-v1",
        "prompt_version": prompt_version,
        "estimated_cost_usd": 0.0,
        "executive_summary": (
            f"{agency} ({deal_id}) is currently in {stage} stage (${value:,}) with "
            f"{len(followups)} open follow-up(s) and {len(notes)} recent note(s)."
        ),
        "talking_points": talking_points[:4],
        "risk_flags": risk_flags,
    }
