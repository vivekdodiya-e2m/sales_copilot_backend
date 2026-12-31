# SalesPilot Backend — FastAPI CRM API, Cerebras AI & Streamable HTTP MCP Server

Backend repository for **SalesPilot**, a B2B agency sales pipeline CRM paired with a live **Model Context Protocol (MCP)** Streamable HTTP server for Claude Desktop and compatible AI clients.

> **Polyrepo Architecture:** This repository ([`sales_copilot_backend`](https://github.com/vivekdodiya-e2m/sales_copilot_backend)) owns the FastAPI server, PostgreSQL + `pgvector` schema, Alembic migrations, idempotent seed loader, Cerebras (`qwen-3.8-27b`) AI services, and Streamable HTTP `/mcp` server. The React + TypeScript web UI lives in the companion repository [**`sales_copilot_frontend`**](https://github.com/vivekdodiya-e2m/sales_copilot_frontend).

---

## Live Deployment & Demo Credentials

| Endpoint | Host | URL |
|---|---|---|
| API Root & OpenAPI Docs | Railway | *Deploy repo root via `railway.toml` and update `<BACKEND_URL>/docs`* |
| Health Check | Railway | `<BACKEND_URL>/health` |
| MCP Streamable HTTP | Railway | `<BACKEND_URL>/mcp` |
| Companion Frontend UI | Vercel | [GitHub: `sales_copilot_frontend`](https://github.com/vivekdodiya-e2m/sales_copilot_frontend) |

### Seeded Demo Admin Account
- **Email**: `ananya@salespilot.io`
- **Password**: `SalesPilotDemo2026!` *(configurable via `DEMO_USER_EMAIL` / `DEMO_USER_PASSWORD`)*

---

## Quick Start with Docker

### Backend + PostgreSQL (`pgvector`) standalone
```bash
cp .env.example .env
# Optional: set CEREBRAS_API_KEY in .env (runs validated fallback if left blank)
docker compose up --build
```

### Full Stack (if `sales_copilot_frontend` is cloned as a sibling folder)
```bash
docker compose --profile fullstack up --build
```

On startup, `entrypoint.sh` waits for PostgreSQL, runs `alembic upgrade head`, executes the idempotent `seed/load_seed.py` loader (25 deals, 28 contacts including both **Rahul Mehta** records, 78 call notes with 384-dim `pgvector` embeddings, and 28 follow-ups), and launches Uvicorn on port `8000`.

---

## Core API & MCP Endpoints

- `GET /health` — Deployment health check (DB connectivity, `pgvector` status, Cerebras config)
- `POST /v1/auth/login`, `GET /v1/auth/me`, `POST /v1/auth/logout` — JWT session auth
- `GET/POST /v1/deals`, `GET/PATCH /v1/deals/{deal_id}` — Agency deals + hybrid `pgvector` search
- `PATCH /v1/deals/{deal_id}/stage` — Stage moves (enforces `confirmed=true` for Won/Lost via HTTP `409`)
- `POST /v1/deals/{deal_id}/notes/extract` — Cerebras (`qwen-3.8-27b`) structured extraction staged as `persisted: false`
- `POST /v1/deals/{deal_id}/notes` — Human-confirmed persistence of note + follow-ups + embeddings
- `POST /v1/deals/{deal_id}/pre-call-brief` — Deterministic CRM facts + grounded AI talking points
- `GET/POST /v1/contacts`, `GET/POST/PATCH /v1/followups` — Contacts (duplicate-name disambiguation) & Follow-ups
- `GET/PATCH /v1/workspace/settings`, `GET /v1/workspace/ai-usage`, `POST /v1/workspace/reset-demo`
- `GET /v1/mcp/config`, `PATCH /v1/mcp/status`, `POST /v1/mcp/tokens`, `POST /v1/mcp/tokens/regenerate`, `GET/PATCH /v1/mcp/tools/{tool_name}`, `POST /v1/mcp/tools/test`, `GET /v1/mcp/confirmations`
- `POST /mcp` — Live MCP (`2025-03-26`) Streamable HTTP JSON-RPC 2.0 endpoint secured by SHA-256 hashed Bearer tokens (`search_deals`, `get_pre_call_brief`, `log_call_note`, `list_due_followups`)

---

## Environment Variables (Names Only)

Never commit `.env` or secrets to Git. Set locally in `.env` and in Railway Variables for production.

- `DATABASE_URL`
- `POSTGRES_USER`
- `POSTGRES_PASSWORD`
- `POSTGRES_DB`
- `APP_ENV`
- `APP_HOST`
- `APP_PORT`
- `PORT` *(provided by Railway)*
- `PUBLIC_API_URL`
- `CORS_ORIGINS` *(include your Vercel frontend origin)*
- `JWT_SECRET_KEY`
- `JWT_ACCESS_TOKEN_EXPIRE_MINUTES`
- `DEMO_USER_EMAIL`
- `DEMO_USER_PASSWORD`
- `CEREBRAS_API_KEY`
- `CEREBRAS_MODEL`
- `AI_REQUEST_TIMEOUT_SECONDS`
- `AI_MAX_RETRIES`
- `EMBEDDING_API_KEY` *(optional; defaults to built-in 384-dim `pgvector` vectorizer)*
- `EMBEDDING_API_BASE_URL`
- `EMBEDDING_MODEL`
- `AUTO_SEED`
- `DEFAULT_MCP_TOKEN_SEED`

---

## Database Schema (PostgreSQL + `pgvector`)

```mermaid
erDiagram
    workspaces ||--o{ users : contains
    workspaces ||--o{ deals : owns
    workspaces ||--o{ contacts : owns
    workspaces ||--o{ deal_notes : owns
    workspaces ||--o{ follow_ups : owns
    workspaces ||--o{ pending_confirmations : stages
    workspaces ||--o{ mcp_tokens : authenticates
    workspaces ||--o{ mcp_tool_configs : configures
    workspaces ||--o{ activity_events : audits
    workspaces ||--o{ ai_usage_logs : meters

    deals ||--o{ contacts : has_stakeholders
    deals ||--o{ deal_notes : logs
    deals ||--o{ follow_ups : schedules
    deals ||--o{ pending_confirmations : targets
    deals ||--o{ activity_events : references
    deals ||--o{ ai_usage_logs : tracks

    contacts ||--o{ follow_ups : assigned_contact
    deal_notes ||--o{ follow_ups : extracted_from
    users ||--o{ mcp_tokens : issued_by

    workspaces {
        string id PK
        string name
        string default_owner
        boolean mcp_server_enabled
        boolean require_won_lost_confirmation
        boolean require_note_extraction_confirmation
    }
    users {
        string id PK
        string workspace_id FK
        string email UK
        string full_name
        string role
        string password_hash
    }
    deals {
        string id PK
        string workspace_id FK
        string agency_name
        integer value
        string stage
        string priority
        date next_followup_date
        vector_384 embedding
    }
    contacts {
        string id PK
        string workspace_id FK
        string deal_id FK
        string name
        string agency_name
        string email
    }
    deal_notes {
        string id PK
        string workspace_id FK
        string deal_id FK
        date date
        string source
        text content
        vector_384 embedding
    }
    follow_ups {
        string id PK
        string workspace_id FK
        string deal_id FK
        string contact_id FK
        string source_note_id FK
        text description
        date due_date
        boolean completed
    }
    pending_confirmations {
        string id PK
        string workspace_id FK
        string deal_id FK
        string kind
        string status
        json payload
    }
    mcp_tokens {
        string id PK
        string workspace_id FK
        string token_hash UK
        string token_prefix
        string token_last4
        boolean is_active
    }
    mcp_tool_configs {
        string id PK
        string workspace_id FK
        string tool_name
        boolean enabled
    }
    activity_events {
        string id PK
        string workspace_id FK
        string deal_id FK
        string title
        string category
    }
    ai_usage_logs {
        string id PK
        string workspace_id FK
        string deal_id FK
        string operation
        string provider
        string model
        integer total_tokens
        float estimated_cost_usd
    }
```

---

## Repository Layout

```text
sales_copilot_backend/
├── app/
│   ├── api/            # REST routes (/v1/*, /health) & Streamable HTTP MCP (/mcp)
│   ├── services/       # Business logic, auth, Cerebras AI, pgvector embeddings, MCP
│   ├── models/         # SQLAlchemy 2.0 ORM models & Pydantic v2 schemas
│   └── prompts/        # Versioned prompt files (extract_followups_v1.md, pre_call_brief_v1.md)
├── migrations/         # Alembic migrations (0001_initial_schema.py)
├── seed/               # 25-deal sample_data.json + idempotent load_seed.py
├── tests/              # 17 Pytest integration & protocol tests
├── Dockerfile
├── docker-compose.yml
├── railway.toml
├── .github/workflows/ci.yml
├── .env.example
├── DECISIONS.md
└── README.md
```

---

## Running Lint & Tests Locally

```bash
python -m venv .venv
# Linux/macOS: source .venv/bin/activate | Windows: .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
ruff check .
pytest -v
```

---

## Deploying to Railway

1. Create a Railway project and provision **PostgreSQL (`pgvector`)**.
2. Connect this GitHub repository ([`sales_copilot_backend`](https://github.com/vivekdodiya-e2m/sales_copilot_backend)) with Root Directory `.` — Railway automatically uses `railway.toml` (`Dockerfile`) and monitors `/health`.
3. Configure environment variables (`DATABASE_URL`, `JWT_SECRET_KEY`, `CEREBRAS_API_KEY`, `CEREBRAS_MODEL=qwen-3.8-27b`, `PUBLIC_API_URL`, `CORS_ORIGINS=https://<your-vercel-domain>`, `AUTO_SEED=true`).
