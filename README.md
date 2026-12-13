# OpsPilot

An autonomous product and engineering agent for operations teams. People describe a problem in
plain language. OpsPilot then:

- gathers context and classifies the request;
- investigates bugs against the systems it is authorised to read;
- proposes tested fixes as pull requests for an engineer to approve;
- turns feature asks into approved PRDs and tickets;
- surfaces conflicting requirements instead of overwriting them;
- keeps following up until the original requester confirms the problem is gone.

It ships with a sandbox collections service (dashboard, dialer, WhatsApp reminders, reports)
that contains planted defects, intentional restrictions and misconfigurations, so every workflow
can be exercised end to end.

## Quick start

Requires Python 3.10+.

```bash
pip install -r requirements.txt
cp .env.example .env          # optional; defaults work without it
python -m opspilot            # http://127.0.0.1:8000
```

Open the console, pick a user in the top-right switcher and start a case. Demo users:

| user | role |
|---|---|
| Priya Nair, Rahul Verma | requester |
| Meera Iyer | PM |
| Arjun Rao | engineer |
| Sara Khan | compliance |
| Platform Admin | admin |

Demo API keys are generated locally when the users are first created; no reusable demo keys are stored in the source files.

Without an LLM key, the platform runs on its deterministic decision policy. To use a model, set
`LLM_API_KEY`, and optionally `LLM_BASE_URL` and `LLM_MODEL`, in `.env`. Any OpenAI-compatible
chat-completions endpoint with tool calling works (OpenAI, Azure OpenAI, OpenRouter, Groq, vLLM,
Ollama).

### Deploy (free, Render)

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/Amarnath10i/opspilot)

[render.yaml](render.yaml) defines a free web service that runs the deterministic policy, so no API
key is needed. Free instances sleep after about 15 minutes idle, so the first request takes up to a
minute. Demo data resets when the instance restarts.

### Docker

```bash
docker compose up --build     # http://localhost:8000, data in the opspilot-data volume
```

### Scenario walkthrough in the terminal

```bash
python scripts/demo.py            # all five scenarios + extras
python scripts/demo.py 1 3 --trail   # selected scenarios with the full audit trail
```

### Tests and evaluation

```bash
python -m unittest discover -s tests -t .     # platform tests (31)
python evals/run_evals.py                     # 22 labelled cases -> evals/results/
python evals/run_evals.py --brain llm         # same cases against the configured model
```

## The five scenarios

| # | request | what OpsPilot does |
|---|---|---|
| 1 | "The collection dashboard is showing incorrect numbers." | Asks one targeted question, reproduces the 51,200 vs 45,500 gap, traces it to reversed payments being counted, fixes it in an isolated workspace (first attempt fails, revisited via rule BR-002), opens a PR, verifies after the engineer merges, and closes on the requester's confirmation |
| 2 | "We need AI to improve agent productivity." | Challenges the solution-first framing and the hearsay, establishes the bottleneck, baseline and target, drafts a PRD, gets PM approval, creates tickets |
| 3 | "Agents can't call after 7 PM, please fix." | Starts as a bug, then reclassifies to config/operational on evidence (config, API, compliance rule, superseded 2023 rule), explains, and routes the exception request to Compliance |
| 4 | Two stakeholders disagree on report downloads | Preserves the agreed decisions, raises named conflicts, and records the PM's resolution and rationale in the PRD history |
| 5 | A fix attempt fails | Rejects the hypothesis with the test evidence, forms a different one, recovers within budget, or escalates with a full dossier and the next hypothesis to try |

## How it works (short version)

A single agent loop picks **one tool per step** over a structured case memory. The tools are
scoped: state, conversation, read-only integrations, isolated sandbox writes, and proposals that
a human acts on. **No tool writes to production.** The only path into the deployed service is
an engineer-approved PR, which is merged, re-tested and reverted automatically on failure. Two
interchangeable brains drive the loop: an LLM, and a deterministic policy that is also the
fallback when the LLM fails. Everything is audited and persisted in SQLite.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for details.

## Configuration

| variable | default | meaning |
|---|---|---|
| `OPSPILOT_BRAIN` | `auto` | `auto` (LLM if a key is set), `llm` or `heuristic` |
| `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` | OpenAI / empty / `gpt-4o-mini` | model endpoint |
| `LLM_COST_IN_PER_1K` / `LLM_COST_OUT_PER_1K` | | USD per 1K tokens, for cost tracking |
| `OPSPILOT_AUTONOMY` | `propose_fix` | `investigate_only` disables all code changes |
| `OPSPILOT_DATA_DIR` | `./var` | database, deployed sandbox copy, fix workspaces |
| `OPSPILOT_TODAY` | real date | business date for relative dates (`2026-12-13` matches the seeded data) |
| `OPSPILOT_DEMO` | `1` | exposes the demo user switcher |

## Repository layout

```
opspilot/                  the platform (API, agent loop, brains, tools, PRDs, follow-ups, knowledge)
opspilot/web/              web console
sandbox/collections_app/   the service under investigation, with its own tests and planted conditions
knowledge_seed/            business rules, product docs, past bugs, PRDs, runbooks, service catalog
evals/                     labelled cases, harness and results
tests/                     platform tests
scripts/demo.py            terminal walkthrough of every scenario
docs/                      architecture, decisions, evaluation, limitations, demo script
```

## Deliverables

| deliverable | where |
|---|---|
| Deployable application | `python -m opspilot`, [render.yaml](render.yaml), [Dockerfile](Dockerfile), [docker-compose.yml](docker-compose.yml) |
| Source code with commit history | this repository |
| Architecture documentation | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) |
| Sandbox application | [sandbox/collections_app](sandbox/collections_app/README.md) |
| Evaluation framework and results | [evals/](evals/), [docs/EVALUATION.md](docs/EVALUATION.md) |
| Setup instructions | this README |
| Demo video script | [docs/DEMO.md](docs/DEMO.md) |
| Known limitations | [docs/LIMITATIONS.md](docs/LIMITATIONS.md) |
| Decision log | [docs/DECISION_LOG.md](docs/DECISION_LOG.md) |
