"""LLM client (retry/streaming) and Genie loop tests, using scripted models."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from tests.conftest import find_dish
from twiggy.agent import llm as llm_mod
from twiggy.agent.gate import GateState
from twiggy.agent.genie import Genie, trim_history
from twiggy.agent.llm import LLMError, LLMResult, OpenAICompatLLM, ToolCall, Usage
from twiggy.agent.scope import CLASSIFIER_PROMPT, OUT_OF_SCOPE_REPLY, without_blocked_turns
from twiggy.agent.toolbox import McpToolbox
from twiggy.config import get_settings


# ============================================================================ LLM client
def sse(*chunks: dict | str) -> bytes:
    out = ""
    for c in chunks:
        out += f"data: {c if isinstance(c, str) else json.dumps(c)}\n\n"
    return out.encode()


def delta(**d: Any) -> dict:
    return {"choices": [{"delta": d}]}


def make_llm(
    handler: Callable[[httpx.Request], httpx.Response], monkeypatch, retries=3
) -> OpenAICompatLLM:
    s = get_settings()
    monkeypatch.setattr(s, "llm_api_key", "k")
    monkeypatch.setattr(s, "llm_max_retries", retries)

    async def no_sleep(_):  # keep backoff tests instant
        return None

    monkeypatch.setattr(llm_mod.asyncio, "sleep", no_sleep)
    return OpenAICompatLLM(s, httpx.AsyncClient(transport=httpx.MockTransport(handler)))


async def test_streams_text_and_assembles_chunked_tool_calls(monkeypatch):
    body = sse(
        delta(content="Hel"), delta(content="lo"),
        delta(tool_calls=[{"index": 0, "id": "c1", "function": {"name": "search_restaurants", "arguments": '{"max_pr'},
                          "extra_content": {"google": {"thought_signature": "SIG"}}}]),
        delta(tool_calls=[{"index": 0, "function": {"arguments": 'ice": 300}'}}]),
        {"choices": [{"delta": {}, "finish_reason": "tool_calls"}], "usage": {"prompt_tokens": 11, "completion_tokens": 5}},
        "[DONE]",
    )  # fmt: skip
    llm = make_llm(lambda r: httpx.Response(200, content=body), monkeypatch)
    seen: list[str] = []

    async def sink(t):
        seen.append(t)

    res = await llm.complete([{"role": "user", "content": "hi"}], [], sink)
    assert "".join(seen) == "Hello" and res.content == "Hello"
    tc = res.tool_calls[0]
    assert (tc.id, tc.name, json.loads(tc.arguments)) == (
        "c1",
        "search_restaurants",
        {"max_price": 300},
    )
    assert (res.usage.prompt_tokens, res.usage.completion_tokens) == (11, 5)
    # provider extras (Gemini thought signatures) survive the round trip into history
    assert res.assistant_message()["tool_calls"][0]["extra_content"] == {
        "google": {"thought_signature": "SIG"}
    }


async def test_retries_429_then_succeeds_and_honours_retry_after(monkeypatch):
    calls = {"n": 0}
    ok = sse(delta(content="ok"), "[DONE]")

    def handler(_):
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(429, headers={"retry-after": "2"}, text="slow down")
        return httpx.Response(200, content=ok)

    res = await make_llm(handler, monkeypatch).complete([], [])
    assert res.content == "ok" and calls["n"] == 3


async def test_gives_up_after_max_retries(monkeypatch):
    calls = {"n": 0}

    def handler(_):
        calls["n"] += 1
        return httpx.Response(503, text="down")

    with pytest.raises(LLMError, match="unavailable"):
        await make_llm(handler, monkeypatch, retries=2).complete([], [])
    assert calls["n"] == 3


async def test_client_errors_are_not_retried(monkeypatch):
    calls = {"n": 0}

    def handler(_):
        calls["n"] += 1
        return httpx.Response(400, text="bad schema")

    with pytest.raises(LLMError, match="400"):
        await make_llm(handler, monkeypatch).complete([], [])
    assert calls["n"] == 1


async def test_empty_completion_is_retried(monkeypatch):
    calls = {"n": 0}

    def handler(_):
        calls["n"] += 1
        return httpx.Response(
            200, content=sse("[DONE]") if calls["n"] == 1 else sse(delta(content="hi"), "[DONE]")
        )

    assert (await make_llm(handler, monkeypatch).complete([], [])).content == "hi" and calls[
        "n"
    ] == 2


async def test_transport_error_retried_but_not_after_output_started(monkeypatch):
    calls = {"n": 0}

    def flaky(_):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("boom")
        return httpx.Response(200, content=sse(delta(content="fine"), "[DONE]"))

    assert (await make_llm(flaky, monkeypatch).complete([], [])).content == "fine"

    class Broken(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield sse(delta(content="partial"))
            raise httpx.ReadError("cut")

    llm = make_llm(lambda r: httpx.Response(200, stream=Broken()), monkeypatch)
    out: list[str] = []

    async def sink(t):
        out.append(t)

    with pytest.raises(LLMError, match="interrupted"):
        await llm.complete([], [], sink)
    assert out == ["partial"]  # not duplicated by a retry


# ============================================================================ Genie loop
class Scripted:
    """LLM stand-in: each step is a function(messages) -> LLMResult (or str for plain text)."""

    def __init__(self, *steps, scope="IN"):
        self.steps, self.calls, self.scope = list(steps), 0, scope

    async def complete(self, messages, tools, on_text=None):
        if messages[0]["content"] == CLASSIFIER_PROMPT:  # not counted as an agent step
            return LLMResult(content=self.scope, usage=Usage(10, 1, 1))
        self.calls += 1
        step = self.steps.pop(0)
        res = step(messages) if callable(step) else step
        if isinstance(res, str):
            res = LLMResult(content=res, usage=Usage(10, 5, 1))
        if on_text and res.content:
            await on_text(res.content)
        return res


def call(name: str, **args) -> Callable[[list], LLMResult]:
    def step(_messages):
        return LLMResult(
            tool_calls=[ToolCall(id=f"t_{name}", name=name, arguments=json.dumps(args))],
            usage=Usage(10, 5, 1),
        )

    return step


def last_tool_json(messages: list[dict]) -> dict:
    return json.loads(next(m for m in reversed(messages) if m["role"] == "tool")["content"])


def place_with_last_preview(**extra) -> Callable[[list], LLMResult]:
    def step(messages):
        pv = next(
            json.loads(m["content"])
            for m in reversed(messages)
            if m["role"] == "tool" and "confirmation_id" in m["content"]
        )
        args = {"confirmation_id": pv["confirmation_id"], **extra}
        return LLMResult(
            tool_calls=[ToolCall(id="t_place", name="place_order", arguments=json.dumps(args))]
        )

    return step


async def run(app, user, llm, text, history, state, **kw):
    async with McpToolbox(user.token, asgi_app=app) as tb:
        return await Genie(llm, tb).run_turn(
            profile=user.profile | {"address": ""},
            history=history,
            state=state,
            user_text=text,
            **kw,
        )


async def test_genie_never_places_before_yes_then_places_after(app, make_user):
    u = await make_user("nonveg", [], "Bengaluru", 100000)
    d = find_dish("Bengaluru", veg_type="nonveg")
    history: list = []
    state = GateState()
    events: list[dict] = []

    async def emit(e):
        events.append(e)

    # Turn 1: a misbehaving model tries to place immediately after preview.
    t1 = Scripted(call("add_to_cart", dish_id=d["id"]), call("preview_order"),
                  place_with_last_preview(), "Preview shown. Shall I place it?")  # fmt: skip
    r1 = await run(app, u, t1, "order that", history, state, emit=emit)
    codes = [c["error_code"] for c in r1.tool_calls if not c["ok"]]
    assert codes == ["USER_CONFIRMATION_REQUIRED"] and r1.order_placed is None
    assert (await u.get("/api/orders")).json() == []
    assert state.stage == "AWAIT_CONFIRM"
    assert [e["type"] for e in events if e["type"] in {"tool_call", "tool_result"}][:2] == [
        "tool_call",
        "tool_result",
    ]

    # Turn 2: user says yes -> the same model call is now allowed.
    t2 = Scripted(place_with_last_preview(), "Placed!")
    r2 = await run(app, u, t2, "yes", history, state)
    assert r2.order_placed and r2.order_placed["status"] == "PLACED"
    assert len((await u.get("/api/orders")).json()) == 1 and state.stage == "NONE"


async def test_genie_yes_with_edits_is_not_consent(app, make_user):
    u = await make_user("nonveg", [], "Bengaluru", 100000)
    d = find_dish("Bengaluru", veg_type="nonveg")
    history, state = [], GateState()
    await run(
        app,
        u,
        Scripted(call("add_to_cart", dish_id=d["id"]), call("preview_order"), "Shall I?"),
        "order",
        history,
        state,
    )
    r = await run(
        app, u, Scripted(place_with_last_preview(), "ok"), "yes but make it two", history, state
    )
    assert r.order_placed is None and (await u.get("/api/orders")).json() == []


async def test_high_value_needs_second_yes_and_model_cannot_self_acknowledge(
    app, make_user, monkeypatch
):
    monkeypatch.setattr(get_settings(), "high_value_threshold", 10)
    u = await make_user("nonveg", [], "Bengaluru", 100000)
    d = find_dish("Bengaluru", veg_type="nonveg")
    history, state = [], GateState()
    await run(
        app,
        u,
        Scripted(call("add_to_cart", dish_id=d["id"]), call("preview_order"), "Shall I?"),
        "order",
        history,
        state,
    )
    assert state.requires_ack

    llm = Scripted()  # must not be consulted for the fixed second-confirmation prompt
    r = await run(app, u, llm, "yes", history, state)
    assert llm.calls == 0 and "once more" in r.reply and state.stage == "AWAIT_ACK"

    # Even if the model passes acknowledge_warnings=true, code decides; here the user said yes twice.
    r = await run(
        app,
        u,
        Scripted(place_with_last_preview(acknowledge_warnings=False), "done"),
        "yes",
        history,
        state,
    )
    assert r.order_placed is not None


async def test_unrelated_message_withdraws_consent(app, make_user, monkeypatch):
    monkeypatch.setattr(get_settings(), "high_value_threshold", 10)
    u = await make_user("nonveg", [], "Bengaluru", 100000)
    d = find_dish("Bengaluru", veg_type="nonveg")
    history, state = [], GateState()
    await run(
        app,
        u,
        Scripted(call("add_to_cart", dish_id=d["id"]), call("preview_order"), "Shall I?"),
        "order",
        history,
        state,
    )
    await run(app, u, Scripted(), "yes", history, state)  # AWAIT_ACK
    await run(app, u, Scripted("sure, what about it?"), "what is the delivery fee?", history, state)
    assert state.stage == "AWAIT_CONFIRM"  # must confirm from the start again


async def test_tool_errors_flow_back_to_model_and_bad_args_are_survivable(app, make_user):
    u = await make_user("veg", ["peanut"], "Bengaluru")
    bad = find_dish("Bengaluru", veg_type="veg", allergens=lambda a: "peanut" in a)
    garbled = LLMResult(tool_calls=[ToolCall(id="g1", name="add_to_cart", arguments="{not json")])
    seen: dict = {}

    def final(messages):
        seen["last"] = last_tool_json(messages)
        return "I can't add that."

    history, state = [], GateState()
    r = await run(
        app,
        u,
        Scripted(garbled, call("add_to_cart", dish_id=bad["id"]), final),
        "add the lemon rice",
        history,
        state,
    )
    assert [c["error_code"] for c in r.tool_calls] == ["BAD_ARGUMENTS", "ALLERGEN_CONFLICT"]
    assert seen["last"]["error"]["code"] == "ALLERGEN_CONFLICT" and r.reply == "I can't add that."


async def test_llm_outage_degrades_gracefully(app, make_user):
    class Down:
        async def complete(self, *a, **k):
            raise LLMError("down")

    u = await make_user()
    r = await run(app, u, Down(), "hello", [], GateState())
    assert r.error and "try again" in r.reply


async def test_runaway_tool_loop_is_capped(app, make_user, monkeypatch):
    monkeypatch.setattr(get_settings(), "llm_max_tool_steps", 4)
    u = await make_user()
    llm = Scripted(*[call("view_cart") for _ in range(10)])
    r = await run(app, u, llm, "loop", [], GateState())
    assert r.steps == 4 and "trouble" in r.reply


def test_history_trim_never_splits_tool_pairs():
    msgs: list[dict] = []
    for i in range(40):
        msgs += [{"role": "user", "content": f"u{i}"},
                 {"role": "assistant", "content": None, "tool_calls": [{"id": f"c{i}"}]},
                 {"role": "tool", "tool_call_id": f"c{i}", "content": "{}"},
                 {"role": "assistant", "content": "a"}]  # fmt: skip
    trimmed = trim_history(msgs)
    assert trimmed[0]["role"] == "user" and len(trimmed) <= 60
    assert sum(m["role"] == "tool" for m in trimmed) == sum(
        bool(m.get("tool_calls")) for m in trimmed
    )


async def test_over_budget_asks_twice_then_checks_out_without_the_model(app, make_user):
    u = await make_user("nonveg", [], "Bengaluru", 50)
    d = find_dish("Bengaluru", veg_type="nonveg", price=lambda p: p > 50)
    history, state = [], GateState()
    llm = Scripted(call("add_to_cart", dish_id=d["id"]), call("preview_order"), "Shall I?")
    await run(app, u, llm, "order", history, state)

    silent = Scripted()
    r = await run(app, u, silent, "yes", history, state)
    assert "more than your budget" in r.reply
    r = await run(app, u, silent, "👍", history, state)
    assert r.order_placed is not None and silent.calls == 0
    assert len((await u.get("/api/orders")).json()) == 1


async def test_out_of_scope_gets_fixed_reply_and_never_reaches_the_agent(app, make_user):
    u = await make_user()
    llm = Scripted(scope="OUT")  # no agent steps: consulting the agent would fail
    history, state = [], GateState()
    r = await run(app, u, llm, "who is the prime minister of india", history, state)
    assert r.reply == OUT_OF_SCOPE_REPLY and llm.calls == 0 and r.tool_calls == []
    assert history[-1] == {"role": "assistant", "content": OUT_OF_SCOPE_REPLY}
    assert without_blocked_turns(history) == []
