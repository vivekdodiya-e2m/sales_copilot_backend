from __future__ import annotations

from fastapi.testclient import TestClient


def test_mcp_endpoint_requires_valid_bearer_token(client: TestClient):
    no_auth = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert no_auth.status_code == 401

    bad_auth = client.post(
        "/mcp",
        headers={"Authorization": "Bearer sp_mcp_invalid_token"},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
    )
    assert bad_auth.status_code == 401


def test_mcp_initialize_and_tools_list(client: TestClient, mcp_headers: dict[str, str]):
    init = client.post(
        "/mcp",
        headers=mcp_headers,
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
    )
    assert init.status_code == 200
    assert init.json()["result"]["protocolVersion"] == "2025-03-26"

    listed = client.post(
        "/mcp",
        headers=mcp_headers,
        json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    )
    assert listed.status_code == 200
    tool_names = [t["name"] for t in listed.json()["result"]["tools"]]
    assert tool_names == [
        "search_deals",
        "get_pre_call_brief",
        "log_call_note",
        "list_due_followups",
    ]


def test_mcp_handles_malformed_json_and_unknown_method(
    client: TestClient, mcp_headers: dict[str, str]
):
    bad_json = client.post("/mcp", headers=mcp_headers, content="{not-json")
    assert bad_json.status_code == 400
    assert bad_json.json()["error"]["code"] == -32700

    unknown = client.post(
        "/mcp",
        headers=mcp_headers,
        json={"jsonrpc": "2.0", "id": 9, "method": "nonexistent/method"},
    )
    assert unknown.status_code == 200
    assert unknown.json()["error"]["code"] == -32601


def test_mcp_all_four_tools_and_confirmation_gate(
    client: TestClient, auth_headers: dict[str, str], mcp_headers: dict[str, str]
):
    # 1. search_deals with duplicate contact name disambiguation
    s_resp = client.post(
        "/mcp",
        headers=mcp_headers,
        json={
            "jsonrpc": "2.0",
            "id": 10,
            "method": "tools/call",
            "params": {"name": "search_deals", "arguments": {"contact": "Rahul Mehta"}},
        },
    )
    assert s_resp.status_code == 200
    s_data = s_resp.json()["result"]["structuredContent"]
    assert s_data["count"] == 2
    assert "disambiguation_notice" in s_data

    # 2. get_pre_call_brief
    b_resp = client.post(
        "/mcp",
        headers=mcp_headers,
        json={
            "jsonrpc": "2.0",
            "id": 11,
            "method": "tools/call",
            "params": {"name": "get_pre_call_brief", "arguments": {"deal_id": "DL-1012"}},
        },
    )
    assert b_resp.status_code == 200
    b_data = b_resp.json()["result"]["structuredContent"]
    assert b_data["deal_id"] == "DL-1012"
    assert b_data["agency"] == "BrightWave Agency"
    assert len(b_data["recent_notes"]) >= 1
    assert len(b_data["ai_insights"]["talking_points"]) >= 1

    # 3. list_due_followups
    f_resp = client.post(
        "/mcp",
        headers=mcp_headers,
        json={
            "jsonrpc": "2.0",
            "id": 12,
            "method": "tools/call",
            "params": {
                "name": "list_due_followups",
                "arguments": {"date_range": "all", "status": "overdue"},
            },
        },
    )
    assert f_resp.status_code == 200
    f_data = f_resp.json()["result"]["structuredContent"]
    assert f_data["count"] >= 1
    assert f_data["summary"]["overdue"] == f_data["count"]

    # 4. log_call_note MUST NOT persist until confirmed
    notes_before = len(client.get("/v1/deals/DL-1012", headers=auth_headers).json()["notes"])
    l_resp = client.post(
        "/mcp",
        headers=mcp_headers,
        json={
            "jsonrpc": "2.0",
            "id": 13,
            "method": "tools/call",
            "params": {
                "name": "log_call_note",
                "arguments": {
                    "deal_id": "DL-1012",
                    "note_content": "Spoke with Rahul Mehta. Send final invoice tomorrow and check in Friday.",
                },
            },
        },
    )
    assert l_resp.status_code == 200
    l_data = l_resp.json()["result"]["structuredContent"]
    assert l_data["status"] == "confirmation_required"
    assert l_data["persisted"] is False
    conf_id = l_data["confirmation_id"]

    # Still not persisted in deal_notes
    notes_mid = len(client.get("/v1/deals/DL-1012", headers=auth_headers).json()["notes"])
    assert notes_mid == notes_before

    # Confirm via admin queue endpoint
    pending_list = client.get("/v1/mcp/confirmations", headers=auth_headers).json()
    pending_item = next(p for p in pending_list if p["id"] == conf_id)

    confirm = client.post(
        f"/v1/mcp/confirmations/{conf_id}/confirm",
        headers=auth_headers,
        json={
            "content": pending_item["payload"]["noteContent"],
            "source": "mcp_claude",
            "confirmedFollowUps": pending_item["payload"]["extractedItems"],
        },
    )
    assert confirm.status_code == 200
    notes_after = len(client.get("/v1/deals/DL-1012", headers=auth_headers).json()["notes"])
    assert notes_after == notes_before + 1


def test_mcp_token_rotation_and_tool_toggles(
    client: TestClient, auth_headers: dict[str, str], mcp_headers: dict[str, str]
):
    # Disable search_deals
    toggle_off = client.patch(
        "/v1/mcp/tools/search_deals",
        headers=auth_headers,
        json={"enabled": False},
    )
    assert toggle_off.status_code == 200

    blocked = client.post(
        "/mcp",
        headers=mcp_headers,
        json={
            "jsonrpc": "2.0",
            "id": 20,
            "method": "tools/call",
            "params": {"name": "search_deals", "arguments": {}},
        },
    )
    assert blocked.json()["result"]["isError"] is True
    assert blocked.json()["result"]["structuredContent"]["error"]["code"] == "TOOL_DISABLED"

    # Re-enable search_deals
    client.patch("/v1/mcp/tools/search_deals", headers=auth_headers, json={"enabled": True})

    # Rotate MCP token -> old token immediately returns 401, new token works
    rotated = client.post("/v1/mcp/tokens/regenerate", headers=auth_headers)
    assert rotated.status_code == 200
    new_token = rotated.json()["rawToken"]

    old_call = client.post(
        "/mcp",
        headers=mcp_headers,
        json={"jsonrpc": "2.0", "id": 21, "method": "ping"},
    )
    assert old_call.status_code == 401

    new_call = client.post(
        "/mcp",
        headers={"Authorization": f"Bearer {new_token}", "Content-Type": "application/json"},
        json={"jsonrpc": "2.0", "id": 22, "method": "ping"},
    )
    assert new_call.status_code == 200
