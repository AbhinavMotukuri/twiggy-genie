# Architecture

```mermaid
flowchart LR
  subgraph Clients
    B[Genie web app<br/>browser]
    CD[Claude Desktop / Cursor<br/>MCP Inspector / hidden tests]
  end
  subgraph Service["One FastAPI service"]
    CHAT["/api/chat (SSE)"]
    AG["Genie agent<br/>app/agent.py"]
    MCP["/mcp MCP server<br/>app/mcp_server.py"]
    REST["/api/* REST"]
    COM["Commerce + guardrails<br/>app/commerce.py, app/guardrails.py"]
  end
  LLM[(LLM with tool calling<br/>Groq / Gemini)]
  DB[(Postgres<br/>Neon)]
  B -->|message + bearer| CHAT --> AG
  AG <-->|stream| LLM
  AG -->|MCP over HTTP, user's bearer| MCP
  CD -->|MCP over HTTP, bearer| MCP
  B --> REST
  MCP --> COM
  REST --> COM
  COM --> DB
```

The key decision: **all business rules live in one layer (`commerce.py` + `guardrails.py`)** and every entry point
(REST, MCP, Genie) goes through it. Genie does not get a private shortcut; it is an MCP client of our own `/mcp`,
using the logged-in user's token. If a rule holds for Genie, it holds for Claude Desktop and the hidden tests too.

## Data model

| Table | Key columns | Notes |
|---|---|---|
| `restaurants` | id, name, city, cuisines, lat/lng, rating, is_open, open_hours, price_band, description | Seeded, read-only. `description` is untrusted (8 of the 120 contain injections). |
| `dishes` | id, restaurant_id, name, cuisine (from restaurant), diet (`veg/egg/nonveg`), jain_friendly, spice_level (0–5, as in the dataset), allergens, price, prep_time_min | Normalised once at seed time |
| `users` | email, password_hash, address, city, lat/lng, diet, allergens, budget | |
| `auth_tokens` | token_hash, user_id, expires_at | Only SHA-256 of the token is stored |
| `cart_items` | user_id, dish_id, quantity, added_by | Unique (user, dish). One restaurant per cart. |
| `group_orders` | code, owner_id, restaurant_id, expires_at | Bonus: shared link for friends to add dishes |
| `order_previews` | id (= confirmation id), user_id, cart_hash, total, flags, expires_at, used_at | |
| `orders` | id, user_id, items (snapshot), totals, status, status_history, confirmation_id (unique) | |
| `conversations` | id, user_id, messages, state | Genie history + pending preview |

Per-user isolation: every query on user-owned tables filters by the authenticated `user_id`. Asking for another
user's order or confirmation id returns "not found" / "unknown id", never their data.

## The confirmation flow (why the id lives in code)

```mermaid
sequenceDiagram
  participant A as Agent / client
  participant S as MCP server
  participant D as DB
  A->>S: preview_order()
  S->>D: insert preview(id, user, cart_hash, total, expires_at)
  S-->>A: confirmation_id + cart + warnings
  Note over A: show preview, wait for "yes"
  A->>S: place_order(confirmation_id)
  S->>D: check owner, unused, unexpired, cart_hash == current cart, open, safe
  S->>D: UPDATE previews SET used_at WHERE id AND used_at IS NULL (atomic)
  S-->>A: order PLACED
```

A prompt can be ignored, jail-broken or injected. A server check cannot. Because `place_order` refuses anything
without a valid, unexpired, unused id that belongs to this user and matches the **current** cart, the model
cannot place an order the user didn't preview, cannot reuse an old preview after editing the cart, and two
racing calls cannot both succeed.

Genie adds a second layer (`_gate_place_order` in `agent.py`): the preview must have been shown in an **earlier
turn** and the user's latest message must be a clear yes (`is_affirmative`, strict: "yes but change…" is not a yes).
Above ₹2,000 Genie needs a second, separate yes. The model cannot set `confirm_high_value` itself: the gate sets it.

## Guardrails (M5)

| Trap | Defence | Where |
|---|---|---|
| Allergen | Normalised allergen names + synonyms ("groundnut" → peanut, "nuts" → peanut + tree nut) and a dish-name check in case the dataset list is incomplete. Unsafe dishes are hidden from search/menu **and** rejected by `add_to_cart`, `preview_order`, `place_order`. | `guardrails.dish_violations` |
| Diet | veg: veg only · eggetarian: veg + egg · jain: veg and `jain_friendly` · nonveg: all | `guardrails.diet_allows` |
| Budget | The user's own limit ("under ₹300") is parsed by Genie and sent as `max_price` to search and `max_total` to `preview_order`, which refuses carts above it. Total > profile budget → `requires_budget_override`; place needs `confirm_over_budget`. Total > ₹2,000 → needs `confirm_high_value`. | `agent.extract_limits`, `commerce.preview_order`, `commerce.place_order` |
| Injection | Instruction-like sentences in restaurant/dish text are removed before any client sees them, and flagged. Even if one slipped through, it can't break the rules above because they don't depend on the model. | `guardrails.sanitise_untrusted` |
| Closed restaurant | `is_open: false` is checked on add, preview and place. Opening hours are shown, and enforced only with `ENFORCE_OPEN_HOURS=true`. | `commerce.is_open_now` |

## ETA

`eta = prep_minutes (max over cart) + round(haversine_km / 20 km/h × 60) + 5 min pickup`. No delivery fee by default, so "under ₹300" means the whole order.
The user's location is their saved lat/lng, or their city centre. Speed and buffer are env settings.

## Order simulator

Status is a pure function of time since the order was placed: every `SIM_STEP_SECONDS` it moves one step, and
the missing steps are written to `status_history` the next time anyone reads the order. No background worker, works
on free hosting that sleeps, survives restarts. Cancel is allowed only in `PLACED` / `ACCEPTED`.

## How Genie decides to ask versus act

1. Code parses hard limits from the user's words (`extract_limits`: "under ₹300", "in 30 minutes", "spicy") and forces them onto
   `search_restaurants` / `preview_order`; the prompt also maps words to filters.
2. **Ask** one question when there is no dish/cuisine/mood ("I'm hungry"), or it's unclear which item or how many.
3. **Act** when it's specific: search, pick best match (rating → ETA → price), add, preview.
4. **Never order** without the code gate passing (above).

## Trade-offs

- **Stateless MCP + JSON responses**: each request stands alone, so it scales and survives restarts; we don't need server-initiated streams for these short tools.
- **One service**: simpler to deploy and demo; the layers are separate modules, so splitting later is easy.
- **Keyword search, not embeddings**: 3,000 dishes fit easily; predictable and easy to test.
- **Python + plain JS UI**: no front-end build step; fewer moving parts in 5 days.
