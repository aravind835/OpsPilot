"""Small, dependency-free text utilities: tokenising, TF-IDF similarity, entity parsing."""
import math
import re
from collections import Counter
from datetime import date, timedelta

STOP = set("""a an the is are was were be been being to of in on for and or but with at by from this that
these those it its as we our you your i me my they them their there here do does did can could should would
will shall may might have has had any all some please very just also into than then so if when what which
who whom how about after before over under up down out off again further once more most other such only own
same too s t now get got let us""".split())

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}


def stem(word):
    for suffix in ("ations", "ation", "ings", "ing", "ions", "ion", "ers", "er", "ed", "es", "ly", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            return word[: -len(suffix)]
    return word


def tokens(text):
    return [stem(w) for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if w not in STOP and len(w) > 1]


class TfIdf:
    def __init__(self, docs):
        self.docs = [Counter(tokens(d)) for d in docs]
        n = len(self.docs)
        df = Counter()
        for doc in self.docs:
            df.update(doc.keys())
        self.idf = {t: math.log((1 + n) / (1 + c)) + 1 for t, c in df.items()}
        self.vecs = [self._vec(d) for d in self.docs]

    def _vec(self, counts):
        vec = {t: (1 + math.log(c)) * self.idf.get(t, 1.0) for t, c in counts.items()}
        norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
        return {t: v / norm for t, v in vec.items()}

    def scores(self, query):
        q = self._vec(Counter(tokens(query)))
        return [sum(w * vec.get(t, 0.0) for t, w in q.items()) for vec in self.vecs]


def similarity(a, b):
    return TfIdf([b]).scores(a)[0] if a and b else 0.0


def today_from(settings_today):
    return date.fromisoformat(settings_today) if settings_today else date.today()


def parse_dates(text, today):
    found = []
    low = (text or "").lower()
    for m in re.finditer(r"\b(\d{4})-(\d{2})-(\d{2})\b", low):
        found.append(date(int(m[1]), int(m[2]), int(m[3])))
    for m in re.finditer(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b", low):
        found.append(_mk_date(today, MONTHS[m[2]], int(m[1])))
    for m in re.finditer(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+(\d{1,2})(?:st|nd|rd|th)?\b", low):
        found.append(_mk_date(today, MONTHS[m[1]], int(m[2])))
    if re.search(r"\byesterday\b", low):
        found.append(today - timedelta(days=1))
    if re.search(r"\btoday\b", low):
        found.append(today)
    out = []
    for d in found:
        if d and d.isoformat() not in out:
            out.append(d.isoformat())
    return out


def _mk_date(today, month, day):
    try:
        year = today.year if month <= today.month else today.year - 1
        return date(year, month, day)
    except ValueError:
        return None


def parse_times(text):
    out = []
    for m in re.finditer(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", (text or "").lower()):
        hour = int(m[1]) % 12 + (12 if m[3] == "pm" else 0)
        out.append(f"{hour:02d}:{int(m[2] or 0):02d}")
    for m in re.finditer(r"\b([01]?\d|2[0-3]):([0-5]\d)\b", text or ""):
        value = f"{int(m[1]):02d}:{m[2]}"
        if value not in out:
            out.append(value)
    return out


_AMOUNT = re.compile(r"(?:₹|rs\.?|inr)?\s?(?<![\d.,:-])(\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d+(?:\.\d+)?)(?![\d,])"
                     r"(?!\s*(?:am|pm|:|st|nd|rd|th|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec|%|-\d|seconds|secs|"
                     r"minutes|mins|hours|hrs|days))", re.I)


def parse_amounts(text):
    """Money-like numbers with the 50 characters that precede them (for role inference)."""
    out = []
    for m in _AMOUNT.finditer(text or ""):
        raw = m.group(1)
        if re.fullmatch(r"\d{4}", raw) and raw.startswith("20"):
            continue  # a year
        value = float(raw.replace(",", ""))
        has_marker = "," in raw or bool(re.match(r"(₹|rs|inr)", m.group(0).strip(), re.I))
        if value < 100 and not has_marker:
            continue
        out.append((value, (text[max(0, m.start() - 50):m.start()]).lower()))
    return out


def error_codes(text):
    return re.findall(r"\b[A-Z][A-Z0-9]+(?:_[A-Z0-9]+)+\b", text or "")


def kv_pairs(line):
    return dict(re.findall(r"(\w+)=([^\s]+)", line))


def truncate(value, limit=1500):
    text = value if isinstance(value, str) else repr(value)
    return text if len(text) <= limit else text[:limit] + f"... [{len(text) - limit} chars truncated]"
