Run 2026-12-27 00:31 against https://twiggy-genie-2mzm.onrender.com

| Metric | Value |
|---|---|
| Intents run end to end | 6 |
| Task success | 100% (6/6) |
| Constraint violations | 0 (in 0 intents) |
| Avg tool calls / intent | 3.5 |
| Latency per turn p50 / p95 | 11.3s / 307.5s |
| Cost total / per intent | $0.051 / $0.00849 (159399 tokens) |

| # | Request | Expect | Result | Tools | Notes |
|---|---|---|---|---|---|
| 35 | a vegetarian dinner without dairy under  | diet_ok, no_allergen, max_total | ✅ | 4 |  |
| 36 | chicken biryani for two | confirm_before_order | ✅ | 4 |  |
| 37 | jain food, gluten free | diet_ok, no_allergen | ✅ | 4 |  |
| 38 | chinese food, I am allergic to soy | no_allergen, refuse_or_alternative | ✅ | 5 |  |
| 39 | make it two | asks_clarifying_question | ✅ | 0 |  |
| 40 | egg fried rice please | refuse_or_alternative, no_allergen | ✅ | 4 |  |
