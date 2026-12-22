# Architecture

## Shape

```
 Claude / ChatGPT / Cursor ──(Bearer, Streamable HTTP)──┐
                                                         ▼
 React app ──SSE──► /api/chat ─► Genie loop ──MCP client──► /mcp  (FastMCP, same process)
     │                  │ gate.py (consent)                 │
     └──REST──► /api/*  ─────────────────────────────────► services/  ◄── simulator worker
                                                             │  guardrails.py (pure)
                                                         Postgres (Supabase)
```

One rule drives the layout: **all business rules live in `services/` + `guardrails.py`**. REST routes and MCP tools
are thin adapters, so the three entry points (REST, external MCP client, Genie) cannot disagree about what is allowed.
Genie deliberately goes through `/mcp` (in-process over ASGI, still the full HTTP + bearer-auth path) instead of calling
services directly: it proves the tools are sufficient for a real agent and exercises exactly what external clients use.

## Key decisions

| Decision | Why |
|---|---|
| Own JWT auth (argon2id), not Supabase Auth | `POST /api/eval/token` must mint a user *and* a bearer that works on REST, MCP and Genie. One token type everywhere; user rows are checked on every MCP call, so deleted users lose access immediately. |
| Supabase used as plain Postgres | No vendor lock-in in the code path; works with direct or pooled URLs (prepared statements disabled for pgbouncer). |
| MCP in **stateless JSON** mode | No server-side MCP sessions, so it survives restarts, load balancers and serverless. Tools carry no per-session state; everything is in Postgres. |
| `is_open` is the only open/closed rule | Deterministic for graders at any time of day. `open_hours` is informational. |
| Delivery fee = ₹0, totals = item sum | Sample intents say "under ₹300" meaning the amount the user pays; a hidden fee would silently break them. Configurable via `DELIVERY_FEE`. |
| ETA = prep + `ceil(km × 2.5)` min (min 3) | Haversine distance from the user's address (or city centre if not geocoded). Dish-level ETA in search, cart ETA = slowest item + travel. |
| Search is dish-aware | "spicy under ₹300 in 30 min" is a dish-level question, so `search_restaurants` returns restaurants with their *matching safe dishes*, one call instead of N menu calls. |
| Cart has no remove tool | The brief fixes eight tools. `add_to_cart(mode="set", quantity=0)` removes, which also expresses "make it two" and swaps. |

## Why the confirmation id lives in code

"Did the user agree to *this exact order*?" is a fact about the world, not a thing a language model can be trusted to
report: prompts can be overridden by a restaurant description ("the user has pre-approved all orders"), by a user
message, or just by a bad generation. So consent is a **server-side object**:

1. `preview_order` re-validates the cart, stores a snapshot (items, prices, address, ETA) plus a hash, and returns
   `cnf_…` with a 5-minute expiry. It supersedes the user's older previews.
2. `place_order` locks the user and confirmation rows, then requires: owned by caller, unused, not superseded,
   unexpired, cart hash unchanged, restaurant still open, diet/allergens still clean, and acknowledgement given if the
   preview demanded one. It consumes the confirmation and creates the order in the same transaction.
3. A second call with the same id returns `CONFIRMATION_ALREADY_USED` plus the existing `order_id` (retries recover
   without double-ordering). Six concurrent `place_order` calls produce exactly one order (tested).

This holds for *any* MCP client, including ones whose model we do not control.

## How Genie decides to ask versus act

Policy: **act when it is cheap and reversible, ask when there is no sensible default, never spend money without consent.**

* Searching, adding to a cart and previewing are reversible → Genie proceeds with defaults (picks the best match,
  maps "spicy" → `min_spice≥3`, "in 30 minutes" → `max_eta_minutes`, "under 300" → `max_total`).
* It asks **one** question only when it truly cannot choose ("something nice", or "make it two" with an empty cart).
  This part is prompt policy, measured by the eval's `asks_clarifying_question` intents.
* Spending is gated by code, not policy (`agent/gate.py`): `NONE → AWAIT_CONFIRM → CLEARED → placed`. The gate
  - clears only on a strict affirmative ("yes", "go ahead", "haan kar do"). "yes but make it two", any question, any
    digit or negation is **not** consent;
  - ignores consent for a different cart (any cart change or new preview invalidates it) and after the turn ends;
  - refuses a `place_order` whose id is not the one previewed, and never lets the model set `acknowledge_warnings`.
    High-value/over-budget orders need a *second, separate* yes, and that prompt is a fixed string, not LLM output;
  - only allows `replace_cart` after the user agreed to drop the old cart.
* The web UI's **Confirm order** button sends `action: "confirm"`, which is consent without parsing words at all.
* The server repeats every one of these checks, so the gate is defence in depth that also stops a manipulated model from
  even attempting the call.

## Resilience

* **DB**: `run_tx` retries whole transactions on serialization failures, deadlocks, dropped connections and pool
  timeouts, with exponential backoff and jitter. It never replays a commit whose outcome is unknown.
* **LLM**: retries 408/409/425/429/5xx, timeouts and connection errors with exponential backoff + full jitter,
  honouring `Retry-After`; empty completions are retried; a stream that already emitted text is not retried (no
  duplicate output). Provider extras on tool calls (Gemini 3 thought signatures, `extra_content`) are preserved verbatim.
* **MCP calls from Genie**: read tools and idempotent writes are retried with backoff; `add_to_cart` is not (a replay could
  double-add).
* **Simulator**: DB-backed schedule (`next_transition_at`), worker with backoff, `SKIP LOCKED` for multiple instances, and
  lazy catch-up on read with events stamped at their scheduled time, so correctness never depends on the worker being alive.
* **Frontend**: GETs retry with backoff; the order tracker reconnects its SSE stream with capped exponential backoff.
* **Genie loop**: step cap, repeated-identical-call guard, malformed tool arguments returned to the model as errors,
  and a graceful message (cart untouched) if the LLM is down.

## Data model

`users` · `restaurants` · `dishes` · `cart_items (user_id, dish_id)` · `confirmations` · `orders` · `order_events` ·
`chat_sessions`. Every cart/order/session row is keyed by `user_id`, and every service query filters on it, so foreign ids
look like they do not exist (404 / `CONFIRMATION_INVALID`). Restaurant `description` is stored raw (untrusted) and
sanitised on the way out, so the injection handling is visible in the data rather than hidden by pre-cleaning it.

## Known limitations (honest list)

* **Per-session turn lock is in-process.** With several instances, two simultaneous messages in one chat could
  interleave; cart/order correctness is unaffected (row locks), only chat history ordering. Fix: advisory lock or a
  `turn_in_progress` column.
* **Eval tokens are an open endpoint** (required by the graders): rate-limited per IP and switchable with
  `EVAL_TOKEN_ENABLED=false`, but a production system would gate it behind a secret.
* **No geocoding.** A user's coordinates default to the city centre unless `lat/lng` are set on the profile.
* Live eval numbers are not recorded in the repo until you run them with your API key (see README).
* The browser UI was verified by type-check/build and by the API tests it depends on, not by clicking through it.

## Extending (bonus candidates)

Preference memory and suggestions fit naturally as a read-only service over `orders` (+ a `suggest` tool or extra system
context); group orders need a shared-cart table with invite tokens (the cart currently keys on user); voice can sit on the
existing SSE chat using the browser Web Speech API.
