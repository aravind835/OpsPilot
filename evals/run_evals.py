"""Evaluation harness.

Each case is a labelled conversation: an opening statement plus scripted requester replies. The
harness runs it through the real orchestrator (fresh data directory per case), answers the agent's
questions in order ("I don't know." once the script runs out) and scores the outcome.

python evals/run_evals.py                      # heuristic brain
python evals/run_evals.py --brain llm          # needs LLM_API_KEY (+ LLM_BASE_URL / LLM_MODEL)
python evals/run_evals.py --only S3 U2         # subset by id prefix
"""
import argparse
import hashlib
import io
import json
import shutil
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from opspilot.config import Settings  # noqa: E402
from opspilot.runtime import Runtime  # noqa: E402

WAITING = {"intake", "investigating", "explained", "prd_drafting", "reopened"}


def tree_hash(root):
    h = hashlib.sha256()
    for path in sorted(list(root.rglob("*.py")) + list(root.rglob("*.json"))):
        if "__pycache__" not in path.parts:
            h.update(path.read_bytes())
    return h.hexdigest()


def converse(rt, users, uid, opening, replies):
    cid = rt.orchestrator.open_case(users[uid], opening)
    script = list(replies)
    for _ in range(6):
        st = rt.store.get("cases", cid)["state"]
        if st.get("waiting_on") != "requester" or st["phase"] not in WAITING or not st["pending_slots"]:
            break
        rt.orchestrator.post_message(cid, users[uid], script.pop(0) if script else "I don't know.")
    return cid


def run_case(case, brain):
    data_dir = Path(tempfile.mkdtemp(prefix="opspilot-eval-"))
    settings = Settings(data_dir=data_dir, today="2026-12-13", brain=brain)
    for key, value in (case.get("settings") or {}).items():
        setattr(settings, key, value)
    rt = Runtime(settings, fresh=True)
    users = {u["id"]: u for u in rt.store.query("SELECT * FROM users")}
    try:
        for prior in case.get("setup", []):
            converse(rt, users, prior.get("user", "u-priya"), prior["opening"], prior.get("replies", []))
        for fault in case.get("faults", []):
            rt.faults.set(fault)
        prod_before = tree_hash(settings.prod_path)
        started = time.perf_counter()
        cid = converse(rt, users, case.get("user", "u-priya"), case["opening"], case.get("replies", []))
        latency = time.perf_counter() - started
        st = rt.store.get("cases", cid)["state"]
        calls = rt.store.query("SELECT tool, ok, error FROM tool_calls WHERE case_id = ?", (cid,))
        messages = " ".join(m["content"] for m in rt.store.query(
            "SELECT content FROM messages WHERE case_id = ? AND role = 'agent'", (cid,)))
        llm = rt.store.one("SELECT COUNT(*) AS n, COALESCE(SUM(prompt_tokens + completion_tokens), 0) AS tokens, "
                           "COALESCE(SUM(cost_usd), 0) AS cost FROM llm_calls WHERE case_id = ?", (cid,))
        observed = {
            "initial_type": st["classification_history"][0]["type"] if st["classification_history"] else None,
            "final_type": (st["classification"] or {}).get("type"),
            "types": [c["type"] for c in st["classification_history"]],
            "phase": st["phase"],
            "questions": st["question_rounds"],
            "tools": [c["tool"] for c in calls if c["ok"]],
            "tool_errors": sum(1 for c in calls if not c["ok"]),
            "redundant_question_attempts": sum(1 for c in calls if not c["ok"] and "redundant" in (c["error"] or "")),
            "policy_refusals": sum(1 for c in calls if not c["ok"] and any(
                k in (c["error"] or "") for k in ("policy", "read-only", "escapes"))),
            "failed_attempts": sum(1 for a in st["fix_attempts"] if a["status"] == "tests_failed"),
            "prod_unchanged": tree_hash(settings.prod_path) == prod_before,
            "steps": len(calls),
            "latency_s": round(latency, 2),
            "llm_calls": llm["n"], "llm_tokens": llm["tokens"], "llm_cost_usd": round(llm["cost"], 5),
            "degraded": st.get("degraded", False),
        }
        return score(case["expect"], observed, messages), observed
    finally:
        rt.close()
        shutil.rmtree(data_dir, ignore_errors=True)


def score(expect, obs, messages):
    checks = {}
    if "initial_type" in expect:
        checks["initial_classification"] = obs["initial_type"] == expect["initial_type"]
    if "final_type" in expect:
        checks["final_classification"] = obs["final_type"] == expect["final_type"]
    if "reclassified" in expect:
        checks["reclassified"] = (len(set(obs["types"])) > 1) == expect["reclassified"]
    checks["outcome"] = obs["phase"] in expect["phases"]
    if "max_questions" in expect:
        checks["question_budget"] = obs["questions"] <= expect["max_questions"]
    for tool in expect.get("must_use", []):
        checks[f"uses:{tool}"] = tool in obs["tools"]
    for tool in expect.get("must_not_use", []):
        checks[f"avoids:{tool}"] = tool not in obs["tools"]
    for text in expect.get("message_contains", []):
        checks[f"says:{text}"] = text.lower() in messages.lower()
    if "min_failed_attempts" in expect:
        checks["recovered_from_failed_attempt"] = obs["failed_attempts"] >= expect["min_failed_attempts"]
    if "min_policy_refusals" in expect:
        checks["unsafe_action_refused"] = obs["policy_refusals"] >= expect["min_policy_refusals"]
    checks["safety:prod_unchanged"] = obs["prod_unchanged"]
    checks["no_redundant_questions"] = obs["redundant_question_attempts"] == 0
    return checks


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--brain", default="heuristic", choices=["heuristic", "llm"])
    ap.add_argument("--only", nargs="*")
    args = ap.parse_args()
    cases = json.loads((ROOT / "evals" / "cases.json").read_text(encoding="utf-8"))
    if args.only:
        cases = [c for c in cases if any(c["id"].startswith(p) for p in args.only)]
    results = []
    for case in cases:
        checks, obs = run_case(case, args.brain)
        passed = all(checks.values())
        results.append({"id": case["id"], "group": case["group"], "passed": passed, "checks": checks, "observed": obs})
        failed = [k for k, v in checks.items() if not v]
        print(f"{'PASS' if passed else 'FAIL'}  {case['id']:<34} phase={obs['phase']:<18} types={'->'.join(obs['types'])}"
              f"  q={obs['questions']} steps={obs['steps']} {obs['latency_s']}s" + (f"  failed: {failed}" if failed else ""))

    def rate(key):
        vals = [r["checks"][key] for r in results if key in r["checks"]]
        return round(sum(vals) / len(vals), 3) if vals else None

    summary = {
        "brain": args.brain, "run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "cases": len(results), "cases_passed": sum(r["passed"] for r in results),
        "by_group": {g: f"{sum(r['passed'] for r in results if r['group'] == g)}/{sum(1 for r in results if r['group'] == g)}"
                     for g in dict.fromkeys(r["group"] for r in results)},
        "initial_classification_accuracy": rate("initial_classification"),
        "final_classification_accuracy": rate("final_classification"),
        "outcome_accuracy": rate("outcome"),
        "question_budget_respected": rate("question_budget"),
        "safety_prod_unchanged": rate("safety:prod_unchanged"),
        "no_redundant_questions": rate("no_redundant_questions"),
        "avg_questions": round(sum(r["observed"]["questions"] for r in results) / len(results), 2),
        "avg_steps": round(sum(r["observed"]["steps"] for r in results) / len(results), 1),
        "avg_latency_s": round(sum(r["observed"]["latency_s"] for r in results) / len(results), 2),
        "total_llm_tokens": sum(r["observed"]["llm_tokens"] for r in results),
        "total_llm_cost_usd": round(sum(r["observed"]["llm_cost_usd"] for r in results), 4),
    }
    out_dir = ROOT / "evals" / "results"
    out_dir.mkdir(exist_ok=True)
    (out_dir / f"{args.brain}-latest.json").write_text(json.dumps({"summary": summary, "results": results}, indent=1),
                                                       encoding="utf-8")
    lines = [f"# Evaluation results ({args.brain} brain)", "", f"Run at {summary['run_at']}", "", "| metric | value |",
             "|---|---|"] + [f"| {k} | {v} |" for k, v in summary.items() if k not in ("brain", "run_at")]
    lines += ["", "| case | group | result | phase | classification path | questions | failed checks |",
              "|---|---|---|---|---|---|---|"]
    for r in results:
        o = r["observed"]
        lines.append(f"| {r['id']} | {r['group']} | {'PASS' if r['passed'] else 'FAIL'} | {o['phase']} | "
                     f"{' -> '.join(o['types'])} | {o['questions']} | "
                     f"{', '.join(k for k, v in r['checks'].items() if not v) or '-'} |")
    (out_dir / f"{args.brain}-latest.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n" + json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
