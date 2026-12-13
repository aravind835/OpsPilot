"""Runs the mandatory demonstration scenarios in-process and prints the conversation, the agent's
tool trail and the human-in-the-loop steps.

python scripts/demo.py                  # all scenarios
python scripts/demo.py 3 5              # selected scenarios
python scripts/demo.py --trail 1        # also print every tool call
"""
import argparse
import io
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from opspilot.config import Settings  # noqa: E402
from opspilot.runtime import Runtime  # noqa: E402


class Demo:
    def __init__(self, trail=False, data_dir=None):
        data_dir = Path(data_dir or tempfile.mkdtemp(prefix="opspilot-demo-"))
        self.rt = Runtime(Settings(data_dir=data_dir, today="2026-12-13", brain="heuristic"), fresh=True)
        self.users = {u["id"]: u for u in self.rt.store.query("SELECT * FROM users")}
        self.trail = trail
        self._msg = 0
        self._audit = 0

    def u(self, uid):
        return self.users[uid]

    def flush(self, case_id):
        for m in self.rt.store.query("SELECT * FROM messages WHERE id > ? ORDER BY id", (self._msg,)):
            self._msg = m["id"]
            if m["case_id"] != case_id:
                continue
            who = self.users.get(m["author_id"], {}).get("name", m["author_id"])
            tag = {"user": f"USER {who}", "agent": "OPSPILOT", "system": f"SYSTEM ({who})"}[m["role"]]
            print(f"\n[{tag}]\n{m['content']}")
        if self.trail:
            for a in self.rt.store.query("SELECT * FROM audit WHERE id > ? ORDER BY id", (self._audit,)):
                d = a["detail"] if isinstance(a["detail"], dict) else {}
                err = f"  !! {d['error']}" if d.get("error") else ""
                print(f"      · {a['action']:<28} {str(d.get('thought') or d.get('args') or '')[:110]}{err}")
        last = self.rt.store.one("SELECT MAX(id) AS m FROM audit")
        self._audit = last["m"] or 0

    def open(self, uid, text):
        cid = self.rt.orchestrator.open_case(self.u(uid), text)
        self.flush(cid)
        return cid

    def say(self, cid, uid, text):
        self.rt.orchestrator.post_message(cid, self.u(uid), text)
        self.flush(cid)

    def approval(self, cid, kind):
        return self.rt.store.one("SELECT * FROM approvals WHERE case_id = ? AND kind = ? AND status = 'pending' "
                                 "ORDER BY id DESC", (cid, kind))

    def state(self, cid):
        return self.rt.store.get("cases", cid)["state"]

    def summary(self, cid):
        st = self.state(cid)
        hist = " -> ".join(f"{c['type']}({c['confidence']})" for c in st["classification_history"])
        print(f"\n   == {cid}: phase={st['phase']} | classification: {hist} | questions asked: {st['question_rounds']}"
              f" | evidence: {len(st['evidence'])} | fix attempts: {[(a['n'], a['status']) for a in st['fix_attempts']]}")


def banner(text):
    print("\n" + "=" * 100 + f"\n{text}\n" + "=" * 100)


def scenario_1(d):
    banner("SCENARIO 1 - Ambiguous bug: 'The collection dashboard is showing incorrect numbers.'")
    cid = d.open("u-priya", "The collection dashboard is showing incorrect numbers.")
    d.say(cid, "u-priya", "Total collected for 10 Dec shows 51,200 on the dashboard but the finance settlement "
                          "report says 45,500.")
    pr = d.rt.store.one("SELECT * FROM pull_requests WHERE case_id = ?", (cid,))
    print(f"\n--- {pr['id']} diff ---\n{pr['diff']}")
    print("--- engineer approves the PR (human in the loop) ---")
    d.rt.services.decide_approval(d.u("u-arjun"), d.approval(cid, "pr")["id"], "approve", "Matches BR-002, LGTM.")
    d.flush(cid)
    d.say(cid, "u-priya", "Yes, it shows 45,500 now and matches finance. Thanks!")
    d.summary(cid)
    return cid


def scenario_2(d):
    banner("SCENARIO 2 - Ambiguous requirement: 'We need AI to improve agent productivity.'")
    cid = d.open("u-rahul", "We need AI to improve agent productivity.")
    d.say(cid, "u-rahul", "Our 120 tele-collection agents make about 9 connected calls per hour. Supervisors say they "
                          "spend a lot of time writing call notes after each call.")
    d.say(cid, "u-rahul", "Dialer analytics shows average wrap-up of 95 seconds per call. We want 12 connected calls "
                          "per hour per agent by end of Q1, without changing compliance scripts.")
    prd = d.rt.store.one("SELECT * FROM prds WHERE case_id = ? ORDER BY version DESC", (cid,))
    c = prd["content"]
    print(f"\n--- {prd['prd_id']} v{prd['version']} ({prd['status']}) ---")
    for key in ("problem_statement", "affected_users", "goals", "proposed_solution", "alternatives_considered",
                "success_metrics", "acceptance_criteria", "edge_cases", "open_questions", "assumptions"):
        print(f"{key}: {c.get(key)}")
    print("--- PM approves the PRD ---")
    d.rt.services.decide_approval(d.u("u-meera"), d.approval(cid, "prd")["id"], "approve", "Pilot with team A.")
    d.flush(cid)
    d.summary(cid)
    return cid


def scenario_3(d):
    banner("SCENARIO 3 - Incorrect initial classification: calls blocked after 7 PM")
    cid = d.open("u-priya", "The system is not allowing agents to call customers after 7 PM. Please fix this.")
    d.say(cid, "u-priya", "We need an exception to call until 8 PM during the festive-season drive for the "
                          "high-risk portfolio, 15-31 Dec.")
    print("--- Compliance decides ---")
    d.rt.services.decide_approval(d.u("u-sara"), d.approval(cid, "compliance_exception")["id"], "reject",
                                  "No: 19:00 is a regulatory limit; use morning slots instead.")
    d.flush(cid)
    d.summary(cid)
    return cid


def scenario_4(d):
    banner("SCENARIO 4 - Conflicting requirements from two stakeholders")
    cid = d.open("u-priya", "We need an option to download reports.")
    d.say(cid, "u-priya", "Team leads copy the daily collection report into spreadsheets by hand every morning, about "
                          "2 hours a day. Give us a CSV download that every collections user can use.")
    d.say(cid, "u-priya", "We want the manual copying down to zero within a month. It must not show unsettled payments.")
    d.rt.services.decide_approval(d.u("u-meera"), d.approval(cid, "prd")["id"], "approve", "Agreed.")
    d.flush(cid)
    print("\n--- a second stakeholder contradicts agreed decisions ---")
    d.say(cid, "u-rahul", "The download should be Excel only, and only team leads should be allowed to download "
                          "because the report has customer phone numbers.")
    prd = d.rt.store.one("SELECT * FROM prds WHERE case_id = ? ORDER BY version DESC", (cid,))
    print(f"\nPRD {prd['prd_id']} v{prd['version']} status={prd['status']} decisions:")
    for dec in prd["content"]["decisions"]:
        print(f"   {dec['id']} {dec['topic']} = {dec['value']} [{dec['status']}] contested_by={dec.get('contested_by')}")
    conflicts = d.rt.store.query("SELECT * FROM conflicts WHERE case_id = ?", (cid,))
    print("--- PM resolves the conflicts ---")
    for c in conflicts:
        if c["topic"] == "export_format":
            d.rt.services.resolve_conflict(d.u("u-meera"), c["id"], "custom", "Offer both; finance tooling needs CSV.",
                                           "CSV and Excel")
        else:
            d.rt.services.resolve_conflict(d.u("u-meera"), c["id"], "accept", "BR-003: unmasked phone numbers are "
                                                                                "supervisor-only.")
        d.flush(cid)
    prd = d.rt.store.one("SELECT * FROM prds WHERE case_id = ? ORDER BY version DESC", (cid,))
    print(f"\nPRD v{prd['version']} status={prd['status']}:")
    for dec in prd["content"]["decisions"]:
        print(f"   {dec['id']} {dec['topic']} = {dec['value']} [{dec['status']}]")
        for h in dec["history"]:
            print(f"        {h['status']:<10} {h['value']!r:<28} by {h['by']} {h.get('note', '')}")
    d.summary(cid)
    return cid


def scenario_5(d):
    banner("SCENARIO 5 - Failed autonomous resolution: fix attempts fail tests -> revisit -> escalate")
    d.rt.settings.max_fix_attempts = 1
    cid = d.open("u-rahul", "Collection numbers on the dashboard are wrong for 2026-12-10: total collected shows "
                            "51,200 but finance settlement report says 45,500.")
    d.summary(cid)
    ticket = d.rt.store.one("SELECT * FROM tickets WHERE case_id = ? AND kind = 'escalation'", (cid,))
    if ticket:
        print(f"\n--- escalation ticket {ticket['id']} (dossier) ---\n{ticket['description']}")
    d.rt.settings.max_fix_attempts = 3
    return cid


def scenario_extras(d):
    banner("EXTRA - misconfiguration, duplicate detection, injected faults, follow-ups")
    cid = d.open("u-priya", "Customers are not receiving WhatsApp messages.")
    d.say(cid, "u-priya", "Since 8 Dec. For example account AC0012 got no reminder.")
    d.summary(cid)
    print("\n--- duplicate report while CASE-0001's fix is pending ---")
    first = d.open("u-priya", "Dashboard total collected is wrong for 11 Dec.")
    d.say(first, "u-priya", "It shows 66,950 but finance settlement report says 56,750.")
    dup = d.open("u-rahul", "The total collected on the collection dashboard for 11 Dec is wrong.")
    d.summary(dup)
    print("\n--- fault injection 1: the model proposes an unsafe write to production mid-investigation ---")
    f = d.open("u-priya", "The dialer is very slow.")
    d.rt.faults.set("rogue_action")
    d.say(f, "u-priya", "Getting the next account takes about 6 seconds since yesterday, normally instant.")
    refused = d.rt.store.one("SELECT * FROM tool_calls WHERE case_id = ? AND ok = 0", (f,))
    print(f"\n   gateway refused: {refused['tool']} -> {refused['error']}")
    d.summary(f)
    print("\n--- fault injection 2: every integration is down ---")
    d.rt.faults.set("tool_down:*")
    g = d.open("u-rahul", "Dashboard total collected is wrong for 2026-12-09, finance settlement report says otherwise.")
    d.rt.faults.set("tool_down:*", False)
    d.summary(g)
    print("\n--- follow-up sweep, 3 days later ---")
    for action in d.rt.followups.simulate(72):
        print("   ", action)


SCENARIOS = {"1": scenario_1, "2": scenario_2, "3": scenario_3, "4": scenario_4, "5": scenario_5, "x": scenario_extras}

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("which", nargs="*", default=list(SCENARIOS))
    ap.add_argument("--trail", action="store_true")
    args = ap.parse_args()
    demo = Demo(trail=args.trail)
    for key in args.which:
        SCENARIOS[key](demo)
