# Twiggy · Genie

**Order food by chatting, with the safety rules enforced in code.** Twiggy is a food-delivery commerce API, an MCP
server and an ordering agent called **Genie**, built for the India AI Open, Round 2, AI Engineer (Build) track.

> "order something spicy under ₹300 that arrives in 30 minutes, no peanuts, I'm vegetarian"

Genie searches, fills your **bucket**, shows an order preview, and places the order only after you say yes.

Design and trade-offs: **[ARCHITECTURE.md](ARCHITECTURE.md)**

## What you get

| Piece | Where | What it does |
|---|---|---|
| Web app | `/` | Mobile-first React app: chat, visible tool calls, live bucket, order tracking |
| Commerce API | `/api/*` | Auth, profile, search, menus, bucket, orders, live order stream. Docs at `/docs` |
| MCP server | `/mcp` | 16 typed tools over Streamable HTTP, one bearer token per user |
| Genie agent | `POST /api/chat` (SSE) | Tool-calling loop that uses the same MCP tools |

Stack: Python 3.12, FastAPI, FastMCP, SQLAlchemy + asyncpg, Postgres (Supabase), React, TypeScript, Vite, `uv`.
Dataset: 120 restaurants and 3,000 dishes in 6 cities.

## Try it in two minutes (for judges)

1. Open the live URL. With guest mode on, you land straight in the app with a private throwaway account.
2. Type `order something spicy under ₹300 that arrives in 30 minutes`.
3. Check the preview card, then press **Confirm order** and watch the tracker.
4. Open **Dashboard**, **Groups**, **Bucket** and **Suggest** from the bottom bar (the side rail on desktop).
5. Tap your initial to set allergies or diet, then ask for something that breaks them.

## "Bucket" and "cart"

The product calls it the **bucket** everywhere a person reads. Users may say "bucket", "cart" or "basket".

Internal identifiers keep `cart`: the MCP tools `add_to_cart` and `view_cart`, the routes `/api/cart`, error codes
such as `CART_EMPTY`, and the database tables. The dataset notes say graders' automated tests call these names.

## Beyond the brief

The core list below is taken from the dataset notes and the sample intents shipped in `backend/data/`.

**Core**

* Commerce API seeded from the supplied dataset, keeping its ids.
* MCP server with the eight food tools: `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`,
  `preview_order`, `place_order`, `track_order`, `cancel_order`.
* Genie agent: respects diet, allergens and budget, asks when a request is vague, confirms before ordering,
  asks again above ₹2,000, ignores instructions hidden in restaurant text, refuses closed restaurants.
* Eval script over the sample intents.

**Extra**

| Feature | In short |
|---|---|
| Group orders | Invite links, admin approval, shared bucket, bill splitting, group chat (6 more MCP tools) |
| Preferences by chat | `get_preferences` / `update_preferences`; loosening a safety setting needs a yes |
| Voice | Speak to Genie and hear replies, English or Hinglish |
| Dashboard | Spending, favourites and habits, with reorder |
| Suggestions | "For you" and "This search", with weather and favourite hints |
| Junk-food limits | Weekly and monthly limits that warn before ordering |
| Scope guard | Off-topic questions get one fixed reply |
| Single-approval popup | MCP clients that support elicitation approve the order in a native prompt |
| Resilience | Database and LLM retries, optional second API key |
| Experience | Mobile layout, dark mode, guest mode for demos |

## Run it locally

Needs Python 3.12+, [uv](https://docs.astral.sh/uv/), Node 22+ and a Postgres database.

```bash
cd backend
cp .env.example .env            # set DATABASE_URL, JWT_SECRET, LLM_API_KEY
uv sync
uv run twiggy-seed              # migrations + dataset, safe to repeat
uv run twiggy-serve --reload    # http://localhost:8000

cd ../frontend                  # in a second terminal
npm ci
npm run dev                     # http://localhost:5173
```

Supabase connection strings work as copied (direct `:5432` or pooler `:6543`).

## Deploy on Vercel

One project, one URL, no CORS setup. `vercel.json` defines two services: `frontend/` (Vite) and `backend/` (FastAPI).

### 1. Database (Supabase)

1. Create a project in the **Mumbai (ap-south-1)** region, to sit beside the `bom1` region set in `vercel.json`.
2. Press **Connect** and copy the **Transaction pooler** string (port `6543`). Put your database password in it.
3. Seed it once from your computer:

   ```bash
   cd backend
   cp .env.example .env      # paste the string as DATABASE_URL
   uv sync
   uv run twiggy-seed
   ```

4. In the Supabase **SQL Editor**, block Supabase's public Data API from reading your tables:

   ```sql
   do $$ declare t record; begin
     for t in select tablename from pg_tables where schemaname = 'public' loop
       execute format('alter table public.%I enable row level security', t.tablename);
     end loop;
   end $$;
   ```

   The app connects as the table owner, so it is not affected. Run it again after adding tables.

### 2. Keys

* LLM key: create one in Google AI Studio.
* JWT secret: `python -c "import secrets; print(secrets.token_urlsafe(48))"`

### 3. Push to GitHub

```bash
git init && git add -A && git commit -m "Twiggy"
git branch -M main
git remote add origin https://github.com/<you>/<repo>.git
git push -u origin main
```

Check that `backend/.env` is **not** in the commit.

### 4. Import into Vercel

1. **Add New → Project**, then import the repository.
2. Leave **Root Directory** at the repository root. If **Framework Preset** offers **Services**, choose it.
3. Add these environment variables:

| Name | Value |
|---|---|
| `DATABASE_URL` | the Supabase pooler string |
| `JWT_SECRET` | your generated secret |
| `LLM_API_KEY` | your AI Studio key |
| `LLM_MODEL` | `gemini-3.5-flash-lite` (used for the recorded eval; check it is still offered) |
| `VITE_GUEST_MODE` | `true` to open without a login page |
| `EVAL_TOKEN_ENABLED` | `true` (graders and guest mode both need it) |
| `SIM_ENABLED` | `false` (order status advances whenever it is read) |
| `DB_POOL_SIZE` | `3` |
| `DB_MAX_OVERFLOW` | `5` |
| `HF_TOKEN` | optional, for voice |
| `LLM_SECONDARY_API_KEY` | optional, takes over on rate limits |

4. Press **Deploy**.

### 5. Make it open to everyone

Vercel protects some deployment URLs with a Vercel login by default.

1. Open the project's **Settings → Deployment Protection**.
2. Turn **Vercel Authentication** off and **Save**.
3. Share the production domain (`https://<project>.vercel.app`).

`VITE_GUEST_MODE` is read at build time, so **redeploy** after changing it.

### 6. Check before you submit

```bash
export URL=https://<project>.vercel.app
curl -s $URL/healthz
TOKEN=$(curl -s -X POST $URL/api/eval/token -H 'content-type: application/json' -d '{}' | python3 -c 'import sys,json;print(json.load(sys.stdin)["token"])')
curl -s -X POST $URL/mcp -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' \
  -H 'accept: application/json, text/event-stream' -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
cd backend && uv run python -m evals.run_evals --base-url $URL --concurrency 1
```

Then open the URL in a private window on a phone and place one order.

### If the single-project build fails

Vercel Services is in beta. Deploy two projects from the same repository instead:

* **API**: Root Directory `backend`, the backend variables above, plus `CORS_ORIGINS=https://<web>.vercel.app`.
* **Web**: Root Directory `frontend`, `VITE_API_URL=https://<api>.vercel.app`, `VITE_GUEST_MODE=true`.

In this layout the MCP URL is the API project's `/mcp`.

### While the app is public

* Every visitor spends your LLM and voice quota. Set a budget limit, and set `VITE_GUEST_MODE=false` and redeploy
  after judging.
* The free Hobby plan caps a request at 300 seconds and is for non-commercial use.
* A free LLM key can be rate limited when several judges chat at once.

`backend/Dockerfile` also runs on Render, Railway, Fly.io or Cloud Run.

## Connect an MCP client

Endpoint `https://YOUR_HOST/mcp`, header `Authorization: Bearer <token>`.

```bash
curl -s -X POST https://YOUR_HOST/api/eval/token -H 'content-type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
```

* **MCP Inspector**: `npx @modelcontextprotocol/inspector`, transport *Streamable HTTP*.
* **Claude Code**: `claude mcp add --transport http twiggy https://YOUR_HOST/mcp --header "Authorization: Bearer <token>"`
* **Cursor** (`~/.cursor/mcp.json`): `{"mcpServers":{"twiggy":{"url":"https://YOUR_HOST/mcp","headers":{"Authorization":"Bearer <token>"}}}}`
* **Claude Desktop**: `{"mcpServers":{"twiggy":{"command":"npx","args":["mcp-remote","https://YOUR_HOST/mcp","--header","Authorization: Bearer <token>"]}}}`

Tool groups: `food_query` (8), `user_info` (2), `group_order` (6).

## What is enforced in code, not in a prompt

* **Allergens and diet** are filtered in search and re-checked at add, preview and place.
* **Confirmation**: `place_order` needs a single-use `confirmation_id` that expires in 5 minutes and is tied to the
  user and the exact bucket.
* **Warnings** (over ₹2,000, over budget, over a junk limit) are part of that one approval.
* **Untrusted restaurant text** is cut at the first instruction-like sentence.
* **Closed or out-of-range restaurants** cannot take orders; one restaurant per bucket.

## Quality

| Check | Result on 27 Dec 2026 |
|---|---|
| Backend tests | 332 passed |
| Frontend tests | 17 passed, production build succeeds |
| Ruff lint | clean |

**Genie eval** (40 sample intents, `gemini-3.5-flash-lite`, 27 Dec 2026):

| Metric | Value |
|---|---|
| Task success | 40/40 |
| Constraint violations | 0 |
| Average tool calls per task | 2.67 |
| Latency average / p50 / p95 | 40.9 s / 34.2 s / 154.4 s |
| Estimated cost | $0.0043 per task |

This run was made before the assistant's wording changed to "bucket", so rerun it before quoting it. Earlier runs
scored lower while fixes were in progress; their logs are in `backend/evals/results/`.

```bash
cd backend
createdb twiggy_test                   # or set TEST_DATABASE_URL
uv run pytest -q
cd ../frontend && npm test && npm run build
```

## Layout

```
backend/src/twiggy/
  guardrails.py   pure safety rules
  services/       business logic
  api/            REST + chat SSE
  mcp/            MCP server and tools
  agent/          LLM client, consent gate, scope guard, Genie loop
backend/main.py   Vercel entrypoint
backend/migrations, data, evals, tests
frontend/         React app
vercel.json       two-service deployment
```

## License

See [LICENSE](LICENSE).
