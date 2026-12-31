from __future__ import annotations

import json
from datetime import date, timedelta
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.services import ai_service


def test_extract_note_stages_without_persisting_until_confirmed(
    client: TestClient, auth_headers: dict[str, str]
):
    before = client.get("/v1/deals/DL-1012", headers=auth_headers).json()
    before_notes = len(before["notes"])
    before_fus = len(before["followUps"])

    note_text = (
        "Spoke with Rahul Mehta at BrightWave Agency. Pricing is approved; "
        "send updated MSA redlines tomorrow and schedule onboarding review next Tuesday."
    )
    extract_resp = client.post(
        "/v1/deals/DL-1012/notes/extract",
        json={"noteContent": note_text},
        headers=auth_headers,
    )
    assert extract_resp.status_code == 200
    extracted = extract_resp.json()
    assert extracted["persisted"] is False
    assert extracted["confirmationId"].startswith("CNF-")
    assert len(extracted["extractedItems"]) >= 1

    # Verify nothing was persisted to deal_notes or follow_ups yet
    during = client.get("/v1/deals/DL-1012", headers=auth_headers).json()
    assert len(during["notes"]) == before_notes
    assert len(during["followUps"]) == before_fus

    # Now explicitly confirm and save
    confirm_resp = client.post(
        "/v1/deals/DL-1012/notes",
        json={
            "content": note_text,
            "source": "manual",
            "confirmationId": extracted["confirmationId"],
            "confirmedFollowUps": extracted["extractedItems"],
        },
        headers=auth_headers,
    )
    assert confirm_resp.status_code == 201
    saved = confirm_resp.json()
    assert saved["note"]["id"].startswith("NT-")
    assert len(saved["createdFollowUps"]) == len(extracted["extractedItems"])

    after = client.get("/v1/deals/DL-1012", headers=auth_headers).json()
    assert len(after["notes"]) == before_notes + 1
    assert len(after["followUps"]) == before_fus + len(extracted["extractedItems"])


def test_groq_structured_output_validated_clamped_and_cost_logged(
    client: TestClient, auth_headers: dict[str, str], monkeypatch
):
    # Simulate GROQ_API_KEY configured and AsyncGroq returning valid JSON + one out-of-range date + duplicate
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    fake_json = json.dumps(
        {
            "items": [
                {
                    "description": "Send signed order form to Rahul Mehta",
                    "due_date": tomorrow,
                    "contact_name": "Rahul Mehta",
                    "assignee": "Ananya Menon",
                },
                {
                    "description": "Send signed order form to Rahul Mehta",
                    "due_date": tomorrow,
                    "contact_name": "Rahul Mehta",
                    "assignee": "Ananya Menon",
                },
                {
                    "description": "Verify SSO token rotation schedule",
                    "due_date": "1999-01-01",
                    "contact_name": "Rahul Mehta",
                    "assignee": "Ananya Menon",
                },
            ]
        }
    )

    class FakeCompletions:
        async def create(self, **kwargs):
            assert kwargs["model"] == "openai/gpt-oss-20b"
            assert kwargs["response_format"]["type"] == "json_schema"
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=f"<think>plan</think>\n{fake_json}"))],
                usage=SimpleNamespace(prompt_tokens=320, completion_tokens=110),
            )

    class FakeAsyncGroq:
        def __init__(self, api_key: str, timeout: float):
            self.chat = SimpleNamespace(completions=FakeCompletions())

    fake_settings = ai_service.get_settings().model_copy(
        update={"groq_api_key": "gsk_test_key_1234567890abcdef"}
    )
    monkeypatch.setattr(ai_service, "get_settings", lambda: fake_settings)
    monkeypatch.setattr(ai_service, "AsyncGroq", FakeAsyncGroq)

    resp = client.post(
        "/v1/deals/DL-1012/notes/extract",
        json={"noteContent": "Send signed order form tomorrow and verify SSO token rotation."},
        headers=auth_headers,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["extractionMode"] == "groq"
    assert body["model"] == "openai/gpt-oss-20b"
    assert body["estimatedCostUsd"] > 0
    # Duplicate item was deduplicated -> 2 unique items remain
    assert len(body["extractedItems"]) == 2
    # Out-of-range 1999-01-01 was safely clamped to today
    assert body["extractedItems"][1]["dueDate"] == date.today().isoformat()

    # Check AI usage accounting recorded the Groq call
    usage = client.get("/v1/workspace/ai-usage", headers=auth_headers).json()
    assert usage["groqCalls"] >= 1
    assert usage["totalTokens"] >= 430


def test_groq_downgrades_to_json_object_when_model_rejects_json_schema(
    client: TestClient, auth_headers: dict[str, str], monkeypatch
):
    import httpx

    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    fake_json = json.dumps(
        {
            "items": [
                {
                    "description": "Share updated agency SLA tomorrow",
                    "due_date": tomorrow,
                    "contact_name": "Rahul Mehta",
                    "assignee": "Ananya Menon",
                }
            ]
        }
    )
    seen_formats: list[str] = []

    class DowngradeCompletions:
        async def create(self, **kwargs):
            fmt = kwargs["response_format"]["type"]
            seen_formats.append(fmt)
            if fmt == "json_schema":
                req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
                resp = httpx.Response(400, request=req)
                raise ai_service.BadRequestError(
                    "json_schema response_format is not supported for this model",
                    response=resp,
                    body=None,
                )
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=fake_json))],
                usage=SimpleNamespace(prompt_tokens=210, completion_tokens=75),
            )

    class DowngradeAsyncGroq:
        def __init__(self, api_key: str, timeout: float):
            self.chat = SimpleNamespace(completions=DowngradeCompletions())

    fake_settings = ai_service.get_settings().model_copy(
        update={
            "groq_api_key": "gsk_test_key_1234567890abcdef",
            "groq_model": "llama-3.3-70b-versatile",
        }
    )
    monkeypatch.setattr(ai_service, "get_settings", lambda: fake_settings)
    monkeypatch.setattr(ai_service, "AsyncGroq", DowngradeAsyncGroq)

    resp = client.post(
        "/v1/deals/DL-1012/notes/extract",
        json={"noteContent": "Share updated agency SLA tomorrow with Rahul Mehta."},
        headers=auth_headers,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["extractionMode"] == "groq"
    assert body["model"] == "llama-3.3-70b-versatile"
    assert seen_formats == ["json_schema", "json_object"]


def test_groq_timeout_falls_back_gracefully(
    client: TestClient, auth_headers: dict[str, str], monkeypatch
):
    class TimeoutCompletions:
        async def create(self, **kwargs):
            raise TimeoutError("Simulated Groq API timeout")

    class FailingAsyncGroq:
        def __init__(self, api_key: str, timeout: float):
            self.chat = SimpleNamespace(completions=TimeoutCompletions())

    fake_settings = ai_service.get_settings().model_copy(
        update={"groq_api_key": "gsk_test_key_1234567890abcdef", "ai_max_retries": 1}
    )
    monkeypatch.setattr(ai_service, "get_settings", lambda: fake_settings)
    monkeypatch.setattr(ai_service, "AsyncGroq", FailingAsyncGroq)

    resp = client.post(
        "/v1/deals/DL-1007/notes/extract",
        json={"noteContent": "Need to send 12-seat scoping estimate tomorrow for PixelCraft Studio."},
        headers=auth_headers,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["extractionMode"] == "fallback"
    assert body["warning"] is not None
    assert len(body["extractedItems"]) >= 1
