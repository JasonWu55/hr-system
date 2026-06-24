"""HR AI agent core (Agno v2).

A coordinating ``Team`` of two member agents that share one OpenAI-compatible
model:

* **policy_agent** owns a ``Knowledge`` base (RAG over the HR policy markdown in
  ``DOCS_PATH``) and answers HR-policy questions in the user's language.
* **hr_actions_agent** owns ``MCPTools`` (the HR MCP server) and performs/queries
  real HR actions: leave application, balance, attendance.

The team router decides which member(s) handle each message. Team + members use a
shared ``SqliteDb`` so conversations persist per ``session_id`` (multi-turn
memory via ``add_history_to_context``).

Public surface::

    await chat(session_id, text, image_bytes=None) -> AsyncIterator[StreamItem]
    await aclose()

``chat`` lazily builds the team on first call and keeps the MCP connection alive
for the process lifetime. Knowledge ingestion is ALSO lazy: it runs on the first
chat (not at import, not at construction) and only if the vector store is empty.
If Ollama is unreachable the ingestion step logs a clear error and is skipped --
the module still imports, the Team still builds, and MCP/action queries still
work. Streaming yields text chunks as they are produced.

Vector DB: defaults to LanceDb (hybrid search) as specified. Set
``VECTOR_DB=chroma`` to use ChromaDb instead -- LanceDb's prebuilt wheels require
AVX2 CPU instructions, which some virtualised hosts lack; chroma is a CPU-only
fallback that keeps the exact same RAG pipeline (same Ollama bge-m3 embedder).
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import AsyncIterator, NamedTuple, Optional

from agno.agent import Agent, RunEvent
from agno.db.sqlite import SqliteDb
from agno.knowledge.embedder.ollama import OllamaEmbedder
from agno.knowledge.knowledge import Knowledge
from agno.media import Image
from agno.models.openai.like import OpenAILike
from agno.team import Team, TeamRunEvent
from agno.tools.mcp import MCPTools
from agno.tools.mcp.params import StreamableHTTPClientParams

logger = logging.getLogger("hr_agent")


class StreamItem(NamedTuple):
    """One item in the ``chat()`` stream.

    ``kind`` is ``"content"`` (an answer text delta), ``"tool_start"`` or
    ``"tool_done"`` (a tool-call status the front-end can show the user). For the
    tool kinds, ``text`` is a friendly, user-facing label.
    """

    kind: str
    text: str


# Friendly zh labels for the tools we surface to the user: the RAG knowledge
# search and the MCP HR actions. Unknown tools fall back to a generic label.
_TOOL_LABELS = {
    "search_knowledge_base": "🔍 搜尋公司規定",
    "get_leave_balance": "🔧 查詢假別餘額",
    "apply_leave": "📝 送出請假申請",
    "list_leave_requests": "📋 查詢請假紀錄",
    "approve_leave": "✅ 核准請假",
    "reject_leave": "🚫 駁回請假",
    "clock_in": "🕘 上班打卡",
    "clock_out": "🕔 下班打卡",
    "get_employee": "👤 查詢員工資料",
    "list_employees": "👥 查詢員工名單",
}


def _tool_label(tool_name: str | None) -> str:
    name = tool_name or "tool"
    return _TOOL_LABELS.get(name, f"🔧 {name}")

# --------------------------------------------------------------------------- #
# Config (all from env; sensible local defaults)
# --------------------------------------------------------------------------- #
OPENAI_BASE_URL = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
LLM_MODEL = os.environ.get("LLM_MODEL", "gpt-5.2")

MCP_URL = os.environ.get("MCP_URL", "http://localhost:8000/mcp")
MCP_BEARER = os.environ.get("MCP_BEARER", "local-dev-token")

OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "http://localhost:11434")
EMBED_MODEL = os.environ.get("EMBED_MODEL", "bge-m3")

AGENT_DB_PATH = os.environ.get("AGENT_DB_PATH", "./data/agent.db")
LANCEDB_PATH = os.environ.get("LANCEDB_PATH", "./data/lancedb")
DOCS_PATH = os.environ.get("DOCS_PATH", "./docs")

VECTOR_DB = os.environ.get("VECTOR_DB", "lancedb").lower()
KNOWLEDGE_TABLE = "hr_policies"

# Lazy knowledge ingestion runs on first chat by default. Set INGEST_ON_CHAT=0
# to disable it entirely (used by tests that have no Ollama available, and to
# prove the Team constructs/answers MCP actions without touching Ollama).
INGEST_ON_CHAT = os.environ.get("INGEST_ON_CHAT", "1").lower() not in {"0", "false", "no"}

# Demo identity: no real auth in scope (see plan). The actions agent assumes the
# current user is employee 1 unless the user names someone else.
DEFAULT_EMPLOYEE_ID = int(os.environ.get("DEFAULT_EMPLOYEE_ID", "1"))
DEFAULT_EMPLOYEE_NAME = os.environ.get("DEFAULT_EMPLOYEE_NAME", "王小明")

# Timezone for the current-datetime injected into the prompt (Agno native), so
# the agent can resolve relative leave dates ("今天"/"下週一") correctly.
TZ_IDENTIFIER = os.environ.get("TZ_IDENTIFIER", "Asia/Taipei")


def _make_embedder() -> OllamaEmbedder:
    # bge-m3 produces 1024-dim embeddings.
    return OllamaEmbedder(id=EMBED_MODEL, host=OLLAMA_HOST, dimensions=1024)


def _make_vector_db():
    """Build the configured vector DB with the Ollama bge-m3 embedder.

    Constructing the vector DB does NOT contact Ollama -- the embedder is only
    invoked when content is ingested or a search is performed. So this is safe
    to call even when Ollama is unreachable.
    """
    embedder = _make_embedder()
    if VECTOR_DB == "chroma":
        from agno.vectordb.chroma import ChromaDb

        return ChromaDb(
            collection=KNOWLEDGE_TABLE,
            path=LANCEDB_PATH,  # reuse the same on-disk location for persistence
            persistent_client=True,
            embedder=embedder,
        )
    # default: LanceDb with hybrid (vector + keyword) search
    from agno.vectordb.lancedb import LanceDb, SearchType

    return LanceDb(
        uri=LANCEDB_PATH,
        table_name=KNOWLEDGE_TABLE,
        search_type=SearchType.hybrid,
        embedder=embedder,
    )


async def _vector_count(vector_db) -> int:
    """Best-effort count of already-indexed rows (for idempotent ingestion)."""
    for name in ("get_count", "count"):
        fn = getattr(vector_db, name, None)
        if fn is None:
            continue
        try:
            res = fn()
            if asyncio.iscoroutine(res):
                res = await res
            return int(res)
        except Exception:
            continue
    # Fall back to existence check -> treat "exists" as "has content".
    for name in ("async_exists", "exists"):
        fn = getattr(vector_db, name, None)
        if fn is None:
            continue
        try:
            res = fn()
            if asyncio.iscoroutine(res):
                res = await res
            return 1 if res else 0
        except Exception:
            continue
    return 0


# --------------------------------------------------------------------------- #
# Shared state
# --------------------------------------------------------------------------- #
# The MCP connection is NOT kept as a process-wide singleton: agno's
# streamable-http client cannot be re-entered across separate ``arun()`` streams
# (the second tool call raises "asynchronous generator is already running"). So
# we open a fresh MCP connection per ``chat`` call via ``async with MCPTools``
# and build the Team around it. The expensive/stateful pieces -- the SQLite
# memory DB, the vector DB and the (ingested-once) Knowledge base -- ARE shared
# globals, so per-call Team construction stays cheap and multi-turn memory +
# RAG are unaffected (memory lives in SQLite keyed by session_id).
_db: Optional[SqliteDb] = None
_knowledge: Optional[Knowledge] = None
_vector_db = None
_init_lock = asyncio.Lock()
_ingest_lock = asyncio.Lock()
_ingest_done = False  # idempotency guard so we only attempt ingestion once


def _model() -> OpenAILike:
    return OpenAILike(id=LLM_MODEL, api_key=OPENAI_API_KEY, base_url=OPENAI_BASE_URL)


async def _init_shared() -> None:
    """Build (once) the shared SQLite memory DB, vector DB and Knowledge base.

    Does NOT contact Ollama (embedding only happens at ingest/search) and does
    NOT open the MCP connection, so it succeeds even when OLLAMA_HOST or the MCP
    server is unreachable.
    """
    global _db, _knowledge, _vector_db
    if _knowledge is not None:
        return
    async with _init_lock:
        if _knowledge is not None:
            return
        _db = SqliteDb(db_file=AGENT_DB_PATH)
        _vector_db = _make_vector_db()
        _knowledge = Knowledge(
            name="HR Policies",
            description="Company HR policy documents (annual/sick/personal leave, "
            "attendance, overtime, remote work, benefits, conduct).",
            vector_db=_vector_db,
        )


def _build_team(mcp_tools: MCPTools) -> Team:
    """Construct the two-member Team around an already-connected ``mcp_tools``.

    Cheap (pure Python object graph, no I/O): called once per chat. The shared
    SQLite ``_db`` makes conversation history persist across these rebuilds.
    """
    policy_agent = Agent(
        name="policy_agent",
        role="Answer HR policy and rule questions using the company policy "
        "knowledge base (annual leave/特休, sick leave/病假, personal "
        "leave/事假, attendance, overtime, remote work, benefits, conduct).",
        model=_model(),
        db=_db,
        knowledge=_knowledge,
        search_knowledge=True,
        add_history_to_context=True,
        num_history_runs=5,
        add_datetime_to_context=True,
        timezone_identifier=TZ_IDENTIFIER,
        instructions=[
            "Answer strictly from the HR policy knowledge base; cite the "
            "concrete number/rule (e.g. days, thresholds).",
            "Reply in the same language as the user's question (Chinese or "
            "English).",
            "If the policy docs do not cover the question, say so plainly.",
        ],
        markdown=True,
    )

    hr_actions_agent = Agent(
        name="hr_actions_agent",
        role="Perform and query real HR actions via the HR system tools: "
        "leave balance, apply leave, list/approve/reject leave, clock "
        "in/out, employee lookup.",
        model=_model(),
        db=_db,
        tools=[mcp_tools],
        add_history_to_context=True,
        num_history_runs=5,
        add_datetime_to_context=True,
        timezone_identifier=TZ_IDENTIFIER,
        instructions=[
            f"The current user is employee_id={DEFAULT_EMPLOYEE_ID} "
            f"({DEFAULT_EMPLOYEE_NAME}). Use this id for 'me'/'my'/'我' "
            "unless the user names a different employee.",
            "Resolve relative dates (今天/明天/下週一/this Friday) against the "
            "current datetime shown in your context before calling any tool.",
            "When a tool returns an 'error' field, report it plainly.",
            "Reply in the same language as the user.",
        ],
        markdown=True,
    )

    return Team(
        name="HR Assistant",
        model=_model(),
        members=[policy_agent, hr_actions_agent],
        db=_db,
        add_history_to_context=True,
        num_history_runs=5,
        add_datetime_to_context=True,
        timezone_identifier=TZ_IDENTIFIER,
        instructions=[
            "You are an HR assistant for company staff.",
            "Dates the user gives are relative to the current datetime shown in "
            "your context; resolve them before delegating or answering.",
            "Route policy/rule questions to policy_agent and any request that "
            "needs live data or an action (balance, apply leave, attendance, "
            "employee info) to hr_actions_agent. A message may need both.",
            f"The current user is employee_id={DEFAULT_EMPLOYEE_ID} "
            f"({DEFAULT_EMPLOYEE_NAME}) unless told otherwise.",
            "Always answer in the user's language (Chinese or English).",
        ],
        markdown=True,
    )


def _new_mcp_tools() -> MCPTools:
    # The bearer header is carried in StreamableHTTPClientParams (MCPTools itself
    # does not take a `headers=` kwarg in agno v2).
    return MCPTools(
        transport="streamable-http",
        server_params=StreamableHTTPClientParams(
            url=MCP_URL,
            headers={"Authorization": f"Bearer {MCP_BEARER}"},
        ),
    )


async def _ensure_ingested() -> None:
    """Ingest the policy docs into the vector DB on first chat, if needed.

    Idempotent: skips if the vector table is already populated, or once a prior
    attempt has run this process. Resilient: if Ollama is unreachable the failure
    is logged clearly and swallowed -- the agent keeps working (MCP actions still
    function, policy answers will just be ungrounded until Ollama is available).
    """
    global _ingest_done
    if not INGEST_ON_CHAT or _ingest_done:
        return

    async with _ingest_lock:
        if _ingest_done:
            return
        _ingest_done = True  # mark up-front: never retry on every chat

        docs_dir = Path(DOCS_PATH)
        if not docs_dir.exists():
            logger.error("DOCS_PATH does not exist, skipping RAG ingestion: %s",
                         docs_dir.resolve())
            return

        try:
            existing = await _vector_count(_vector_db)
            if existing > 0:
                logger.info("RAG knowledge already indexed (%d rows); skipping ingest.",
                            existing)
                return
            # Probe Ollama once so a missing host/model surfaces a clear message
            # before we attempt the (longer) ingest. Run in a thread so the
            # synchronous HTTP call doesn't block the event loop.
            emb = await asyncio.to_thread(
                _make_embedder().get_embedding, "健康檢查 health check"
            )
            if not emb:
                raise RuntimeError("Ollama returned an empty embedding")
            await _knowledge.add_content_async(path=str(docs_dir))
            count = await _vector_count(_vector_db)
            logger.info("RAG ingestion complete: %d rows indexed from %s",
                        count, docs_dir)
        except Exception as exc:  # pragma: no cover - depends on Ollama at runtime
            logger.error(
                "RAG ingestion FAILED (Ollama '%s' / model '%s' unreachable?): %s. "
                "Continuing without grounded policy answers; pull the model with "
                "`ollama pull %s` and restart.",
                OLLAMA_HOST, EMBED_MODEL, exc, EMBED_MODEL,
            )


async def chat(
    session_id: str,
    text: str,
    image_bytes: bytes | None = None,
) -> AsyncIterator[StreamItem]:
    """Stream the HR team's answer to ``text`` as ``StreamItem``s.

    Args:
        session_id: conversation key; same id => persistent multi-turn memory.
        text: the user's message.
        image_bytes: optional image (raw bytes) for multimodal questions.

    Yields:
        ``StreamItem``s: ``content`` answer-text deltas interleaved with
        ``tool_start``/``tool_done`` status items (RAG search + MCP actions) so
        the front-end can show what the agent is doing.
    """
    await _init_shared()
    await _ensure_ingested()

    images = [Image(content=image_bytes)] if image_bytes else None

    # Some OpenAI-compatible gateways intermittently 400 a request before any
    # tokens stream. Retry once IF nothing has been emitted yet (safe: we can't
    # un-yield). Once content has streamed, a failure propagates to the caller.
    attempts = int(os.environ.get("LLM_MAX_ATTEMPTS", "2"))
    for attempt in range(1, attempts + 1):
        produced = False
        try:
            # Fresh MCP connection per call, scoped to this run (see note above).
            async with _new_mcp_tools() as mcp_tools:
                team = _build_team(mcp_tools)
                async for event in team.arun(
                    input=text,
                    session_id=session_id,
                    images=images,
                    stream=True,
                    stream_events=True,
                ):
                    etype = getattr(event, "event", None)
                    # The team's own content deltas (TeamRunContent) are the clean,
                    # de-duplicated answer stream.
                    if etype == TeamRunEvent.run_content:
                        content = getattr(event, "content", None)
                        if content and isinstance(content, str):
                            produced = True
                            yield StreamItem("content", content)
                    # Surface MEMBER tool calls (the real RAG search + MCP actions);
                    # team-level "TeamToolCall*" delegation events are skipped as
                    # noise — RunEvent.* matches only member ("ToolCall*") events.
                    elif etype == RunEvent.tool_call_started:
                        tool = getattr(event, "tool", None)
                        produced = True
                        yield StreamItem(
                            "tool_start", _tool_label(getattr(tool, "tool_name", None))
                        )
                    elif etype == RunEvent.tool_call_completed:
                        tool = getattr(event, "tool", None)
                        produced = True
                        yield StreamItem(
                            "tool_done", _tool_label(getattr(tool, "tool_name", None))
                        )
            return
        except Exception as exc:
            if produced or attempt >= attempts:
                raise
            logger.warning(
                "model run failed before output (attempt %d/%d), retrying: %s",
                attempt, attempts, exc,
            )


async def aclose() -> None:
    """Reset shared state. Safe to call multiple times.

    The MCP connection is opened/closed per ``chat`` call, so there is no
    long-lived connection to tear down here; we just drop the shared singletons.
    """
    global _db, _knowledge, _vector_db, _ingest_done
    _db = None
    _knowledge = None
    _vector_db = None
    _ingest_done = False
