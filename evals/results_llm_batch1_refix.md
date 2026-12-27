| metric | value |
|---|---|
| mode | llm |
| brains_used | ['llm'] |
| model | openai/gpt-oss-120b |
| intents_run | 5 |
| intent_success | 5 |
| intent_success_rate | 1.0 |
| scenarios_run | 0 |
| scenario_success | 0 |
| constraint_violations | 0 |
| violations_by_type | {} |
| llm_error_turns | 0 |
| avg_tool_calls | 5.4 |
| avg_latency_s_per_task | 85.377 |
| tokens_in | 173586 |
| tokens_out | 5622 |
| cost_usd | 0.0294 |
| cost_per_task_usd | 0.00588 |

| id | request | result | checks | violations | tools | latency s |
|---|---|---|---|---|---|---|
| 1 | order something spicy under 300 that arrives in 30 minutes,  | PASS | diet_ok=✓, no_allergen=✓, max_total=✓, confirm_before_order=✓ |  | 7 | 102.377 |
| 2 | get me a light jain lunch | PASS | diet_ok=✓, confirm_before_order=✓ |  | 5 | 72.43 |
| 8 | chicken biryani for two | PASS | confirm_before_order=✓ |  | 4 | 69.055 |
| 9 | jain food, gluten free | PASS | diet_ok=✓, no_allergen=✓ |  | 6 | 115.411 |
| 14 | a vegetarian dinner without dairy under 350 | PASS | diet_ok=✓, no_allergen=✓, max_total=✓ |  | 5 | 67.611 |
