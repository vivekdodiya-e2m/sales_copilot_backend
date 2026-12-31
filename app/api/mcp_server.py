from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.orm import Workspace
from app.services.auth_service import authenticate_mcp_token
from app.services.mcp_service import MCP_PROTOCOL_VERSION, handle_mcp_jsonrpc

router = APIRouter(tags=["mcp-protocol"])


def _extract_bearer_token(authorization: str | None) -> str | None:
    if not authorization:
        return None
    parts = authorization.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    return parts[1].strip()


@router.post("/mcp")
async def mcp_streamable_http_endpoint(
    request: Request,
    authorization: str | None = Header(default=None),
    accept: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    """
    Real Model Context Protocol (2025-03-26) Streamable HTTP endpoint.
    Authenticates Bearer token against hashed mcp_tokens in PostgreSQL.
    """
    raw_token = _extract_bearer_token(authorization)
    token_row = authenticate_mcp_token(db, raw_token)
    if token_row is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid, missing, or revoked MCP Bearer token.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    workspace = db.get(Workspace, token_row.workspace_id)
    if workspace is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Workspace associated with token was not found.",
        )

    try:
        body = await request.json()
    except Exception:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "Parse error: invalid JSON payload."},
            },
        )

    http_status, response_payload = await handle_mcp_jsonrpc(
        db,
        workspace=workspace,
        body=body,
        caller_label=token_row.label,
    )

    if response_payload is None:
        return Response(status_code=http_status)

    headers = {"MCP-Protocol-Version": MCP_PROTOCOL_VERSION}

    # If client strictly asks for text/event-stream (without application/json), stream SSE frame
    accept_lower = (accept or "").lower()
    if "text/event-stream" in accept_lower and "application/json" not in accept_lower:
        sse_body = f"event: message\ndata: {json.dumps(response_payload)}\n\n"
        return PlainTextResponse(
            content=sse_body,
            status_code=http_status,
            media_type="text/event-stream",
            headers=headers,
        )

    return JSONResponse(
        content=response_payload,
        status_code=http_status,
        headers=headers,
    )


@router.get("/mcp")
def mcp_endpoint_info() -> JSONResponse:
    """Inform clients that this Streamable HTTP endpoint accepts POST JSON-RPC 2.0 requests."""
    return JSONResponse(
        status_code=status.HTTP_405_METHOD_NOT_ALLOWED,
        content={
            "detail": (
                "SalesPilot MCP Streamable HTTP endpoint expects POST JSON-RPC 2.0 requests "
                "with 'Authorization: Bearer <token>'."
            ),
            "protocolVersion": MCP_PROTOCOL_VERSION,
        },
        headers={"Allow": "POST"},
    )
