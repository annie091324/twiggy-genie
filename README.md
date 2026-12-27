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

> Hosted on Render's free tier: after 15 minutes idle the service sleeps, and the first request
> takes about 30–60 s to wake it. Users and orders reset on redeploy; the catalogue is re-seeded.

---

## Quick start

```bash
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
uvicorn app.main:app --reload --port 8000          # http://localhost:8000
pytest -q                                           # 26 tests
python -m evals.run_evals                           # M6 evals → evals/results.md
```

The DB (SQLite) is created and seeded from `data/*.json` on first start. Copy `.env.example`
to `.env` to set an LLM key. **Without a key Genie still works**, using its deterministic
planner (see “Two brains” below).

### Deploy (Render, free tier)

The repo has a `Dockerfile` and `render.yaml`: on Render, *New → Blueprint →* pick the repo,
set `LLM_API_KEY` (e.g. a free Groq key), deploy. Any Docker host works the same
(`docker build -t twiggy . && docker run -p 8000:8000 -e LLM_API_KEY=… twiggy`). The free tier's
disk is ephemeral; the catalogue is re-seeded on boot. Users and orders reset on redeploy.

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
| `place_order` | Requires that `confirmation_id`. Above ₹2,000 or above the budget, also `acknowledged_total` |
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
- Bonus: **voice** in and out (Web Speech API, Chrome/Edge; mic button and 🔊 toggle), **Hinglish**,
  **time-of-day suggestions** (breakfast, lunch, snack and dinner chips).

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

`pytest -q`: 26 tests. They cover auth, per-user isolation (REST and MCP), ETA formula, search
filters, closed restaurants, diet and allergen blocks, forged/reused/expired/stale confirmation ids,
the ₹2,000 acknowledgement, the simulator and cancel rules, injection stripping, MCP schemas and
401s, Genie's yes-gate and double-yes, and the LLM loop with a scripted fake model that tries to
order in the same turn as the preview.

See [ARCHITECTURE.md](ARCHITECTURE.md) for design and trade-offs.
