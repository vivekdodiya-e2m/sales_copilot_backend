# Architectural & Engineering Decisions — SalesPilot Backend (`sales_copilot_backend`)

## 1. What I built (2-3 lines)
SalesPilot Backend is a standalone FastAPI + PostgreSQL (`pgvector`) API and live Streamable HTTP Model Context Protocol (MCP) server powering the SalesPilot B2B agency CRM ([`sales_copilot_frontend`](https://github.com/vivekdodiya-e2m/sales_copilot_frontend)). It manages agency deals, contacts, chronological call notes, follow-ups, Groq (`openai/gpt-oss-20b`) structured AI extraction, hybrid `pgvector` search, and server-enforced human-in-the-loop confirmation gates.

## 2. Why this approach
- **Polyrepo split (`sales_copilot_backend` + `sales_copilot_frontend`)**: Keeps server secrets, Python/PostgreSQL/Alembic/MCP dependencies, Railway deployments, and backend CI completely isolated from the React/Vite/Vercel frontend lifecycle. Both services communicate strictly over versioned REST (`/v1/*`) and JSON-RPC 2.0 (`/mcp`) contracts.
- **Bundling `seed/` inside `sales_copilot_backend`**: Keeps Alembic migrations, idempotent seed loading, demo reset, and `pytest` fixtures 100% self-contained in this repository with zero cross-repo file references.
- **Groq Python SDK (`openai/gpt-oss-20b`) with strict JSON Schema output**: Considered OpenAI GPT-4o, Claude, and Cerebras directly; chose Groq (`openai/gpt-oss-20b` default, with automatic `json_object` fallback for models like `llama-3.3-70b-versatile`) for sub-second LPU structured extraction latency and low token cost, backed by Pydantic v2 validation, date clamping, cost logging, and a deterministic fallback extractor if `GROQ_API_KEY` is unset or times out.
- **`pgvector` inside PostgreSQL**: Avoids split-brain sync with an external vector DB; 384-dim embeddings live transactionally on `deals` and `deal_notes` with HNSW cosine indexes (`vector_cosine_ops`).
- **Two-phase `pending_confirmations` table**: AI/MCP writes (`log_call_note`) never persist directly to `deal_notes` or `follow_ups`; they stage a confirmation row (`persisted: false`) until explicitly approved.

## 3. Data model
11 tables managed by Alembic (`migrations/versions/0001_initial_schema.py`):
- `workspaces`: Tenant settings, `mcp_server_enabled` toggle, Won/Lost and note-extraction guardrail flags.
- `users`: PBKDF2-SHA256 authenticated workspace users/admins (`email` unique, `role`).
- `deals`: Agency opportunities (`DL-1001`..), stage, priority, USD value, `primary_contact_id`, `next_followup_date`, `closed_reason`, and `embedding vector(384)` (HNSW indexed).
- `contacts`: Stakeholders (`CT-2001`..) scoped by `deal_id` and `agency_name` so duplicate names (**Rahul Mehta** at **BrightWave Agency** `DL-1012` vs **PixelCraft Studio** `DL-1007`) remain strictly disambiguated.
- `deal_notes`: Chronological call notes (`NT-4001`..), `source`, confirmed action-item snapshots, and `embedding vector(384)` (HNSW indexed).
- `follow_ups`: Tasks (`FU-3001`..) linked to `deal_id`, `contact_id`, optional `source_note_id`, indexed on `(workspace_id, completed, due_date)`.
- `pending_confirmations`: Staged AI/MCP write proposals (`pending` | `confirmed` | `cancelled`) with `extraction_mode`.
- `mcp_tokens`: SHA-256 hashed Bearer tokens (`token_hash` unique) storing only prefix + last4 for safe UI masking.
- `mcp_tool_configs`: Per-tool enable/disable switches for the 4 MCP tools.
- `activity_events`: Audit trail of CRM, MCP, and human confirmation actions.
- `ai_usage_logs`: Per-call token counts, latency, model, prompt version, provider, and estimated USD spend.

## 4. Where AI is used and how
- **Plain code handles**: JWT auth, RBAC, SHA-256 MCP Bearer auth, CRUD persistence, `HTTP 409` Won/Lost blocking, duplicate-name disambiguation, follow-up deduplication, Overdue/Today/Upcoming bucketing, and deterministic assembly of factual CRM fields in `get_pre_call_brief`.
- **AI handles**:
  1. Extracting follow-ups and resolved ISO due dates from plain-English call notes (`app/prompts/extract_followups_v1.md`).
  2. Synthesizing grounded executive summary, talking points, and risk flags in `get_pre_call_brief` (`app/prompts/pre_call_brief_v1.md`).
  3. 384-dim `pgvector` embeddings for semantic matching inside `search_deals` and `/v1/deals`.
- **Verification**: Strict JSON Schema constrained decoding on Groq (with automatic `json_object` fallback for non-`json_schema` models) -> stripping optional `<think>` / markdown wrappers -> Pydantic v2 validation -> date clamping (`[today - 7d, today + 365d]`) + deduplication -> mandatory human review before DB commit.

## 5. How I handled messy input
- Pydantic v2 rejects blank notes (<5 chars), oversized notes (>10,000 chars), negative values, invalid emails, and invalid enums with structured `422` errors.
- Identical contact names trigger `disambiguation_notice`; duplicate open follow-ups return `409` (or increment `skippedDuplicates` on note confirm).
- Unconfirmed Won/Lost moves return `409 Conflict (CONFIRMATION_REQUIRED)`.
- Malformed MCP JSON returns `-32700`, unknown methods return `-32601`, disabled tools return `TOOL_DISABLED`, invalid/revoked Bearer tokens return `401`.
- Groq timeouts (`15s`, `2` retries) or invalid output fall back cleanly to the deterministic rule-based extractor with a warning banner.

## 6. Architecture and deployment
- **This repo (`sales_copilot_backend`)**: FastAPI + Uvicorn + PostgreSQL (`pgvector`) in Docker (`Dockerfile`, `docker-compose.yml`), deployed on **Railway** via `railway.toml` (Root Directory `.`, `/health` check).
- **Companion repo (`sales_copilot_frontend`)**: React 18 + Vite SPA deployed on **Vercel** (`vercel.json`, Root Directory `.`), pointing `VITE_API_BASE_URL` to this Railway backend URL.
- **Local full-stack**: `docker compose up --build` starts DB + backend; `docker compose --profile fullstack up --build` also launches the sibling `../sales_copilot_frontend` container.

## 7. Cost and limits
- **Groq `openai/gpt-oss-20b`** (est. \$0.17 / 1M input & \$0.36 / 1M output tokens):
  - Call note extraction (~450 in / ~150 out tokens): ~**\$0.00013 per note**.
  - Pre-call brief synthesis (~850 in / ~270 out tokens): ~**\$0.00024 per brief**.
  - Built-in 384-dim `pgvector` embeddings: **\$0.00** (optional `EMBEDDING_API_KEY` supported).
- **What breaks first**: Groq tier RPM/TPM rate limits (mitigated by retries + deterministic fallback), followed by single-worker Uvicorn / DB pool saturation (`pool_size=5, max_overflow=10`) above ~50 concurrent users.

## 8. What I skipped and what I'd add next
- Skipped: Gmail/Calendar OAuth sync, multi-tenant org signup, refresh-token rotation, Redis rate limiting on `/mcp` and `/v1/auth/login`, and automated OpenAPI-to-TypeScript contract publishing between repos.
- Next: Add Redis sliding-window rate limits, publish `/openapi.json` contract tests in CI between the two repos, and add direct MCP stage-change staging into `pending_confirmations`.

## 9. Demo steps and what happened in each
1. `GET /health` returned `200 OK` with DB connected and `openai/gpt-oss-20b` configured on Groq.
2. `alembic upgrade head` + double-run `python seed/load_seed.py` created all 11 tables and idempotently loaded 25 deals, 28 contacts, 78 notes, and 28 follow-ups.
3. Unauthenticated requests returned `401`; `POST /v1/auth/login` with demo credentials returned a valid admin JWT.
4. `GET /v1/deals?contact=Rahul+Mehta` returned 2 distinct agency deals (`DL-1012` & `DL-1007`) with `duplicateContactNames: ["Rahul Mehta"]`; semantic query `"legal security MSA redlines"` retrieved `DL-1012`.
5. Unconfirmed Won/Lost update returned `409 Conflict`; confirmed update succeeded.
6. Call note extraction staged follow-ups (`persisted: false`, zero writes to `deal_notes`/`follow_ups`); explicit confirmation persisted note + follow-ups and logged tokens/cost in `ai_usage_logs`.
7. `POST /mcp` verified Bearer auth, `tools/list` (4 tools), all 4 tool executions, tool disable toggle, and immediate `401` invalidation on token rotation.
