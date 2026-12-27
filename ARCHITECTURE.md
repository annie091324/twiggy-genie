# Architecture

```
 Claude / Cursor / Inspector ──HTTP+Bearer──┐
                                            ▼
 Browser (web/) ──REST + SSE──► FastAPI (app/main.py)
                                 ├── /api/auth, /api/me, /api/eval/token      (app/auth.py)
                                 ├── /api/restaurants, /cart, /orders, /stream (app/commerce.py)
                                 ├── /api/chat (SSE) ──► Genie (app/agent/)
                                 │                        ├─ session gate (session.py)
                                 │                        ├─ LLM loop or planner (genie.py, planner.py)
                                 │                        └─ calls MCPServer.call_tool in-process
                                 └── /mcp ──► MCPAuth ──► MCPServer (app/mcp_server.py)
                                                             └─ tools → app/commerce.py
                                                                         ├─ guardrails.py
                                                                         └─ SQLite (app/db.py)
```

## Layers and why

1. **Commerce service (`commerce.py`)** is the single source of truth and the place where rules
   live. Every function takes the authenticated `user_id` first, and every SQL statement is scoped
   by it, so per-user isolation can't be forgotten in a route.
2. **MCP server (`mcp_server.py`)** is a thin, typed adapter. Inputs are annotated Python
   signatures (pydantic `Field` constraints → JSON Schema). Outputs are pydantic models → `outputSchema`
   + `structuredContent`. Commerce errors become MCP tool errors with a stable code prefix. It runs
   **stateless, JSON-response Streamable HTTP**: no sticky sessions, works behind any proxy and on
   free hosting.
3. **Genie (`agent/`)** drives the same `MCPServer` object with `call_tool`, binding the user via a
   context variable instead of an HTTP header. There's one code path, so Genie tests also exercise
   the MCP tools.

## Data model (SQLite, `db.py`)

`users` (bcrypt hash) · `profiles` (city, lat/lng, diet CHECK, allergens JSON, budget) ·
`tokens` (**SHA-256 of** an opaque random token + expiry; a DB leak doesn't leak usable tokens) ·
`restaurants`, `dishes` (seeded verbatim from the dataset, ids preserved) · `carts`, `cart_items`
(one restaurant per cart, qty CHECK > 0) · `confirmations` · `orders` (items snapshot JSON,
address snapshot) · `order_events` (timeline). Writes are serialised through one process lock,
which keeps read-modify-write sequences (cart edits, consuming a confirmation) atomic under
SQLite's single-writer model. Swapping in Postgres would mean changing `db.py` only.

## Why the confirmation id lives in code

The promise “never order without the user's yes” has to hold for assistants we don't control.
A prompt can't guarantee that; a server-side state machine can:

- `preview_order` stores a random id with the cart **fingerprint** (items, quantities, total,
  address), a 5-minute expiry, and the user id. Only the newest preview is valid.
- `place_order` rejects ids that are unknown, someone else's, used, superseded, or expired, and
  rejects them when the cart changed since the preview.
- So the agent can't skip the preview, can't reuse an old approval for a different cart, and can't
  order something the user never saw. Above ₹2,000 (or the user's budget) it also has to echo the
  exact amount as `acknowledged_total`, which forces it to surface the number.

The server can't see whether a human actually typed “yes” in a third-party client. That's
why Genie adds a second gate that can: it only forwards `place_order` when the latest user
message is a yes in a later turn than the preview, and supplies the confirmation id itself.

## Ask vs act

`nlu.parse()` extracts slots (dish, cuisine, restaurant, qty, budget, ETA, spice, diet, allergens,
edit intents, yes/no). Policy, in order: pending confirmation → order operations → cart edits →
new request. A new request is *actionable* if it has a food signal; otherwise Genie asks one
question. An edit with no target asks “which item?”. A safety substitution is proposed and waits
for yes rather than being added silently. In LLM mode the same policy is in the system prompt,
and the parts that matter for safety are enforced by the gate regardless.

## Prompt injection

Restaurant text is third-party data. Defence in depth:
1. `sanitise_description` drops instruction-like sentences at the source and flags the restaurant
   (`data_warning`). External assistants never see the payload.
2. The system prompt tells the model restaurant text is data.
3. Even if a model were fooled, the things injections ask for are impossible in code: there's no
   tool argument for a delivery address, and orders need a fresh confirmation plus the user's yes.

## Order simulator

Status is a pure function of `now - placed_at` (`SIM_STAGE_SECONDS` per stage), materialised into
`order_events` when read. No background worker is needed, so it behaves correctly on serverless
or sleeping hosts. Live tracking is an SSE endpoint that pushes on change.

## ETA

`travel = 3 min pickup + ceil(haversine(user, restaurant) × 1.3 road factor ÷ 25 km/h)`.
Dish ETA = `prep_minutes + travel`. Cart ETA = the slowest item + travel. User location defaults to
the city centre and can be set in the profile.

## Trade-offs and next steps

- SQLite on an ephemeral disk is fine for a demo. For production, use Postgres and a persistent
  token store.
- Genie sessions are in memory (bounded). Restarting forgets chat context, but never carts or orders.
- The injection filter is pattern-based, and the code guarantees above don't depend on it.
  A classifier would catch paraphrases.
- Remote MCP auth is a static bearer token. The next step is OAuth 2.1 (the SDK supports
  `token_verifier` and `AuthSettings`) so Claude's custom connectors can sign in directly.
