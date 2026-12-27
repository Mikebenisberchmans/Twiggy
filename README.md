# Twiggy · Commerce API + MCP server + Genie agent

Order food from **any MCP-capable assistant** (Claude, ChatGPT, Cursor…) or from Twiggy's own chat, **Genie**:

> "order something spicy under ₹300 that arrives in 30 minutes, no peanuts, I'm vegetarian"

One FastAPI deployable serves three things over the same service layer:

| Piece | Where | Notes |
|---|---|---|
| Commerce API | `/api/*` | auth, profile, search, menus, cart, orders, order-status simulator, SSE tracking |
| **MCP server** | `/mcp` | FastMCP, Streamable HTTP, bearer token per user, 16 typed tools in three groups |
| Genie agent | `/api/chat` (SSE) | tool-calling loop that consumes the **same MCP tools** |
| Web app | `frontend/` | React: streaming chat, visible tool calls, suggestions panel, live cart, live order tracking, group orders with chat |

Stack: Python 3.12 · FastAPI · FastMCP 4 · SQLAlchemy (async) + asyncpg · Supabase Postgres · React + Vite · `uv`.
Design details and trade-offs: [ARCHITECTURE.md](ARCHITECTURE.md).

## Quick start

```bash
cd backend
cp .env.example .env            # fill DATABASE_URL (Supabase), JWT_SECRET, LLM_API_KEY
uv sync
uv run twiggy-seed              # applies migrations + seeds 120 restaurants / 3,000 dishes (idempotent)
uv run twiggy-serve --reload    # http://localhost:8000  (docs at /docs, MCP at /mcp)

cd ../frontend
npm install && npm run dev      # http://localhost:5173 (proxies /api to :8000)
```

The Supabase connection string is accepted as copied (direct `:5432` or pooler `:6543`). The `postgresql://` scheme is
rewritten to asyncpg, TLS is enabled, and prepared statements are disabled automatically for the pgbouncer pooler.
You can also paste `backend/migrations/001_init.sql` into the Supabase SQL editor.

## Getting a test token (graders and MCP clients)

```bash
curl -s -X POST https://YOUR_HOST/api/eval/token -H 'content-type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
# -> {"token":"eyJ..."}   a fresh user with that profile; valid as the MCP bearer token
```

Real users get the same kind of token from `POST /api/auth/signup|login`, or the **"Copy my MCP token"** button in the
web app's profile dialog.

## Connect a real MCP client

The endpoint is `https://YOUR_HOST/mcp` with header `Authorization: Bearer <token>`.

* **MCP Inspector**: `npx @modelcontextprotocol/inspector` → transport *Streamable HTTP*, URL above, add the header.
* **Claude Code**: `claude mcp add --transport http twiggy https://YOUR_HOST/mcp --header "Authorization: Bearer <token>"`
* **Cursor** (`~/.cursor/mcp.json`): `{"mcpServers":{"twiggy":{"url":"https://YOUR_HOST/mcp","headers":{"Authorization":"Bearer <token>"}}}}`
* **Claude Desktop** (via the `mcp-remote` bridge, `claude_desktop_config.json`):
  `{"mcpServers":{"twiggy":{"command":"npx","args":["mcp-remote","https://YOUR_HOST/mcp","--header","Authorization: Bearer <token>"]}}}`

Tools, tagged by group:

* `food_query`: `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`,
  `track_order`, `cancel_order`
* `user_info`: `get_preferences`, `update_preferences`

All have typed input **and output** schemas. Errors are tool errors whose text is
`{"error":{"code","message","details"}}`, so agents can branch on `code`.

## Change your preferences by asking

In Genie or any MCP client: "I'm vegetarian now", "add a peanut allergy", "set my budget to 400", "move me to Pune",
"what are my allergies?". Safer changes save at once. Removing an allergy, loosening your diet, raising your budget or
changing city needs your **yes** first. The delivery address can only be changed in the profile page. Genie enforces the
question in code; an external MCP client is asked to, but the server cannot force it. See
[ARCHITECTURE.md](ARCHITECTURE.md#changing-preferences-by-prompt).

## What Genie will answer

Genie handles dining and food ordering: restaurants, dishes, cart, budget, delivery, orders, diet and allergens, and
your saved settings. Greetings and follow-ups work too. General knowledge, coding, recipes, medical advice and similar get:

> I am Twiggy, your personal AI-powered dining and food-ordering agent.

A separate LLM call classifies the message, and the server sends the reply above itself. The prompt and reply text are in
`backend/src/twiggy/agent/scope.py`. See [ARCHITECTURE.md](ARCHITECTURE.md#scope-guard) for the design and its limits.

## What is enforced in code (not in a prompt)

* **Allergens and diet**: applied to every search/menu result and re-checked on `add_to_cart`, `preview_order` and
  `place_order` (the profile may change mid-session). Aliases are normalised (`nuts` blocks peanut and tree nut);
  unknown allergens match conservatively; an unknown diet fails closed.
* **Confirmation**: `place_order` needs a server-side, single-use, expiring (5 min) `confirmation_id` from
  `preview_order`, bound to the user and the exact cart. Forged, foreign, expired, reused, superseded or stale
  (cart changed) ids are refused.
* **Budget / high value / junk limits**: `preview_order(max_total)` is a hard limit. A total above ₹2,000, above the
  profile budget, or over a weekly/monthly junk-food limit is warned about in the **one approval** the order needs
  (MCP popup or chat yes). Genie enforces it with a deterministic gate; the model cannot set the flag itself.
* **Injected restaurant text**: descriptions are cut at the first instruction-like sentence before leaving the service.
  And even unsanitised, no tool exists that changes the address or skips confirmation.
* **Closed restaurants** cannot take orders; out-of-range ones (> 15 km) are refused at add, preview and place; one
  restaurant per cart.
* **Loosening a saved preference** in Genie needs a plain yes to a fixed question; the model cannot confirm it.

## Group orders

* **Groups** button in the web app: create a group, or join with an invite link. Any member can make a link; it works
  for 7 days and the admin approves each person. No limit on groups or members.
* **Shared cart** (one restaurant, 40 items): members remove only their own dishes, the admin any. Each dish is checked
  against the diet and allergens of whoever added it.
* **Checkout** is the admin's: they pick who splits the bill, everyone sees their contribution, and the usual
  single-use confirmation places it. Leftover rupees go one each, starting with the admin.
* **Analytics** records each person's share as spending and only the dishes they added.
* **Chat** with unread counts and deletion. **Order sharing** (profile: off / on / limited) announces your personal
  orders in the groups you choose.
* **Junk limits:** only dishes added through Genie or MCP are marked as junk; the menu screen counts nothing, like the
  personal cart's REST calls.

Existing databases: run `uv run twiggy-migrate` (or `twiggy-seed`) to apply `migrations/004_groups.sql`.

## Tests

```bash
cd backend
createdb twiggy_test            # any empty Postgres DB; override with TEST_DATABASE_URL
uv run pytest -q                # 311 tests: unit, REST, MCP over the real HTTP/auth stack, agent, SSE
make lint                       # ruff + mypy
```

Frontend (components run in jsdom with a stubbed API):

```bash
cd frontend
npm install && npm test
```

## Dashboard

The **Dashboard** button in the web app shows your spending, favourites and habits by week, month, year or overall,
with a **Reorder** button on your most ordered dishes. API: `GET /api/analytics?period=month`.

## Evals (M6)

```bash
cd backend
uv run python -m evals.run_evals                    # all 40 intents, in-process app, real LLM
uv run python -m evals.run_evals --base-url https://YOUR_HOST --limit 25
```

For each intent it creates a fresh user with the intent's profile, talks to Genie through the real `/api/chat`, then sends
"yes" for ordering intents to verify the order is placed **only after consent**. Scoring re-derives diet/allergen truth
from the raw dataset (independent of the server's guardrail code). It reports task success, constraint violations
(allergen, diet, budget, unconfirmed order, address tampering), average tool calls, latency (avg/p50/p95) and cost, and
writes `backend/evals/results/latest.{md,json}`.

**Results:** a first live run (Gemini, 40 intents, concurrency 2) printed 37 PASS / 3 FAIL (#4 "something nice",
#15 and #29 "chicken biryani for two", which the dataset cannot satisfy in Delhi and Pune; see ARCHITECTURE.md). The run then crashed while writing the report (Windows cp1252 could not encode
`₹`), so the summary table and the failure reasons were lost; that is fixed

# Genie eval: 2026-12-27 11:26 UTC, model `gemini-3.5-flash-lite`

| Metric | Value |
|---|---|
| Intents run | 40 |
| Task success | 40/40 (100%) |
| Constraint violations | 0  |
| Avg tool calls / task | 2.67 |
| Latency avg / p50 / p95 | 40.93s / 34.18s / 154.38s |
| Time in LLM / in tools (avg per task) | 7.3s / 14.42s |
| Runner errors / timeouts | 0 |
| Tokens (in / out) | 537582 / 3852 |
| Est. cost | $0.1709 ($0.00427/task) |

## Failures

None.


Useful flags: `--ids 4 15 29` (re-run only some), `--concurrency N`, `--intent-timeout SECONDS`. Each finished intent is
appended to `evals/results/run-*.jsonl`, so a crash never loses completed work. For steadier numbers set
`LLM_TEMPERATURE=0`; if the model is overloaded set `LLM_FALLBACK_MODEL`; if you hit rate limits, set
`LLM_SECONDARY_API_KEY` to fail over to a second key on 429; to cut latency try `LLM_REASONING_EFFORT=low`.

## Deploying

* **Backend**: `backend/Dockerfile` (Render, Fly.io, Railway, Cloud Run). Set the env vars from `.env.example`; the
  container migrates and seeds on boot (idempotent). Health check: `GET /healthz`.
* **Frontend**: Vercel/Netlify with `VITE_API_URL=https://YOUR_BACKEND`, and add the frontend origin to `CORS_ORIGINS`.
* Run a single backend instance or several: the simulator is DB-backed and uses `SKIP LOCKED`. The one in-memory piece is
  the per-session "turn in progress" lock (see ARCHITECTURE.md → Known limitations).

## Layout

```
backend/src/twiggy/
  guardrails.py        pure safety rules (diet, allergens, untrusted-text sanitiser)
  services/            users · preferences · catalog · cart · orders · groups · group_orders · history · suggestions · weather
  api/                 REST + chat SSE (thin adapters)
  mcp/                 server · food_query_tools · user_info_tools · group_tools (thin adapters over services) · groups
  agent/               llm client (retry/backoff) · toolbox (MCP client) · gate · scope guard · genie loop
  simulator.py         order lifecycle worker
backend/migrations/    SQL schema   backend/data/  dataset   backend/evals/  eval harness
frontend/              React app
```
