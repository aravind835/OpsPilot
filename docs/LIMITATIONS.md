# Known limitations

These are stated plainly so reviewers know where the edges are.

## Decision-making
- **The heuristic brain is a policy, not language understanding.** It relies on lexicons, slot
  patterns and the service catalog. Phrasing far from its vocabulary falls back to clarifying
  questions or escalation, never to a confident wrong action, but it can feel rigid. The LLM
  brain is the intended mode for open-ended language.
- **The LLM brain has been exercised less than the heuristic.** Tool-call parsing, usage tracking
  and fallback are covered by tests with a stubbed endpoint; retry behaviour is not. The published evaluation numbers
  are for the heuristic brain only. Running `evals/run_evals.py --brain llm` against a real model
  is the next step.
- **Mixed requests are not split.** "The dashboard is wrong and also add an export button" is
  handled by dominant intent and escalated with both intents noted (eval H3).
- **Fix search is narrow.** Automatic patches cover query-level defects (status filters, subset
  exclusion, rule-derived whitelists). Anything needing a design change, a schema migration or a
  multi-file refactor is escalated with a dossier instead of attempted.
- **Performance issues are diagnosed, not fixed.** The agent gathers latency evidence and similar
  past incidents, then escalates.

## Evaluation
- The 22 eval cases were authored alongside the policy, so they are a regression baseline rather
  than a measure of generalisation. A blind set written by someone else would be more convincing.
- Conversation quality (tone, clarity of explanations) is not scored automatically. It is
  reviewed from transcripts.

## Integrations
- Jira, Slack/Teams, GitHub PRs and email are **simulated in process**: tickets, pull requests,
  approvals and notifications are records in the platform database, and the outbox holds
  messages that a real deployment would deliver. The interfaces are narrow so real adapters can
  be added, but none are included.
- The sandbox "production" system is a local copy of a small service. Real systems would need
  credentials, rate limits, network timeouts and change windows, which the sandbox does not model.

## Platform
- **SQLite, single process.** Fine for a demo and a small team. Concurrent writers across
  multiple instances would need Postgres and a job queue for the agent loop.
- **Agent turns run synchronously in the request.** A long investigation holds the HTTP call
  (typically under a second with the heuristic brain, longer with an LLM). A real deployment
  would run turns in a worker and stream progress.
- **Follow-ups run on demand** (`POST /api/followups/run` or the console button), not on a
  built-in scheduler. Cron or a scheduler would call the same endpoint.
- **Authentication is API keys** with a demo user switcher. There is no SSO, key rotation or
  per-key rate limiting.
- **Knowledge retrieval is TF-IDF.** It is good enough for the seed corpus, but weaker than
  embeddings on paraphrase-heavy queries.
- **Business "today" is configurable** (`OPSPILOT_TODAY`) so relative dates in the demo resolve
  against the seeded data window. Left empty, it uses the real date.

## Deliverables
- **The Docker image was not built on the development machine** (Docker was not installed).
  The Dockerfile and compose file are standard, but untested. The documented local
  `pip install` path is verified.
- **The demo video is not included in the repository.** `docs/DEMO.md` contains the recording
  script.
