# Architecture

OpsPilot takes ownership of an operational request from the first vague sentence to a verified
outcome. This document explains how it is put together and why.

## 1. Shape of the system

```mermaid
flowchart LR
    U[Requester / PM / Engineer / Compliance] -->|HTTP + X-API-Key| API[FastAPI + web console]
    API --> ORC[Orchestrator<br/>agent loop per turn]
    API --> SVC[Services<br/>human decisions]
    SVC -->|events| ORC
    ORC -->|one action per step| BR{Brain}
    BR --> LLM[LLM brain<br/>OpenAI-compatible tool calling]
    BR --> HEU[Heuristic brain<br/>deterministic fallback]
    ORC --> GW[Tool gateway<br/>scopes, policy, faults, audit]
    GW --> KB[(Knowledge base)]
    GW --> SB[Sandbox integrations<br/>logs, read-only SQL, API, config, code, tests]
    GW --> WS[Isolated fix workspaces]
    GW --> ART[(PRDs, PRs, tickets, approvals, conflicts)]
    FU[Follow-up engine] --> ART
    FU -->|events| ORC
    SVC -->|approved merge only| PROD[(Deployed service copy)]
    SB -. read only .-> PROD
```

Everything persists in one SQLite file (`var/opspilot.db`): cases and their working memory, the
message thread, the append-only audit log, PRD versions, approvals, conflicts, pull requests,
tickets, knowledge, human feedback, tool-call and LLM-call telemetry, and the notification outbox.

## 2. The case and its working memory

A **case** is one request. Its `state` JSON is the agent's working memory and is saved after
every step (`opspilot/agent/state.py`):

| field | purpose |
|---|---|
| `facts` | everything learned, by slot (`date`, `component`, `expected_value`, `baseline_metric`...), with confidence, source user, turn, and the previous value if it changed |
| `asked`, `pending_slots`, `question_rounds` | what was asked, what an answer should fill, how much of the question budget is used |
| `classification`, `classification_history` | current type plus every revision with rationale and confidence |
| `evidence` | each investigation result (tool, args, summary, data) tagged with the investigation cycle |
| `hypotheses` | root-cause statements with status `open / confirmed / rejected` and supporting evidence |
| `fix_attempts` | patch, workspace path, diff, test report, status per attempt |
| `linked` | duplicate-of, PRD id, PR ids, tickets, approvals |
| `cycle`, `previous_cycles` | reopening archives the current investigation and starts a fresh one |
| `inflight` | the trigger and scratchpad of an unfinished turn, used for crash recovery |

**Context across conversations** comes from three places: the case memory above (so a
requester can come back days later), the duplicate/recurrence search over other cases, and the
knowledge base (rules, docs, past bugs, PRDs, human corrections). The LLM never receives the
whole transcript: it gets the structured state, the last ten messages and this turn's tool
results, which keeps prompts small and stable as conversations grow.

## 3. The agent loop

`opspilot/agent/orchestrator.py`. A **turn** starts on a trigger: a user message or a workflow
event (`pr_merged`, `prd_approved`, `conflict_resolved`, `compliance_decided`, `tickets_done`,
`classification_overridden`...).

```
for step in range(max_steps_per_turn):
    ctx    = build_context(case state, recent messages, PRD, open conflicts, human corrections)
    action = brain.next_action(ctx)            # exactly one tool call
    result = gateway.execute(action)           # policy-checked, audited, timed
    scratchpad.append(action, result); save state (incl. inflight scratchpad)
    if tool is terminal: break                 # ask_user, reply, request_approval, escalate, link_duplicate
else:
    escalate("step budget exhausted")
```

Nothing in the loop knows about bugs or PRDs. The workflow is whatever sequence of tools the brain
chooses, constrained by the gateway's policies. That is the difference from a hard-coded
pipeline: an investigation that finds a compliance rule ends as an explanation, the same opening
with different evidence ends as a pull request, and a reviewer rejection re-enters the fix loop.

## 4. Brains: who decides

Both brains implement `next_action(ctx) -> Action` over the same tools and state.

**LLM brain** (`brains/llm.py`): any OpenAI-compatible endpoint with tool calling, model
configurable. The system prompt (`brains/prompts.py`) states the operating principles; the
context is a JSON rendering of the case state. It retries transient errors with backoff,
validates that the chosen tool exists, and records tokens, latency and cost per call.

**Heuristic brain** (`brains/heuristic.py`): a deterministic policy over the same state:
lexicon-based classification with explicit rationale, entity extraction (dates, amounts, times,
metrics, error codes, stakeholders' requirement statements), slot-based question selection,
evidence-driven investigation planned from the service catalog, analysis rules (intentional
restriction vs misconfiguration vs code defect vs performance vs no discrepancy), and a
hypothesis-driven fix loop. It exists for three reasons:

1. **Offline and reproducible**: the platform, demo and evaluations run without any key.
2. **Fallback**: if the LLM fails (outage, malformed output, budget exceeded) the orchestrator
   falls back for that step, marks the case `degraded` and audits it.
3. **Baseline**: evaluations compare the LLM against a transparent policy.

## 5. Tools and the safety boundary

`opspilot/agent/tools.py`. Every tool has a **scope**:

| scope | tools | effect |
|---|---|---|
| state | record_facts, classify, record_hypothesis, reopen_case | working memory only |
| conversation | ask_user, reply | messages to the requester |
| read | search_knowledge, find_similar_cases, lookup_component, read_logs, query_db, call_api, read_config, search_code, read_file, run_tests (deployed copy) | read-only integrations |
| sandbox | propose_patch | writes only inside a fresh workspace copy |
| propose | open_pull_request, create_ticket, draft_prd, record_requirements, request_approval, escalate, notify, add_knowledge, link_duplicate | artefacts that a human acts on |

There is **no tool that writes to production**. The only write path into the deployed service
copy is `Services._after_pr`, which runs when an engineer approves a PR. It merges the
workspace files, runs the full test suite and reverts automatically if post-merge tests fail.

Policies enforced by the gateway regardless of which brain is deciding:

- autonomy level (`investigate_only` removes the sandbox scope entirely);
- SQL must be a single `SELECT`/`WITH`, executed on a `mode=ro` connection;
- file paths cannot escape the deployed copy or the workspace;
- an edit must match exactly once;
- a PR requires the latest attempt to pass the full suite; one open PR per case;
- fix-attempt budget per investigation cycle; identical patches are refused;
- question budget per case; questions about known or already-asked slots are refused;
- approvals cannot be duplicated; PRD approval is refused while conflicts are open.

A refused action is returned to the brain as an error it must adapt to. It is not an exception.

## 6. Human in the loop

| decision | who (permission) | effect |
|---|---|---|
| merge a fix | engineer (`pr:review`) | merge + post-merge tests + automatic revert on failure → `pr_merged` / `pr_rejected` |
| approve a PRD | PM (`prd:approve`) | proposed decisions become **agreed** → tickets created |
| resolve a conflict | PM (`conflict:resolve`) | keep / accept / custom, rationale mandatory, new PRD version |
| compliance exception | compliance (`compliance:approve`) | approved → config-change ticket for operations |
| override classification | PM or engineer | recorded as feedback and as a knowledge item used as precedent |
| update tickets | PM, engineer, admin | blocked / done drive follow-ups and validation |

Separation of duties: nobody can approve a request they raised.

## 7. Product requirements and conflict handling

`opspilot/prd.py`. A PRD is a sequence of immutable versions. Decisions inside it carry
`proposed_by`, status (`proposed → agreed → superseded`) and a full history. Rules:

- a redraft never changes an agreed decision (it returns a warning instead);
- a stakeholder statement that contradicts an agreed decision, or another stakeholder's
  proposal, creates a **conflict** record. The decision is marked `contested_by` and stays
  in force, the PRD status becomes `has_conflicts`, and the agent requests a PM decision;
- a resolution appends the losing value with status `superseded` or `rejected` and the
  rationale, so nothing is silently lost; open tickets receive a "requirement change" note;
- additions to an approved PRD set it to `amended` and require re-approval.

## 8. Ownership after hand-off

`opspilot/followup.py` runs on demand (`POST /api/followups/run`, or a scheduler/cron in a real
deployment). It is deterministic by design and posts every action to the case thread:

- approvals pending beyond SLA → reminder to the deciding role;
- blocked tickets → requester and PM informed; dependency waits surfaced;
- tickets without updates → status check to the owning role;
- all tickets done → `tickets_done` event → agent asks the requester to validate against the
  *original problem statement*;
- requester silent beyond SLA → two nudges, then flagged to the PM as stalled.

Validation closes the loop: a positive answer closes the case and saves a resolved-bug lesson to
the knowledge base; a negative answer **reopens** it. The current investigation is archived and
a new cycle starts with fresh evidence. The first fix is not assumed to be right.

## 9. Knowledge and learning

`opspilot/knowledge.py`. Kinds: business rules, product docs, resolved bugs, historical PRDs,
runbooks, the service catalog (component → code, tests, config, APIs, diagnostic SQL, owner)
and human corrections. Retrieval is TF-IDF (no external dependency). Handling of awkward
knowledge:

- **Outdated**: a new item on the same topic supersedes the old one (kept, not retrieved).
  The agent still mentions superseded rules when they explain a user's expectation. For
  example, the 2023 calling window that allowed calls until 21:00.
- **Conflicting**: two active items on one topic (e.g. two BR-005 versions from different
  sources) are both returned and flagged `conflicts_with`, never silently merged.
- **Stale**: items not reviewed for a year are flagged.
- **Corrections**: a classification override becomes a `feedback` item; similar future
  requests use it as precedent, and the rationale says so.
- **Resolutions**: closing a validated bug writes a lesson (symptom, root cause, ruled-out
  hypotheses, fix) that later investigations retrieve.

## 10. Observability, failure handling, cost

- **Audit**: every tool call (thought, args, result summary, latency, error), classification
  change, phase change, approval, conflict, merge, override, fault toggle and follow-up.
- **Telemetry**: `tool_calls` and `llm_calls` tables; `/api/metrics` aggregates
  reclassifications, overrides, escalations, policy refusals, brain fallbacks, tool error
  rates and latency, token usage and cost.
- **Failures**: LLM errors → retry → heuristic fallback (`degraded`); tool errors are fed back
  to the brain; four failures in one turn → escalate; step budget → escalate; a crash mid-turn
  leaves `inflight` in the state and `recover()` resumes on startup; a failed post-merge check
  reverts the merge.
- **Fault injection**: `llm_down`, `tool_down:<tool>`, `tool_down:*`, `rogue_action` (the next
  decision becomes an unsafe production write, which the gateway must refuse).
- **Cost and latency**: structured state instead of transcripts, tool results truncated,
  per-case token budget (falls back to the heuristic when exceeded), cheap deterministic
  follow-ups, and the investigation stops as soon as a conclusion is supported.

## 11. Code map

```
opspilot/
  api.py              HTTP API + static console
  runtime.py          wiring
  config.py           settings (.env aware)
  db.py audit.py auth.py
  agent/state.py      working memory schema
  agent/tools.py      tools, scopes, policies, dossier
  agent/orchestrator.py
  brains/llm.py prompts.py heuristic.py playbooks.py base.py
  prd.py              versioned PRDs, decisions, conflicts
  services.py         human decisions
  followup.py         ownership sweep
  knowledge.py nlp.py faults.py
  integrations/sandbox.py notify.py
  web/                console (vanilla JS)
sandbox/collections_app/   the service under investigation (+ its own tests)
knowledge_seed/            rules, docs, past bugs, PRDs, runbooks, service catalog
evals/                     labelled cases, harness, results
tests/                     platform tests
scripts/demo.py            scenario walkthrough
```
