"""Async REPL for manual Q&A testing of the HR agent.

Reads stdin lines and streams the agent's reply live within a single CLI
session ("cli-session"), so multi-turn memory works across lines.

Usage:
    python chat_cli.py            # interactive REPL
"""

from __future__ import annotations

import asyncio
import sys

from hr_agent import aclose, chat

SESSION_ID = "cli-session"


async def _amain() -> None:
    print("HR agent CLI. Type a question (Ctrl-D / 'exit' to quit).", flush=True)
    loop = asyncio.get_event_loop()
    while True:
        print("\n> ", end="", flush=True)
        line = await loop.run_in_executor(None, sys.stdin.readline)
        if not line:  # EOF
            break
        line = line.strip()
        if not line:
            continue
        if line.lower() in {"exit", "quit"}:
            break
        try:
            async for item in chat(SESSION_ID, line):
                if item.kind == "tool_start":
                    # Show the tool being used on its own line.
                    print(f"\n[{item.text}]", flush=True)
                elif item.kind == "content":
                    print(item.text, end="", flush=True)
                # tool_done: ignore (the answer text continues inline)
            print()
        except Exception as exc:  # surface errors but keep the REPL alive
            print(f"\n[error] {exc}", flush=True)
    await aclose()
    print("\nbye", flush=True)


def main() -> None:
    try:
        asyncio.run(_amain())
    except (KeyboardInterrupt, EOFError):
        pass


if __name__ == "__main__":
    main()
