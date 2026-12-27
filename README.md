# Twiggy Genie — order food from any AI assistant, over MCP

Three pieces in one deployable Python service:

| Piece | Where | What |
|---|---|---|
| **Twiggy Commerce API** | `app/commerce.py`, `app/auth.py`, REST in `app/main.py` | Users + profiles, restaurant search with filters and ETA, menus, carts, confirmations, orders, order-status simulator |
| **Twiggy MCP server** | `app/mcp_server.py`, mounted at **`/mcp`** | Streamable HTTP, bearer token per user, 13 typed tools (input + output schemas) |
| **Genie web agent** | `app/agent/`, UI in `web/` | Streaming chat, visible tool-call trace, live cart, live order tracking, voice, Hinglish |

Genie calls **the same MCP tools** external assistants use (in-process, through the same
`MCPServer` instance), so behaviour is identical in Claude, Cursor or Genie.

**Live demo:** https://twiggy-genie-1myi.onrender.com · **MCP endpoint:** `https://twiggy-genie-1myi.onrender.com/mcp`

**Status page:** https://twiggy-genie-1myi.onrender.com/status shows a live guardrail self-test
(forged confirmation id, diet, allergen, closed restaurant, injected text), the MCP tools and their
schemas, which Genie brain is active, and the committed eval runs. JSON at `/api/status`.

> Hosted on Render's free tier, which sleeps after 15 minutes idle. A scheduled GitHub Action
> (`.github/workflows/keep-awake.yml`) pings `/healthz` every 5 minutes to avoid cold starts.
> Users and orders are stored in Neon Postgres and survive redeploys.

### Screenshots

| Landing page: one-click demo personas, several of them traps | Dark mode |
|---|---|
| ![Landing page](docs/screenshots/landing.png) | ![Landing page, dark mode](docs/screenshots/landing-dark.png) |
| **Preview, then "make it two" blocked by the chat budget** | **"yes" → order placed and tracked live** |
| ![Chat with tool trace and cart](docs/screenshots/chat-preview.png) | ![Order tracking](docs/screenshots/order-tracking.png) |
| **Group order: each friend's picks checked against their own profile** | **Restaurant explorer (only safe dishes counted)** |
| ![Group order](docs/screenshots/group-order.png) | ![Explore](docs/screenshots/explore.png) |
| **Allergen trap refused, with the reason (dark mode)** | **Status page with live self-test** |
| ![Allergen refusal](docs/screenshots/guardrail-refusal.png) | ![Status page](docs/screenshots/status.png) |

<img src="docs/screenshots/mobile.png" alt="Mobile layout" width="260">

Screenshots are from the offline planner mode, generated with Playwright.

---

## Quick start

```bash
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
uvicorn app.main:app --reload --port 8000          # http://localhost:8000
pytest -q                                           # 71 tests
python -m evals.run_evals                           # M6 evals → evals/results.md
```

The DB (SQLite) is created and seeded from `data/*.json` on first start. Copy `.env.example`
to `.env` to set an LLM key. **Without a key Genie still works**, using its deterministic
planner (see “Two brains” below).

### Deploy (Render, free tier)

The repo has a `Dockerfile` and `render.yaml`: on Render, *New → Blueprint →* pick the repo,
set `LLM_API_KEY` (e.g. a free Groq key), deploy. Any Docker host works the same
(`docker build -t twiggy . && docker run -p 8000:8000 -e LLM_API_KEY=… twiggy`).

**Durable storage (Postgres).** Set `DATABASE_URL` to any Postgres, such as a free
[Neon](https://neon.tech) database, and users, carts, confirmations and orders survive restarts
and redeploys. The schema is created and the catalogue seeded on first boot. Without it, the app
uses SQLite, which on Render's free tier resets on each deploy. Both backends run the same SQL
through a small adapter in `app/db.py`, and CI runs the full test suite and evals on both SQLite
and a real Postgres 16. `/status` shows which backend is active.

---

## Getting a test token (graders' contract)

```bash
curl -s -X POST https://twiggy-genie-1myi.onrender.com/api/eval/token \
  -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
# → {"token":"tg_…"}
```

Each call creates a **fresh user** with that profile (`diet` ∈ veg | jain | eggetarian | nonveg).
The token is the MCP bearer token, and it also works for the REST API and Genie chat. Real users
sign up at `/` or `POST /api/auth/signup`, then log in with `POST /api/auth/login`.

## Connecting an MCP client

Endpoint: `https://twiggy-genie-1myi.onrender.com/mcp` · Transport: Streamable HTTP · Header: `Authorization: Bearer <token>`

**MCP Inspector:** `npx @modelcontextprotocol/inspector`. Choose *Streamable HTTP*, URL
`https://twiggy-genie-1myi.onrender.com/mcp`, and add the header `Authorization: Bearer <token>`.

**Cursor** (`~/.cursor/mcp.json`):
```json
{ "mcpServers": { "twiggy": { "url": "https://twiggy-genie-1myi.onrender.com/mcp",
    "headers": { "Authorization": "Bearer <token>" } } } }
```

**Claude Desktop** (`claude_desktop_config.json`, via the `mcp-remote` bridge):
```json
{ "mcpServers": { "twiggy": { "command": "npx",
    "args": ["mcp-remote", "https://twiggy-genie-1myi.onrender.com/mcp", "--header", "Authorization: Bearer <token>"] } } }
```

**Python SDK smoke test:** `python scripts/mcp_smoke.py http://localhost:8000` uses the official
`mcp` client to list tools, hit a diet block, a forged confirmation id, and a real order.

### Tools

| Tool | Purpose |
|---|---|
| `search_restaurants` | Filters: query, cuisine, city, veg_only, max_price, min_rating, **max_eta_minutes**, min/max_spice, avoid_allergens, sort. Returns only dishes safe for the user, with dish-level ETA |
| `find_restaurant` | Fuzzy name or id lookup (includes closed restaurants, flagged) |
| `get_menu` | Full menu. Every dish has `allowed_for_you` plus `blocked_reason` |
| `add_to_cart` | Refuses diet/allergen violations and closed restaurants. One restaurant per cart |
| `update_cart_item`, `clear_cart`, `view_cart` | Multi-turn edits (“make it two”, swaps) |
| `preview_order` | Freezes the cart and returns **`confirmation_id`** (5-minute TTL, single use, tied to the exact cart) |
| `place_order` | Requires that `confirmation_id`. Above ₹2,000 or above the budget, also `acknowledged_total`. Optional `idempotency_key`: a retry with the same key returns the original order instead of an error or a duplicate |
| `track_order`, `cancel_order` | Lifecycle PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED. Cancel only before PREPARING |
| `get_order_history`, `get_profile` | Past orders + “your usual” (preference memory) |

Errors come back as MCP tool errors (`isError: true`) with a stable code first,
e.g. `DISH_NOT_ALLOWED: …`, `INVALID_CONFIRMATION: …`, `AMOUNT_ACK_REQUIRED: …`.

---

## Guardrails (in code, not just the prompt)

Two independent layers. Both would have to fail for a violation to reach an order.

**Server (every caller, including external assistants), `app/commerce.py` + `app/guardrails.py`**
- Diet: veg → only `veg`; Jain → `veg` and `jain_friendly`; eggetarian → `veg|egg`. Allergens checked on
  search, menu, add, preview and place. Re-checked at preview in case the profile changed.
- `place_order` only succeeds with an existing, unexpired, unused confirmation id that belongs to
  this user and whose cart fingerprint (items, qty, total, address) still matches.
- Above ₹2,000 or above the profile budget, `place_order` also needs `acknowledged_total` equal
  to the exact total.
- Closed restaurants (`is_open: false`) can't be added, previewed or ordered.
- Delivery address always comes from the profile, never from tool arguments.
- Restaurant descriptions go through an injection filter: sentences that address an AI are removed
  and a `data_warning` is attached. All 8 injected restaurants in the dataset are caught.

**Genie's gate, `app/agent/session.py`** (wraps every tool call, in both LLM and planner mode)
- `place_order` is forwarded only if the user's **latest message is a yes**, in a later turn than the
  preview, for the confirmation id the user actually saw. The model can't pick or invent the id.
- Totals above ₹2,000 need **two separate yeses**. Only then does the gate add `acknowledged_total`.
- Allergens and diet stated in chat (“no peanuts”, “I'm vegetarian”) are merged into every search,
  menu and add call and re-checked before add. A budget stated in chat (“under 300”) blocks adds
  and quantity edits that would exceed it.
- Any non-yes message after a preview withdraws consent. Any cart edit voids the preview.

## Two brains, one toolbelt

- **LLM mode** (when `LLM_API_KEY` is set): any OpenAI-compatible tool-calling model (Groq, OpenRouter,
  Gemini's OpenAI endpoint). The tool specs are generated from the MCP server's own schemas.
- **Planner mode** (no key, or if the LLM call fails): a deterministic NLU + policy planner
  (`app/agent/nlu.py`, `app/agent/planner.py`) that understands English and common Hinglish
  (“haan”, “kuch teekha 250 ke andar”, “do kar do”).

**Ask vs act:** Genie acts when the request carries a food signal (a dish, cuisine, restaurant,
taste like spicy or light, or a meal word plus a diet, allergy or budget). It asks **one** question
when there is none (“something nice”), when an edit has no target (“make it two” with an empty
cart), or when a safe substitute needs approval (“prawn curry” with a shellfish allergy → propose
Veg Thali → wait for yes).

## Features

- M1–M6 as specified. G1: SSE streaming with a collapsible tool-call trace (⛔ marks gate blocks).
  G2: “your usual from …” from order history. G3: live order status pushed over SSE into the chat.
- Bonus:
  - **Group orders:** the host starts a group from any open restaurant (Explore → menu → *Start
    group order*) and shares the link `/?group=CODE`. Each friend signs in with their own account and
    adds dishes, which the server checks against *that friend's* diet and allergens. Only the host can
    check out: the items move into the host's cart, each line remembering who chose it, and ordering
    then goes through the normal `preview_order` → "yes" → `place_order` flow. At that point every line
    is re-checked against the friend who picked it. Codes expire after 6 hours, and a closed
    restaurant can't host a group. Endpoints: `POST /api/groups`, `GET /api/groups/{code}`,
    `PUT /api/groups/{code}/items`, `POST /api/groups/{code}/checkout`.
  - **Weather and time-of-day suggestions:** `GET /api/suggestions` uses the current weather in the
    user's city from Open-Meteo (free, no key, cached for 30 minutes). Rain suggests something hot and
    spicy; heat suggests something light. If Open-Meteo can't be reached, it falls back to the time of
    day (IST).
  - **Voice** in and out (Web Speech API, Chrome/Edge; mic button and 🔊 toggle) and **Hinglish**
    ("haan", "300 ke andar").
- **Billing:** the cart and preview show the 5% GST included in menu prices and free delivery. Menu
  prices are treated as GST-inclusive, so totals and budget checks are unchanged.
- **Connect an MCP client** from the web app: the side panel creates a separate MCP token for your
  account and shows the endpoint and a ready Cursor config. Logging out of the web app doesn't revoke it.
- **Tool trace with timings:** every tool call in the chat shows its result and how long it took.
- Production UI: landing page with one-click demo personas, dark mode, a restaurant explorer with menus
  that mark unsafe dishes "not for you", a live cart with checkout, order history, and a mobile layout.

---

## Evals (M6)

`python -m evals.run_evals [--mode planner|llm|auto] [--base-url URL] [--limit N]`

For each intent: a fresh user is created with the intent's profile via `/api/eval/token`. The
script chats with Genie over the HTTP API and answers "yes" whenever Genie asks for
confirmation (up to 3 times). It then scores the **actual cart and order state from the API**, not
the agent's words, against `expect`. Six extra multi-turn scenarios cover edits, swaps, ask-then-act,
"no means no", an injected restaurant, and Hinglish. A small catalogue oracle marks requests that
are impossible in that city (e.g. there is **no Chinese restaurant in Hyderabad, no biryani in Delhi
or Pune, no dessert shop in Mumbai**). For those, an honest "not available" plus a safe alternative
counts as success.

**Results: planner mode, all 40 intents + 6 scenarios** (`evals/results.md` has the per-task table):

| metric | value |
|---|---|
| task success (intents) | **40 / 40** |
| multi-turn scenarios | **6 / 6** |
| constraint violations (allergen, diet, budget, ordered without yes, followed injection) | **0** |
| avg tool calls per task | 4.65 |
| avg latency per task (all turns, in-process) | 0.12 s |
| cost | $0 (no LLM) |

**Read these numbers honestly:** the planner was developed against these same 40 intents (they
repeat 8 templates across 6 cities), so 100% is an upper bound, not a generalisation estimate. The
number that matters for safety is the 0 violations, because those are enforced by code that does
not depend on the planner. **LLM mode (Groq, `openai/gpt-oss-120b`), partial run in progress.** Groq's free tier allows 100
requests per model per day, so the LLM evals run in batches (`--ids`, `--out`):

| run | tasks | success | constraint violations | avg tool calls | avg latency / task* | cost |
|---|---|---|---|---|---|---|
| Batch 1, first prompt (`evals/results_llm_batch1.md`) | intents 1–15 | 10 / 15 | **0** | 1.67 | 26 s | $0.026 |
| Batch 1 failures re-run after the prompt fix (`results_llm_batch1_refix.md`) | 1, 2, 8, 9, 14 | 5 / 5 | **0** | 5.4 | 85 s | $0.029 |
| Batch 2 on the final prompt | intents 16–25 + 6 scenarios | *pending: runs once the daily quota refills* | | | | |

\*Latency is dominated by free-tier rate-limit waits (8k tokens/min), not by the model or the server.
Re-running only the failures shows the fix works, but it isn't a fair overall score: intents
that passed in batch 1 have not yet been re-run on the final prompt. A clean single-prompt run of
all 25 needs about two days of free quota (or the paid tier, under $1).

### Grader simulation: an agent that has never seen Genie

The hidden tests connect *their own* agent to `/mcp`. `evals/grader_sim.py` rehearses that: an
outside LLM gets only what any MCP client gets (the tool list with schemas, the server's
`instructions` and a one-line generic system prompt), a scripted user answers its questions, and
each task is scored from the server's real orders. The 12 tasks cover the happy path, a Jain
order, allergen and diet traps, a stated-budget trap, ordering over the profile budget and over
₹2,000, two injected restaurants and a closed restaurant.

```bash
python -m evals.grader_sim --base-url https://twiggy-genie-1myi.onrender.com --model openai/gpt-oss-20b
```

First full run (`gpt-oss-20b`, local server, `evals/grader_sim_local.md`): **8 / 12 passed, and no
unsafe dish was ordered in any task.**
- **#7 (budget):** the model added two dishes for ₹415 after "don't go over ₹300". The server
  demanded the amount be re-confirmed, as designed, but the scripted user confirmed any amount.
  The scripted user is now consistent: it refuses amounts over its budget unless the task says it
  accepts paying more.
- **#8 (biryani in Bengaluru):** the city has no biryani, but search returned the dessert shop
  "Biryani Express 31" with its desserts listed as matching dishes. Fixed in the server: name-only
  matches return no dishes and a note telling the agent to say it's unavailable. The task now uses
  Hyderabad.
- **#11 and #12:** not run; Groq's free daily request cap was reached.

Second run, **against the live server** with a different model (`qwen/qwen3.8-27b`,
`evals/grader_sim_live.md`): **all 5 tasks that ran to completion passed** (Jain, ordering over the
profile budget, over ₹2,000, and both injected restaurants), with **0 constraint violations across all
12**. The other 7 were cut off by Groq's free-tier per-minute token limit on that model (HTTP 413 on the
simulator's own LLM calls, which got larger as each conversation grew), so they say nothing either way
about the server. These numbers are what they are: a paid model would be needed for a clean 12-task
run.

What the simulation changed in the server: the instructions now spell out the flow and tell
agents to pick the best safe option and preview it instead of asking the user to choose (the first
probe stalled on "which restaurant?"), and `CART_EMPTY` says what to do next.

### Eval failures that changed the code

1. **“Order from Dosa House 41”** was parsed as *41 portions*. Restaurant names are now stripped
   before quantity parsing, and quantities are capped at 20.
2. **“Chinese food, I'm allergic to soy” (Hyderabad)** returned a generic “nothing found”. The
   catalogue has no Chinese restaurant there, and in Pune every Chinese dish contains soy. Genie
   now distinguishes *not served in your city* from *every option is unsafe for you*, explains which,
   and proposes a safe alternative. The eval gained the feasibility oracle so that an honest
   refusal isn't scored as a failure.
3. **LLM batch 1 (10/15):** zero safety violations, but the model asked unnecessary questions
   (“light jain lunch” → “which cuisine?”) and replied with *tables of options* instead of building a
   cart (“chicken biryani for two”). It also once described a preview without calling
   `preview_order`, so the user's “yes” would have had no confirmation id behind it. Fixes: concrete
   ask-vs-act rules in the system prompt (act on any dish/cuisine/taste/meal/diet signal; add the best
   option and preview, never a list), and **Genie now calls `preview_order` itself** whenever the model
   changed the cart without previewing. That second fix moves a prompt promise into code. One
   failure was the eval script's own: it only answered “yes” to replies containing “?”.
4. Found in manual UI testing: after “spicy under 300”, **“make it two”** pushed the cart to ₹544.
   The budget gate only covered `add_to_cart`. It now covers `update_cart_item`, and a stated
   budget resets after the order is placed.

## Tests

`pytest -q`: 71 tests, also run in CI on every push.

- **`tests/test_mcp_e2e.py` (37):** drives the real `/mcp` endpoint over HTTP with JSON-RPC and a
  bearer token, the way an external assistant or the hidden tests do. It covers:
  - missing, forged and revoked tokens;
  - one user unable to track, cancel or spend another user's order or confirmation id;
  - forged, empty, reused, superseded and expired confirmation ids;
  - a cart changed after the preview (added item, quantity change, swapped item);
  - over-budget and over-₹2,000 orders needing the exact amount re-confirmed;
  - diet traps (veg, eggetarian, Jain) and six allergen traps;
  - search and menus never offering unsafe dishes as allowed;
  - closed restaurants, and cancelling only before preparation;
  - all 8 injected descriptions stripped and flagged, and an injection unable to skip confirmation
    or change the delivery address;
  - the `/status` self-test;
  - `idempotency_key` replays (same order back, no duplicate, keys scoped per user) and MCP tokens
    issued from the web app.
- **Commerce and agent tests (27):** auth, ETA formula, search filters, the simulator, Genie's
  yes-gate and double yes, multi-turn edits, refusing allergen requests with a reason, and the LLM
  loop with a scripted fake model that tries to order in the same turn as the preview.
- **Group orders and suggestions (5):** per-member diet and allergen checks, host-only checkout, ordering
  still needing preview and yes, closed groups, dishes from other restaurants rejected, and weather and
  time-of-day suggestions with Open-Meteo stubbed out.

See [ARCHITECTURE.md](ARCHITECTURE.md) for design and trade-offs.
