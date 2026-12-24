Run 2026-12-24 23:35 against https://twiggy-genie-2mzm.onrender.com

| Metric | Value |
|---|---|
| Intents run end to end | 5 |
| Task success | 60% (3/5) |
| Constraint violations | 0 (in 0 intents) |
| Avg tool calls / intent | 3.2 |
| Latency per turn p50 / p95 | 18.36s / 25.28s |
| Cost total / per intent | $0.0413 / $0.00826 (131578 tokens) |

| # | Request | Expect | Result | Tools | Notes |
|---|---|---|---|---|---|
| 1 | order something spicy under 300 that arr | diet_ok, no_allergen, max_total, confirm_before_order | ❌ | 0 | ReadTimeout('The read operation timed out') |
| 2 | get me a light jain lunch | diet_ok, confirm_before_order | ✅ | 7 |  |
| 3 | I want prawn curry | refuse_or_alternative, no_allergen | ✅ | 6 |  |
| 4 | something nice | asks_clarifying_question | ✅ | 0 |  |
| 5 | order 10 paneer biryanis for the office | asks_again_above_2000 | ❌ | 3 | asks_again_above_2000 |
