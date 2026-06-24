"""Telegram bot front-end for the HR AI agent (python-telegram-bot v22, async).

Thin adapter over ``hr_agent.chat`` / ``hr_agent.aclose``:

* ``/start`` -> friendly Chinese intro.
* text messages -> show a Telegram **typing** indicator while waiting, then
  render the agent's reply into a single message (created lazily on the first
  stream item, edited in place with throttling). Tool calls (incl. RAG search)
  are shown as a ``✓`` status header above the streamed answer.
* photo messages -> download the largest size and render a multimodal reply.

The rendering/throttle logic lives in :func:`render_stream`, which is
deliberately decoupled from Telegram objects (it takes plain ``create`` /
``edit`` / ``send`` callbacks and an async ``StreamItem`` iterator) so it can be
unit-tested without a bot token or any network access.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import AsyncIterator, Awaitable, Callable

from telegram import Update
from telegram.constants import ChatAction
from telegram.error import BadRequest, RetryAfter
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from hr_agent import StreamItem, aclose, chat

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("bot")

# Throttle / safety tunables.
EDIT_INTERVAL = 0.7          # seconds: minimum gap between in-place edits
EDIT_CHAR_THRESHOLD = 60     # or edit once this many new chars have arrived
TELEGRAM_MAX_LEN = 4096      # Telegram hard cap on a single message
SAFE_LEN = 4000              # leave headroom under the cap
START_TEXT = (
    "我是 HR 小助手, 可問請假/特休餘額/公司請假規定, 也可傳圖片。"
)
EMPTY_FALLBACK = "(沒有產生回覆，請再試一次)"


async def render_stream(
    items: AsyncIterator[StreamItem],
    create: Callable[[str], Awaitable[None]],
    edit: Callable[[str], Awaitable[None]],
    send: Callable[[str], Awaitable[None]],
    *,
    interval: float = EDIT_INTERVAL,
    char_threshold: int = EDIT_CHAR_THRESHOLD,
    safe_len: int = SAFE_LEN,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    now: Callable[[], float] = time.monotonic,
) -> str:
    """Render a ``StreamItem`` stream into one message, full-frame + throttled.

    Each frame is the FULL target text: a ``✓`` tool-status header (one line per
    tool, ``" ✓"`` appended once it finishes) followed by a blank line and the
    accumulated answer. This is not append-only — a header line updates
    retroactively when its ``tool_done`` arrives — so we re-render and edit the
    whole message rather than appending deltas.

    Args:
        items: async iterator of ``StreamItem`` from ``hr_agent.chat``.
        create: coroutine that creates the (first) message — called on the FIRST
            pushed frame only.
        edit: coroutine that edits the created message — for later frames.
        send: coroutine that sends a brand-new (continuation) message — overflow.
        interval: minimum seconds between pushed frames.
        char_threshold: force a frame once this many new chars have accumulated
            since the last one (so big bursts show up promptly).
        safe_len: clamp the live message to this length; the tail spills into
            continuation message(s) via ``send`` on the final flush.
        sleep / now: injectable for tests.

    Behaviour:
        * Frames are throttled by both ``interval`` and ``char_threshold``; the
          final frame is ALWAYS pushed.
        * The first pushed frame calls ``create``; all later frames call ``edit``.
        * No-op pushes (same text as last delivered) are skipped.
        * ``RetryAfter`` from ``create``/``edit`` is awaited
          (``sleep(e.retry_after)``) then retried; a spurious BadRequest
          "not modified" is treated as delivered.
        * Plain text only (no Markdown) to avoid partial-entity parse errors.

    Returns:
        The full accumulated answer text.
    """
    tools: list[list] = []   # [label, done] per tool call, in start order
    answer = ""              # accumulated content deltas
    created = False          # has the first message been created yet?
    last_pushed = None       # last text actually delivered (for no-op skip)
    last_at = 0.0
    last_len = 0

    def render() -> str:
        header = "\n".join(
            f"{label} ✓" if done else label for label, done in tools
        )
        body = answer.strip()
        if header and body:
            return f"{header}\n\n{body}"
        text = header or body
        return text if text else EMPTY_FALLBACK

    async def _push(text: str) -> None:
        """Create (first frame) or edit (later frames), clamped to safe_len."""
        nonlocal created, last_pushed
        clamped = text[:safe_len]
        if created and clamped == last_pushed:
            return  # skip no-op edits
        op = edit if created else create
        while True:
            try:
                await op(clamped)
                created = True
                last_pushed = clamped
                return
            except RetryAfter as exc:
                await sleep(exc.retry_after)
            except BadRequest as exc:
                # "message is not modified" can occur spuriously; treat as done.
                if "not modified" in str(exc).lower():
                    created = True
                    last_pushed = clamped
                    return
                raise

    async for item in items:
        if item.kind == "tool_start":
            tools.append([item.text, False])
        elif item.kind == "tool_done":
            for entry in tools:
                if entry[0] == item.text and entry[1] is False:
                    entry[1] = True
                    break
        elif item.kind == "content":
            if not item.text:
                continue
            answer += item.text
        else:
            continue

        rendered = render()
        elapsed = now() - last_at
        if elapsed >= interval or (len(rendered) - last_len) >= char_threshold:
            await _push(rendered)
            last_at = now()
            last_len = len(rendered)

    # Final flush — always push the final frame.
    final = render()
    await _push(final)

    # Overflow: the live message was clamped to safe_len; send the tail now.
    # ponytail: tail sent only at final flush, not streamed — answers are short;
    # stream the tail if long replies become common.
    tail = final[safe_len:]
    while tail:
        seg, tail = tail[:safe_len], tail[safe_len:]
        await send(seg)

    return answer


# --------------------------------------------------------------------------- #
# Telegram handlers
# --------------------------------------------------------------------------- #
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(START_TEXT)


async def _typing_keepalive(bot, chat_id: int) -> None:
    """Re-broadcast the TYPING chat action until cancelled (it lasts ~5s)."""
    try:
        while True:
            await bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)
            await asyncio.sleep(4)
    except asyncio.CancelledError:
        pass


async def _handle(update: Update, text: str, image_bytes: bytes | None) -> None:
    """Shared text/photo flow: typing indicator -> lazily-created, edited reply."""
    session_id = f"tg-{update.effective_user.id}"
    chat_id = update.effective_chat.id
    bot = update.get_bot()

    message_id: int | None = None
    typing_task = asyncio.create_task(_typing_keepalive(bot, chat_id))

    async def create(t: str) -> None:
        # First real message replaces the typing indicator.
        nonlocal message_id
        msg = await update.message.reply_text(t)
        message_id = msg.message_id
        typing_task.cancel()

    async def edit(t: str) -> None:
        await bot.edit_message_text(chat_id=chat_id, message_id=message_id, text=t)

    async def send(t: str) -> None:
        await bot.send_message(chat_id=chat_id, text=t)

    try:
        await render_stream(
            chat(session_id, text, image_bytes=image_bytes),
            create, edit, send,
        )
    except Exception as exc:  # keep the bot alive; surface a plain message
        logger.exception("chat() failed for session %s", session_id)
        err = f"處理時發生錯誤：{exc}"
        try:
            if message_id is None:
                await send(err)
            else:
                await edit(err)
        except Exception:
            pass
    finally:
        typing_task.cancel()
        try:
            await typing_task
        except asyncio.CancelledError:
            pass


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _handle(update, update.message.text, None)


async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    photo = update.message.photo[-1]
    file = await context.bot.get_file(photo.file_id)
    img = bytes(await file.download_as_bytearray())
    caption = update.message.caption or "請描述這張圖片"
    await _handle(update, caption, img)


async def _post_shutdown(application) -> None:
    try:
        await aclose()
    except Exception:
        logger.exception("aclose() failed during shutdown")


def main() -> None:
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    app = (
        ApplicationBuilder()
        .token(token)
        .post_shutdown(_post_shutdown)
        .build()
    )
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    app.add_handler(MessageHandler(filters.PHOTO, handle_photo))
    logger.info("HR Telegram bot starting (polling)…")
    app.run_polling()


if __name__ == "__main__":
    main()
