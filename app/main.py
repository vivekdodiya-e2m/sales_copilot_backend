from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api import auth, contacts, deals, followups, health, mcp_admin, mcp_server, workspace
from app.config import get_settings

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)

settings = get_settings()

app = FastAPI(
    title="SalesPilot CRM & MCP Server API",
    version="1.0.0",
    description=(
        "B2B agency sales pipeline CRM backend with PostgreSQL + pgvector hybrid search, "
        "Cerebras AI follow-up extraction, and Streamable HTTP Model Context Protocol (MCP) server."
    ),
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(_request: Request, exc: RequestValidationError):
    """Return clean, readable validation messages for messy inputs."""
    errors = []
    for err in exc.errors():
        loc = ".".join(str(p) for p in err.get("loc", []))
        errors.append({"field": loc, "message": err.get("msg", "Invalid input")})
    return JSONResponse(
        status_code=422,
        content={
            "detail": "Input validation failed. Please check the submitted fields.",
            "errors": errors,
        },
    )


app.include_router(health.router)
app.include_router(auth.router)
app.include_router(deals.router)
app.include_router(contacts.router)
app.include_router(followups.router)
app.include_router(workspace.router)
app.include_router(mcp_admin.router)
app.include_router(mcp_server.router)


@app.get("/")
def root() -> dict:
    return {
        "service": "SalesPilot CRM & MCP Server",
        "docs": "/docs",
        "health": "/health",
        "mcp_endpoint": "/mcp",
    }
