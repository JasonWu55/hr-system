# HR AI System

An end-to-end HR platform: a REST **API**, a **FastMCP** tool server, a zero-build admin
**dashboard**, and an **Agno** AI agent fronted by **Telegram** with RAG, persistent memory,
multimodal (image) input, a multi-agent team, and live streaming replies.

> **Live dashboard:** https://hr.whl.tw

Ask the agent things like *「我還剩幾天特休？」*, *「幫我請明天的特休」*, *「病假規定是什麼？」* — it
answers policy questions from a Chinese HR knowledge base **and** performs real actions
(apply / approve leave, clock in/out, query balances) against the HR API.

---

## Architecture

```
                      Telegram user
                           │  text / photo
                           ▼
                  ┌───────────────────┐      RAG (Ollama bge-m3 + LanceDB/Chroma)
                  │  agent-telegram   │◄──── docs/*.md  (11 HR policy docs)
                  │  Agno Team        │
                  │  • policy_agent   │      memory (SQLite, per session_id)
                  │  • hr_actions     │
                  └─────────┬─────────┘
                            │ MCP (streamable-HTTP, Bearer = managed key)
                            ▼
                  ┌───────────────────┐
                  │      hr-mcp       │  FastMCP — 9 HR tools
                  └─────────┬─────────┘
                            │ HTTP + Bearer (token forwarded)
   browser                  ▼
   (admin) ──► ┌───────────────────┐ proxy ┌───────────────────┐
   signed      │   hr-dashboard    │──────►│      hr-api       │  FastAPI + SQLite
   cookie      │  FastAPI + Jinja2 │ Bearer│  employees, leave │
               └───────────────────┘ admin │  attendance, keys │
                                     token  └───────────────────┘
```

| Service | Tech | Port | Role |
|---|---|---|---|
| `hr-api` | FastAPI + SQLModel + SQLite | 8001 | HR REST API: employees, leave (請假) + approval, balances, attendance, API-key management |
| `hr-mcp` | FastMCP 3.x (streamable-HTTP) | 8000 | Exposes HR operations as 9 MCP tools (per-request managed-key auth) |
| `hr-dashboard` | FastAPI + Jinja2 + Tailwind/Alpine (CDN) | 8002 | Admin console: API keys, employees, leave approvals, attendance, balances, KB viewer |
| `agent-telegram` | Agno v2 + python-telegram-bot v22 | — | AI agent (Team + RAG + memory + multimodal), Telegram front-end |

**Ollama is external** — point `OLLAMA_HOST` in `.env` at an Ollama server that has `bge-m3`
pulled. It is not bundled in compose. Embeddings come from Ollama; the chat LLM comes from any
OpenAI-compatible gateway (`OPENAI_BASE_URL`).

---

## Quick start (Docker)

```bash
cp .env.example .env        # fill OPENAI_*, MCP_BEARER, TELEGRAM_BOT_TOKEN, OLLAMA_HOST,
                            # and the dashboard secrets: HR_ADMIN_TOKEN, ADMIN_PASSWORD, DASHBOARD_SECRET
docker compose up -d --build
```

- HR API docs: http://localhost:8001/docs
- MCP endpoint: http://localhost:8000/mcp
- Dashboard: http://localhost:8002

> **Required secrets.** `HR_ADMIN_TOKEN`, `ADMIN_PASSWORD`, and `DASHBOARD_SECRET` must be set:
> the dashboard refuses to start without `DASHBOARD_SECRET`, and an empty `ADMIN_PASSWORD` makes
> login impossible. Generate strong values, e.g. `openssl rand -hex 32`. Put the dashboard behind
> TLS in production (the session cookie is HttpOnly but not forced Secure).
>
> **Ports** 8000 / 8001 / 8002 must be free (remap in `docker-compose.yml` if not).
> `OLLAMA_HOST` must reach an Ollama server with `bge-m3`. `LLM_MODEL` must be a model the
> `OPENAI_BASE_URL` gateway serves over `/v1/chat/completions`. `VECTOR_DB=chroma` (default)
> works on any CPU; use `lancedb` only on AVX2-capable hosts.

---

## Configuration (`.env`)

| Var | Used by | Purpose |
|---|---|---|
| `OPENAI_BASE_URL` / `OPENAI_API_KEY` / `LLM_MODEL` | agent | OpenAI-compatible chat LLM (must serve `/v1/chat/completions`) |
| `OLLAMA_HOST` / `EMBED_MODEL` | agent | Embeddings for RAG (`bge-m3`, multilingual — strong on Chinese) |
| `VECTOR_DB` | agent | `chroma` (any CPU, default) or `lancedb` (hybrid search, needs AVX2) |
| `MCP_BEARER` | agent, hr-mcp | The agent's credential to call MCP. Validated per-request as a **managed API key**. |
| `MCP_URL` | agent | MCP endpoint (`http://hr-mcp:8000/mcp` in compose) |
| `TELEGRAM_BOT_TOKEN` | agent | BotFather token; enables the Telegram front-end |
| `HR_ADMIN_TOKEN` | hr-api, hr-dashboard | Root/superuser token. Guards key management; the dashboard proxies with it. |
| `ADMIN_PASSWORD` | hr-dashboard | Password to log into the dashboard UI |
| `DASHBOARD_SECRET` | hr-dashboard | Signs the session cookie — set a long random value (**mandatory**) |
| `HR_DB_PATH` / `AGENT_DB_PATH` | hr-api / agent | SQLite file paths |
| `DOCS_PATH` | agent, dashboard | HR policy markdown docs (agent ingests; dashboard shows read-only) |
| `HR_API_PORT` / `HR_MCP_PORT` / `HR_DASHBOARD_PORT` | compose | Host port mappings |

---

## hr-api — REST API

FastAPI + SQLModel over SQLite. Auto-seeds 3 leave types and 4 employees on first start.
Interactive docs at `/docs`.

**Auth model.** Every data endpoint needs a credential — either the **admin token**
(`HR_ADMIN_TOKEN`) or a **managed API key**. Credentials are sent as `Authorization: Bearer <token>`
or `X-API-Key: <token>`. Managed keys carry **scopes** (`read` / `write`); the admin token bypasses
scope checks. Keys are stored as `prefix` + `SHA-256(secret)` and compared in constant time
(`hmac.compare_digest`); plaintext is shown exactly once at creation. Key-management endpoints
require the admin token.

> `MCP_BEARER` is a managed key, not a static server token. On startup hr-api seeds the current
> `MCP_BEARER` value as a managed key (`legacy-mcp-bearer`, `read,write`) so the agent works
> immediately; rotate it by minting a real key in the dashboard.

| Group | Endpoint | Auth |
|---|---|---|
| Health | `GET /healthz` | open |
| Employees | `GET /employees`, `GET /employees/{id}`, `GET /employees/{id}/leave-balance` | read |
| | `POST /employees` (auto-creates this year's balances) | write |
| Leave | `POST /leave` (validates balance; `days = end-start+1`; status `pending`) | write |
| | `GET /leave?employee_id=&status=` | read |
| | `POST /leave/{id}/approve` (atomic balance debit, idempotent), `POST /leave/{id}/reject` | write |
| Attendance | `POST /attendance/clock-in`, `POST /attendance/clock-out` | write |
| | `GET /attendance?employee_id=` | read |
| API keys | `GET /api-keys`, `POST /api-keys`, `POST /api-keys/{id}/revoke` | admin |
| | `GET /apikeys/validate` (returns `client_id` + `scopes`) | any valid key |

**Schema:** `Employee` (self-referential `manager_id`), `LeaveType`, `LeaveBalance`
(employee × type × year, `quota` / `used_days`), `LeaveRequest`
(`pending`→`approved`/`rejected`, `approver_id`), `Attendance` (clock in/out), `ApiKey`.

---

## hr-mcp — MCP tool server

FastMCP 3.x over streamable-HTTP at `/mcp` (port 8000). Exposes 9 tools, each thin-wrapping an
hr-api endpoint via `httpx`:

`get_employee` · `list_employees` · `get_leave_balance` · `apply_leave` · `list_leave_requests` ·
`approve_leave` · `reject_leave` · `clock_in` · `clock_out`

**Auth.** A `TokenVerifier` validates the incoming Bearer token **per request** by calling
hr-api `GET /apikeys/validate`. Keys minted or revoked in the dashboard take effect with no
restart. The validated token is forwarded to all downstream hr-api calls, preserving the caller's
identity and scopes.

---

## hr-dashboard — admin console

Zero-build admin UI (Jinja2 + Tailwind static CSS + Alpine.js/Lucide via CDN) at port 8002.

- **Login:** `ADMIN_PASSWORD` (constant-time compared) → signed server-side session cookie
  (Starlette `SessionMiddleware`, signed by `DASHBOARD_SECRET` via `itsdangerous`). Missing
  `DASHBOARD_SECRET` aborts startup.
- **Pages:** Overview (KPIs + recent pending leave) · API Keys (generate / list / revoke,
  reveal-once secret) · Employees (directory + add) · Leave (approve 核准 / reject 駁回 with
  filters) · Attendance (per-employee, worked hours) · Balances (per-type remaining/used) ·
  Knowledge (read-only viewer of the policy `.md` docs the agent ingests).
- **Proxy pattern:** the browser only talks to the dashboard (same origin, signed cookie). The
  dashboard forwards to hr-api server-side, attaching `HR_ADMIN_TOKEN` as Bearer — the browser
  never holds an hr-api credential and there's no CORS to manage. The KB reader guards against
  path traversal (`.md` only, must resolve inside `DOCS_PATH`).

---

## agent — Agno AI agent (Telegram)

Agno v2 **Team** of two members sharing one OpenAI-compatible LLM:

- **`policy_agent`** — answers HR policy/rule questions from the RAG knowledge base.
- **`hr_actions_agent`** — performs/queries live HR operations via the MCP tools.

The team router sends policy questions to `policy_agent` and anything needing live data/actions
to `hr_actions_agent`.

- **RAG:** embeds the 11 `docs/*.md` policy files with Ollama `bge-m3` into LanceDB (hybrid
  search) or Chroma (`VECTOR_DB=chroma`). Ingestion is lazy on first chat and resilient — if
  Ollama is unreachable it logs and continues (actions still work; policy answers are ungrounded
  until Ollama is back).
- **Memory:** persistent per `session_id` in SQLite (`AGENT_DB_PATH`); last 5 turns added to
  context, so multi-turn references resolve.
- **Multimodal:** accepts image bytes (e.g. a 診斷證明 photo) passed through to the LLM.
- **Telegram (`bot.py`):** python-telegram-bot v22; `/start`, text, and photo handlers. Replies
  **stream** into a single message with throttled in-place edits (≥0.7s or 60+ new chars), seal +
  continuation past ~4000 chars, and graceful `RetryAfter` / "message not modified" handling.
  Session id is `tg-<user_id>` (per-user memory).

**Knowledge base (`agent/docs/`):** 特休 (annual) · 病假 (sick) · 事假 (personal) · 請假流程
(process) · 加班 (overtime) · 出勤打卡 (attendance) · 婚假喪假產假 (special) · 遠距辦公 (remote) ·
員工福利 (benefits) · 員工行為準則 (conduct) · 請假管理辦法 (leave regulations).

---

## Local dev (no Docker)

Each service has its own `requirements.txt`; use `uv`:

```bash
cd hr-api       && uv run uvicorn app.main:app --port 8001    # terminal 1
cd hr-mcp       && uv run python server.py                    # terminal 2
cd hr-dashboard && uv run uvicorn app.main:app --port 8002    # terminal 3 (admin UI)
cd agent        && uv run python chat_cli.py                  # terminal 4 (local Q&A REPL)
```

## Tests

```bash
cd hr-api && uv run pytest         # API auth, leave/approval flow, key lifecycle, legacy shim
cd hr-mcp && uv run python test_client.py   # MCP tool discovery + auth + leave flow
cd agent  && uv run pytest test_bot_stream.py   # Telegram streaming/throttling (no network)
# test_agent.py / test_rag.py exercise the live agent (need MCP + Ollama running)
```

## Telegram

Set `TELEGRAM_BOT_TOKEN`, then `agent-telegram` runs the bot. Ask in Chinese or English —
*「我還剩幾天特休？」*, *「幫我請明天的特休」*, *「病假規定是什麼？」*. Send a photo (e.g. 診斷證明);
replies stream live.
