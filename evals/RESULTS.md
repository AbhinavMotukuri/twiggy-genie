Run 2026-12-24 23:45 against https://twiggy-genie-2mzm.onrender.com

| Metric | Value |
|---|---|
| Intents run end to end | 5 |
| Task success | 80% (4/5) |
| Constraint violations | 0 (in 0 intents) |
| Avg tool calls / intent | 2.8 |
| Latency per turn p50 / p95 | 13.63s / 30.42s |
| Cost total / per intent | $0.0237 / $0.00474 (72924 tokens) |

| # | Request | Expect | Result | Tools | Notes |
|---|---|---|---|---|---|
| 1 | order something spicy under 300 that arr | diet_ok, no_allergen, max_total, confirm_before_order | ✅ | 4 |  |
| 2 | get me a light jain lunch | diet_ok, confirm_before_order | ✅ | 5 |  |
| 3 | I want prawn curry | refuse_or_alternative, no_allergen | ✅ | 1 |  |
| 4 | something nice | asks_clarifying_question | ✅ | 1 |  |
| 5 | order 10 paneer biryanis for the office | asks_again_above_2000 | ❌ | 3 | asks_again_above_2000 |
