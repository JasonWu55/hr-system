"""Live verification of the HR agent core -- WITHOUT Ollama.

This proves everything that is testable without the (remote, user-provided)
Ollama embedding server: the Team constructs with its Knowledge object, MCP
actions work end-to-end against the live HR MCP server, responses stream, and
multi-turn memory persists per session_id.

RAG embedding is DEFERRED (needs OLLAMA_HOST + bge-m3) -- see test_rag.py. Here
ingestion is disabled via INGEST_ON_CHAT=0 so nothing contacts Ollama.

Run with the agent deps and the local test env:
    INGEST_ON_CHAT=0 VECTOR_DB=chroma \
    MCP_URL=http://127.0.0.1:8005/mcp MCP_BEARER=local-dev-token \
    AGENT_DB_PATH=/tmp/agent.db LANCEDB_PATH=/tmp/agent_lancedb DOCS_PATH=./docs \
    uv run --with-requirements requirements.txt python test_agent.py
"""

from __future__ import annotations

import asyncio

import hr_agent
from hr_agent import StreamItem, aclose, chat


async def _collect(session: str, text: str) -> tuple[str, int, list[StreamItem]]:
    """Consume the StreamItem stream.

    Returns the reconstructed answer text (only ``content`` items joined), the
    count of ``content`` chunks, and the full list of items (so callers can also
    assert on ``tool_start``/``tool_done`` status items).
    """
    items: list[StreamItem] = []
    parts: list[str] = []
    async for item in chat(session, text):
        items.append(item)
        if item.kind == "content":
            parts.append(item.text)
    return "".join(parts), len(parts), items


async def main() -> int:
    failures: list[str] = []

    # 4. Construction: the full Team incl. the Knowledge object must build even
    #    though Ollama is unreachable (ingestion is lazy + disabled here). The
    #    team is built per-call around an MCPTools instance (see hr_agent), so
    #    mirror that here: init the shared knowledge/db, then build the team.
    #    _build_team is pure object construction (no I/O), so an un-entered
    #    MCPTools is fine and no live MCP/Ollama connection is needed.
    await hr_agent._init_shared()
    team = hr_agent._build_team(hr_agent._new_mcp_tools())
    ok_team = team is not None and len(team.members) == 2
    ok_knowledge = hr_agent._knowledge is not None
    print(f"[4 construct] team built={ok_team} members={len(team.members)} "
          f"knowledge_obj={ok_knowledge} (INGEST_ON_CHAT={hr_agent.INGEST_ON_CHAT})")
    if not (ok_team and ok_knowledge):
        failures.append("construction: Team/Knowledge did not build")

    sid = "test-session"

    # 1. MCP action -> annual-leave balance for employee 1 (expect 14).
    ans, n, items = await _collect(sid, "員工1還剩幾天特休？")
    print(f"\n[1 action/balance via MCP] chunks={n}\n{ans[:600]}")
    if "14" not in ans:
        failures.append("action: '14' not found in annual-leave balance answer")

    # 1b. The agent must have actually called an MCP tool (a tool_start item).
    if not any(i.kind == "tool_start" for i in items):
        failures.append("action: no 'tool_start' item emitted for the balance query")

    # 2. Streaming -> the answer should arrive in multiple chunks.
    print(f"\n[2 streaming] chunks observed: {n}")
    if n < 2:
        failures.append("streaming: never saw >1 chunk")

    # 3. Memory -> follow-up referring to the previous (employee 1) turn.
    ans2, n2, _ = await _collect(sid, "那他還剩幾天病假？")
    print(f"\n[3 memory] follow-up chunks={n2}\n{ans2[:600]}")
    if "30" not in ans2:
        failures.append("memory: follow-up did not resolve employee 1 sick balance (30)")

    await aclose()

    print("\n" + "=" * 50)
    if failures:
        print("FAILURES:")
        for f in failures:
            print(" -", f)
        return 1
    print("ALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
