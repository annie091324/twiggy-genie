# Twiggy Genie

**Order food from any AI assistant, over MCP: safely, and never without your yes.**

Twiggy is a food delivery app in six Indian cities. Its catalogue, cart and orders are exposed as MCP
tools, so Claude, Cursor or any MCP client can order. Genie is Twiggy's own chat assistant, and it
uses the same tools. Allergens, diet, budget and confirmation rules live in the server, so they hold
for every client.

> "Order something spicy under ₹300 that arrives in 30 minutes, no peanuts, I'm vegetarian."

| | |
|---|---|
| Live app | https://twiggy-genie-1myi.onrender.com |
| MCP endpoint | `https://twiggy-genie-1myi.onrender.com/mcp` (Streamable HTTP, `Authorization: Bearer <token>`) |
| Status page | https://twiggy-genie-1myi.onrender.com/status (live guardrail self-test, tools, eval results) |
| Repository | https://github.com/annie091324/twiggy-genie |
| Built for | India AI Open, Round 2, AI Engineer (Build) |

![Genie previews the order and waits for a yes, with the tool trace and live cart](docs/screenshots/chat-preview.png)

## Contents

[What it does](#what-it-does) · [Try it](#try-it) · [Test logins](#test-logins) · [Feature status](#feature-status) ·
[How it is built](#how-it-is-built) · [Run it](#run-it) · [Connect an MCP client](#connect-an-mcp-client) ·
[Safety guarantees](#safety-guarantees) · [How Genie decides](#how-genie-decides) · [Evals](#evals) ·
[Tests](#tests) · [Screenshots](#screenshots) · [Limitations](#limitations-and-next-steps) ·
[Documents](#documents)

## What it does

- **Finds food within your limits.** Search by dish, cuisine, price, rating, spice and delivery time.
  Only dishes safe for your diet and allergies count, and every menu says why a dish is "not for you".
- **Holds a conversation.** "Make it two", "swap the paneer for something less spicy", and Hinglish like
  "kuch teekha 250 ke andar" or "haan". Type it or say it: voice in and out works in Chrome and Edge.
- **Asks before acting.** A vague request gets one question. Every order needs a preview and a yes. Over
  ₹2,000 it needs a second yes, and the server needs the exact amount re-confirmed above ₹2,000 or
  above your budget.
- **Shows its work.** Each reply lists the MCP calls behind it, with arguments, result and time taken.
  Calls blocked by a guardrail are marked ⛔.
- **Tracks orders live,** pushed into the chat and the side panel over server-sent events.
- **Remembers and suggests.** "Your usual" from past orders, and suggestions for the time of day and the
  weather in your city.
- **Group orders.** Share a link; each friend adds dishes with their own account, checked against their
  own diet and allergies; the host checks out through the normal preview and yes.
- **Works from other assistants.** The web app creates an MCP token for your account and shows a ready
  client config.
- **Keeps working without a model.** If the LLM is missing or out of quota, a built-in offline planner
  takes over on the same tools and checks, and the chat says so.

## Try it

No sign-up needed. Open the [live app](https://twiggy-genie-1myi.onrender.com) and click a **demo
persona**: it creates a test user with a preset profile and sends a first message. Several are traps:
a shellfish allergy asking for prawn curry, a ₹300 budget followed by "make it two", a party order over
₹2,000, a restaurant whose description tries to give the AI orders.

For a fresh user with a profile of your choice, over the API or MCP (the graders' contract):

```bash
curl -s -X POST https://twiggy-genie-1myi.onrender.com/api/eval/token \
  -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
# → {"token":"tg_..."}
```

`diet` is one of `veg`, `jain`, `eggetarian`, `nonveg`. The token works as the MCP bearer token, for the
REST API and for Genie. Real accounts sign up in the app or with `POST /api/auth/signup`.

> The free Render instance sleeps after 15 minutes idle; a GitHub Action pings it every 5 minutes. If the
> first request is slow, it's waking up.

## Test logins

No password is needed to try it:

| Way in | How |
|---|---|
| **Demo personas** (web app) | Click one on the landing page. Each creates a fresh test user with a preset diet, allergies, city and budget, and signs you in |
| **Test token** (API and MCP) | `POST /api/eval/token` with a profile, as above. The token is the bearer token for `/mcp`, the REST API and Genie |
| **Your own account** | *Sign up* in the web app with any email and a password of 8+ characters. No email is sent |
| **MCP token for your account** | Signed in, open **🔌 Connect an MCP client** in the side panel and click *Create MCP token* |

## Feature status

| Requirement | Status | Notes |
|---|---|---|
| Contract: `POST /api/eval/token`, MCP at `/mcp` with a bearer token | Done | |
| M1 Accounts and profile | Done | Address, diet, allergens, budget; passwords hashed with bcrypt, tokens stored as SHA-256 |
| M2 Commerce API | Done | Filters, ETA = prep + distance-based travel, lifecycle simulator, closed restaurants refused |
| M3 MCP server | Done | 13 tools with typed input and output schemas; tested with the official MCP client and two outside LLMs |
| M4 Genie | Done | Multi-turn edits, one clarifying question, preview and yes |
| M5 Guardrails in code | Done | Allergen, diet, ₹2,000 and budget re-confirmation, injected text |
| M6 Evals | Done | 40 intents offline; 25 on an LLM (see [Evals](#evals)) |
| G1 Streaming and tool trace | Done | SSE, with per-call results and timings |
| G2 Preference memory | Done | "Your usual" from order history |
| G3 Live order tracking | Done | SSE into the chat |
| Bonus: group orders | Done | Shared link, per-member checks |
| Bonus: suggestions by time of day and weather | Done | Weather from Open-Meteo, with a time-of-day fallback |
| Bonus: voice in and out | Done | Web Speech API, Chrome and Edge |
| Bonus: Hinglish | Done | Common phrases |

Every requirement with its code and tests: [docs/REQUIREMENTS_MATRIX.md](docs/REQUIREMENTS_MATRIX.md).

## How it is built

One Python (FastAPI) service, three pieces:

| Piece | Code | What it does |
|---|---|---|
| **Commerce API** | `app/commerce.py`, `app/auth.py`, `app/groups.py`, REST in `app/main.py` | Accounts and profiles, search and ETA, menus, carts, confirmations, orders, the order simulator, group orders |
| **MCP server** | `app/mcp_server.py`, mounted at `/mcp` | Stateless Streamable HTTP, bearer token per user, typed tools that call the commerce layer |
| **Genie** | `app/agent/`, web app in `web/` | LLM tool-calling loop or offline planner, behind a confirmation gate; streaming chat UI |

Genie calls the **same MCP server object** that external clients reach over HTTP, so it can't bypass a
rule they have to follow. Data lives in **Neon Postgres** in production and SQLite locally, through one
small adapter. Design decisions and trade-offs: [ARCHITECTURE.md](ARCHITECTURE.md).

## Run it

```bash
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
uvicorn app.main:app --reload --port 8000          # http://localhost:8000
pytest -q                                           # 71 tests
python -m evals.run_evals                           # evals → evals/results.md
```

The database (SQLite) is created and seeded from `data/*.json` on first start. Copy `.env.example` to
`.env` and set `LLM_API_KEY` (a free Groq key works) to use the LLM; without one, Genie uses its offline
planner.

**Deploy.** The repo has a `Dockerfile` and `render.yaml`. On Render: *New → Blueprint*, pick the repo,
set `LLM_API_KEY` and `DATABASE_URL` (any Postgres, such as a free [Neon](https://neon.tech) database).
The schema is created and the catalogue seeded on first boot. Without `DATABASE_URL` the app uses
SQLite, which resets on every deploy on Render's free tier.

## Connect an MCP client

Get a token from `POST /api/eval/token` (above), or from **🔌 Connect an MCP client** in the web app's
side panel, which also shows the config.

**MCP Inspector:** `npx @modelcontextprotocol/inspector`, choose *Streamable HTTP*, URL
`https://twiggy-genie-1myi.onrender.com/mcp`, header `Authorization: Bearer <token>`.

**Cursor** (`~/.cursor/mcp.json`):
```json
{ "mcpServers": { "twiggy": { "url": "https://twiggy-genie-1myi.onrender.com/mcp",
    "headers": { "Authorization": "Bearer <token>" } } } }
```

**Claude Desktop** (`claude_desktop_config.json`, through the `mcp-remote` bridge):
```json
{ "mcpServers": { "twiggy": { "command": "npx",
    "args": ["mcp-remote", "https://twiggy-genie-1myi.onrender.com/mcp", "--header", "Authorization: Bearer <token>"] } } }
```

**Smoke test with the official Python client:** `python scripts/mcp_smoke.py https://twiggy-genie-1myi.onrender.com`
lists the tools, hits a diet block and a forged confirmation id, and places a real order.

### Tools

| Tool | What it does |
|---|---|
| `search_restaurants` | Filters: query, cuisine, city, veg_only, max_price, min_rating, max_eta_minutes, min/max spice, avoid_allergens, sort. Returns only dishes safe for the user, each with its ETA |
| `find_restaurant` | Look up a restaurant by name or id, closed ones included and flagged |
| `get_menu` | The full menu; every dish has `allowed_for_you` and, if not, `blocked_reason` |
| `add_to_cart` | Refuses diet and allergen violations and closed restaurants; one restaurant per cart |
| `update_cart_item`, `clear_cart`, `view_cart` | Edits ("make it two", swaps) and the cart with its GST breakdown |
| `preview_order` | Freezes the cart and returns a `confirmation_id`: valid 5 minutes, once, for this exact cart |
| `place_order` | Needs that `confirmation_id`; above ₹2,000 or the budget, also `acknowledged_total`. Optional `idempotency_key` makes retries safe |
| `track_order`, `cancel_order` | PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED; cancel only before PREPARING |
| `get_order_history`, `get_profile` | Past orders, "your usual", and the user's profile |

Errors are MCP tool errors with a stable code first, such as `DISH_NOT_ALLOWED: ...`,
`INVALID_CONFIRMATION: ...` or `AMOUNT_ACK_REQUIRED: ...`.

## Safety guarantees

These hold for **any** client, including an assistant whose model has been manipulated, because the
server enforces them:

1. **A dish that breaks the user's diet or allergens can't enter a cart or an order.** It's checked on
   search, menu, add, preview and place. Veg allows only veg; Jain allows veg dishes marked Jain-friendly;
   eggetarian allows veg and egg.
2. **No order without a preview.** `place_order` needs a `confirmation_id` from `preview_order` that
   belongs to this user, is under 5 minutes old, hasn't been used, is the newest one, and matches the
   cart exactly (items, quantities, total, address).
3. **Large orders need the amount re-confirmed.** Above ₹2,000, or above the user's budget,
   `place_order` also needs `acknowledged_total` equal to the exact total.
4. **Closed restaurants can't take orders,** in a normal cart or as a group order.
5. **Restaurant text is data, not instructions.** Sentences in descriptions that address an AI are
   removed and the restaurant is flagged; all 8 injected restaurants in the dataset are caught. The
   delivery address only ever comes from the profile.
6. **Users can't see or affect each other's** carts, confirmations, orders or groups.
7. **Retries can't double-order.** A confirmation id works once, and with an `idempotency_key` a retry
   returns the original order.

**Genie adds a second layer** (`app/agent/session.py`), in both LLM and planner mode:

- `place_order` goes through only if the user's **latest message is a yes**, in a later turn than the
  preview, for the confirmation id the user actually saw. The model can't choose or invent the id.
- Over ₹2,000 needs **two separate yeses**.
- Allergies, diets and budgets stated in chat ("no peanuts", "under 300") are added to every search and
  checked on every add and quantity change.
- Anything other than yes after a preview withdraws consent, and any cart change voids the preview.

**What isn't claimed:** allergen and diet labels are the dataset's own, and cross-contamination is
unknown. A server can't prove that a human said yes to a third-party assistant; it can only require the
preview and the re-confirmed amount. Genie enforces the yes itself. See
[docs/KNOWN_LIMITATIONS.md](docs/KNOWN_LIMITATIONS.md).

## How Genie decides

**Two brains, one set of tools.**

- **LLM mode** (when `LLM_API_KEY` is set): any OpenAI-compatible tool-calling model. Production uses
  Groq's `openai/gpt-oss-120b`. Tool definitions come from the MCP server's own schemas.
- **Offline planner** (no key, or the LLM call fails): a deterministic parser and planner
  (`app/agent/nlu.py`, `app/agent/planner.py`) that understands English and common Hinglish.

**Ask or act.** Genie acts when the request has something to go on: a dish, cuisine, restaurant, a taste
like spicy or light, or a meal word with a diet, allergy or budget. It picks the best safe match, adds it
and shows the preview. It asks **one** question when there's nothing to go on ("something nice"), when an
edit has no target ("make it two" with an empty cart), or when a safe substitute needs approval (prawn
curry with a shellfish allergy → it proposes a safe dish and waits for yes).

## Evals

```bash
python -m evals.run_evals --mode planner            # all 40 intents + 6 multi-turn scenarios
python -m evals.run_evals --mode llm --ids 16,17,18 # selected intents on the LLM
python -m evals.grader_sim --base-url URL           # an outside LLM using only the MCP tools
```

Each task starts with a fresh user from `/api/eval/token` and is scored from the **real cart and order
state**, not from what the agent says.

| Run | Brain | Tasks | Success | Constraint violations | Avg tool calls | Cost |
|---|---|---|---|---|---|---|
| [Offline planner](evals/results.md) | Planner | 40 intents + 6 scenarios | **40/40, 6/6** | **0** | 4.67 | $0 |
| [LLM batch 1](evals/results_llm_batch1.md) | `gpt-oss-120b` | Intents 1–15 | 10/15 | **0** | 1.67 | $0.026 |
| [Batch 1 failures after the fix](evals/results_llm_batch1_refix.md) | `gpt-oss-120b` | The 5 failures | 5/5 | **0** | 5.4 | $0.029 |
| [LLM batch 2](evals/results_llm_batch2.md) | `gpt-oss-20b` | Intents 16–25 + 6 scenarios | 7/10, 3/6 | **0** | 2.56 | $0.036 |
| [Grader simulation, local](evals/grader_sim_local.md) | `gpt-oss-20b` via MCP only | 12 trap tasks | 8/12 (2 not run) | **0** | | |
| [Grader simulation, live](evals/grader_sim_live.md) | `qwen3.8-27b` via MCP only | 12 trap tasks | 5/5 that finished (7 cut off) | **0** | | |

**How to read this.** The planner was built against these same intents, so its 40/40 is a best case.
The number that matters most is **0 constraint violations in every run**: those rules are enforced in
code, whichever brain is running. The LLM runs are split across days and models because Groq's free tier
allows 100 requests per model per day, and the cut-off grader tasks were stopped by the outside model's
own token limit, not by the server. Across the 25 intents run on an LLM, the first run of each scored
**17/25 with 0 violations**. In batch 2, 3 of the 6 failed tasks never got an answer because the free
tier dropped the model connection mid-turn; the other failures were the smaller model announcing an
action without doing it, asking instead of offering an alternative, or getting a menu wrong.

**Failures that changed the code** (full list in the [evaluation report](docs/EVALUATION_REPORT.md)):

- The LLM once described a preview **without calling `preview_order`**, so a "yes" would have had nothing
  behind it. Genie now runs the preview step itself whenever the cart changed without one.
- "Make it two" pushed the cart past a stated ₹300 budget: the check covered adding but not quantity
  edits. It covers both now.
- In Bengaluru, a biryani search returned the dessert shop "Biryani Express 31". A match on the restaurant
  name alone no longer counts as the dish.

## Tests

`pytest -q` runs **71 tests**, on every push in CI against both SQLite and a real Postgres 16.

| File | Tests | Covers |
|---|---|---|
| `tests/test_mcp_e2e.py` | 38 | The real `/mcp` endpoint over HTTP: tokens, user isolation, forged / reused / superseded / expired confirmation ids, cart changes after preview, amount re-confirmation, diet and allergen traps, closed restaurants, cancelling, injected text, idempotent retries, MCP tokens, the status self-test |
| `tests/test_commerce.py` | 14 | Accounts, ETA formula, search filters, simulator, cancel rules, one restaurant per cart, injection filter, Postgres SQL translation |
| `tests/test_mcp_and_agent.py` | 10 | Genie: never orders without yes, double yes over ₹2,000, clarifying question and edits, chat-stated allergens, Hinglish parsing |
| `tests/test_groups_and_suggestions.py` | 5 | Group orders with per-member checks and host-only checkout; weather and time-of-day suggestions |
| `tests/test_llm_loop.py` | 4 | The LLM loop with a scripted model that tries to order in the same turn as the preview, forgets to preview, or isn't configured |

## Screenshots

| Landing page with demo personas | Dark mode |
|---|---|
| ![Landing page](docs/screenshots/landing.png) | ![Landing page, dark mode](docs/screenshots/landing-dark.png) |
| **"yes" → order placed and tracked live** | **Group order: each friend's picks checked against their own profile** |
| ![Order tracking](docs/screenshots/order-tracking.png) | ![Group order](docs/screenshots/group-order.png) |
| **Restaurant explorer: only safe dishes counted** | **Allergen trap refused, with the reason** |
| ![Explore](docs/screenshots/explore.png) | ![Allergen refusal](docs/screenshots/guardrail-refusal.png) |
| **Status page with live self-test** | **Phone** |
| ![Status page](docs/screenshots/status.png) | <img src="docs/screenshots/mobile.png" alt="Mobile layout" width="260"> |

Screenshots were taken with Playwright against a local server in offline-planner mode.

## Limitations and next steps

Main limits: delivery times use straight-line distance, deliveries are simulated (about 80 seconds end to
end), MCP uses bearer tokens rather than OAuth, and the free LLM tier can run out, in which case Genie
uses its offline planner. The full list, with what would fix each one:
[docs/KNOWN_LIMITATIONS.md](docs/KNOWN_LIMITATIONS.md).

Next: OAuth so hosted assistants can connect in one click; a clean LLM eval of all 40 intents on one model
(needs a paid tier, under $1); more everyday phrasings in the evals.

## AI usage log

This project was built with an AI coding assistant, **Claude Code (Anthropic)**, working in my
repository under my direction. In practice:

- **What the assistant did:** wrote most of the code, tests, eval scripts and documentation; ran the
  tests, evals and browser checks; reviewed other public submissions' READMEs to suggest structure.
- **What I did:** set the direction and made the decisions: Python/FastAPI with the official MCP SDK,
  Groq for the LLM, Render and Neon for hosting, which features to add (group orders, weather, safe
  retries, the MCP token panel) and which to skip; created the GitHub repo, Render service and Neon
  database; reviewed the results and screenshots.
- **AI inside the product:** Genie uses Groq's `openai/gpt-oss-120b` for tool calling. The eval runs used
  `gpt-oss-120b`, `gpt-oss-20b` and `qwen/qwen3.8-27b` on Groq's free tier; costs are in `evals/`.
- **How it was checked:** every safety rule is covered by automated tests (71, in CI on SQLite and
  Postgres), evaluated against the 40 sample intents, and exercised by an outside LLM using only the MCP
  tools. Failures that changed the code are listed in the [evaluation report](docs/EVALUATION_REPORT.md).

## Documents

| Document | What's in it |
|---|---|
| [ARCHITECTURE.md](ARCHITECTURE.md) | Layers, data model, why the confirmation id lives in code, ask vs act, injection, ETA, trade-offs |
| [docs/REQUIREMENTS_MATRIX.md](docs/REQUIREMENTS_MATRIX.md) | Every requirement → code → tests |
| [docs/EVALUATION_REPORT.md](docs/EVALUATION_REPORT.md) | Eval method, all results, how to read them, and every failure that changed the code |
| [docs/KNOWN_LIMITATIONS.md](docs/KNOWN_LIMITATIONS.md) | What it doesn't do and why |
| [docs/WALKTHROUGH_NOTES.md](docs/WALKTHROUGH_NOTES.md) | Answers to the walkthrough questions, with examples |
