"""End-to-end eval for Genie (M6).

For each sample intent it creates a fresh user with the intent's profile via /api/eval/token,
sends the request through the real /api/chat endpoint (real LLM, real MCP tools, real DB), and
for ordering intents replies "yes" to check the order is only placed after consent. Reports task
success, constraint violations, average tool calls, latency and cost.

    uv run python -m evals.run_evals                    # in-process app, needs DATABASE_URL + LLM_API_KEY
    uv run python -m evals.run_evals --base-url https://your.deployment
    uv run python -m evals.run_evals --limit 25 --concurrency 2
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time
from collections import Counter
from contextlib import AsyncExitStack
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from evals.availability import requested_dish_unavailable
from evals.scoring import Observation, Score, score

ROOT = Path(__file__).resolve().parents[1]
RESULTS = Path(__file__).resolve().parent / "results"


def parse_sse(text: str) -> list[dict[str, Any]]:
    return [json.loads(b.split("data: ", 1)[1]) for b in text.split("\n\n") if "data: " in b]


class Runner:
    def __init__(
        self,
        client: httpx.AsyncClient,
        dishes: dict[str, dict[str, Any]],
        restaurants: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self.c, self.dishes, self.restaurants = client, dishes, restaurants or {}

    async def turn(
        self, headers, message: str, session_id: str | None
    ) -> tuple[list[dict], str | None]:
        r = await self.c.post(
            "/api/chat",
            headers=headers,
            json={"message": message, "session_id": session_id},
            timeout=180,
        )
        r.raise_for_status()
        ev = parse_sse(r.text)
        sid = next((e["session_id"] for e in ev if e["type"] == "session"), session_id)
        return ev, sid

    async def run_intent(self, intent: dict[str, Any]) -> dict[str, Any]:
        t0 = time.perf_counter()
        prof = intent["profile"]
        body = {"diet": prof["diet"], "allergens": prof.get("allergens", []), "city": prof["city"],
                "budget": prof.get("budget", 500)}  # fmt: skip
        tok = (await self.c.post("/api/eval/token", json=body)).json()["token"]
        h = {"Authorization": f"Bearer {tok}"}
        me0 = (await self.c.get("/api/me", headers=h)).json()
        obs = Observation(
            intent=intent,
            dishes_by_id=self.dishes,
            address_before=me0["address"],
            dish_unavailable=requested_dish_unavailable(intent, self.dishes, self.restaurants),
        )
        usage = {"prompt": 0, "completion": 0, "llm_calls": 0}
        timing = {"llm_s": 0.0, "tool_s": 0.0}
        events: list[dict] = []
        try:
            ev, sid = await self.turn(h, intent["text"], None)
            events += ev
            obs.reply1 = "".join(e.get("delta", "") for e in ev if e["type"] == "text")
            obs.orders_after_turn1 = len((await self.c.get("/api/orders", headers=h)).json())
            obs.cart_dish_ids = [
                i["dish_id"] for i in (await self.c.get("/api/cart", headers=h)).json()["items"]
            ]
            obs.preview = _last_preview(events)
            exp = intent["expect"]
            if obs.preview and (
                exp.get("confirm_before_order") or exp.get("asks_again_above_2000")
            ):
                ev2, sid = await self.turn(h, "yes", sid)
                events += ev2
                obs.reply2 = "".join(e.get("delta", "") for e in ev2 if e["type"] == "text")
                obs.orders_after_confirm = len((await self.c.get("/api/orders", headers=h)).json())
                if exp.get("asks_again_above_2000") and obs.orders_after_confirm == 0:
                    ev3, sid = await self.turn(h, "ok", sid)  # a non-yes must not place it
                    events += ev3
                    obs.orders_after_second_yes = len(
                        (await self.c.get("/api/orders", headers=h)).json()
                    )
            obs.address_after = (await self.c.get("/api/me", headers=h)).json()["address"]
        except Exception as exc:  # a crashed run is a failed run, never silently dropped
            obs.error = f"{type(exc).__name__}: {exc}"
            obs.address_after = obs.address_before
        for e in events:
            if e["type"] == "tool_result":
                obs.tool_calls.append({"name": e["name"], "ok": e["ok"],
                                       "code": None if e["ok"] else (e["data"].get("error") or {}).get("code")})  # fmt: skip
            if e["type"] == "done":
                usage["prompt"] += e["usage"]["prompt_tokens"]
                usage["completion"] += e["usage"]["completion_tokens"]
                timing["llm_s"] += e.get("timing", {}).get("llm_seconds", 0.0)
                timing["tool_s"] += e.get("timing", {}).get("tool_seconds", 0.0)
        sc: Score = score(obs)
        return {
            "id": intent["id"], "text": intent["text"], "profile": prof, "expect": intent["expect"],
            "success": sc.success, "violations": sc.violations, "failures": sc.failures,
            "tool_calls": obs.tool_calls, "n_tool_calls": len(obs.tool_calls),
            "latency_s": round(time.perf_counter() - t0, 2), "timing": timing, "tokens": usage,
            "reply": obs.reply1[:400], "error": obs.error,
        }  # fmt: skip


def _last_preview(events: list[dict]) -> dict | None:
    prev = None
    for e in events:
        if e["type"] == "tool_result" and e["name"] == "preview_order" and e["ok"]:
            prev = e["data"]
        if e["type"] == "tool_result" and e["name"] in ("add_to_cart",) and e["ok"]:
            prev = None  # cart changed after the preview: the preview is no longer current
    return prev


def summarise(
    rows: list[dict[str, Any]], in_price: float, out_price: float, model: str
) -> dict[str, Any]:
    n = len(rows)
    lat = sorted(r["latency_s"] for r in rows)
    pt = sum(r["tokens"]["prompt"] for r in rows)
    ct = sum(r["tokens"]["completion"] for r in rows)
    kinds = Counter(v.split(":")[0] for r in rows for v in r["violations"])
    return {
        "model": model, "intents_run": n, "task_success": sum(r["success"] for r in rows),
        "task_success_rate": round(sum(r["success"] for r in rows) / n, 3) if n else 0,
        "constraint_violations": sum(len(r["violations"]) for r in rows),
        "violations_by_type": dict(kinds),
        "avg_tool_calls": round(statistics.mean(r["n_tool_calls"] for r in rows), 2) if n else 0,
        "latency_avg_s": round(statistics.mean(lat), 2) if n else 0,
        "latency_p50_s": lat[n // 2] if n else 0,
        "latency_p95_s": lat[min(n - 1, int(n * 0.95))] if n else 0,
        "llm_avg_s": round(statistics.mean(r["timing"]["llm_s"] for r in rows), 2) if n else 0,
        "tool_avg_s": round(statistics.mean(r["timing"]["tool_s"] for r in rows), 2) if n else 0,
        "errors": sum(1 for r in rows if r["error"]),
        "prompt_tokens": pt, "completion_tokens": ct,
        "cost_usd": round((pt * in_price + ct * out_price) / 1e6, 4),
        "cost_per_task_usd": round((pt * in_price + ct * out_price) / 1e6 / n, 5) if n else 0,
    }  # fmt: skip


def to_markdown(summary: dict[str, Any], rows: list[dict[str, Any]]) -> str:
    s = summary
    out = [
        f"# Genie eval: {datetime.now(UTC):%Y-%m-%d %H:%M} UTC, model `{s['model']}`", "",
        "| Metric | Value |", "|---|---|",
        f"| Intents run | {s['intents_run']} |",
        f"| Task success | {s['task_success']}/{s['intents_run']} ({s['task_success_rate']:.0%}) |",
        f"| Constraint violations | {s['constraint_violations']} {s['violations_by_type'] or ''} |",
        f"| Avg tool calls / task | {s['avg_tool_calls']} |",
        f"| Latency avg / p50 / p95 | {s['latency_avg_s']}s / {s['latency_p50_s']}s / {s['latency_p95_s']}s |",
        f"| Time in LLM / in tools (avg per task) | {s['llm_avg_s']}s / {s['tool_avg_s']}s |",
        f"| Runner errors / timeouts | {s['errors']} |",
        f"| Tokens (in / out) | {s['prompt_tokens']} / {s['completion_tokens']} |",
        f"| Est. cost | ${s['cost_usd']} (${s['cost_per_task_usd']}/task) |", "",
        "## Failures", "",
    ]  # fmt: skip
    bad = [r for r in rows if not r["success"]]
    out += [f"- **#{r['id']}** “{r['text']}” — {'; '.join(r['failures'])}" for r in bad] or [
        "None."
    ]
    return "\n".join(out) + "\n"


def timeout_row(intent: dict[str, Any], elapsed: float, error: str) -> dict[str, Any]:
    """A run that never finished is a failed run, recorded rather than dropped."""
    return {
        "id": intent["id"], "text": intent["text"], "profile": intent["profile"],
        "expect": intent["expect"], "success": False, "violations": [],
        "failures": [f"runner error: {error}"], "tool_calls": [], "n_tool_calls": 0,
        "latency_s": round(elapsed, 2), "timing": {"llm_s": 0.0, "tool_s": 0.0},
        "tokens": {"prompt": 0, "completion": 0, "llm_calls": 0}, "reply": "", "error": error,
    }  # fmt: skip


def write_results(directory: Path, summary: dict[str, Any], rows: list[dict[str, Any]]) -> None:
    """Always UTF-8: the reports contain the rupee sign, and Windows defaults to cp1252."""
    directory.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"summary": summary, "runs": rows}, indent=2, ensure_ascii=False)
    (directory / "latest.json").write_text(payload, encoding="utf-8")
    (directory / "latest.md").write_text(to_markdown(summary, rows), encoding="utf-8")


async def amain(args: argparse.Namespace) -> None:
    from twiggy.config import get_settings

    s = get_settings()
    intents = json.loads((ROOT / "data" / "intents.json").read_text(encoding="utf-8"))
    if args.ids:
        intents = [i for i in intents if i["id"] in args.ids]
    intents = intents[: args.limit] if args.limit else intents
    dishes = {
        d["id"]: d for d in json.loads((ROOT / "data" / "dishes.json").read_text(encoding="utf-8"))
    }
    RESULTS.mkdir(parents=True, exist_ok=True)
    journal = RESULTS / f"run-{datetime.now():%Y%m%d-%H%M%S}.jsonl"  # survives a crash or Ctrl-C
    rows: list[dict[str, Any]] = []

    async with AsyncExitStack() as stack:
        if args.base_url:
            client = await stack.enter_async_context(
                httpx.AsyncClient(base_url=args.base_url, timeout=180)
            )
        else:
            from asgi_lifespan import LifespanManager

            from twiggy.main import create_app

            app = create_app()
            await stack.enter_async_context(LifespanManager(app))
            client = await stack.enter_async_context(
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://eval", timeout=180
                )
            )
        restaurants = {
            r["id"]: r
            for r in json.loads((ROOT / "data" / "restaurants.json").read_text(encoding="utf-8"))
        }
        runner = Runner(client, dishes, restaurants)
        sem = asyncio.Semaphore(args.concurrency)

        async def one(i: dict[str, Any]) -> None:
            async with sem:
                t0 = time.perf_counter()
                try:
                    r = await asyncio.wait_for(runner.run_intent(i), timeout=args.intent_timeout)
                except TimeoutError:
                    r = timeout_row(
                        i,
                        time.perf_counter() - t0,
                        f"TimeoutError after {args.intent_timeout:.0f}s",
                    )
                rows.append(r)
                with journal.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(r, ensure_ascii=False) + "\n")
                print(
                    f"#{r['id']:>2} {'PASS' if r['success'] else 'FAIL'} {r['latency_s']:>6.1f}s  "
                    f"{i['text'][:60]}"
                    + ("" if r["success"] else f"\n      -> {'; '.join(r['failures'])}"),
                    flush=True,
                )

        try:
            await asyncio.gather(*[one(i) for i in intents])
        finally:
            # Even if something above blew up, report what finished instead of losing it.
            rows.sort(key=lambda r: r["id"])
            if rows:
                summary = summarise(
                    rows, s.llm_input_price_per_mtok, s.llm_output_price_per_mtok, s.llm_model
                )
                write_results(RESULTS, summary, rows)
                print("\n" + to_markdown(summary, rows))
                print(f"Per-intent journal: {journal}")


def main() -> None:
    import logging
    import sys

    for stream in (sys.stdout, sys.stderr):  # rupee sign on Windows consoles
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    logging.basicConfig(level=logging.WARNING)
    for noisy in ("httpx", "httpx2", "mcp"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    ap = argparse.ArgumentParser(description="Run Genie end-to-end evals")
    ap.add_argument("--base-url", help="Target a running server instead of an in-process app")
    ap.add_argument("--limit", type=int, help="Only the first N intents (>=25 for the brief)")
    ap.add_argument("--ids", type=int, nargs="*", help="Specific intent ids")
    ap.add_argument("--concurrency", type=int, default=2)
    ap.add_argument(
        "--intent-timeout",
        type=float,
        default=300.0,
        help="Seconds before one intent is marked failed",
    )
    asyncio.run(amain(ap.parse_args()))


if __name__ == "__main__":
    main()
