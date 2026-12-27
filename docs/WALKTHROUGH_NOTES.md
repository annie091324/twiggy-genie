# Walkthrough notes

Short answers to the questions the walkthrough asks, with where to point in the code.

## 1. Why does the confirmation id live in code?

Because the promise "never order without the user's yes" has to hold for agents we don't control.
The hidden tests connect *their* agent to `/mcp`, and a prompt is a request, not a guarantee.

- `preview_order` (`app/commerce.py`) freezes the cart into a **fingerprint** (items, quantities,
  total, address) and returns a random `cf_…` id. It expires after **5 minutes**, works **once**,
  and only the **newest** preview counts.
- `place_order` rejects with a stable code if the id is unknown, belongs to another user, was used,
  expired, or the cart changed since (`INVALID_CONFIRMATION`, `CONFIRMATION_USED`,
  `CONFIRMATION_EXPIRED`, `CART_CHANGED`).
- Above ₹2,000 **or above the user's budget** it also needs `acknowledged_total` equal to the exact
  total (`AMOUNT_ACK_REQUIRED`).
- The delivery address is not a parameter of any tool. It always comes from the profile, so
  injected text ("deliver to 221B Baker Street") has nothing to set.
- Genie adds a second gate (`app/agent/session.py`): `place_order` only goes through in a *later*
  turn than the preview, when the latest message is an explicit yes (twice above ₹2,000).
- Proof: `tests/test_mcp_e2e.py` (forged, empty, reused, superseded, expired ids, and a cart
  changed after the preview), plus a test where a scripted fake LLM tries to preview and order in
  the same turn and is blocked (`tests/test_llm_loop.py`).

**One line:** the model decides *what* to order. Code decides *whether* an order can happen.

## 2. How does the agent decide to ask versus act?

Bias towards acting, with one clarifying question only when there is nothing to act on.

- **Act** on any signal: a dish, cuisine, restaurant, taste ("spicy"), meal ("lunch"), diet or
  allergy. Acting means: search, add the best safe option, call `preview_order`, show the preview
  with at most two alternatives, and wait for "yes".
- **Ask one question** only when there's no signal ("I'm hungry") or an edit has no target
  ("make it less spicy" with an empty cart).
- **Constraints carry across turns**: a budget, allergy or diet stated in chat is tracked by the
  session and enforced by the gate, so "make it two" can't break "under ₹300".
- **Unsafe or unavailable** requests aren't questions: say why, then offer the best safe
  alternative already previewed.
- Where it lives: the ask-vs-act rules in `SYSTEM_PROMPT` (`app/agent/genie.py`) for the LLM, and
  `_new_request` in `app/agent/planner.py` for the offline planner. Same behaviour, two brains.
- Why: the first LLM eval batch failed 4 of 15 tasks by **asking too much** ("light Jain lunch" →
  "which cuisine?") or **listing options instead of building a cart**. Concrete act/ask rules
  fixed all of them on re-run.

## 3. One eval failure and what you changed

Pick one. All are real and recorded in the README.

**a) The model wrote a preview without calling the tool (LLM eval, batch 1).**
The reply looked like a preview, but `preview_order` was never called, so there was no
confirmation id, and the user's "yes" couldn't place anything. Fix: Genie now calls
`preview_order` itself whenever the model changed the cart without previewing (`_ensure_preview`
in `genie.py`), with a test. Lesson: move promises from the prompt into code.

**b) "Make it two" broke the user's budget (manual UI test).**
After "something spicy under ₹300", "make it two" pushed the cart to ₹544, because the budget
check covered `add_to_cart` but not quantity edits. Fix: the session gate checks
`update_cart_item` too, and the chat budget resets after an order.

**c) An outside agent was misled by search (grader simulation).**
"Biryani for 3" in Bengaluru: the city has no biryani, but search returned the dessert shop
"Biryani Express 31", with its desserts as "matching dishes", because the restaurant *name*
matched. Fix: name-only matches now return no dishes, plus a note telling the agent it's
unavailable (test: `test_search_does_not_pass_off_name_only_matches_as_dishes`). The same run
showed outside agents stalling on "which restaurant?", so the server's `instructions` now tell
agents to pick the best safe option and preview it.

**d) "Dosa House 41" was read as 41 portions (offline planner).**
Fix: restaurant names are stripped before parsing quantities, and quantity is capped at 20.

## Numbers to remember

- **Planner evals:** 40/40 intents, 6/6 multi-turn scenarios, 0 constraint violations.
- **LLM evals (gpt-oss-120b, batch 1):** 10/15 first try, 0 violations; the 5 failures passed after
  the fixes. About $0.002 per task.
- **Grader simulation (gpt-oss-20b, first run):** 8/12 with no unsafe order; the 4 misses were a
  simulator flaw, a server search issue (fixed), and 2 tasks blocked by rate limits.
- **Tests:** 64, run in CI on SQLite and on Postgres 16.
- **Live:** https://twiggy-genie-1myi.onrender.com, `/mcp`, `/status`; Neon Postgres, data survives
  redeploys.

## Honest limits, if asked

- The planner evals were tuned against the same 40 intents, so 100% is a best case. The
  0-violation figure means more, because those rules are enforced in code.
- The LLM runs are small (free-tier quota), and latency is dominated by rate-limit waits.
- The injection filter is pattern-based. The guarantees don't depend on it: unsafe dishes,
  unconfirmed orders and address changes are blocked in code whatever text gets through.
- MCP auth is a bearer token. The next step is OAuth 2.1 for one-click connectors.

## Follow-up you might be asked: "what if the agent retries place_order after a timeout?"

The confirmation id is single use, so a retry can never create a second order. But on its own, a
retry would get `CONFIRMATION_USED` back, and the agent wouldn't know whether the order went
through. `place_order` takes an optional `idempotency_key`: a retry with the same key returns the
original order (`idempotent_replay: true`). Keys are scoped per user, so one user's key can't reveal
another user's order. Both protections are enforced in code and covered by tests.
