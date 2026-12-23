"""Regression tests for problems found in the first live eval run (see ARCHITECTURE.md)."""

from __future__ import annotations

import pathlib

import pytest
from evals.run_evals import summarise, timeout_row, to_markdown, write_results

from tests.test_agent import Scripted, call, run
from twiggy import db
from twiggy.agent.gate import GateState
from twiggy.agent.llm import backoff_delay
from twiggy.agent.toolbox import McpToolbox
from twiggy.config import get_settings


async def test_toolbox_drops_unknown_and_null_arguments(app, make_user):
    """The log showed `unexpected_keyword_argument` failures when the model invented parameters."""
    u = await make_user("veg", [], "Bengaluru")
    async with McpToolbox(u.token, asgi_app=app) as tb:
        res = await tb.call(
            "search_restaurants",
            {
                "user_id": "someone-else",
                "max_price": 300,
                "min_spice": None,
                "diet": "nonveg",
                "limit": 2,
            },
        )
    assert res.ok, res.data
    assert res.data["ignored_arguments"] == ["diet", "user_id"]  # reported, never obeyed
    assert (
        res.data["applied_profile"]["diet"] == "veg"
    )  # a made-up `diet` arg cannot widen the profile
    assert all(d["price"] <= 300 for r in res.data["restaurants"] for d in r["matching_dishes"])


async def test_toolbox_reports_ignored_arguments_on_errors_too(app, make_user):
    u = await make_user()
    async with McpToolbox(u.token, asgi_app=app) as tb:
        res = await tb.call("track_order", {"order_id": "ORD-NOPE0000", "bogus": 1})
    assert not res.ok and res.error_code == "ORDER_NOT_FOUND"
    assert res.data["error"]["details"]["ignored_arguments"] == ["bogus"]


def test_backoff_has_a_growing_floor_against_overload_spikes():
    # full jitter could return ~0s on a 503; equal jitter keeps half the exponential as a floor
    for _ in range(200):
        assert backoff_delay(0) >= 0.5
        assert backoff_delay(3) >= 4.0
        assert backoff_delay(10) <= 20.0
    assert backoff_delay(0, retry_after=9.0) >= 9.0


def test_db_engine_gets_client_side_timeouts(monkeypatch):
    seen: dict = {}
    monkeypatch.setattr(db, "_engine", db._engine)  # restore the real engine after this test
    monkeypatch.setattr(db, "_factory", db._factory)
    monkeypatch.setattr(db, "create_async_engine", lambda url, **kw: seen.update(kw) or object())
    monkeypatch.setattr(db, "async_sessionmaker", lambda *a, **k: object())
    db.init_engine("postgresql://u:p@localhost/x")
    s = get_settings()
    assert seen["connect_args"]["command_timeout"] == s.db_command_timeout_seconds
    assert seen["connect_args"]["timeout"] == s.db_connect_timeout_seconds
    assert seen["pool_pre_ping"] is True


def test_results_are_written_as_utf8_even_on_a_cp1252_machine(tmp_path, monkeypatch):
    """The run crashed after ~2h writing the rupee sign with Windows' default cp1252 codec."""
    original = pathlib.Path.write_text
    encodings: list[str | None] = []

    def strict(self, data, encoding=None, errors=None, newline=None):
        encodings.append(encoding)
        return original(self, data, encoding=encoding or "cp1252", errors=errors, newline=newline)

    monkeypatch.setattr(pathlib.Path, "write_text", strict)
    intent = {"id": 7, "text": "a dessert under ₹150", "profile": {}, "expect": {}}
    rows = [timeout_row(intent, 12.3, "TimeoutError after 300s")]
    summary = summarise(rows, 0.3, 2.5, "m")
    write_results(tmp_path, summary, rows)  # must not raise UnicodeEncodeError
    assert encodings == ["utf-8", "utf-8"]
    assert "₹150" in (tmp_path / "latest.md").read_text(encoding="utf-8")
    assert summary["errors"] == 1 and summary["task_success"] == 0


async def test_turn_deadline_stops_a_slow_turn_gracefully(app, make_user, monkeypatch):
    monkeypatch.setattr(get_settings(), "llm_turn_deadline_seconds", -1)
    u = await make_user()
    llm = Scripted()  # raises IndexError if consulted
    r = await run(app, u, llm, "hello", [], GateState())
    assert (
        llm.calls == 0 and r.error == "turn deadline exceeded" and "longer than expected" in r.reply
    )


async def test_turn_reports_llm_and_tool_timing(app, make_user):
    u = await make_user()
    r = await run(
        app, u, Scripted(call("view_cart"), "empty"), "what is in my cart", [], GateState()
    )
    assert r.llm_seconds >= 0 and r.tool_seconds > 0


@pytest.mark.parametrize("n", [0])
def test_markdown_report_has_latency_split(n):
    intent = {"id": 1, "text": "x", "profile": {}, "expect": {}}
    rows = [timeout_row(intent, 1.0, "e")]
    md = to_markdown(summarise(rows, 0.3, 2.5, "m"), rows)
    assert "Time in LLM / in tools" in md and "Runner errors" in md


def test_gemini_quota_wait_is_read_from_the_429_body():
    from twiggy.agent.llm import MAX_SERVER_DELAY, server_retry_delay

    body = '[{"error":{"code":429,"details":[{"@type":"x.RetryInfo","retryDelay":"23s"}]}}]'
    assert server_retry_delay(body) == 23.0
    assert server_retry_delay("Please retry in 7.5s.") == 7.5
    assert server_retry_delay('"retryDelay": "9999s"') == MAX_SERVER_DELAY
    assert server_retry_delay("boom") is None
