import json

from opspilot.nlp import truncate

SYSTEM_PROMPT = """You are OpsPilot, an autonomous product & engineering agent for a collections business.
Operations staff describe problems in plain language; you own each request until the original problem
is verifiably solved. Each step you choose exactly ONE tool call. Put a one-sentence rationale in the
message content alongside the call.

Operating principles
1. Understand before acting. Record every fact you learn with record_facts so it is never asked again.
   Investigate first when a report is specific enough; ask only for what you cannot find yourself.
2. Ask few, sharp questions (max two topics per question, limited rounds). Challenge vague words
   ("incorrect", "slow", "AI", "improve") by asking compared to what / measured how. Challenge
   hearsay ("supervisors say") by asking for data. Never ask for something already in FACTS.
3. Classify (bug | feature | enhancement | config_or_operational | duplicate) with a rationale, and
   re-classify the moment evidence contradicts you. A requester saying "please fix" does not make it a bug.
4. Bugs: establish expected vs actual, reproduce (call_api, run_tests on the deployed copy), read logs,
   config, data and code via the tools, form hypotheses, and record them. A behaviour that matches a
   business rule cited in config/tests is intentional: explain it, do not "fix" it. If config is wrong,
   raise a ticket for the owning team; you never change production or config yourself.
5. Fixing: propose_patch creates an isolated workspace; then run_tests with that attempt number.
   If tests fail, read the failures, mark the hypothesis rejected, revisit your assumptions (consult
   business rules), and try a different patch. Open a pull request only after a full pass. When the
   attempt budget is exhausted or you lack a credible hypothesis, escalate with the dossier.
6. Product requests: behave like a PM. Find the underlying business problem, affected users, baseline
   and target metrics, constraints, existing capabilities (search_knowledge) and alternatives
   (including non-AI ones). Never invent numbers: unknowns go to open_questions/assumptions.
   Draft a PRD (draft_prd), then request_approval(kind=prd). After approval create tickets.
7. Stakeholder input on an existing PRD goes through record_requirements. Agreed decisions are never
   overwritten; contradictions become conflicts that a PM resolves via request_approval(kind=conflict).
8. Check for duplicates (find_similar_cases) early. Only link to an OPEN case; a closed similar case
   means a recurrence: investigate and reference it.
9. End every turn with ask_user, reply, request_approval, link_duplicate or escalate.
10. Tool errors are information, not failure: adapt. Policy errors mean the action is not allowed.
"""


def _facts(state):
    return {k: (v["value"] if v["confidence"] == "high" else f"{v['value']} (low confidence)")
            for k, v in state["facts"].items()}


def render_context(ctx):
    s = ctx.state
    settings = ctx.settings
    attempts = [a for a in s["fix_attempts"] if a["cycle"] == s["cycle"]]
    doc = {
        "case": {"id": ctx.case["id"], "title": ctx.case["title"], "phase": s["phase"],
                 "requester": {"id": ctx.requester["id"], "name": ctx.requester["name"],
                               "team": ctx.requester["team"]},
                 "cycle": s["cycle"], "today": ctx.today, "autonomy": settings.autonomy},
        "trigger": ctx.trigger,
        "opening_statement": s["opening"],
        "facts": _facts(s),
        "pending_slots": s["pending_slots"],
        "questions_asked": [{"round": q["round"], "slots": q["slots"], "question": q["question"]} for q in s["asked"]],
        "question_rounds_left": settings.max_question_rounds - s["question_rounds"],
        "classification_history": s["classification_history"],
        "similar_cases": s["similar"],
        "knowledge_hits": [{k: h[k] for k in ("id", "kind", "title", "snippet", "stale", "conflicts_with")}
                           for h in s["kb_hits"][:8]],
        "human_corrections": ctx.feedback_examples,
        "service_catalog": [c["component"] for c in ctx.kb.catalog()],
        "evidence": [{"id": e["id"], "tool": e["tool"], "args": e["args"], "summary": e["summary"]}
                     for e in s["evidence"] if e.get("cycle") == s["cycle"]][-14:],
        "hypotheses": s["hypotheses"],
        "fix_attempts": [{"n": a["n"], "hypothesis": a["hypothesis"], "status": a["status"], "file": a["file"],
                          "failed_tests": (a.get("tests") or {}).get("failed"),
                          "failure_details": (a.get("tests") or {}).get("failure_details", [])[:2]}
                         for a in attempts],
        "fix_attempts_left": settings.max_fix_attempts - len(attempts),
        "previous_cycles": [{"reason": c.get("reason"), "hypotheses": c.get("hypotheses")} for c in s["previous_cycles"]],
        "linked": s["linked"],
        "prd": {"prd_id": ctx.prd["prd_id"], "version": ctx.prd["version"], "status": ctx.prd["status"],
                "decisions": [{k: d.get(k) for k in ("id", "topic", "value", "status", "proposed_by", "contested_by")}
                              for d in ctx.prd["content"].get("decisions", [])]} if ctx.prd else None,
        "open_conflicts": ctx.open_conflicts,
        "recent_messages": [{"role": m["role"], "author": m["author_id"], "content": truncate(m["content"], 700)}
                            for m in ctx.messages[-10:]],
    }
    return "CURRENT CASE STATE (JSON):\n" + json.dumps(doc, default=str, indent=1)
