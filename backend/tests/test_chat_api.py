"""/api/chat: SSE streaming, persistence, and session isolation."""

from __future__ import annotations

import json

from tests.conftest import find_dish
from tests.test_agent import Scripted, call
from twiggy.agent.llm import LLMResult, Usage


def parse_sse(text: str) -> list[dict]:
    return [json.loads(b.split("data: ", 1)[1]) for b in text.split("\n\n") if "data: " in b]


async def chat(u, app, llm, message, session_id=None, action=None):
    app.state.llm = llm
    body = {"message": message, "session_id": session_id, "action": action}
    r = await u.http.post("/api/chat", headers=u.headers, json=body)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/event-stream")
    return parse_sse(r.text)


async def test_chat_streams_events_persists_and_resumes(app, make_user):
    u = await make_user("nonveg", [], "Bengaluru", 100000)
    d = find_dish("Bengaluru", veg_type="nonveg")
    llm = Scripted(call("add_to_cart", dish_id=d["id"]), call("preview_order", junk_dish_ids=[]),
                   LLMResult(content="Here is your preview. Shall I place it?", usage=Usage(7, 3, 1)))  # fmt: skip
    ev = await chat(u, app, llm, "get me something")
    types = [e["type"] for e in ev]
    assert types[0] == "session" and types[-1] == "done"
    assert types.count("tool_call") == 2 and types.count("tool_result") == 2
    assert any(e["type"] == "text" and "preview" in e["delta"] for e in ev)
    sid = ev[0]["session_id"]
    assert ev[-1]["gate"]["stage"] == "AWAIT_CONFIRM"
    assert {"llm_seconds", "tool_seconds"} <= set(ev[-1]["timing"])

    # The live cart reflects the tool calls (what the UI's cart panel shows).
    assert (await u.get("/api/cart")).json()["item_count"] == 1

    # Button-confirm places the order with no LLM wording involved in consent.
    from tests.test_agent import place_with_last_preview

    ev2 = await chat(
        u, app, Scripted(place_with_last_preview(), "Placed!"), "", sid, action="confirm"
    )
    assert any(e["type"] == "order" for e in ev2)
    assert len((await u.get("/api/orders")).json()) == 1

    saved = (await u.get(f"/api/chat/sessions/{sid}")).json()
    roles = [m["role"] for m in saved["messages"]]
    assert roles[0] == "user" and "tool" in roles and roles[-1] == "assistant"
    assert sid in [s["id"] for s in (await u.get("/api/chat/sessions")).json()]


async def test_other_users_cannot_read_or_continue_a_session(app, make_user):
    a, b = await make_user(), await make_user()
    ev = await chat(a, app, Scripted("hello"), "hi")
    sid = ev[0]["session_id"]
    assert (await b.get(f"/api/chat/sessions/{sid}")).status_code == 404
    app.state.llm = Scripted("x")
    r = await b.http.post("/api/chat", headers=b.headers, json={"message": "hi", "session_id": sid})
    assert r.status_code == 404
    assert sid not in [s["id"] for s in (await b.get("/api/chat/sessions")).json()]


async def test_chat_requires_auth_and_message(app, make_user, http):
    assert (await http.post("/api/chat", json={"message": "hi"})).status_code == 401
    u = await make_user()
    r = await u.post("/api/chat", {"message": "   "})
    assert r.status_code == 422
