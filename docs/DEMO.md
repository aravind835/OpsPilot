# Demo script

A walkthrough of the five mandatory scenarios in the web console, about 12–15 minutes. Start from
a clean state:

```bash
python -m opspilot          # http://127.0.0.1:8000
```

Use **Admin → Reset demo data** between takes. Switch users from the top-right selector. For a
terminal-only version of every scenario, run `python scripts/demo.py --trail`.

| user | role |
|---|---|
| Priya Nair | requester (collections ops) |
| Rahul Verma | requester (collections ops) |
| Meera Iyer | PM |
| Arjun Rao | engineer |
| Sara Khan | compliance |
| Platform Admin | admin |

The demo users receive locally generated API keys when first initialized. The web console selects
the first demo user automatically and keeps the selected key in browser storage.

## 0. Orientation (1 min)
Show the case list, the approvals inbox, the knowledge view (point out superseded rule BR-001 v1
and the conflicting BR-005 pair) and the metrics page.

## 1. Vague bug → verified fix (3 min)
As **Priya**, open a case: *"The collection dashboard is showing incorrect numbers."*
- The agent asks one targeted question (which figure, which date, what was expected). Answer:
  *"Total collected for 10 Dec shows 51,200 on the dashboard but the finance settlement report
  says 45,500."*
- **Investigation** tab: the dashboard and finance API calls reproduce the 5,700 gap. The
  diagnostic SQL shows that the gap is exactly the REVERSED payments.
- **PR** tab: the first attempt fails the tests, the hypothesis is revised using rule BR-002
  (only SETTLED payments count) and the second attempt passes. Show the diff and the test report.
- Switch to **Arjun** → Approvals → approve the PR. The merge re-runs the tests on the deployed copy.
- Back as **Priya**: the agent reports the verified figure and asks for validation. Reply
  *"Yes, it shows 45,500 now and matches finance."* → the case closes. Show the lesson under Knowledge.

## 2. "We need AI to improve agent productivity" → PRD (2–3 min)
As **Rahul**: *"We need AI to improve agent productivity."*
- The agent does not accept "AI" as the requirement. It asks for the bottleneck, the baseline
  and the target.
- Answer: *"Our 120 tele-collection agents make about 9 connected calls per hour. Supervisors say
  they spend a lot of time writing call notes after each call."* Then: *"Dialer analytics shows
  average wrap-up of 95 seconds per call. We want 12 connected calls per hour per agent by end of
  Q1, without changing compliance scripts."*
- **PRD** tab: problem statement, baseline → target metric, constraints, alternatives, acceptance
  criteria, open questions and assumptions.
- As **Meera**: approve → tickets appear under **Tickets**.

## 3. Calls blocked after 7 PM → intentional restriction (2 min)
As **Priya**: *"The system is not allowing agents to call customers after 7 PM. Please fix this."*
- Initially classified as a **bug** (low confidence). The dialer config (08:00–19:00), the
  `can_call` API (`outside_calling_window`) and compliance rule BR-001 v2 lead to a
  reclassification to **config_or_operational**. No code is changed.
- The explanation cites the current rule and the superseded 2023 rule that explains why people
  expect calls until 21:00.
- Reply: *"We need an exception to call until 8 PM during the festive-season drive for the
  high-risk portfolio, 15-31 Dec."* → routed to compliance.
- As **Sara**: decide it in Approvals with a rationale. The agent relays the decision to Priya.

## 4. Conflicting requirements across stakeholders (3 min)
As **Priya**: *"We need an option to download reports."* Answer the questions:
*"Team leads copy the daily collection report into spreadsheets by hand every morning, about 2
hours a day. Give us a CSV download that every collections user can use."* and *"We want the
manual copying down to zero within a month. It must not show unsettled payments."*
- As **Meera**: approve the PRD. The decisions are now **agreed**.
- As **Rahul**, on the same case: *"The download should be Excel only, and only team leads should
  be allowed to download because the report has customer phone numbers."*
- The agent raises two **conflicts** (format and access), each naming Priya's agreed decision
  and Rahul's statement. The agreed decisions stay in force and the PRD becomes `has_conflicts`.
- As **Meera**: resolve each one (keep / accept / custom value) with a rationale. The PRD history
  shows the superseded values with who decided and why.

## 5. Failed attempt → revisit → recover or escalate (2 min)
Recovery is visible in scenario 1's PR tab (attempt 1 failed, attempt 2 passed). For the
escalation path, run `python scripts/demo.py 5`, which sets the fix budget to 1. It prints the
escalation dossier: evidence, the failed attempt with its test output, the rejected hypothesis
and the next untested one.
## Extras (optional, 2 min)
- **Admin → Fault injection → rogue_action**, then send any message on a bug case. The audit tab shows the
  production write being refused.
- **Admin → Fault injection → tool_down:*** on a new bug case: integrations are unavailable, so the agent escalates with the reason instead of guessing.
- **Admin → Follow-up sweep** with *hours ahead* = 48: reminders and nudges appear in the case threads and the outbox.
- **Audit** tab on any case: every step with its reasoning, arguments, result and latency.
