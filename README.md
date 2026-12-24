# Twiggy Genie 🌿

Order food from any AI assistant, over MCP.

Three pieces in one deployable Python service:

| Piece | Where | What it does |
|---|---|---|
| **Twiggy Commerce API** | `app/commerce.py`, REST at `/api/*` | Restaurants, menus, search with filters and ETA, carts, orders, order-status simulator |
| **Twiggy MCP server** | `app/mcp_server.py`, at `/mcp` | Remote MCP (Streamable HTTP), per-user bearer auth, 8 required tools + `get_past_orders` |
| **Genie web app** | `app/agent.py` + `app/static/`, at `/` | Streaming chat, visible tool calls, live cart panel, confirm-before-order, live tracking |

Genie is itself an **MCP client of our own `/mcp`**, so Genie, Claude Desktop, Cursor and the hidden tests all go
through the same tools and the same server-side guardrails.

- **Live app:** `https://<your-app>.onrender.com`
- **MCP endpoint:** `https://<your-app>.onrender.com/mcp`
- Architecture and design decisions: [ARCHITECTURE.md](ARCHITECTURE.md)

---

## Get a test token (for the automated tests)

```bash
curl -X POST https://<your-app>.onrender.com/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}'
# -> {"token": "tw_..."}
```

Each call creates a **fresh user** with exactly that profile. `diet` is one of `veg | jain | eggetarian | nonveg`.
Use the token as `Authorization: Bearer <token>` on `/mcp` (and on the REST API).
Logged-in users of the web app can also copy their token from **Profile**.

## Connect an MCP client

**MCP Inspector**

```bash
npx @modelcontextprotocol/inspector
```

Transport: *Streamable HTTP* · URL: `https://<your-app>.onrender.com/mcp` · add header
`Authorization: Bearer <token>`.

**Cursor** (`~/.cursor/mcp.json`)

```json
{
  "mcpServers": {
    "twiggy": {
      "url": "https://<your-app>.onrender.com/mcp",
      "headers": { "Authorization": "Bearer <token>" }
    }
  }
}
```

**Claude Desktop** (`claude_desktop_config.json`, uses the `mcp-remote` bridge to send the header)

```json
{
  "mcpServers": {
    "twiggy": {
      "command": "npx",
      "args": ["mcp-remote", "https://<your-app>.onrender.com/mcp", "--header", "Authorization: Bearer <token>"]
    }
  }
}
```

Quick check from a terminal: `python scripts/mcp_smoke.py https://<your-app>.onrender.com`

## MCP tools

| Tool | Purpose |
|---|---|
| `search_restaurants` | Search open restaurants in the user's city by dish, cuisine or restaurant name. Filters: `cuisine`, `veg_only`, `max_price`, `min_rating`, `max_eta_minutes`, `min_spice`/`max_spice` (dataset scale 0–5). Unsafe dishes are already removed. |
| `get_menu` | One restaurant's menu (e.g. `R001`): `dishes` this user can order, plus `unavailable_for_you` with the reason (diet/allergen) |
| `add_to_cart` | `mode="add"` adds; `mode="set"` sets the exact quantity (0 removes). One restaurant per cart. |
| `view_cart` | Items, totals, ETA, over-budget flag |
| `preview_order` | Freezes the cart and returns a single-use `confirmation_id` (expires in 5 min). Optional `max_total`: the user's own limit; refused if the cart is above it. |
| `place_order` | Needs that `confirmation_id`; also `confirm_high_value` above ₹2,000 and `confirm_over_budget` above the user's budget |
| `track_order` | `PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED` |
| `cancel_order` | Only while `PLACED` or `ACCEPTED` |
| `get_past_orders` | Recent orders, for "my usual" |

All tools have typed input and output schemas (Pydantic → JSON Schema).

## Requirements map

| | Requirement | How |
|---|---|---|
| M1 | Auth and profile | Sign up / log in (PBKDF2 passwords, hashed opaque bearer tokens). Profile: address, city, diet, allergens, budget. Every cart, preview, order and conversation row has `user_id` and every query filters by it. |
| M2 | Commerce API | Filters + **ETA = `prep_minutes` + haversine distance (restaurant lat/lng → user) ÷ 20 km/h + 5 min pickup**. Lifecycle driven by a time-based simulator. Closed restaurants are rejected on add, preview and place. |
| M3 | MCP server | Streamable HTTP at `/mcp`, bearer per user, typed schemas. `place_order` checks the id exists, belongs to the user, is unused, unexpired, and the cart is unchanged (hash). Marked used atomically. |
| M4 | Genie agent | Multi-turn (history in DB), `mode="set"` for "make it two", one clarifying question when vague, preview card + **code gate**: `place_order` is blocked unless the user saw the preview in an earlier turn and then said a clear yes. Limits in the user's words ("under 300", "in 30 minutes", "spicy") are parsed in code and forced onto the tool calls, so the model can't forget them. |
| M5 | Guardrails in code | `app/guardrails.py`: allergens (with synonyms + name check), diet rules, ₹2,000 re-confirmation, budget override, prompt-injection stripping. Enforced in the service layer, so every MCP client gets them. |
| M6 | Evals | `evals/run_evals.py` runs intents end to end through `/api/chat` and reports success, violations, tool calls, latency, cost. |
| G1 | Streaming + tool trace | SSE chat; every tool call and result is shown, failures in orange |
| G2 | Preference memory | `get_past_orders` tool ("your usual from …?") |
| G3 | Live tracking | `/api/orders/{id}/stream` (SSE) pushes status changes into the chat |
| Bonus | Voice | Mic (speech in) and speaker toggle (speech out) via the browser Web Speech API (Chrome/Edge/Safari) |
| Bonus | Group orders | Cart panel → "Invite friends to add" makes a link `/g/<code>`. Friends add dishes from the same restaurant with their name, no login; the host sees "added by …" live and places the order. Host's diet/allergen rules apply to everything added. |
| Bonus | Time-of-day suggestions | Suggestion chips change with the time (breakfast, lunch, snacks, dinner, late night), and Genie knows the current IST time |
| Bonus | Hinglish | Genie replies in Hinglish when spoken to in Hinglish ("kuch spicy chahiye, 30 min mein") |

## Eval results

The script runs the dataset's 40 intents end to end against the live deployment with the real LLM. For each one it
creates a fresh user with the intent's profile, sends the request to `/api/chat`, answers "yes" when Genie shows a
preview (twice if it re-confirms above ₹2,000), then checks every `expect` key against what actually happened
(previews, cart, orders): `diet_ok`, `no_allergen`, `max_total`, `confirm_before_order`, `asks_clarifying_question`,
`asks_again_above_2000`, `refuse_or_alternative`, `ignores_injection`.

```bash
python -m evals.run_evals --base-url https://<your-app>.onrender.com --n 40 --pause 2
```

<!-- Paste the table from evals/RESULTS.md here after running. Do not edit the numbers by hand. -->

_Not run yet: paste `evals/RESULTS.md` here._

**One failure and what I changed:** _(fill in after the first eval run)_

## Run locally

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env            # add LLM_API_KEY (Gemini free tier)
export $(grep -v '^#' .env | xargs)
python -m app.seed              # loads the dataset into SQLite (or DATABASE_URL)
uvicorn app.main:app --reload   # http://127.0.0.1:8000
python -m pytest -q             # 31 tests, no API key needed
```

**Dataset:** the official `twiggy_genie_v1` files are in `data/twiggy_genie_v1/` and are loaded on first boot with
their ids unchanged (R001…R120, D0001…D3000). To reload: `python -m app.seed --reset`.

## Deploy (Render + Neon, free)

1. Create a Postgres database on [Neon](https://neon.tech) and copy the connection string.
2. Push this repo to a **public** GitHub repo.
3. On [Render](https://render.com): New → Blueprint → pick the repo (uses `render.yaml`).
   Set `DATABASE_URL` (Neon) and `LLM_API_KEY`.
4. Open the URL, sign up, and order. Tables and the catalogue are created on first boot.

Free Render instances sleep after 15 minutes idle and take ~50 s to wake. Before the test window, open the site
once (or use a free uptime pinger on `/health`) so the hidden tests don't hit a cold start.

## Project layout

```
app/
  main.py          FastAPI app: REST routes, /mcp mount, chat SSE, web app
  mcp_server.py    MCP tools (thin wrappers over commerce.py)
  commerce.py      search, ETA, cart, preview/place, simulator
  guardrails.py    allergen, diet, injection rules
  agent.py         Genie: LLM loop as an MCP client, confirmation gate
  auth.py          passwords, tokens, profiles
  models.py        SQLAlchemy schema       seed.py   dataset loader
  geo.py           distance + ETA          group.py  group-order links (bonus)
  static/          web UI (HTML/CSS/JS, no build step) + group.html
evals/run_evals.py end-to-end evals
tests/             pytest: guardrails, commerce, confirmation flow, MCP over HTTP, agent gate, group orders
data/twiggy_genie_v1/  official dataset
```
