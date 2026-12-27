# Architecture

How Twiggy Genie is put together and why. For what it does and how to run it, see the
[README](README.md); for every requirement mapped to code and tests, see
[docs/REQUIREMENTS_MATRIX.md](docs/REQUIREMENTS_MATRIX.md).

## Contents

[Layers](#layers-and-why) · [Data model](#data-model-dbpy-postgres-in-production-sqlite-locally) ·
[Group orders](#group-orders) · [Confirmation id](#why-the-confirmation-id-lives-in-code) ·
[Ask vs act](#ask-vs-act) · [Prompt injection](#prompt-injection) · [Order simulator](#order-simulator) ·
[ETA](#eta) · [Observability](#observability-and-outside-agent-testing) ·
[Trade-offs](#trade-offs-and-next-steps)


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
                                                                         └─ Postgres (Neon) or SQLite (app/db.py)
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

## Data model (`db.py`: Postgres in production, SQLite locally)

`users` (bcrypt hash) · `profiles` (city, lat/lng, diet CHECK, allergens JSON, budget) ·
`tokens` (**SHA-256 of** an opaque random token + expiry; a DB leak doesn't leak usable tokens) ·
`restaurants`, `dishes` (seeded verbatim from the dataset, ids preserved) · `carts`, `cart_items`
(one restaurant per cart, qty CHECK > 0; `for_users` records which group members chose a line) ·
`group_orders`, `group_items` (per-member picks for a shared group order) · `confirmations` · `orders` (items snapshot JSON,
address snapshot) · `order_events` (timeline). Writes are serialised through one process lock,
which keeps read-modify-write sequences (cart edits, consuming a confirmation) atomic under
both backends. Production runs on **Neon Postgres** (`DATABASE_URL`), so users and orders survive
redeploys; without it the app uses SQLite. The SQL is written once: a small adapter in `db.py`
translates placeholders, `INSERT OR IGNORE` and literal `%`, stores timestamps as double
precision, and disables server-side prepared statements so it works behind Neon's pooler. CI runs
the whole test suite and the evals on both SQLite and a real Postgres 16.

## Group orders

A group is one restaurant plus a share code. Each member adds dishes with their own token, and
`groups.set_item` checks every pick against **that member's** profile, not the host's. Only the
host can check out. Checkout copies the picks into the host's cart, and each `cart_items.for_users`
records who chose that line. From there, nothing new is trusted: ordering is the usual
`preview_order` → "yes" → `place_order`. The cart summary re-checks every group line against the
diet and allergens of the members who chose it, so a friend's change of profile after adding a dish
is still caught before the order goes out. Group operations reuse the same transaction helper,
which supports nesting, so a checkout is all or nothing.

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

## Observability and outside-agent testing

- `/status` (JSON at `/api/status`) runs a cached live self-test of the guardrails against the
  production database: a forged confirmation id, a diet trap, an allergen trap, a closed
  restaurant, and all 8 injected descriptions. It also shows the database backend, the MCP tools
  with output schemas, which Genie brain is active with its last LLM success or error, and the
  committed eval runs.
- `evals/grader_sim.py` connects an outside LLM to `/mcp` with only the tool list and server
  instructions, as the hidden tests do, and scores tasks from the server's real orders. It found
  two issues the in-house evals missed (agents stalling on "which restaurant?", and name-only
  search matches), both fixed in the server.

## Trade-offs and next steps

- One process holds one Postgres connection under a lock. That is right for a single small
  instance; scaling out would mean a connection pool and row-level locking (`SELECT … FOR UPDATE`)
  for consuming confirmations.
- Genie sessions are in memory (bounded). Restarting forgets chat context, but never carts or orders.
- The injection filter is pattern-based, and the code guarantees above don't depend on it.
  A classifier would catch paraphrases.
- Remote MCP auth is a static bearer token. The next step is OAuth 2.1 (the SDK supports
  `token_verifier` and `AuthSettings`) so Claude's custom connectors can sign in directly.

Known limitations, with what would fix each: [docs/KNOWN_LIMITATIONS.md](docs/KNOWN_LIMITATIONS.md).
