"""DEFERRED RAG verification -- run this once OLLAMA_HOST + bge-m3 are available.

This is the half of the test suite that requires the (remote, user-provided)
Ollama embedding server. It ingests the HR policy docs under DOCS_PATH into the
vector DB via the bge-m3 embedder, then asks two policy questions and checks the
grounded answers contain the expected numbers from the docs:

  * new-hire annual leave (特休) -> 14 days
  * consecutive sick days needing a medical certificate (病假) -> 3 days

It is NOT run during the 05-agent-core build (no Ollama there). Run it like:

    OLLAMA_HOST=http://<your-ollama>:11434 EMBED_MODEL=bge-m3 \
    VECTOR_DB=lancedb \
    MCP_URL=http://127.0.0.1:8005/mcp MCP_BEARER=local-dev-token \
    AGENT_DB_PATH=/tmp/agent.db LANCEDB_PATH=/tmp/agent_lancedb DOCS_PATH=./docs \
    uv run --with-requirements requirements.txt python test_rag.py

(Make sure the model is pulled on the Ollama host: `ollama pull bge-m3`.)
"""

from __future__ import annotations

import asyncio

import hr_agent
from hr_agent import aclose, chat


async def _collect(session: str, text: str) -> str:
    parts: list[str] = []
    async for c in chat(session, text):
        parts.append(c)
    return "".join(parts)


async def main() -> int:
    failures: list[str] = []

    # Force ingestion on (it is the whole point of this test).
    hr_agent.INGEST_ON_CHAT = True

    # Build + trigger lazy ingestion via the first chat.
    await hr_agent._build()

    sid = "rag-session"

    # 1. Policy RAG -> expect 14 (new-hire annual-leave quota).
    ans = await _collect(sid, "新人有幾天特休？請只用政策文件回答。")
    indexed = await hr_agent._vector_count(hr_agent._vector_db)
    print(f"[ingest] vector DB ({hr_agent.VECTOR_DB}) indexed rows: {indexed}")
    print(f"\n[1 policy/特休]\n{ans[:600]}")
    if "14" not in ans:
        failures.append("policy: '14' not found in annual-leave answer")

    # 2. Policy RAG -> expect 3 (consecutive sick days needing a certificate).
    ans2 = await _collect(sid, "連續病假幾天要附診斷證明？")
    print(f"\n[2 policy/病假]\n{ans2[:400]}")
    if "3" not in ans2 and "三" not in ans2:
        failures.append("policy: '3' not found in sick-leave answer")

    await aclose()

    print("\n" + "=" * 50)
    if failures:
        print("FAILURES:")
        for f in failures:
            print(" -", f)
        return 1
    print("ALL RAG CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
