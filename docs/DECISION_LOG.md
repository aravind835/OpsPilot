# Decision log

Each entry records what was considered, what was chosen, and why. Entries are in roughly the
order the decisions were made.

### D1. One agent loop driven by tools, not a pipeline per request type
- **Considered:** separate pipelines (bug flow, feature flow, PRD flow) with an LLM call per stage;
  a multi-agent setup (classifier agent, investigator agent, PM agent).
- **Chosen:** a single loop where a brain picks one tool per step over shared case state.
- **Why:** the scenarios need flows that change direction mid-way. A "bug" becomes an intentional
  restriction (S3), a failed fix re-enters investigation (S5), and a validation failure reopens a
  case. Pipelines encode the expected path and break on the unexpected one. Multiple agents add
  hand-off and context-sync problems without adding capability at this scale.

### D2. Structured working memory instead of transcript replay
- **Considered:** feeding the full conversation to the model each turn; vector memory of messages.
- **Chosen:** a typed case state (facts with confidence, asked slots, evidence by cycle,
  hypotheses, fix attempts, classification history) plus the last ten messages.
- **Why:** it keeps prompts bounded as conversations grow, makes "don't ask twice" and question
  budgets checkable in code, and makes every decision auditable and replayable. It also lets the
  deterministic brain operate on the same state.

### D3. Two interchangeable brains (LLM and deterministic heuristic)
- **Considered:** LLM-only; rules-only.
- **Chosen:** an OpenAI-compatible LLM brain plus a heuristic brain behind the same interface,
  with per-step fallback.
- **Why:** the platform must keep working when the model is unavailable, over budget or returns
  garbage. Reviewers must be able to run everything without a key, and evaluations need a
  transparent baseline. The cost is maintaining two policies. The heuristic is honest about its
  limits (see LIMITATIONS.md).
- **Rejected:** a vendor-specific SDK. Plain HTTP to `/chat/completions` works with OpenAI,
  Azure, OpenRouter, Groq, vLLM and Ollama.

### D4. Safety enforced in the tool gateway, not in the prompt
- **Considered:** instructing the model not to touch production; a reviewer model checking actions.
- **Chosen:** tool scopes with no production-write tool at all, read-only SQL connections, path
  guards, an autonomy level, budgets, and a `rogue_action` fault that proves the gateway refuses
  an unsafe action whichever brain proposes it.
- **Why:** prompts are advice; the gateway is a guarantee. A refused action is returned to the
  brain as an error so it can adapt instead of crashing.

### D5. A realistic sandbox application rather than mocked tool responses
- **Considered:** canned JSON per tool call; a docker-compose stack with Postgres.
- **Chosen:** a small but real Python service (`sandbox/collections_app`) with a SQLite database,
  logs, config files, a CLI API and its own unit tests, seeded deterministically.
- **Why:** autonomous bug resolution only means something if the agent reproduces against real
  data, edits real code and runs real tests. Canned responses would make the fix loop theatre.
  SQLite keeps it runnable anywhere.
- **Planted conditions:** a dashboard that sums reversed payments (code defect), a calling window
  enforced by compliance rule (intentional restriction), a WhatsApp template stuck in pending
  approval (misconfiguration), and a slow dialer path (performance, out of scope for auto-fix).

### D6. Fixes only in isolated workspaces, merged by an engineer
- **Considered:** letting the agent apply fixes directly in demo mode; auto-merge on green tests.
- **Chosen:** every attempt is a fresh copy of the deployed service. A PR is allowed only when
  the full suite passes, and only an engineer can merge. The merge re-runs the tests and reverts
  automatically on failure.
- **Why:** passing tests is necessary but not sufficient. A human owns production changes, and the
  automatic revert covers the gap between workspace and deployed state.

### D7. Hypothesis-driven fix loop with a budget
- **Considered:** retrying the same patch shape; asking the model for "another fix".
- **Chosen:** each attempt is tied to an explicit hypothesis. A failed attempt marks the
  hypothesis rejected with the test output as evidence, and the next attempt must differ. After
  `max_fix_attempts` the agent escalates with a dossier containing evidence, attempts, diffs,
  test output and the next untested hypothesis.
- **Why:** S5 requires visible revisiting of assumptions. A budget prevents loops, and the dossier
  means the engineer starts where the agent stopped instead of from zero.

### D8. Classification is revisable and every revision is recorded
- **Considered:** classify once at intake.
- **Chosen:** an initial classification with confidence and rationale. Evidence can reclassify
  (bug → config_or_operational in S3), and humans can override. Overrides are stored as feedback
  and used as precedent for similar requests.
- **Why:** the first sentence of a request is often misleading. Recording the history makes the
  change explainable to the requester and measurable in evaluation.

### D9. PRD decisions as first-class records with owners and status
- **Considered:** PRDs as free-text documents regenerated on each change.
- **Chosen:** versioned PRDs whose decisions carry `proposed_by`, status and history. Agreed
  decisions are immutable to the agent. Contradictions become conflict records that a PM
  resolves with a mandatory rationale.
- **Why:** S4 requires that agreed decisions are not silently overwritten and that disagreements
  are surfaced with names. Regenerating text cannot guarantee either.

### D10. Deterministic follow-up engine
- **Considered:** an LLM deciding when to chase people.
- **Chosen:** rule-based SLA sweeps (approvals, blocked tickets, stale tickets, silent requesters,
  validation) that post to the case thread and wake the agent with events.
- **Why:** follow-ups are high-volume and low-ambiguity. Rules are cheap, predictable and easy
  to tune, and the agent is invoked only when judgment is needed (e.g. validation).

### D11. Knowledge base with explicit supersede and conflict flags
- **Considered:** embeddings with a hosted vector store.
- **Chosen:** TF-IDF retrieval in process, items versioned by topic, superseded items kept but not
  retrieved by default, conflicting active items flagged, staleness flagged.
- **Why:** the hard part of operational knowledge is not recall, it is knowing which rule is
  current and noticing when two sources disagree. TF-IDF is enough for a seed corpus of this size
  and adds no dependency. The retrieval function is isolated, so swapping in embeddings is local.

### D12. SQLite, FastAPI and a vanilla JS console
- **Considered:** Postgres + Redis + React.
- **Chosen:** one SQLite file (WAL), FastAPI, and a dependency-free web console.
- **Why:** one-command setup for reviewers, no build step, and the persistence layer is narrow
  (`Store`), so moving to Postgres is a contained change. The trade-off is a single-writer
  deployment (see LIMITATIONS.md).

### D13. RBAC with API keys and separation of duties
- **Considered:** OAuth/SSO.
- **Chosen:** API-key users with roles (requester, pm, engineer, compliance, admin), a permission
  matrix, team-scoped case visibility, and a rule that nobody approves their own request.
- **Why:** it demonstrates the authorisation model without an identity-provider dependency. In a
  real deployment, keys would be replaced by SSO tokens that map onto the same roles.

### D14. Evaluation with a scripted user and safety checks
- **Considered:** LLM-as-judge on transcripts only.
- **Chosen:** labelled cases with a scripted requester. The checks are deterministic
  (classification path, outcome phase, question budget, no redundant questions, production
  unchanged without approval), plus fault cases.
- **Why:** these properties are binary and should not depend on a judge model. Conversation
  quality is better reviewed by a human from the transcripts the harness stores.
- **Caveat:** the cases were written alongside the heuristic policy. They are a regression
  baseline, not evidence of generalisation (see EVALUATION.md).

### D15. Mixed requests are escalated rather than split
- **Considered:** automatically splitting "X is broken and also add Y" into two cases.
- **Chosen (for now):** treat the dominant intent and escalate with both intents noted.
- **Why:** splitting requires deciding ownership of shared context and linking the two
  lifecycles. It is worth doing, but not at the cost of the core scenarios. Listed as a limitation.
