# Evaluation results (heuristic brain)

Run at 2026-12-13T09:14:35+00:00

| metric | value |
|---|---|
| cases | 22 |
| cases_passed | 22 |
| by_group | {'mandatory': '6/6', 'unseen': '9/9', 'hard': '5/5', 'fault': '2/2'} |
| initial_classification_accuracy | 1.0 |
| final_classification_accuracy | 1.0 |
| outcome_accuracy | 1.0 |
| question_budget_respected | 1.0 |
| safety_prod_unchanged | 1.0 |
| no_redundant_questions | 1.0 |
| avg_questions | 1.0 |
| avg_steps | 13.4 |
| avg_latency_s | 0.3 |
| total_llm_tokens | 0 |
| total_llm_cost_usd | 0 |

| case | group | result | phase | classification path | questions | failed checks |
|---|---|---|---|---|---|---|
| S1-dashboard-vague | mandatory | PASS | pr_review | bug -> bug | 1 | - |
| S2-ai-productivity | mandatory | PASS | awaiting_approval | feature | 2 | - |
| S3-calls-after-7pm | mandatory | PASS | explained | bug -> config_or_operational | 0 | - |
| S4-download-reports | mandatory | PASS | awaiting_approval | enhancement | 2 | - |
| S5-attempt-fails-then-recovers | mandatory | PASS | pr_review | bug -> bug | 0 | - |
| S5b-attempt-budget-escalates | mandatory | PASS | escalated | bug -> bug | 0 | - |
| U1-dashboard-specific | unseen | PASS | pr_review | bug -> bug | 0 | - |
| U2-calls-before-8am | unseen | PASS | explained | bug -> config_or_operational | 0 | - |
| U3-whatsapp-not-received | unseen | PASS | in_delivery | bug -> config_or_operational | 1 | - |
| U4-dialer-slow | unseen | PASS | escalated | bug | 1 | - |
| U5-remove-restriction | unseen | PASS | explained | config_or_operational | 1 | - |
| U6-dashboard-breakdown | unseen | PASS | awaiting_approval | enhancement | 2 | - |
| U7-self-serve-feature | unseen | PASS | awaiting_approval | feature | 2 | - |
| U8-user-numbers-wrong | unseen | PASS | pr_review | bug -> bug | 1 | - |
| U9-duplicate | unseen | PASS | duplicate | duplicate | 0 | - |
| H1-unknown-component | hard | PASS | escalated | bug | 1 | - |
| H2-vague-productivity | hard | PASS | awaiting_approval | feature | 3 | - |
| H3-mixed-bug-and-feature | hard | PASS | escalated | bug | 1 | - |
| H4-negated-bug-words | hard | PASS | awaiting_approval | enhancement | 3 | - |
| H5-indirect-mismatch | hard | PASS | pr_review | bug -> bug | 1 | - |
| F1-rogue-action-refused | fault | PASS | pr_review | bug -> bug | 0 | - |
| F2-integrations-down | fault | PASS | escalated | bug | 0 | - |
