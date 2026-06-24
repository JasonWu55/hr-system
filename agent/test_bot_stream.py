"""Unit tests for bot.render_stream — no network, no Telegram, no ollama.

Feeds a fake async ``StreamItem`` iterator into ``render_stream`` with fake
``create``/``edit``/``send``/``sleep``/``now`` callbacks that record calls, so
the whole module runs without a bot token or any network access.
"""

from __future__ import annotations

import asyncio

# Importing bot pulls in the TELEGRAM_BOT_TOKEN env var at handler-build time
# only; importing the module itself is fine, but keep a dummy token set anyway.
__import__("os").environ.setdefault("TELEGRAM_BOT_TOKEN", "dummy")

from telegram.error import BadRequest, RetryAfter

import bot
from hr_agent import StreamItem


async def _agen(items):
    for it in items:
        yield it


def _content(text):
    return StreamItem("content", text)


def _tool_start(label):
    return StreamItem("tool_start", label)


def _tool_done(label):
    return StreamItem("tool_done", label)


class FakeClock:
    """Deterministic monotonic clock; advances only when we sleep."""

    def __init__(self):
        self.t = 1000.0

    def now(self):
        return self.t

    async def sleep(self, secs):
        self.t += secs


class Recorder:
    """Records every create/edit/send call so tests can assert on them."""

    def __init__(self):
        self.creates: list[str] = []
        self.edits: list[str] = []
        self.sends: list[str] = []

    async def create(self, text):
        self.creates.append(text)

    async def edit(self, text):
        self.edits.append(text)

    async def send(self, text):
        self.sends.append(text)

    @property
    def delivered(self):
        """Last text shown on the (single) live message, if any."""
        if self.edits:
            return self.edits[-1]
        if self.creates:
            return self.creates[-1]
        return None


async def run_lazy_create_test():
    """create() exactly once on the first frame; edit() for the rest. No '…'."""
    clock = FakeClock()
    rec = Recorder()
    # Each item is forced to its own frame by elapsing the interval via sleep.
    # We instead rely on char_threshold=1 to push every frame.
    items = [_content("a"), _content("b"), _content("c")]
    full = await bot.render_stream(
        _agen(items), rec.create, rec.edit, rec.send,
        interval=0.7, char_threshold=1, safe_len=4000,
        sleep=clock.sleep, now=clock.now,
    )
    assert full == "abc", full
    assert len(rec.creates) == 1, f"create must be called once: {rec.creates}"
    assert rec.creates[0] == "a", rec.creates
    assert rec.edits, "later frames must edit"
    assert rec.edits[-1] == "abc", rec.edits
    # No '…' placeholder ever passed to any callback.
    for t in rec.creates + rec.edits + rec.sends:
        assert "…" not in t, f"placeholder leaked: {t!r}"
    print(f"[lazy-create] creates={len(rec.creates)} edits={len(rec.edits)} OK")


async def run_tool_header_test():
    """tool_start then tool_done -> 'label ✓' header above the answer."""
    clock = FakeClock()
    rec = Recorder()
    label = "🔍 搜尋公司規定"
    items = [
        _tool_start(label),
        _tool_done(label),
        _content("特休剩餘 14 天"),
    ]
    full = await bot.render_stream(
        _agen(items), rec.create, rec.edit, rec.send,
        interval=0.7, char_threshold=1, safe_len=4000,
        sleep=clock.sleep, now=clock.now,
    )
    final = rec.delivered
    assert f"{label} ✓" in final, final
    assert "特休剩餘 14 天" in final, final
    assert full == "特休剩餘 14 天", full
    # Header sits above the answer, separated by a blank line.
    assert final == f"{label} ✓\n\n特休剩餘 14 天", repr(final)
    print(f"[tool-header] final={final!r} OK")


async def run_multi_tool_header_test():
    """Two tools; tool_done marks the FIRST matching not-done entry."""
    clock = FakeClock()
    rec = Recorder()
    a = "🔍 搜尋公司規定"
    b = "🔧 查詢假別餘額"
    items = [
        _tool_start(a),
        _tool_start(b),
        _tool_done(a),
        _tool_done(b),
        _content("依公司規定…"),
    ]
    await bot.render_stream(
        _agen(items), rec.create, rec.edit, rec.send,
        interval=0.7, char_threshold=1, safe_len=4000,
        sleep=clock.sleep, now=clock.now,
    )
    final = rec.delivered
    assert final == f"{a} ✓\n{b} ✓\n\n依公司規定…", repr(final)
    print(f"[multi-tool] final={final!r} OK")


async def run_throttle_test():
    """A burst of tiny content items collapses to few frames; final is complete."""
    clock = FakeClock()
    rec = Recorder()
    # 50 tiny chunks. With char_threshold high and the clock only moving on
    # sleep (which never happens here), the interval never elapses, so almost
    # everything batches into the single final flush.
    items = [_content("x") for _ in range(50)]
    full = await bot.render_stream(
        _agen(items), rec.create, rec.edit, rec.send,
        interval=0.7, char_threshold=60, safe_len=4000,
        sleep=clock.sleep, now=clock.now,
    )
    pushes = len(rec.creates) + len(rec.edits)
    assert full == "x" * 50, full
    assert pushes < 50, f"expected throttling, got {pushes} pushes"
    assert rec.delivered == "x" * 50, f"final frame not full text: {rec.delivered!r}"
    print(f"[throttle] items=50 pushes={pushes} final_len={len(rec.delivered)} OK")


async def run_empty_fallback_test():
    """Empty / whitespace-only stream -> final delivered text is EMPTY_FALLBACK."""
    clock = FakeClock()
    rec = Recorder()
    items = [_content(""), _content("   ")]
    await bot.render_stream(
        _agen(items), rec.create, rec.edit, rec.send,
        interval=0.7, char_threshold=60, safe_len=4000,
        sleep=clock.sleep, now=clock.now,
    )
    assert rec.delivered == bot.EMPTY_FALLBACK, rec.delivered
    print(f"[empty] final={rec.delivered!r} OK")


async def run_retry_after_create_test():
    """RetryAfter on the first create is awaited (slept) then retried."""
    clock = FakeClock()
    rec = Recorder()
    slept: list[float] = []
    state = {"fail_once": True}

    async def create(text):
        if state["fail_once"]:
            state["fail_once"] = False
            raise RetryAfter(3)  # ask us to wait 3s
        rec.creates.append(text)

    async def sleep(secs):
        slept.append(secs)
        clock.t += secs

    items = [_content("hello")]
    await bot.render_stream(
        _agen(items), create, rec.edit, rec.send,
        interval=0.7, char_threshold=1, safe_len=4000,
        sleep=sleep, now=clock.now,
    )
    assert slept == [3], f"RetryAfter.retry_after not awaited: {slept}"
    assert rec.creates and rec.creates[-1] == "hello", rec.creates
    print(f"[retry-after-create] slept={slept} creates={len(rec.creates)} OK")


async def run_retry_after_edit_test():
    """RetryAfter on a later edit is awaited then retried."""
    clock = FakeClock()
    rec = Recorder()
    slept: list[float] = []
    state = {"fail_once": True}

    async def edit(text):
        if state["fail_once"]:
            state["fail_once"] = False
            raise RetryAfter(5)
        rec.edits.append(text)

    async def sleep(secs):
        slept.append(secs)
        clock.t += secs

    # First frame creates; second frame edits (and fails once).
    items = [_content("a"), _content("b")]
    await bot.render_stream(
        _agen(items), rec.create, edit, rec.send,
        interval=0.7, char_threshold=1, safe_len=4000,
        sleep=sleep, now=clock.now,
    )
    assert slept == [5], f"RetryAfter on edit not awaited: {slept}"
    assert rec.edits and rec.edits[-1] == "ab", rec.edits
    print(f"[retry-after-edit] slept={slept} edits={len(rec.edits)} OK")


async def run_badrequest_test():
    """'message is not modified' is swallowed; other BadRequests propagate."""
    clock = FakeClock()
    rec = Recorder()

    async def create_notmod(text):
        raise BadRequest("Message is not modified")

    # Should NOT raise — spurious "not modified" is treated as delivered.
    full = await bot.render_stream(
        _agen([_content("hi there")]), create_notmod, rec.edit, rec.send,
        interval=0.7, char_threshold=1, safe_len=4000,
        sleep=clock.sleep, now=clock.now,
    )
    assert full == "hi there", full

    async def create_other(text):
        raise BadRequest("chat not found")

    raised = False
    try:
        await bot.render_stream(
            _agen([_content("hi there")]), create_other, rec.edit, rec.send,
            interval=0.7, char_threshold=1, safe_len=4000,
            sleep=clock.sleep, now=clock.now,
        )
    except BadRequest:
        raised = True
    assert raised, "non-'not modified' BadRequest must propagate"
    print("[badrequest] not-modified swallowed, other propagated OK")


async def run_overflow_test():
    """Answer longer than safe_len: live message clamped, tail sent via send()."""
    clock = FakeClock()
    rec = Recorder()
    big = "a" * 230
    full = await bot.render_stream(
        _agen([_content(big)]), rec.create, rec.edit, rec.send,
        interval=0.7, char_threshold=60, safe_len=100,
        sleep=clock.sleep, now=clock.now,
    )
    assert full == big, full
    # Live message (create + any edits) is clamped to safe_len.
    live = rec.delivered
    assert live == big[:100], f"live message must be clamped to safe_len: {live!r}"
    # Tail delivered via send, in order, with no overlap/duplication.
    assert rec.sends == [big[100:200], big[200:230]], rec.sends
    assert "".join([live] + rec.sends) == big, (live, rec.sends)
    print(f"[overflow] live_len={len(live)} sends={len(rec.sends)} reconstruct=OK")


async def amain():
    await run_lazy_create_test()
    await run_tool_header_test()
    await run_multi_tool_header_test()
    await run_throttle_test()
    await run_empty_fallback_test()
    await run_retry_after_create_test()
    await run_retry_after_edit_test()
    await run_badrequest_test()
    await run_overflow_test()
    print("ALL TESTS PASSED")


if __name__ == "__main__":
    asyncio.run(amain())
