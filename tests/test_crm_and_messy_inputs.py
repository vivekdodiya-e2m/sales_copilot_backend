from __future__ import annotations

from datetime import date, timedelta

from fastapi.testclient import TestClient


def test_seed_loads_25_deals_and_disambiguates_duplicate_rahul_mehta(
    client: TestClient, auth_headers: dict[str, str]
):
    resp = client.get("/v1/deals", headers=auth_headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["count"] == 25

    # Both Rahul Mehta contacts must appear as distinct agency deals
    search = client.get("/v1/deals", params={"contact": "Rahul Mehta"}, headers=auth_headers)
    assert search.status_code == 200
    s_body = search.json()
    assert s_body["count"] == 2
    assert "Rahul Mehta" in s_body["duplicateContactNames"]
    agencies = {d["agencyName"] for d in s_body["deals"]}
    assert agencies == {"BrightWave Agency", "PixelCraft Studio"}


def test_semantic_hybrid_search_finds_related_deals(
    client: TestClient, auth_headers: dict[str, str]
):
    # Query conceptual legal/contract terms that appear across notes & summaries
    resp = client.get(
        "/v1/deals",
        params={"q": "legal security MSA redlines", "semantic": "true"},
        headers=auth_headers,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["count"] >= 1
    ids = [d["id"] for d in body["deals"]]
    assert "DL-1012" in ids


def test_won_lost_guardrail_blocks_unconfirmed_closure(
    client: TestClient, auth_headers: dict[str, str]
):
    # Moving to won without confirmed=True must fail with 409 Conflict
    blocked = client.patch(
        "/v1/deals/DL-1012/stage",
        json={"stage": "won", "confirmed": False},
        headers=auth_headers,
    )
    assert blocked.status_code == 409
    assert blocked.json()["detail"]["code"] == "CONFIRMATION_REQUIRED"

    # Moving to won WITH confirmed=True succeeds
    confirmed = client.patch(
        "/v1/deals/DL-1012/stage",
        json={
            "stage": "won",
            "closedReason": "Signed 18-seat annual MSA",
            "confirmed": True,
        },
        headers=auth_headers,
    )
    assert confirmed.status_code == 200
    assert confirmed.json()["stage"] == "won"
    assert confirmed.json()["closedReason"] == "Signed 18-seat annual MSA"


def test_messy_inputs_rejected_cleanly(client: TestClient, auth_headers: dict[str, str]):
    # Negative deal value
    bad_deal = client.post(
        "/v1/deals",
        json={
            "agencyName": "Bad Co",
            "value": -500,
            "contactName": "Jane Doe",
            "contactEmail": "jane@bad.co",
        },
        headers=auth_headers,
    )
    assert bad_deal.status_code == 422

    # Invalid email
    bad_email = client.post(
        "/v1/deals",
        json={
            "agencyName": "Valid Agency",
            "value": 10000,
            "contactName": "Jane Doe",
            "contactEmail": "not-an-email",
        },
        headers=auth_headers,
    )
    assert bad_email.status_code == 422

    # Invalid stage enum
    bad_stage = client.patch(
        "/v1/deals/DL-1001/stage",
        json={"stage": "super_secret_stage", "confirmed": True},
        headers=auth_headers,
    )
    assert bad_stage.status_code == 422

    # Blank / whitespace-only call note
    blank_note = client.post(
        "/v1/deals/DL-1001/notes/extract",
        json={"noteContent": "    "},
        headers=auth_headers,
    )
    assert blank_note.status_code == 422

    # Oversized call note (> 10,000 chars)
    huge_note = client.post(
        "/v1/deals/DL-1001/notes/extract",
        json={"noteContent": "a" * 10005},
        headers=auth_headers,
    )
    assert huge_note.status_code == 422

    # Unknown deal returns 404
    missing = client.get("/v1/deals/DL-9999", headers=auth_headers)
    assert missing.status_code == 404


def test_followup_deduplication_and_completion(client: TestClient, auth_headers: dict[str, str]):
    due = (date.today() + timedelta(days=3)).isoformat()
    payload = {
        "dealId": "DL-1001",
        "description": "Send revised onboarding deck to Clara",
        "dueDate": due,
    }
    first = client.post("/v1/followups", json=payload, headers=auth_headers)
    assert first.status_code == 201
    fu_id = first.json()["id"]

    # Duplicate open follow-up on same deal & date returns 409
    dup = client.post("/v1/followups", json=payload, headers=auth_headers)
    assert dup.status_code == 409

    # Mark complete
    done = client.patch(
        f"/v1/followups/{fu_id}",
        json={"completed": True},
        headers=auth_headers,
    )
    assert done.status_code == 200
    assert done.json()["completed"] is True
    assert done.json()["completedAt"] is not None
