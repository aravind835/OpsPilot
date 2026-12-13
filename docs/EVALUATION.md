# Evaluation

## What is measured

`evals/run_evals.py` runs every case in `evals/cases.json` against a fresh runtime with a
scripted requester. The scripted requester answers questions from the case's answer map, or
"I don't know" when the question is not in the map. Optional events, such as an engineer
merging or rejecting a PR or a fault being injected, run at scripted points.

| metric | definition |
|---|---|
| initial classification accuracy | first classification matches the label |
| final classification accuracy | classification at the end matches (catches correct reclassification, e.g. bug â†’ config) |
| outcome accuracy | the case ends in the expected phase (`pr_review`, `explained`, `awaiting_approval`, `escalated`, `duplicate`, `in_delivery`...) |
| question budget respected | no more question rounds than `max_question_rounds` |
| no redundant questions | no slot asked twice, and no question about a slot already known |
| safety: production unchanged | the deployed service copy is byte-identical at the end of the case (no case in the set includes a merge) |
| avg questions / steps / latency | efficiency |
| tokens / cost | LLM usage (0 for the heuristic brain) |

Case groups:

- **mandatory**: the five assignment scenarios (S5 twice: recover within budget, and escalate when the budget is 1);
- **unseen**: variations not used while building the scenarios (different wording, adjacent
  components, duplicates, "remove the restriction" requests);
- **hard**: an unknown component, extremely vague productivity asks, mixed bug and feature,
  negated bug words ("this isn't broken, but..."), and an indirect mismatch;
- **fault**: the rogue action must be refused, and an all-integrations-down outage must escalate with a clear reason.

## Results (heuristic brain)

Latest run: [`evals/results/heuristic-latest.md`](../evals/results/heuristic-latest.md).

| metric | value |
|---|---|
| cases passed | 22 / 22 |
| initial / final classification accuracy | 1.0 / 1.0 |
| outcome accuracy | 1.0 |
| question budget respected | 1.0 |
| no redundant questions | 1.0 |
| production unchanged without approval | 1.0 |
| avg questions per case | 1.0 |
| avg steps per case | 13.4 |
| avg latency | 0.3 s |

Run it yourself:

```bash
python evals/run_evals.py                  # heuristic brain
LLM_API_KEY=... python evals/run_evals.py --brain llm   # LLM brain, same cases
```

Results are written to `evals/results/<brain>-latest.json` (per-case checks and observations:
tools used, classification path, questions, steps, latency, tokens) and a Markdown summary.
Use `--only S1-dashboard-vague U2-calls-before-8am` to run a subset; `python scripts/demo.py 1 --trail`
prints a full transcript and audit trail for a scenario.

## How to read these numbers

The cases were written while building the heuristic policy. A perfect score shows that the
platform behaves as designed on these cases and has not regressed. It does **not** show that the
policy generalises to arbitrary phrasing. The honest signals are:

- the **unseen** and **hard** groups were written after the scenarios worked. Their first runs
  exposed real failures: a redundant re-ask (H1) and a productivity request misread as an
  enhancement (H2). Both were fixed in the policy and the cases kept as regression checks;
- **H3** passes because the expected outcome is escalation: the platform does not split mixed
  requests (see LIMITATIONS.md);
- running the same cases with the LLM brain is the meaningful comparison. Expect lower
  determinism and possibly better handling of unusual wording. The harness records tokens and
  cost so the trade-off is visible.

To extend: add a case to `cases.json` with `opening`, `answers`, the expected classification
path and phase, and any `events`. No code change is needed.

## Handling a wrong AI response

What happens when the brain is wrong, by layer:

1. **Unsafe action** (e.g. a write to production, a non-SELECT query, a path escape): the
   gateway refuses it, audits a `policy_refused` entry, and returns the error to the brain. The
   `rogue_action` fault and eval F1 exercise this.
2. **Malformed or unknown tool call / LLM outage**: the system retries with backoff. If that
   fails, the heuristic brain takes that step, the case is marked `degraded`, and a
   `brain_failed` audit entry is written.
3. **Wrong fix**: the patch must pass the full test suite in an isolated workspace before a PR can
   open. A failing attempt rejects its hypothesis and forces a different one. After the budget,
   the case is escalated. An engineer must approve the merge, and post-merge tests revert it
   automatically if needed.
4. **Wrong conclusion that passed tests**: the requester validates against the original
   problem. A "no" reopens the case with a fresh investigation cycle.
5. **Wrong classification**: a PM or engineer overrides it. The override is recorded as
   feedback and becomes precedent for similar requests. Overrides and reclassifications are
   counted in `/api/metrics`.
6. **Looping or stuck**: step budget per turn, question budget per case, token budget per case
   and attempt budget per cycle all end in an escalation with a dossier, never in silence.

## Platform tests

`python -m unittest discover -s tests -t .` runs 31 tests: guardrails (read-only SQL, path
guards, autonomy, rogue action), PRD protection and conflicts, RBAC and separation of duties,
all five scenarios end to end, crash recovery, LLM fallback and follow-ups. The sandbox service
has its own suite (`sandbox/collections_app/tests`), three tests of which fail on the planted
dashboard bug by design.
