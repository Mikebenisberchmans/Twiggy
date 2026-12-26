"""Genie chat API: streams a turn as Server-Sent Events, persists the conversation per user."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from twiggy.agent.gate import GateState
from twiggy.agent.genie import Genie
from twiggy.agent.llm import LLM, OpenAICompatLLM
from twiggy.agent.toolbox import McpToolbox
from twiggy.api.deps import UserId
from twiggy.db import run_tx
from twiggy.errors import Conflict, NotFound, ValidationFailed
from twiggy.models import ChatSession
from twiggy.schemas import Language
from twiggy.services import users as users_svc

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/chat", tags=["genie"])
_bearer = HTTPBearer(auto_error=True)

_locks: dict[uuid.UUID, asyncio.Lock] = {}
_background: set[asyncio.Task[None]] = set()


class ChatIn(BaseModel):
    message: str = Field(default="", max_length=2000)
    session_id: uuid.UUID | None = None
    action: str | None = Field(default=None, pattern="^confirm$")
    language: Language | None = None  # overrides the saved preference for this turn
    input_mode: Literal["text", "voice"] = "text"  # spoken words are never consent to order
    live: bool = False  # the reply will be read aloud


def get_llm(request: Request) -> LLM:
    llm = getattr(request.app.state, "llm", None)
    if llm is None:
        llm = request.app.state.llm = OpenAICompatLLM()
    return llm


def _sse(event: dict[str, Any]) -> bytes:
    return f"event: {event['type']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n".encode()


async def _load_session(uid: uuid.UUID, session_id: uuid.UUID | None) -> ChatSession:
    async def op(s):
        if session_id is not None:
            row = (
                await s.execute(
                    select(ChatSession).where(
                        ChatSession.id == session_id, ChatSession.user_id == uid
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                raise NotFound("Chat session not found", code="SESSION_NOT_FOUND")
            return row
        row = ChatSession(user_id=uid, messages=[], state={})
        s.add(row)
        await s.flush()
        return row

    return await run_tx(op)


@router.post("")
async def chat(
    body: ChatIn,
    request: Request,
    uid: UserId,
    creds: HTTPAuthorizationCredentials = Depends(_bearer),
    llm: LLM = Depends(get_llm),
) -> StreamingResponse:
    if not body.message.strip() and body.action != "confirm":
        raise ValidationFailed("Message must not be empty")
    session = await _load_session(uid, body.session_id)
    lock = _locks.setdefault(session.id, asyncio.Lock())
    if lock.locked():
        raise Conflict("Genie is still answering the previous message", code="TURN_IN_PROGRESS")

    profile = await run_tx(lambda s: _profile(s, uid))
    if body.language:
        profile["language"] = body.language
    queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

    async def emit(ev: dict[str, Any]) -> None:
        await queue.put(ev)

    async def worker() -> None:
        # Runs to completion even if the client disconnects: a half-finished turn must still
        # be persisted so the cart/order state and the conversation stay consistent.
        async with lock:
            history: list[dict[str, Any]] = list(session.messages)
            state = GateState.from_dict(session.state)
            text = body.message.strip() or "yes"
            try:
                await emit({"type": "session", "session_id": str(session.id)})
                async with McpToolbox(creds.credentials, asgi_app=request.app) as toolbox:
                    result = await Genie(llm, toolbox).run_turn(
                        profile=profile, history=history, state=state, user_text=text,
                        button_confirm=body.action == "confirm", emit=emit,
                        via_voice=body.input_mode == "voice", spoken=body.live,
                    )  # fmt: skip
                await _save(session.id, uid, history, state)
                await emit({
                    "type": "done", "session_id": str(session.id), "steps": result.steps,
                    "timing": {"llm_seconds": round(result.llm_seconds, 2),
                               "tool_seconds": round(result.tool_seconds, 2)},
                    "usage": {"prompt_tokens": result.usage.prompt_tokens,
                              "completion_tokens": result.usage.completion_tokens},
                    "gate": state.to_dict(),
                })  # fmt: skip
            except Exception:
                log.exception("chat turn failed")
                await emit({"type": "error", "message": "Something went wrong. Please try again."})
            finally:
                await queue.put(None)
                _locks.pop(session.id, None)

    task = asyncio.create_task(worker())
    _background.add(task)
    task.add_done_callback(_background.discard)

    async def stream() -> AsyncIterator[bytes]:
        while True:
            ev = await queue.get()
            if ev is None:
                return
            yield _sse(ev)

    return StreamingResponse(
        stream(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )  # fmt: skip


async def _profile(s, uid: uuid.UUID) -> dict[str, Any]:
    return users_svc.profile_out(await users_svc.get_user(s, uid)).model_dump()


async def _save(
    session_id: uuid.UUID, uid: uuid.UUID, history: list[dict[str, Any]], state: GateState
) -> None:
    async def op(s):
        row = (
            await s.execute(
                select(ChatSession)
                .where(ChatSession.id == session_id, ChatSession.user_id == uid)
                .with_for_update()
            )
        ).scalar_one()
        row.messages = history
        row.state = state.to_dict()
        row.updated_at = func.now()

    await run_tx(op)


def _display(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Messages shaped for the UI: user/assistant text plus a tool trace."""
    names: dict[str, tuple[str, dict[str, Any]]] = {}
    out: list[dict[str, Any]] = []
    for m in messages:
        role = m.get("role")
        if role == "user":
            out.append({"role": "user", "content": m.get("content", "")})
        elif role == "assistant":
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function", {})
                try:
                    a = json.loads(fn.get("arguments") or "{}")
                except json.JSONDecodeError:
                    a = {}
                names[tc["id"]] = (fn.get("name", ""), a)
            if m.get("content"):
                out.append({"role": "assistant", "content": m["content"]})
        elif role == "tool":
            name, args = names.get(m.get("tool_call_id", ""), ("tool", {}))
            try:
                data = json.loads(m.get("content") or "{}")
            except json.JSONDecodeError:
                data = {}
            out.append(
                {
                    "role": "tool",
                    "name": name,
                    "args": args,
                    "ok": "error" not in data,
                    "data": data,
                }
            )
    return out


@router.get("/sessions")
async def list_sessions(uid: UserId) -> list[dict[str, Any]]:
    async def op(s):
        rows = (
            await s.execute(
                select(ChatSession).where(ChatSession.user_id == uid).order_by(ChatSession.updated_at.desc()).limit(20)
            )
        ).scalars().all()  # fmt: skip
        out = []
        for r in rows:
            first = next((m["content"] for m in r.messages if m.get("role") == "user"), "")
            out.append(
                {
                    "id": str(r.id),
                    "title": first[:60] or "New chat",
                    "updated_at": r.updated_at.isoformat(),
                }
            )
        return out

    return await run_tx(op)


@router.get("/sessions/{session_id}")
async def get_session(uid: UserId, session_id: uuid.UUID) -> dict[str, Any]:
    row = await _load_session(uid, session_id)
    return {"id": str(row.id), "messages": _display(row.messages), "gate": row.state}
