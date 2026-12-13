"""Deterministic decision-maker.

It reads the same case state and chooses among the same tools as the LLM brain, using explicit
signals (lexicons, extracted entities, evidence) instead of a language model. It exists so the
platform runs offline, in CI and in evaluations with reproducible results, and it is the fallback
when the LLM is unavailable or over budget. It is intentionally conservative: when its signals run
out it escalates rather than guessing.
"""
import itertools
import json
import re

from opspilot.agent.state import current_attempts, evidence_of, fact
from opspilot.brains import playbooks as pb
from opspilot.brains.base import Action, Brain
from opspilot.nlp import error_codes, kv_pairs, parse_amounts, parse_dates, parse_times, today_from

A = Action
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TIME_RE = re.compile(r"^\d{2}:\d{2}$")
NEGATIVE = re.compile(r"\b(still|again|not (fixed|working|correct|resolved|matching|right)|doesn'?t (work|match)|"
                      r"didn'?t (work|help|fix)|same (issue|problem)|wrong|incorrect|no\b)", re.I)
POSITIVE = re.compile(r"\b(yes|works|working|fixed|correct|matches|resolved|looks good|thanks|thank you|confirmed)\b", re.I)


def _score(text, lexicon):
    hits = [(p, w) for p, w in lexicon if re.search(p, text, re.I)]
    return sum(w for _, w in hits), [re.search(p, text, re.I).group(0) for p, _ in hits]


def symptom_category(text):
    for name, pattern in pb.SYMPTOMS:
        if re.search(pattern, text, re.I):
            return name
    return "other"


# ----------------------------------------------------------------------------- extraction
def extract_facts(ctx, text):
    s = ctx.state
    known = s["facts"]
    today = today_from(ctx.today)
    out = {}
    low = text.lower()

    comp = ctx.kb.find_component(text)
    if comp and ("component" not in known or known["component"]["confidence"] == "low"):
        out["component"] = comp["component"]
    dates = parse_dates(text, today)
    if dates:
        out["date"] = dates[0]
        if len(dates) > 1:
            out["date_range"] = dates
    times = parse_times(text)
    if times:
        out["time_of_day"] = times[0]
    codes = error_codes(text)
    if codes:
        out["error_code"] = codes[0]
    m = re.search(r"(total collected|collected amount|collection amount|total collection|payment count|"
                  r"number of payments|collection total)", low)
    if m:
        out["metric"] = m.group(1)
    m = re.search(r"(finance (?:settlement )?report|finance team|settlement report|bank statement|ledger|tally|"
                  r"excel sheet|our sheet)", low)
    if m:
        out["reference_source"] = m.group(1)
    for value, before in parse_amounts(text):
        if re.search(r"(expect|should|finance|settle|bank|ledger|tally|real|actually)", before[-45:]):
            out.setdefault("expected_value", value)
        elif re.search(r"(show|display|dashboard|seeing|reads|getting|says)", before[-45:]):
            out.setdefault("actual_value", value)
    m = re.search(r"\bsince\s+([^.,;]+)", text, re.I) or re.search(r"\b(?:started|began)\s+([^.,;]+)", text, re.I)
    if m:
        out["since"] = m.group(1).strip()
    m = re.search(r"\b(AC\d{4}|P\d{5}|customer\s+\d{3,})\b", text)
    if m:
        out["example"] = m.group(1)

    # product signals
    product_slots = set(pb.PRODUCT_SLOTS["feature"] + pb.PRODUCT_SLOTS["enhancement"] + ["evidence"])
    product_context = bool(product_slots & set(s["pending_slots"])) or \
        (s["classification"] or {}).get("type") in ("feature", "enhancement")
    m = re.search(r"\b(\d[\d,]*\s+(?:[\w-]+\s){0,2}(?:agents|collectors|callers|team leads|supervisors|managers|users))\b", text, re.I) \
        or (product_context and re.search(r"\b((?:all\s+|our\s+)?(?:[\w-]+\s)?(?:agents|collectors|callers|team leads|"
                                          r"supervisors|managers))\b", text, re.I))
    if m:
        out["affected_users"] = m.group(1)
    if product_context:
        _extract_product(text, low, known, out)

    # an answer to a pending question fills the slot even when no pattern matched
    for slot in s["pending_slots"]:
        if slot not in out and slot not in known:
            out[slot] = {"value": text.strip()[:400], "confidence": "low"}
    # remember earlier answers: a confident fact only changes when the user signals a correction
    correcting = re.search(r"\b(actually|correction|sorry|i meant|instead|changed|update:)\b", low)
    for key in list(out):
        if key.startswith("_") or key not in known:
            continue
        if known[key]["value"] == out[key] or (known[key]["confidence"] == "high" and not correcting
                                               and key not in s["pending_slots"]):
            del out[key]
    return out


def _extract_product(text, low, known, out):
    m = re.search(r"(\d+(?:\.\d+)?\s*(?:connected\s+)?(?:calls|ptps?|promises|payments|accounts|contacts)\s*"
                  r"(?:per|an|a|/)\s*(?:hour|day|agent|shift))", text, re.I)
    if m:
        target_ctx = text[max(0, m.start() - 30):m.start()].lower()
        if re.search(r"want|target|goal|reach|get to|increase to", target_ctx):
            pass
        else:
            out["baseline_metric"] = m.group(1)
    m = re.search(r"(?:spend|spending|spent|waste|wasting|lose|losing)\s+(?:a lot of |too much |most of their |"
                  r"significant |about \w+ )?(?:time|hours?|minutes?)\s+(?:on\s+|in\s+|with\s+)?([^.;]+)", text, re.I)
    if m:
        out["bottleneck"] = m.group(1).strip()
    m = re.search(r"((?:copy|copying|manually|by hand|re-?typ)[^.;]*)", text, re.I)
    if m:
        out["current_workaround"] = m.group(1).strip()
    m = re.search(r"((?:[\w-]+\s){0,2}(?:analytics|data|logs|time study|survey|report)\s+(?:shows?|says|indicates?)[^.;]*)", text, re.I)
    if m:
        out["evidence"] = m.group(1).strip()
    m = re.search(r"\b(?:we want|target is|goal is|aim is|we aim|success is|success would be)\s+(?:to\s+(?:reach|get to|hit)\s+)?([^.;]{8,})", text, re.I)
    if m:
        out["target_outcome"] = re.split(r",?\s+(?:without|but|while)\b", m.group(1).strip())[0]
    m = re.search(r"((?:without|must not|mustn't|cannot|can't|should not|no changes? to)\s[^.;]*)", text, re.I)
    if m and not re.search(r"(can't|cannot)\s+(call|see|send|download)", m.group(1), re.I):
        out["constraints"] = m.group(1).strip()
    m = re.search(r"(?:problem is|issue is|because)\s+([^.;]+)", text, re.I)
    if m and "business_problem" not in known:
        out["business_problem"] = m.group(1).strip()
    hearsay = re.search(r"[^.]*\b(say|says|said|feel|feels|think|thinks|believe|probably|maybe|i guess|"
                        r"apparently)\b[^.]*", text, re.I)
    if hearsay and "evidence" not in out and "evidence" not in known:
        out["_hearsay"] = hearsay.group(0).strip()


def extract_requirements(text):
    items = []
    for topic, regex in pb.REQUIREMENT_TOPICS:
        m = regex.search(text)
        if not m:
            continue
        if topic == "export_format":
            value = {"xlsx": "Excel"}.get(m.group(1).lower(), m.group(1).upper() if m.group(1).lower() in ("csv", "pdf")
                                          else m.group(1).capitalize())
        elif topic == "access_scope":
            who = m.group(2).lower()
            who = who if who.endswith("s") else who + "s"
            value = f"{who} only" if m.group(1).lower() == "only" else f"all {who}"
        else:
            value = m.group(1).lower()
        sentence = next((s for s in re.split(r"(?<=[.!?])\s+", text) if m.group(0) in s), text)
        items.append({"topic": topic, "value": value, "statement": sentence.strip()})
    return items


# ----------------------------------------------------------------------------- classification
def classify_request(ctx, text):
    if ctx.feedback_examples and ctx.feedback_examples[0]["score"] >= 0.5:
        fb = ctx.feedback_examples[0]
        return {"type": fb["label"], "confidence": 0.8,
                "rationale": f"A reviewer corrected a very similar earlier request to '{fb['label']}' "
                             f"({fb['note']}); following that precedent."}
    bug, bug_hits = _score(text, pb.BUG_WORDS)
    feat, feat_hits = _score(text, pb.FEATURE_WORDS)
    cfg, cfg_hits = _score(text, pb.CONFIG_WORDS)
    enh, enh_hits = 0.0, []
    # "enhancement" means the request itself names an existing capability, not a later answer
    entry = ctx.kb.find_component(ctx.state["opening"])
    comp = entry["component"] if entry else None
    if comp and feat > 0 and feat >= bug:
        extra, enh_hits = _score(text, pb.ENHANCEMENT_WORDS)
        enh, feat = feat + extra, feat * 0.6
    scores = {"bug": bug, "feature": feat, "enhancement": enh, "config_or_operational": cfg}
    best = max(scores, key=scores.get)
    if scores[best] == 0:
        return {"type": "bug", "confidence": 0.3,
                "rationale": "No clear signal yet; treating as a possible defect until I learn more."}
    conf = max(0.3, min(0.9, scores[best] / (sum(scores.values()) + 1.5)))
    reasons = {
        "bug": f"describes existing behaviour as wrong ({', '.join(bug_hits)})",
        "feature": f"asks for a capability that does not exist today ({', '.join(feat_hits)})",
        "enhancement": f"asks to extend an existing capability ({comp}; {', '.join(enh_hits + feat_hits) or 'request wording'})",
        "config_or_operational": f"describes something being blocked/limited ({', '.join(cfg_hits)})",
    }
    rationale = "The request " + reasons[best] + "."
    runner_up = sorted(scores, key=scores.get, reverse=True)[1]
    if scores[runner_up] > 0 and scores[runner_up] >= 0.6 * scores[best]:
        rationale += (f" It could also be {runner_up.replace('_', ' ')} because it {reasons[runner_up]}; "
                      f"confidence is low and I will revisit this once I have evidence.")
    return {"type": best, "confidence": round(conf, 2), "rationale": rationale}


# ----------------------------------------------------------------------------- analysis helpers
def resolve_params(api, state):
    if not api:
        return None
    params = {}
    for name, slot in (api.get("params") or {}).items():
        value = fact(state, slot)
        if value is None or (slot == "date" and not DATE_RE.match(str(value))) or \
                (slot == "time_of_day" and not TIME_RE.match(str(value))):
            return None
        params[name] = value
    return params


def referenced_rules(state):
    blob = json.dumps([e["data"] for e in state["evidence"] if e.get("cycle") == state["cycle"]
                       and e["tool"] in ("read_config", "read_logs", "call_api")], default=str)
    return sorted(set(re.findall(r"\bBR-\d{3}\b", blob)))


def _flatten(obj, prefix=""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _flatten(v, f"{prefix}.{k}" if prefix else k)
    else:
        yield prefix, obj


def config_issues(state, cfgs, logs):
    entities = set()
    for line in (logs["data"]["sample"] if logs else []):
        for key, value in kv_pairs(line).items():
            if key not in ("agent", "account", "local_time", "amount", "payment_id", "day") and len(value) > 3:
                entities.add(value)
    issues = []
    for cfg in cfgs:
        for path, value in _flatten(cfg["data"]):
            if any(ent in path for ent in entities) and \
                    (value is False or re.search(r"PENDING|DISABLED|REJECTED|INACTIVE|PAUSED", str(value))):
                issues.append(f"{cfg['args']['path']}: {path} = {value}")
    return issues


def analyze(ctx, comp, category="other"):
    s = ctx.state
    logs = evidence_of(s, "read_logs")
    cfgs = [e for e in s["evidence"] if e["tool"] == "read_config" and e.get("cycle") == s["cycle"]]
    api, ref = comp.get("api"), comp.get("reference_api")
    api_ev = evidence_of(s, "call_api", endpoint=api["name"]) if api else None
    ref_ev = evidence_of(s, "call_api", endpoint=ref["name"]) if ref else None
    tests_ev = next((e for e in reversed(s["evidence"]) if e["tool"] == "run_tests" and e.get("cycle") == s["cycle"]
                     and e["args"].get("attempt") is None), None)
    codes = (logs["data"]["codes"] if logs else {}) or {}
    blocking = {c: n for c, n in codes.items() if c.split("=")[0] in ("reason", "error")}
    api_blocked = bool(api_ev and isinstance(api_ev["data"], dict) and api_ev["data"].get("allowed") is False)

    if category == "performance":
        lines = [l for l in (logs["data"]["sample"] if logs else []) if re.search(r"latency|p95|timeout|slow", l, re.I)]
        return {"kind": "performance", "signals": lines, "tests": tests_ev}
    # a block/refusal only explains the report when the report is about something being blocked or not arriving
    if cfgs and (api_blocked or blocking) and category in ("restriction", "delivery", "failure", "other"):
        rules =[r for r in (ctx.kb.rule(x) for x in referenced_rules(s)) if r]
        if rules:
            return {"kind": "intentional_restriction", "rule": rules[0], "codes": blocking, "logs": logs,
                    "api": api_ev, "tests": tests_ev, "configs": cfgs}
        issues = config_issues(s, cfgs, logs)
        if issues:
            return {"kind": "misconfiguration", "issues": issues, "codes": blocking, "logs": logs, "api": api_ev}
    if api_ev and ref_ev:
        a, r = api_ev["data"].get(api.get("field")), ref_ev["data"].get(ref.get("field"))
        if isinstance(a, (int, float)) and isinstance(r, (int, float)):
            if abs(a - r) > 0.005:
                return {"kind": "code_defect", "actual": a, "reference": r, "discrepancy": round(a - r, 2),
                        "tests": tests_ev}
            if not (tests_ev and not tests_ev["data"]["passed"]):
                return {"kind": "no_discrepancy", "actual": a, "reference": r}
    if tests_ev and not tests_ev["data"]["passed"]:
        return {"kind": "code_defect", "tests": tests_ev, "discrepancy": None}
    return {"kind": "inconclusive", "codes": codes}


def add_sql_filter(src, table, condition):
    if not src or not table:
        return None
    pattern = re.compile(r'(["\'])(SELECT[^"\']*\bFROM\s+' + re.escape(table) + r'\s+WHERE\s+[^"\']*?)(\1)', re.I)
    matches = list(pattern.finditer(src))
    if len(matches) != 1:
        return None
    m = matches[0]
    return m.group(0), f"{m.group(1)}{m.group(2)} AND {condition}{m.group(3)}"


def smallest_subset(groups, target):
    keys = list(groups)
    for size in range(1, len(keys)):
        for combo in itertools.combinations(keys, size):
            if abs(sum(groups[k] for k in combo) - target) < 0.01:
                return list(combo)
    return None


def statuses_from_rule(text):
    for sentence in re.split(r"(?<=[.;])\s+", text):
        if re.search(r"\bonly\b", sentence, re.I):
            found = [t for t in re.findall(r"\b[A-Z]{4,}\b", sentence) if t not in ("RBI",)]
            if found:
                return found
    return []


# ----------------------------------------------------------------------------- the policy
class HeuristicBrain(Brain):
    name = "heuristic"

    # -- scratchpad helpers
    @staticmethod
    def _used(ctx, tool):
        return any(p["tool"] == tool and p["ok"] for p in ctx.scratchpad)

    @staticmethod
    def _failed(ctx, tool):
        return any(p["tool"] == tool and not p["ok"] for p in ctx.scratchpad)

    @staticmethod
    def _results(ctx, tool):
        return [p["result"] for p in ctx.scratchpad if p["tool"] == tool and p["ok"]]

    def _can_ask(self, ctx):
        return ctx.state["question_rounds"] < ctx.settings.max_question_rounds and not self._failed(ctx, "ask_user")

    def _component(self, ctx):
        name = fact(ctx.state, "component")
        return ctx.kb.component(name) if name else None

    def _ctype(self, ctx):
        c = ctx.state["classification"]
        return c["type"] if c else None

    # -- entry point
    def next_action(self, ctx):
        s = ctx.state
        failures = [p for p in ctx.scratchpad if not p["ok"]]
        if len(failures) >= 4:
            return self._escalate(ctx, "several of my tools failed in a row (" +
                                  "; ".join(f"{p['tool']}: {p['error']}" for p in failures[-3:]) + ").")
        if ctx.trigger["type"] == "event":
            return self._on_event(ctx)
        text = ctx.trigger.get("text") or ""

        if not self._used(ctx, "record_facts") and not self._failed(ctx, "record_facts"):
            facts = extract_facts(ctx, text)
            if facts:
                return A("record_facts", {"facts": facts}, "Capture what was just said so it is never asked again.")

        reqs = extract_requirements(text)
        if reqs and self._ctype(ctx) in ("feature", "enhancement") and not self._used(ctx, "record_requirements") \
                and not self._failed(ctx, "record_requirements"):
            return A("record_requirements", {"items": reqs},
                     "Stakeholder stated concrete requirements; check them against the PRD's decisions.")
        rr = (self._results(ctx, "record_requirements") or [None])[-1]
        if rr and rr.get("conflicts") and not self._used(ctx, "request_approval") \
                and not self._failed(ctx, "request_approval"):
            return A("request_approval", {"kind": "conflict", "summary": self._conflict_summary(ctx)},
                     "New input contradicts agreed/other stakeholders' decisions; a PM must decide, I will not overwrite.")
        if rr and (rr.get("added") or rr.get("updated")) and ctx.prd and ctx.prd["status"] == "amended" \
                and not self._used(ctx, "request_approval") and not self._failed(ctx, "request_approval"):
            return A("request_approval", {"kind": "prd", "summary": f"{ctx.prd['prd_id']} was amended after approval "
                                                                     f"with new stakeholder requirements "
                                                                     f"({', '.join(rr.get('added', []) + rr.get('updated', []))}); "
                                                                     f"please re-approve.\n" + self._prd_summary(ctx)},
                     "Additions to an approved PRD need re-approval.")

        # route on the phase the turn started in; tools called during this turn move the phase on
        phase = ctx.trigger.get("phase_at_start") or s["phase"]
        if phase == "awaiting_validation":
            return self._validation(ctx, text)
        if phase == "explained":
            return self._after_explanation(ctx, text)
        if phase == "closed":
            if NEGATIVE.search(text) and not self._used(ctx, "reopen_case"):
                return A("reopen_case", {"reason": text}, "Requester reports the problem is back after closure.")
            if not self._used(ctx, "reopen_case"):
                return A("reply", {"message": "This case is closed. If the problem has come back, tell me what you "
                                              "are seeing and I'll reopen it."}, "Closed case; nothing to do.")
        if phase in ("escalated", "pr_review", "awaiting_approval", "in_delivery", "duplicate"):
            return self._status_reply(ctx, text)

        # intake / investigating / fixing / prd_drafting / reopened
        if not s["dup_checked"] and not self._failed(ctx, "find_similar_cases"):
            return A("find_similar_cases", {"query": s["opening"] if text == s["opening"] else f"{s['opening']} {text}"},
                     "Check whether this was already reported before investing effort.")
        dup = self._duplicate_candidate(ctx)
        if dup:
            if self._ctype(ctx) != "duplicate":
                return A("classify", {"type": "duplicate", "confidence": min(0.95, dup["score"] + 0.2),
                                      "rationale": f"Same component and date as open case {dup['id']} "
                                                   f"(similarity {dup['score']})."},
                         "Strong match with an open case.")
            return A("link_duplicate", {"case_id": dup["id"],
                                        "rationale": "It concerns the same component and the same date."},
                     "Link to the open case instead of duplicating work.")
        if not s["kb_queries"] and not self._failed(ctx, "search_knowledge"):
            return A("search_knowledge", {"query": f"{s['opening']} {fact(s, 'component') or ''}"},
                     "Look for rules, docs and past fixes related to this request.")
        if s["phase"] in ("intake", "reopened") and not self._used(ctx, "classify"):
            decision = classify_request(ctx, f"{s['opening']} {text if s['turn'] > 1 else ''}")
            cur = s["classification"]
            if cur is None or (decision["type"] != cur["type"] and cur["type"] != "duplicate"):
                return A("classify", decision, "Initial / revised classification from the request wording.")
        if self._ctype(ctx) in ("bug", "config_or_operational", "duplicate"):
            return self._bug(ctx)
        return self._product(ctx)

    # -- bug / config path
    def _bug(self, ctx):
        s = ctx.state
        comp = self._component(ctx)
        category = symptom_category(s["opening"])
        asked = {x for q in s["asked"] for x in q["slots"]}
        missing = [m for m in self._missing_bug_slots(s, comp, category) if m not in asked]
        if missing and s["phase"] in ("intake", "reopened") and self._can_ask(ctx):
            return self._ask(ctx, missing[:3], category)
        return self._investigate(ctx, comp, category)

    def _missing_bug_slots(self, s, comp, category):
        if not comp:
            return ["component"]
        missing = [x for x in pb.BUG_SLOTS.get(category, []) if x not in s["facts"]]
        if "expected_value" in missing and "reference_source" in s["facts"]:
            missing.remove("expected_value")
        if category in ("restriction", "data_mismatch", "failure", "other"):
            for slot in ((comp.get("api") or {}).get("params") or {}).values():
                if slot not in s["facts"] and slot not in missing:
                    missing.append(slot)
        return missing

    def _ask(self, ctx, slots, category):
        s = ctx.state
        intro = {
            "data_mismatch": "I'll check this against the source data and the finance records. So I compare the right numbers:",
            "delivery": "I'll trace this through the message logs and configuration. Two details will narrow it down:",
            "performance": "I'll look at latency logs and recent changes. To measure the right thing:",
            "failure": "I'll investigate the logs and reproduce it. To do that I need:",
            "restriction": "I'll check the rules and configuration behind this. One detail first:",
        }.get(category, "To investigate this properly I need a bit more detail:")
        questions = [pb.QUESTIONS[x] for x in slots if x in pb.QUESTIONS]
        body = "\n".join(f"{i}. {q}" for i, q in enumerate(questions, start=1))
        return A("ask_user", {"question": f"{intro}\n{body}", "slots": slots,
                              "reason": f"needed to scope the investigation ({category})"},
                 "These facts are not in the report and I cannot infer them from data yet.")

    def _investigate(self, ctx, comp, category="other"):
        s = ctx.state
        if comp is None:
            return self._escalate(ctx, "I could not identify which system is affected from the conversation.")
        failed = {p["tool"] for p in ctx.scratchpad if not p["ok"]}
        if comp.get("log_pattern") and not evidence_of(s, "read_logs") and "read_logs" not in failed:
            args = {"pattern": comp["log_pattern"], "limit": 80}
            if category == "performance":
                args["level"] = "WARN"
            return A("read_logs", args, f"See what the {comp['component']} logged (errors, blocks, warnings).")
        for cfg in comp.get("config") or []:
            if not evidence_of(s, "read_config", path=cfg) and "read_config" not in failed:
                return A("read_config", {"path": cfg}, "Configuration often explains 'not allowed' behaviour.")
        api = comp.get("api")
        params = resolve_params(api, s)
        if api and params is not None and not evidence_of(s, "call_api", endpoint=api["name"]) and "call_api" not in failed:
            return A("call_api", {"endpoint": api["name"], "params": params},
                     "Reproduce what the requester sees through the service API.")
        ref = comp.get("reference_api")
        rparams = resolve_params(ref, s)
        if ref and rparams is not None and not evidence_of(s, "call_api", endpoint=ref["name"]) and "call_api" not in failed:
            return A("call_api", {"endpoint": ref["name"], "params": rparams},
                     "Get the reference (books of record) figure for the same input.")
        sql = comp.get("diagnostic_sql")
        if sql and not evidence_of(s, "query_db") and "query_db" not in failed:
            sql_params = {}
            if ":date" in sql:
                day = fact(s, "date")
                sql_params = {"date": day} if day and DATE_RE.match(str(day)) else None
            if sql_params is not None:
                return A("query_db", {"sql": sql, "params": sql_params}, "Break the underlying data down to find the gap.")
        prod_tests = any(e["tool"] == "run_tests" and e.get("cycle") == s["cycle"] and e["args"].get("attempt") is None
                         for e in s["evidence"])
        if comp.get("tests") and not prod_tests and "run_tests" not in failed:
            return A("run_tests", {"pattern": comp["tests"]},
                     "Existing tests tell me what behaviour is intended and whether it currently holds.")
        for rule_id in referenced_rules(s):
            if rule_id not in s["kb_queries"] and "search_knowledge" not in failed:
                return A("search_knowledge", {"query": rule_id}, f"Config/logs cite {rule_id}; read that rule.")
        gaps = sorted(failed & {"read_logs", "call_api", "query_db", "run_tests", "read_config"})
        concl = analyze(ctx, comp, category)
        if gaps and concl["kind"] in ("inconclusive", "no_discrepancy"):
            return self._escalate(ctx, f"I could not complete the investigation because these integrations failed: "
                                       f"{', '.join(gaps)}.", role=comp.get("owner_role", "engineer"))
        return self._act_on(ctx, comp, concl)

    def _act_on(self, ctx, comp, c):
        s = ctx.state
        ctype = self._ctype(ctx)
        recorded = {h["statement"] for h in s["hypotheses"] if h.get("cycle") == s["cycle"]}
        kind = c["kind"]
        if kind == "intentional_restriction":
            rule = c["rule"]
            if ctype != "config_or_operational":
                return A("classify", {"type": "config_or_operational", "confidence": 0.9,
                                      "rationale": f"Revised: the behaviour is enforced deliberately by configuration that "
                                                   f"cites {rule['topic']} ({rule['source']}), the logs show the block "
                                                   f"reason, and the tests assert it. This is an intentional compliance "
                                                   f"restriction, not a defect."},
                         "Evidence contradicts the initial 'bug' framing.")
            statement = f"Intentional restriction enforced by config per {rule['topic']}"
            if statement not in recorded:
                return A("record_hypothesis", {"statement": statement, "status": "confirmed",
                                               "evidence": ", ".join(f"{k} x{v}" for k, v in c["codes"].items())},
                         "Record the conclusion for the audit trail.")
            return A("reply", {"message": self._explain_restriction(ctx, comp, c), "phase": "explained"},
                     "Explain with evidence; do not change behaviour that compliance requires.")
        if kind == "misconfiguration":
            if ctype != "config_or_operational":
                return A("classify", {"type": "config_or_operational", "confidence": 0.85,
                                      "rationale": "Revised: logs show the system refusing because of a configuration "
                                                   "state (" + "; ".join(c["issues"]) + "), not a code defect."},
                         "Evidence points to configuration, not code.")
            statement = "Operational misconfiguration: " + "; ".join(c["issues"])
            if statement not in recorded:
                return A("record_hypothesis", {"statement": statement, "status": "confirmed",
                                               "evidence": ", ".join(f"{k} x{v}" for k, v in c["codes"].items())},
                         "Record the conclusion.")
            query = f"runbook {comp['component']} " + " ".join(k.split("=")[1] for k in c["codes"])
            if query not in s["kb_queries"] and not self._failed(ctx, "search_knowledge"):
                return A("search_knowledge", {"query": query}, "Find the runbook / past resolution for this state.")
            if not s["linked"]["tickets"]:
                return A("create_ticket", {"title": f"Fix configuration: {c['issues'][0]}",
                                           "description": self._config_ticket(ctx, comp, c), "kind": "config_change",
                                           "assignee_role": comp.get("owner_role", "admin")},
                         "Config changes go through the owning team; I never edit production config.")
            return A("reply", {"message": self._explain_misconfig(ctx, comp, c), "phase": "in_delivery"},
                     "Tell the requester what is wrong and who is fixing it.")
        if kind == "code_defect":
            if ctype != "bug" or s["classification"]["confidence"] < 0.8:
                why = (f"{comp['api']['name']} returns {c['actual']} but {comp['reference_api']['name']} returns "
                       f"{c['reference']} for the same day" if c.get("discrepancy") is not None
                       else f"existing tests fail on the deployed code: {c['tests']['data']['failed']}")
                return A("classify", {"type": "bug", "confidence": 0.9, "rationale": f"Confirmed defect: {why}."},
                         "Reproduced the problem; confidence is now high.")
            return self._fix_loop(ctx, comp, c)
        if kind == "performance":
            lessons = [h for h in s["kb_hits"] if h["kind"] == "resolved_bug"]
            hint = f" A similar past issue: {lessons[0]['title']} ({lessons[0]['snippet'].split(' Lesson:')[0]})" \
                if lessons else ""
            signals = "; ".join(c["signals"][-3:]) or "no latency warnings in the logs"
            return self._escalate(ctx, f"this is a performance problem ({signals}). Diagnosing it needs query plans "
                                       f"and profiling that I cannot run safely against production.{hint}",
                                  role=comp.get("owner_role", "engineer"))
        if kind == "no_discrepancy":
            if not any("clarify:example" in q["slots"] for q in s["asked"]) and self._can_ask(ctx):
                return A("ask_user", {"question": f"I checked {comp['component']} for {fact(s, 'date')}: it shows "
                                                  f"{c['actual']}, which matches the reference figure {c['reference']}. "
                                                  f"Which exact figure, date or filter still looks wrong to you? "
                                                  f"A screenshot or example would help.",
                                      "slots": ["clarify:example"], "reason": "could not reproduce"},
                         "Can't reproduce; challenge the assumption with evidence instead of guessing.")
            return self._escalate(ctx, "I could not reproduce a discrepancy with the data I can access.")
        return self._escalate(ctx, "the evidence I could gather (logs, config, API, data, tests) did not point to a "
                                   "root cause I can act on safely.", role=comp.get("owner_role", "engineer"))

    def _fix_loop(self, ctx, comp, c):
        s = ctx.state
        settings = ctx.settings
        if settings.autonomy == "investigate_only":
            return self._escalate(ctx, "the defect is confirmed but my autonomy level does not allow code changes.")
        attempts = current_attempts(s)
        last = attempts[-1] if attempts else None
        recorded = {h["statement"]: h for h in s["hypotheses"] if h.get("cycle") == s["cycle"]}
        if last and last["status"] == "pending_tests":
            if self._failed(ctx, "run_tests"):
                return self._escalate(ctx, "the test runner is unavailable, so I cannot validate my fix.")
            return A("run_tests", {"attempt": last["n"]}, "Validate the patch with the full test suite in its workspace.")
        if last and last["status"] == "tests_passed":
            if self._used(ctx, "open_pull_request"):
                pr = self._results(ctx, "open_pull_request")[-1]
                return A("reply", {"message": self._explain_fix(ctx, comp, c, pr["pr_id"])},
                         "Tell the requester what was found and that a human will review.")
            h = recorded.get(last["hypothesis"])
            if not h or h["status"] != "confirmed":
                return A("record_hypothesis", {"statement": last["hypothesis"], "status": "confirmed",
                                               "evidence": f"attempt {last['n']}: all {last['tests']['ran']} tests pass"},
                         "The fix is validated.")
            return A("open_pull_request", {"title": f"Fix {comp['component']}: {self._short(last['hypothesis'])}",
                                           "summary": self._pr_summary(ctx, comp, c, last)},
                     "Tests pass; hand over for human review (no direct production change).")
        if last and last["status"] in ("tests_failed", "rejected_in_review"):
            h = recorded.get(last["hypothesis"])
            if not h or h["status"] != "rejected":
                why = (f"reviewer rejected: {last.get('review_comment')}" if last["status"] == "rejected_in_review"
                       else f"attempt {last['n']} failed tests {last['tests']['failed']}")
                return A("record_hypothesis", {"statement": last["hypothesis"], "status": "rejected", "evidence": why},
                         "My assumption was wrong or incomplete; record that before trying again.")
            words = " ".join(re.sub(r"^test_|_", " ", t) for t in (last.get("tests") or {}).get("failed", []))
            query = f"business rule {comp.get('table') or comp['component']} {words}".strip()
            if query not in s["kb_queries"] and not self._failed(ctx, "search_knowledge"):
                return A("search_knowledge", {"query": query},
                         "Revisit assumptions: what do the business rules say the correct behaviour is?")
        file = (comp.get("code") or [None])[0]
        if not file:
            return self._escalate(ctx, "no source location is registered for this component.")
        if file not in s["files"]:
            if self._failed(ctx, "read_file"):
                return self._escalate(ctx, f"I could not read {file}.")
            return A("read_file", {"path": file}, "Read the code that computes the figure.")
        tried = {a["new"] for a in attempts}
        candidates = [x for x in self._fix_candidates(ctx, comp, c, file) if x["new"] not in tried]
        if len(attempts) >= settings.max_fix_attempts or not candidates:
            if candidates:
                reason = (f"my fix-attempt budget ({settings.max_fix_attempts}) is used up and the last attempt failed "
                          f"its tests. The next hypothesis I would test: {candidates[0]['hypothesis']}")
            elif attempts:
                reason = f"{len(attempts)} fix attempt(s) did not pass the tests and I have no further credible hypothesis."
            else:
                reason = "I confirmed the defect but could not derive a safe code change."
            return self._escalate(ctx, reason, role=comp.get("owner_role", "engineer"))
        x = candidates[0]
        return A("propose_patch", {"file": file, "old": x["old"], "new": x["new"], "hypothesis": x["hypothesis"]},
                 "Test the most specific hypothesis consistent with the evidence in an isolated workspace.")

    def _fix_candidates(self, ctx, comp, c, file):
        s = ctx.state
        src = s["files"].get(file)
        table = comp.get("table")
        out = []
        diag = evidence_of(s, "query_db")
        groups = {}
        if diag:
            for row in diag["data"]:
                if "status" in row and "amount" in row:
                    groups[row["status"]] = row["amount"] or 0
        if c.get("discrepancy") and groups:
            subset = smallest_subset(groups, c["discrepancy"])
            if subset:
                patch = add_sql_filter(src, table, "status NOT IN (" + ", ".join(f"'{x}'" for x in subset) + ")")
                if patch:
                    out.append({"old": patch[0], "new": patch[1],
                                "hypothesis": f"The query also sums {'/'.join(subset)} payments; on {fact(s, 'date')} "
                                              f"they explain the whole {c['discrepancy']} gap with the reference. "
                                              f"Excluding {'/'.join(subset)} fixes the figure."})
        for hit in s["kb_hits"]:
            if hit["kind"] != "business_rule" or (table and table not in hit["snippet"].lower()):
                continue
            statuses = statuses_from_rule(hit["snippet"])
            if statuses:
                cond = f"status = '{statuses[0]}'" if len(statuses) == 1 else \
                    "status IN (" + ", ".join(f"'{x}'" for x in statuses) + ")"
                patch = add_sql_filter(src, table, cond)
                if patch:
                    out.append({"old": patch[0], "new": patch[1],
                                "hypothesis": f"Per {hit['topic']} only {'/'.join(statuses)} payments count as collected; "
                                              f"the query must include only those statuses instead of excluding the ones "
                                              f"seen on one day."})
        return out

    # -- after an explanation (intentional restriction)
    def _after_explanation(self, ctx, text):
        s = ctx.state
        if re.search(r"exception|extend|need to call|allow (us|calls|calling)|until \d|till \d|later|business need|"
                     r"request|raise|approv", text, re.I) and not self._used(ctx, "request_approval") \
                and not self._failed(ctx, "request_approval"):
            concl = next((h["statement"] for h in reversed(s["hypotheses"]) if h["status"] == "confirmed"), "")
            summary = (f"Exception request for {ctx.case['id']} ({concl}). Requester {ctx.requester['name']} asks: "
                       f"\"{text.strip()}\". Original report: \"{s['opening']}\". Per the rule and runbook, any "
                       f"exception must be written, time-boxed and approved by Compliance; if approved, operations "
                       f"applies the config change through change management.")
            return A("request_approval", {"kind": "compliance_exception", "summary": summary},
                     "Only Compliance may relax a compliance rule; route it, do not change it.")
        if re.search(r"\b(ok|okay|thanks|thank you|understood|got it|fine|close|makes sense)\b", text, re.I):
            return A("reply", {"message": "Thanks — closing this as working as intended. If the business need "
                                          "changes, reply here and I'll raise an exception request with Compliance.",
                               "phase": "closed"}, "Requester accepted the explanation.")
        return A("reply", {"message": "To recap: the behaviour is intentional. If you need an exception, tell me the "
                                      "business reason, which portfolio/agents and for which dates, and I'll take it "
                                      "to Compliance for approval."}, "Clarify the available options.")

    # -- validation of delivered solutions
    def _validation(self, ctx, text):
        s = ctx.state
        if ctx.trigger.get("author") != ctx.case["requester_id"]:
            return A("reply", {"message": "Thanks for the input. I'm waiting for the original requester to confirm "
                                          "whether the problem is solved."}, "Only the requester validates.")
        if NEGATIVE.search(text):
            if not self._used(ctx, "reopen_case"):
                return A("reopen_case", {"reason": text.strip()}, "The delivered fix did not solve the requester's problem.")
            return self._bug(ctx) if self._ctype(ctx) in ("bug", "config_or_operational") else self._product(ctx)
        if POSITIVE.search(text):
            if self._ctype(ctx) in ("bug", "config_or_operational") and not self._used(ctx, "add_knowledge"):
                return A("add_knowledge", {"kind": "resolved_bug", "title": f"{ctx.case['id']} {ctx.case['title']}",
                                           "topic": f"case:{ctx.case['id']}", "body": self._lesson(ctx)},
                         "Save what was learned so similar issues are solved faster next time.")
            return A("reply", {"message": "Great — confirmed fixed, closing this case. Thanks for checking.",
                               "phase": "closed"}, "Requester confirmed the outcome.")
        return A("ask_user", {"question": "Could you confirm whether the original problem is solved — yes, or what "
                                          "still looks wrong?", "slots": ["clarify:validation"],
                              "reason": "ambiguous validation"}, "Ambiguous answer.")

    # -- product path
    def _product(self, ctx):
        s = ctx.state
        ctype = self._ctype(ctx)
        slots = pb.PRODUCT_SLOTS.get(ctype, pb.PRODUCT_SLOTS["feature"])
        missing = [x for x in slots if x not in s["facts"]]
        asked = {x for q in s["asked"] for x in q["slots"]}
        if s["flags"].get("_hearsay") and "evidence" not in s["facts"] and "evidence" not in asked:
            missing.insert(0, "evidence")
        prd = ctx.prd
        if not prd and missing and self._can_ask(ctx):
            return self._ask_product(ctx, missing[:2])
        if not prd or (prd["status"] == "changes_requested" and not self._used(ctx, "draft_prd")):
            return A("draft_prd", {"prd": self._build_prd(ctx)},
                     "Enough is known to write an implementation-ready PRD; unknowns become open questions.")
        if ctx.open_conflicts:
            return self._status_reply(ctx, "")
        if not self._used(ctx, "request_approval") and not self._failed(ctx, "request_approval"):
            return A("request_approval", {"kind": "prd", "summary": self._prd_summary(ctx)},
                     "A PRD needs stakeholder approval before tickets are created.")
        return self._status_reply(ctx, "")

    def _ask_product(self, ctx, slots):
        s = ctx.state
        first = s["question_rounds"] == 0
        parts = []
        if first and re.search(r"\bai\b", s["opening"], re.I):
            parts.append("Before we decide that AI is the answer, I want to understand the problem it should solve.")
        elif first and self._ctype(ctx) == "enhancement":
            doc = next((h for h in s["kb_hits"] if h["kind"] == "product_doc"), None)
            if doc:
                parts.append(f"For context, today: {doc['snippet'].split('.')[0]}{'.' if doc['snippet'] else ''} "
                             f"{doc['snippet'].split('.')[1].strip() + '.' if doc['snippet'].count('.') > 1 else ''}")
            parts.append("I want to understand what you'll use it for before specifying it.")
        questions = []
        for slot in slots:
            if slot == "evidence" and s["flags"].get("_hearsay"):
                questions.append(f"You mentioned: \"{s['flags']['_hearsay']}\". {pb.QUESTIONS['evidence']}")
            else:
                questions.append(pb.QUESTIONS[slot])
        body = "\n".join(f"{i}. {q}" for i, q in enumerate(questions, start=1))
        return A("ask_user", {"question": (" ".join(parts) + "\n" if parts else "") + body, "slots": slots,
                              "reason": "product discovery"},
                 "Understand problem, users and measurable outcome before specifying a solution.")

    def _build_prd(self, ctx):
        s = ctx.state
        F = lambda k: fact(s, k)
        ctype = self._ctype(ctx)
        corpus = " ".join([s["opening"]] + [str(v["value"]) for v in s["facts"].values()])
        pattern = pb.pick_solution(corpus)
        slots = pb.PRODUCT_SLOTS.get(ctype, pb.PRODUCT_SLOTS["feature"])
        open_questions = [pb.QUESTIONS[x] for x in slots if x not in s["facts"]]
        assumptions = [f"{k.replace('_', ' ')}: \"{v['value']}\" (taken from a free-text answer; to validate)"
                       for k, v in s["facts"].items() if v["confidence"] == "low"]
        if "evidence" not in s["facts"] and s["flags"].get("_hearsay"):
            assumptions.append(f"Unverified claim: \"{s['flags']['_hearsay']}\"")
        existing = [f"{h['title']}: {h['snippet'][:220]}" for h in s["kb_hits"] if h["kind"] in ("product_doc", "prd")][:4]
        rules = [f"{h['topic']}: {h['snippet'][:160]}" for h in s["kb_hits"] if h["kind"] == "business_rule"][:3]
        reqs = (s["facts"].get("requirements") or {}).get("value") or []
        decisions = [{"topic": r["topic"], "value": r["value"], "proposed_by": r.get("stakeholder"),
                      "rationale": r.get("statement", "")} for r in reqs]
        target = F("target_outcome")
        baseline = F("baseline_metric") or F("current_workaround")
        solution = pattern["solution"]
        problem = F("business_problem") if (s["facts"].get("business_problem") or {}).get("confidence") == "high" else None
        users = F("affected_users") if (s["facts"].get("affected_users") or {}).get("confidence") == "high" else "Users"
        if not problem and F("bottleneck"):
            problem = (f"{users} " + (f"currently achieve {F('baseline_metric')}; " if F("baseline_metric") else "") +
                       f"time is lost on {F('bottleneck')}" +
                       (f" (evidence: {F('evidence')})" if F("evidence") else " (not yet measured)"))
        elif not problem and F("current_workaround"):
            problem = f"Today {users[0].lower() + users[1:]} have to {F('current_workaround')}"
        problem = (problem or F("business_problem") or s["opening"]).rstrip(".")
        if re.search(r"\bai\b", s["opening"], re.I):
            solution += (" The original ask named AI; this PRD commits to the outcome, keeps AI as one option among "
                         "the alternatives below, and the pilot decides.")
        return {
            "title": s["opening"].rstrip("."),
            "problem_statement": problem,
            "background": f"Raised by {ctx.requester['name']} ({ctx.requester['team']}) in {ctx.case['id']}: "
                          f"\"{s['opening']}\"",
            "affected_users": F("affected_users") or "To be confirmed",
            "goals": [target] if target else ["Target outcome to be agreed (open question)"],
            "non_goals": ["Changing behaviour mandated by compliance rules"],
            "constraints": [F("constraints")] if F("constraints") else [],
            "current_state": existing + ([f"Workaround today: {F('current_workaround')}"] if F("current_workaround") else []),
            "proposed_solution": solution,
            "alternatives_considered": pattern["alternatives"],
            "requirements": [f"{r['topic'].replace('_', ' ')}: {r['value']}" for r in reqs] +
                            [f"Must respect {r}" for r in rules],
            "decisions": decisions,
            "edge_cases": pattern["edge_cases"],
            "acceptance_criteria": [
                f"In a pilot team, the primary metric moves from '{baseline or 'baseline (to be measured)'}' to "
                f"'{target or 'agreed target'}' and holds for 4 consecutive weeks.",
                "Guardrails do not regress: compliance breaches, complaints, data quality.",
                "Every edge case listed has a defined behaviour and a test.",
            ],
            "success_metrics": [
                {"metric": "Primary outcome", "baseline": baseline or "unknown - measure before build",
                 "target": target or "to be agreed", "measured_by": "Agent productivity analytics / reports"},
                {"metric": "Guardrail: compliance breaches and complaints", "baseline": "current rate",
                 "target": "no increase", "measured_by": "Compliance reporting"},
            ],
            "dependencies": pattern["dependencies"],
            "risks": ["Measured effect smaller than expected; pilot before full rollout"] +
                     (["Relies on an unverified claim; validate early"] if s["flags"].get("_hearsay") and not F("evidence") else []),
            "open_questions": open_questions,
            "assumptions": assumptions,
            "evidence": F("evidence"),
            "engineering_tickets": [{"title": t, "assignee_role": r} for t, r in pattern["tickets"]],
        }

    # -- events
    def _on_event(self, ctx):
        s = ctx.state
        name = ctx.trigger["name"]
        payload = ctx.trigger.get("payload") or {}
        if name == "pr_merged":
            comp = self._component(ctx)
            calls = self._results(ctx, "call_api")
            if comp:
                for api in (comp.get("api"), comp.get("reference_api")):
                    params = resolve_params(api, s)
                    if api and params is not None and len(calls) < (1 if api is comp.get("api") else 2) \
                            and not self._failed(ctx, "call_api"):
                        return A("call_api", {"endpoint": api["name"], "params": params},
                                 "Verify the deployed fix myself before asking the requester.")
            check = ""
            if len(calls) >= 2 and comp:
                a, r = calls[0].get(comp["api"].get("field")), calls[1].get(comp["reference_api"].get("field"))
                check = (f" I re-checked after deployment: {comp['component']} now shows {a} for {fact(s, 'date')}, "
                         f"matching the reference figure {r}." if a == r else
                         f" Warning: after deployment it shows {a} vs reference {r}; I'm keeping a close eye on this.")
            return A("reply", {"message": f"{payload.get('pr_id')} was approved by {payload.get('reviewer')} and is now "
                                          f"live.{check} Could you check on your side and confirm the original problem "
                                          f"is solved?", "phase": "awaiting_validation"},
                     "Fix is deployed; validation by the requester closes the loop.")
        if name == "pr_rejected":
            return self._bug(ctx)
        if name == "prd_approved":
            tickets = (ctx.prd["content"].get("engineering_tickets") or []) if ctx.prd else []
            created = len(self._results(ctx, "create_ticket"))
            if created < len(tickets) and not self._failed(ctx, "create_ticket"):
                t = tickets[created]
                return A("create_ticket", {"title": t["title"], "kind": "engineering",
                                           "assignee_role": t.get("assignee_role", "engineer"),
                                           "description": f"From {ctx.prd['prd_id']} v{ctx.prd['version']} "
                                                          f"({ctx.prd['content'].get('title')}). See PRD for acceptance "
                                                          f"criteria and edge cases."},
                         "Turn the approved PRD into actionable tickets.")
            ids = [r["ticket_id"] for r in self._results(ctx, "create_ticket")]
            return A("reply", {"message": f"{ctx.prd['prd_id']} was approved by {payload.get('approver')}. I created "
                                          f"{', '.join(ids) or 'no'} tickets and will track them, chase blockers and "
                                          f"come back to you to validate the outcome against the success metrics.",
                               "phase": "in_delivery"}, "Hand-off to delivery, with ownership retained.")
        if name == "prd_rejected":
            return A("reply", {"message": f"The PRD was sent back by {payload.get('approver')}: \"{payload.get('comment')}\". "
                                          f"Could you help me address this? I'll revise the PRD with your answer.",
                               "phase": "prd_drafting"}, "Loop back to the requester with the reviewer's concern.")
        if name == "conflict_resolved":
            notified = len(self._results(ctx, "notify"))
            people = [p for p in dict.fromkeys(s["stakeholders"] + [ctx.case["requester_id"]]) if p]
            if notified < len(people) and not self._failed(ctx, "notify"):
                return A("notify", {"user_id": people[notified], "subject": f"Decision on {ctx.case['id']}",
                                    "body": payload.get("summary", "")}, "Everyone involved hears the outcome.")
            next_phase = "in_delivery" if s["linked"]["tickets"] else "prd_drafting"
            return A("reply", {"message": f"Conflict resolved by {payload.get('resolver')}: {payload.get('summary')} "
                                          f"The PRD has a new version; the previous decision stays in its history.",
                               "phase": next_phase}, "Close the loop on the conflict.")
        if name == "compliance_decided":
            if payload.get("decision") == "approved":
                if not self._used(ctx, "create_ticket") and not self._failed(ctx, "create_ticket"):
                    return A("create_ticket", {"title": "Apply approved calling-window exception via change management",
                                               "kind": "config_change", "assignee_role": "admin",
                                               "description": f"Compliance ({payload.get('approver')}) approved: "
                                                              f"{payload.get('comment')}. Apply the time-boxed change "
                                                              f"to config/dialer.json and set a reminder to revert."},
                             "The approved exception is applied by operations, not by me.")
                return A("reply", {"message": f"Compliance approved the exception ({payload.get('comment')}). "
                                              f"Operations will apply it under ticket {s['linked']['tickets'][-1]}; "
                                              f"I'll confirm when it's live.", "phase": "in_delivery"},
                         "Inform the requester.")
            return A("reply", {"message": f"Compliance declined the exception: \"{payload.get('comment')}\". The "
                                          f"calling window stays as is. Closing this request.", "phase": "closed"},
                     "Inform the requester of the decision.")
        if name == "classification_overridden":
            if self._ctype(ctx) in ("bug", "config_or_operational"):
                return self._bug(ctx)
            if self._ctype(ctx) in ("feature", "enhancement"):
                return self._product(ctx)
            return A("reply", {"message": f"Understood — {payload.get('by')} reclassified this as "
                                          f"{payload.get('new')}. I'll proceed on that basis."}, "Acknowledge override.")
        if name == "tickets_done":
            return A("reply", {"message": f"All delivery tickets ({', '.join(payload.get('tickets', []))}) are done. "
                                          f"Original problem: \"{s['opening']}\". Does the delivered change solve it? "
                                          f"Please confirm, or tell me what is still wrong.",
                               "phase": "awaiting_validation"}, "Validate the outcome, not just the output.")
        return A("reply", {"message": payload.get("message") or f"Update: {name}."}, "Relay event.")

    # -- small composers
    def _status_reply(self, ctx, text):
        s = ctx.state
        phase = s["phase"]
        link = s["linked"]
        status = {
            "escalated": f"This is with the engineering team as {', '.join(link['tickets']) or 'an escalation'}; "
                         f"I've added your note and will update you.",
            "pr_review": f"The fix ({', '.join(link['pr_ids'])}) is waiting for engineer review. Nothing changes in "
                         f"production until it is approved.",
            "awaiting_approval": "This is waiting for an approval " +
                                 f"({', '.join(link['approvals'][-1:])}). I'll chase it if it stalls.",
            "in_delivery": f"Delivery is in progress ({', '.join(link['tickets']) or 'tickets pending'}). I'm tracking "
                           f"it and will ask you to validate when done.",
            "duplicate": f"This is linked to {link['duplicate_of']}; you'll receive its updates.",
        }.get(phase, "Noted.")
        if ctx.open_conflicts:
            status += " Open conflicts awaiting PM decision: " + ", ".join(c["id"] for c in ctx.open_conflicts) + "."
        if phase == "escalated" and text and not self._used(ctx, "notify") and link["tickets"]:
            return A("notify", {"role": "engineer", "subject": f"New info on {ctx.case['id']}", "body": text},
                     "Pass new information to the owners of the escalation.")
        return A("reply", {"message": status}, "Keep the requester informed.")

    def _duplicate_candidate(self, ctx):
        for item in ctx.state["similar"]:
            if item["open"] and item["same_component"] and item["score"] >= 0.6:
                return item
        return None

    def _conflict_summary(self, ctx):
        def name(uid):
            user = ctx.kb.store.get("users", uid) if uid else None
            return user["name"] if user else uid

        lines = [f"Conflicting requirements on {ctx.case['id']} need a decision:"]
        for c in ctx.open_conflicts:
            ex = c["existing"]
            who = (f"proposed by {name(ex.get('proposed_by'))}, " if ex.get("proposed_by") else "") + \
                  f"{ex['status']} by {name(ex['by'])}"
            lines.append(f"- {c['id']} {c['topic'].replace('_', ' ')}: currently '{ex['value']}' ({who}) vs "
                         f"'{c['proposed']['value']}' from {name(c['proposed']['by'])}: \"{c['proposed']['statement']}\"")
        lines.append("I have not changed the PRD; the agreed decisions stay in force until a PM resolves this.")
        return "\n".join(lines)

    def _prd_summary(self, ctx):
        prd = ctx.prd["content"]
        return (f"{ctx.prd['prd_id']} v{ctx.prd['version']} \"{prd.get('title')}\" is ready for approval. Problem: "
                f"{prd.get('problem_statement')}. Proposed: {prd.get('proposed_solution')} Success: "
                f"{prd.get('success_metrics', [{}])[0].get('baseline')} -> {prd.get('success_metrics', [{}])[0].get('target')}. "
                f"{len(prd.get('open_questions') or [])} open question(s), {len(prd.get('decisions') or [])} decision(s).")

    def _explain_restriction(self, ctx, comp, c):
        s = ctx.state
        rule = c["rule"]
        older = [i for i in ctx.kb.items(include_inactive=True) if i["topic"] == rule["topic"] and i["status"] == "superseded"]
        cfg = c["configs"][0]
        lines = ["I investigated before changing anything. This is not a bug — it's an intentional compliance restriction.",
                 "", "Evidence:"]
        if c.get("logs"):
            lines.append(f"- Logs: {', '.join(f'{k} ({v}x)' for k, v in c['codes'].items())} in the recent {comp['component']} log lines.")
        lines.append(f"- Config {cfg['args']['path']}: {json.dumps(cfg['data'])[:200]}")
        if c.get("api"):
            lines.append(f"- Reproduced: {c['api']['args']['endpoint']}({json.dumps(c['api']['args']['params'])}) -> {json.dumps(c['api']['data'])}")
        if c.get("tests"):
            lines.append(f"- Tests on the deployed code {'pass' if c['tests']['data']['passed'] else 'fail'}; they assert this behaviour on purpose.")
        lines.append(f"- {rule['title']} ({rule['source']}): {rule['body']}")
        if older:
            lines.append(f"- Note: an older version of this rule ({older[0]['source']}) allowed different hours and was "
                         f"superseded — that may be why this was expected to work.")
        lines += ["", "I've reclassified this from bug to configuration/compliance and I won't change it. If there is a "
                      "business need to call outside these hours, tell me the reason, the portfolio and the dates and "
                      "I'll raise a time-boxed exception request with Compliance."]
        return "\n".join(lines)

    def _explain_misconfig(self, ctx, comp, c):
        ticket = ctx.state["linked"]["tickets"][-1]
        runbook = next((h for h in ctx.state["kb_hits"] if h["kind"] in ("runbook", "resolved_bug")), None)
        return ("This isn't a code defect. The logs show " + ", ".join(f"{k} ({v}x)" for k, v in c["codes"].items()) +
                ", caused by configuration: " + "; ".join(c["issues"]) + ". " +
                (f"This matches a known pattern ({runbook['title']}). " if runbook else "") +
                f"I've raised {ticket} for the {comp.get('owner_role', 'operations')} team to correct it — I don't change "
                f"production configuration myself. I'll track it and ask you to confirm once messages flow again.")

    def _config_ticket(self, ctx, comp, c):
        runbook = next((h for h in ctx.state["kb_hits"] if h["kind"] == "runbook"), None)
        return (f"Reported: \"{ctx.state['opening']}\" ({ctx.case['id']}).\nFindings: " + "; ".join(c["issues"]) +
                f"\nLog codes: {c['codes']}\n" + (f"Runbook: {runbook['title']} - {runbook['snippet']}\n" if runbook else "") +
                "Acceptance: the error stops appearing in logs and the requester confirms delivery.")

    def _explain_fix(self, ctx, comp, c, pr_id):
        s = ctx.state
        attempts = current_attempts(s)
        failed = [a for a in attempts if a["status"] == "tests_failed"]
        text = (f"Found the cause. For {fact(s, 'date')}, {comp['api']['name']} returns {c['actual']:,.2f} while "
                f"{comp['reference_api']['name']} returns {c['reference']:,.2f} (gap {c['discrepancy']:,.2f}). "
                if c.get("discrepancy") is not None else "Found the cause. ")
        text += f"Root cause: {attempts[-1]['hypothesis']} "
        if failed:
            text += (f"My first attempt ({failed[0]['hypothesis'].split(';')[0]}) failed the regression tests "
                     f"({', '.join(failed[0]['tests']['failed'])}), so I revisited the assumption against the business rules. ")
        text += (f"The fix passes all {attempts[-1]['tests']['ran']} tests and is in {pr_id} for engineer review — nothing "
                 f"changes in production until an engineer approves it. I'll let you know when it's live.")
        quoted = [(fact(s, "actual_value"), c.get("actual"), "the dashboard"),
                  (fact(s, "expected_value"), c.get("reference"), "the finance figure")]
        mismatches = [f"{said:,.0f} for {where} (I see {seen:,.0f})" for said, seen, where in quoted
                      if isinstance(said, (int, float)) and isinstance(seen, (int, float))
                      and abs(said - seen) > 0.005 * max(seen, 1)]
        if mismatches:
            text += (f"\n\nOne thing doesn't line up: you quoted {' and '.join(mismatches)} for {fact(s, 'date')}. You may "
                     f"be looking at a different date or filter — tell me if so and I'll check that view too.")
        return text

    def _pr_summary(self, ctx, comp, c, attempt):
        s = ctx.state
        lines = [f"Case {ctx.case['id']}: \"{s['opening']}\"", "", "Root cause:", f"- {attempt['hypothesis']}", "", "Evidence:"]
        lines += [f"- {e['id']} {e['summary']}" for e in s["evidence"] if e.get("cycle") == s["cycle"]][:10]
        lines += ["", "Attempts:"]
        lines += [f"- #{a['n']} {a['status']}: {a['hypothesis']}" for a in current_attempts(s)]
        lines += ["", f"Tests: {attempt['tests']['ran']} run, all passing in the workspace."]
        return "\n".join(lines)

    def _lesson(self, ctx):
        s = ctx.state
        confirmed = [h["statement"] for h in s["hypotheses"] if h["status"] == "confirmed"]
        rejected = [h["statement"] for h in s["hypotheses"] if h["status"] == "rejected"]
        return (f"Symptom: {s['opening']} Facts: " + "; ".join(f"{k}={v['value']}" for k, v in s["facts"].items()
                                                              if v["confidence"] == "high") +
                f". Root cause: {' / '.join(confirmed) or 'n/a'}. Ruled out: {' / '.join(rejected) or 'n/a'}. "
                f"Fix: {', '.join(s['linked']['pr_ids'] + s['linked']['tickets']) or 'n/a'}.")

    @staticmethod
    def _short(text):
        return text.split(";")[0].split(".")[0][:70]

    def _escalate(self, ctx, reason, role="engineer"):
        s = ctx.state
        cls = s["classification"]
        summary = (f"Classified as {cls['type'] if cls else 'unknown'}; {len([e for e in s['evidence'] if e.get('cycle') == s['cycle']])} "
                   f"evidence items, {len(s['hypotheses'])} hypotheses, {len(current_attempts(s))} fix attempts.")
        return A("escalate", {"reason": reason, "summary": summary, "assignee_role": role},
                 "Stop and hand over with full context rather than guess.")
