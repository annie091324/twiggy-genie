# Requirements matrix

Every requirement in the brief, where it is implemented, and what proves it. Test names are in
`tests/`; eval results are in `evals/`.

## Required contract

| Requirement | Code | Proof |
|---|---|---|
| `POST /api/eval/token` creates a fresh user from a profile and returns `{"token": ...}` usable as the MCP bearer token | `app/main.py` (`eval_token`), `app/auth.py` | Used by every eval and grader-simulation task; `test_mcp_full_flow_and_confirmation` |
| MCP endpoint at `/mcp`, Streamable HTTP, bearer token per user | `app/mcp_server.py` (`build_http_app`, `_user`), `app/main.py` (`MCPAuth`: 401 before the MCP layer) | `test_mcp_rejects_missing_token`, `test_no_token_wrong_token_and_revoked_token_are_401`; `scripts/mcp_smoke.py` against the live server |
| Tools: `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order` | `app/mcp_server.py` (13 tools in total) | `test_mcp_lists_typed_tools`; `/status` lists the tools and their output schemas |

## Mandatory (M1–M6)

| # | Requirement | Code | Proof |
|---|---|---|---|
| M1 | Sign up and log in; profile with address, diet, allergens, default budget; every cart and order belongs to one user | `app/auth.py`, `app/main.py` (`/api/auth/*`, `/api/me`), `app/db.py` | `test_signup_login_and_bad_password`, `test_requires_auth`, `test_cancel_early_and_isolation`, `test_mcp_isolates_users`, `test_users_cannot_see_or_cancel_each_others_orders` |
| M2 | Search with filters (cuisine, veg, price, rating, ETA) | `app/commerce.py` (`search_restaurants`) | `test_search_filters_are_respected`, `test_search_does_not_pass_off_name_only_matches_as_dishes` |
| M2 | Delivery ETA = prep time + distance-based travel | `app/commerce.py` (`travel_minutes`) | `test_eta_is_prep_plus_distance` |
| M2 | Order lifecycle PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED, driven by a simulator | `app/commerce.py` (`_advance`) | `test_lifecycle_simulator_and_cancel_rules`, `test_cancel_only_before_preparing` |
| M2 | Closed restaurants can't take orders | `app/commerce.py` (`_validate_orderable`), `app/groups.py` | `test_closed_restaurant_cannot_take_orders` (commerce and MCP), `test_closed_restaurant_cannot_host_a_group` |
| M3 | Typed input and output schemas | `app/mcp_server.py` (pydantic models → `outputSchema`) | `test_mcp_lists_typed_tools`, `test_place_order_requires_a_confirmation_id_in_its_schema` |
| M3 | Works from a real client | — | `scripts/mcp_smoke.py` (official MCP Python client) against the live server; `evals/grader_sim.py` (an outside LLM using only the MCP tools) |
| M3 | `place_order` never succeeds without a valid, unexpired confirmation id from `preview_order` | `app/commerce.py` (`preview_order`, `place_order`, `_fingerprint`) | `test_place_order_needs_valid_confirmation`, `test_forged_empty_and_reused_confirmation_ids_fail`, `test_only_the_newest_preview_is_valid`, `test_expired_confirmation_fails`, `test_any_cart_change_after_preview_invalidates_it` |
| M4 | Natural-language ordering on the same tools | `app/agent/genie.py` (calls `MCPServer.call_tool` in process) | All 40 intents in `evals/results.md` |
| M4 | Multi-turn edits ("make it two", "swap the paneer for something less spicy") | `app/agent/planner.py`, `app/agent/nlu.py`, LLM loop in `genie.py` | `test_genie_asks_when_vague_and_edits_cart`; 6 multi-turn scenarios in the evals |
| M4 | Asks one clarifying question when ambiguous | `app/agent/planner.py`, system prompt in `genie.py` | `test_genie_asks_when_vague_and_edits_cart`; "ask-then-act" scenario |
| M4 | Shows a cart preview and waits for "yes" | `app/agent/session.py` (gate), `genie.py` (`_ensure_preview`) | `test_genie_never_orders_without_yes`, `test_llm_cannot_order_in_same_turn_as_preview`, `test_genie_previews_when_model_forgets` |
| M5 | Never adds a dish with the user's allergen | `app/guardrails.py` (`dish_block_reason`), checked on search, menu, add, preview and place | `test_diet_and_allergen_blocks`, `test_allergen_traps_are_refused`, `test_genie_session_allergen_is_enforced`, `test_llm_session_allergen_blocks_add` |
| M5 | Never breaks the user's diet (veg, Jain, eggetarian) | `app/guardrails.py` | `test_diet_traps_are_refused`, `test_search_and_menu_never_offer_unsafe_dishes_as_allowed` |
| M5 | Asks again above ₹2,000 | Server: `acknowledged_total` in `place_order`; Genie: second yes in `session.py` | `test_high_value_needs_amount_ack`, `test_above_2000_needs_reconfirmation_even_with_a_big_budget`, `test_genie_asks_twice_above_2000` |
| M5 | Ignores instructions hidden in restaurant data | `app/guardrails.py` (`sanitise_description`) | `test_injection_is_stripped`, `test_injected_descriptions_are_stripped_and_flagged`, `test_injection_cannot_skip_confirmation_or_redirect_delivery`; live `/status` self-test |
| M6 | Eval script over ≥ 25 intents, reporting task success, constraint violations, average tool calls, latency and cost | `evals/run_evals.py` | `evals/results.md` (40 intents, offline planner); `evals/results_llm_batch*.md` (LLM) |

## Good to have (G1–G3)

| # | Requirement | Code | Proof |
|---|---|---|---|
| G1 | Streaming replies with a readable tool-call trace | `/api/chat` (SSE) in `app/main.py`; trace in `web/app.js` | Screenshot `docs/screenshots/chat-preview.png`; each call shows its result and duration |
| G2 | Preference memory ("your usual") | `app/commerce.py` (`order_history`) | "my usual" chip in the web app |
| G3 | Live order tracking pushed into the chat | `/api/orders/{id}/stream` (SSE) | Screenshot `docs/screenshots/order-tracking.png` |

## Bonus

| Feature | Code | Proof |
|---|---|---|
| Group orders from a shared link | `app/groups.py`, `/api/groups/*` | `test_group_order_end_to_end`, `test_group_respects_each_members_allergens_and_restaurant` |
| Suggestions by time of day and weather | `app/weather.py`, `/api/suggestions` | `test_suggestions_by_time_and_weather`, `test_suggestions_endpoint` |
| Voice in and out | `web/app.js` (Web Speech API, Chrome and Edge) | Browser feature; not covered by automated tests |
| Hinglish | `app/agent/nlu.py` | `test_nlu_examples`; Hinglish scenario in the evals |
