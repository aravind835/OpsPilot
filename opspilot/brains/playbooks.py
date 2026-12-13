"""Domain knowledge used by the heuristic brain: question wording, signal lexicons and product
solution patterns. The LLM brain does not use this file; it reasons from the same context."""
import re

QUESTIONS = {
    "component": "Which screen or module is this about (e.g. collections dashboard, dialer, reports, WhatsApp reminders)?",
    "metric": "Which figure looks wrong — 'Total collected', the payment count, or something else?",
    "date": "For which date (or date range) are you seeing it?",
    "expected_value": "What number did you expect, and where does that number come from (finance settlement "
                      "report, bank statement, your own tally)? 'Incorrect' only means something against a trusted "
                      "source, so I want to compare with the same one.",
    "actual_behavior": "What exactly happens when you try — an error message, a blank screen, or wrong data?",
    "since": "Since when has this been happening, and did it work correctly before that?",
    "action": "Which action is slow (opening the screen, getting the next account, placing the call) and "
              "roughly how long does it take compared with normal?",
    "example": "Can you share one concrete example (account ID, customer, or time) so I can trace it end-to-end?",
    "time_of_day": "At what time (customer's local time) does this happen?",
    "business_problem": "What problem are you trying to solve — what is happening today that should not be?",
    "affected_users": "Who exactly is affected — which team or role, and roughly how many people?",
    "baseline_metric": "How is this measured today, and what is the current number?",
    "bottleneck": "Where does the time or effort actually go today?",
    "evidence": "Do we have data that confirms this (e.g. dialer wrap-up time, a time study), or is it an "
                "impression so far? I'd rather not build on an unverified assumption.",
    "target_outcome": "What result would make this a success, and by when?",
    "constraints": "Any constraints I should know about — compliance, budget, deadline, systems we must not change?",
    "current_workaround": "How do people handle this today (the workaround), and how much effort does it take?",
}

BUG_WORDS = [(r"\bfix\b", 2.0), (r"please fix", 1.0), (r"\bbug\b", 2.0), (r"incorrect|wrong|mismatch|not matching|don'?t match", 2.0),
             (r"not working|broken|error|crash|fail", 2.0), (r"not receiving|not received|not getting|stopped", 2.0),
             (r"\bslow\b|lag|timeout|takes (too )?long", 2.0), (r"\bissue\b|problem", 0.5)]
FEATURE_WORDS = [(r"\bneed\b|\bwant\b|would like|should be able|\bability\b|\boption to\b", 1.5),
                 (r"\bnew\b|\badd\b|introduce|build", 1.0), (r"\bai\b|automat", 1.0), (r"improve|increase|boost|reduce", 1.0),
                 (r"productiv|efficien|throughput|utili[sz]ation", 1.0), (r"do something|help us|figure out", 0.5)]
ENHANCEMENT_WORDS = [(r"\bexisting\b|current|better|enhance|extend|also", 1.0), (r"\boption to\b|download|export", 1.0)]
CONFIG_WORDS = [(r"not allow|not allowed|blocked|restrict|permission|access denied|disabled", 1.5),
                (r"\b(after|before)\s+\d", 1.0), (r"setting|configur|limit|threshold|window", 1.0),
                (r"template|approval|whitelist", 1.0)]

SYMPTOMS = [
    ("delivery", r"not receiving|not received|not delivered|not getting|stopped (getting|receiving)"),
    ("restriction", r"not allow|not allowed|blocked|can'?t|cannot|unable to|prevent|restricted|denied"),
    ("performance", r"\bslow\b|lag|takes (too )?long|timeout|latency|hang"),
    ("data_mismatch", r"incorrect|wrong|mismatch|not matching|don'?t match|discrepanc|numbers|total|count"),
    ("failure", r"not working|error|crash|broken|fail|down|blank"),
]

BUG_SLOTS = {
    "data_mismatch": ["metric", "date", "expected_value"],
    "delivery": ["since", "example"],
    "performance": ["action", "since"],
    "failure": ["actual_behavior", "since"],
    "restriction": [],
    "other": ["actual_behavior"],
}

PRODUCT_SLOTS = {
    "feature": ["business_problem", "affected_users", "baseline_metric", "bottleneck", "target_outcome", "constraints"],
    "enhancement": ["business_problem", "affected_users", "current_workaround", "target_outcome", "constraints"],
}

REQUIREMENT_TOPICS = [
    ("export_format", re.compile(r"\b(csv|excel|xlsx|pdf)\b", re.I)),
    ("access_scope", re.compile(r"\b(only|every|all)\s+((?:collections?\s+)?(?:team leads?|managers?|supervisors?|agents?|users?|admins?))", re.I)),
    ("delivery_mode", re.compile(r"\b(scheduled email|daily email|emailed|on[- ]demand|weekly email)\b", re.I)),
    ("pii_handling", re.compile(r"\b(mask(?:ed|ing)? (?:phone|pii|customer)[\w ]*|without phone numbers|hide phone numbers)\b", re.I)),
]

SOLUTION_PATTERNS = [
    {
        "match": r"note|wrap|after.?call|summar|typing|documentation|disposition",
        "solution": "AI-drafted call summary and suggested disposition: transcribe each connected call, draft the "
                    "notes and a suggested disposition code into the wrap-up screen; the agent reviews and confirms.",
        "alternatives": [
            {"option": "Structured quick-notes (templates, canned phrases, mandatory fields trimmed)", "ai": False,
             "pros": "cheap, no new vendor, ships in weeks", "cons": "smaller saving; still manual"},
            {"option": "Speech-to-text dictation of notes", "ai": True,
             "pros": "simpler than summarisation", "cons": "agents still compose the note"},
            {"option": "Shorter wrap-up limit with coaching", "ai": False,
             "pros": "no build", "cons": "risks worse notes and compliance gaps"},
        ],
        "edge_cases": ["Calls with poor audio or Hindi-English code-mixing", "Customer disputes or complaints that must be recorded verbatim",
                       "Agent edits the AI draft: the confirmed text is the record of truth", "Transcripts contain PII: retention and masking (BR-003)",
                       "Calls that connect to voicemail or a wrong party"],
        "dependencies": ["Call recording access from the dialer", "Speech-to-text service supporting Indian languages",
                         "Agent desktop wrap-up screen", "Agent productivity analytics for measurement"],
        "tickets": [
            ("Spike: call-recording access and speech-to-text accuracy on 200 sample calls", "engineer"),
            ("Draft summary + suggested disposition service (behind feature flag)", "engineer"),
            ("Wrap-up screen: show draft, require agent confirmation, capture edits", "engineer"),
            ("Pilot with one team + measurement dashboard (wrap-up time, connected calls/hour)", "pm"),
        ],
    },
    {
        "match": r"idle|waiting|dial|pacing|connect rate|no answer|unanswered",
        "solution": "Tune dialer pacing and best-time-to-call ordering to reduce idle time between connected calls.",
        "alternatives": [
            {"option": "Raise pacing ratio by rule", "ai": False, "pros": "config only", "cons": "abandoned-call risk"},
            {"option": "Best-time-to-call model per customer", "ai": True, "pros": "higher contact rate", "cons": "needs history data"},
        ],
        "edge_cases": ["Calling window limits (BR-001)", "Abandoned-call compliance thresholds"],
        "dependencies": ["Dialer pacing configuration", "Call attempt history"],
        "tickets": [("Analyse idle time vs pacing ratio", "engineer"), ("Pilot pacing change with one team", "pm")],
    },
    {
        "match": r"export|download|excel|csv|spreadsheet|copy",
        "solution": "Add an export of the daily collection report, respecting role-based access and PII masking.",
        "alternatives": [
            {"option": "Scheduled e-mail of the report each morning", "ai": False, "pros": "zero clicks", "cons": "less flexible"},
            {"option": "Read-only BI access to the reporting tables", "ai": False, "pros": "fully flexible", "cons": "needs BI licences and training"},
        ],
        "edge_cases": ["Large date ranges (row limits, async generation)", "Phone numbers must be masked for non-supervisors (BR-003)",
                       "Only SETTLED payments are counted (BR-002)", "Dates in customer vs business timezone", "Exports are audit-logged"],
        "dependencies": ["Reports module", "Role/permission model", "Audit logging"],
        "tickets": [("Export endpoint for daily report with masking and audit log", "engineer"),
                    ("Download button and format selection on report screen", "engineer"),
                    ("Role-based access rule for exports", "engineer")],
    },
]

DEFAULT_SOLUTION = {
    "solution": "Not decided yet: run a short discovery (time-and-motion sample, data review) to locate the "
                "bottleneck before committing to a solution.",
    "alternatives": [{"option": "Process change / training", "ai": False, "pros": "no build", "cons": "may not scale"},
                     {"option": "Targeted tooling once the bottleneck is known", "ai": None, "pros": "focused", "cons": "needs discovery first"}],
    "edge_cases": [],
    "dependencies": [],
    "tickets": [("Discovery: measure where agent time goes", "pm")],
}


def pick_solution(text):
    for pattern in SOLUTION_PATTERNS:
        if re.search(pattern["match"], text, re.I):
            return pattern
    return DEFAULT_SOLUTION
