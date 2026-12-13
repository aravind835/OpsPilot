"""Deterministically builds the sandbox database and application log.

python seed.py [--db data/collections.db] [--logs logs/app.log]
"""
import argparse
import os
import random
import sqlite3
from datetime import date, timedelta

from app.db import init_schema

HERE = os.path.dirname(os.path.abspath(__file__))
START = date(2026, 12, 1)
DAYS = 12
# On the 10th the only non-settled payments are reversals (NACH bounces).
REVERSAL_ONLY_DAY = date(2026, 12, 10)


def build(db_path, log_path):
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    if os.path.exists(db_path):
        os.remove(db_path)
    rng = random.Random(42)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    init_schema(conn)
    logs = []

    agents = [(f"AG{i:02d}", f"Agent {i:02d}", "tele-collections" if i <= 8 else "field") for i in range(1, 11)]
    conn.executemany("INSERT INTO agents VALUES (?,?,?)", agents)
    accounts = []
    for i in range(1, 61):
        accounts.append((f"AC{i:04d}", f"Customer {i:04d}", f"+9198{rng.randint(10000000, 99999999)}",
                         "Asia/Kolkata", round(rng.uniform(5000, 90000), 2)))
    conn.executemany("INSERT INTO accounts VALUES (?,?,?,?,?)", accounts)

    pid = 0
    for d in range(DAYS):
        day = START + timedelta(days=d)
        settled_total, count = 0.0, 0
        for _ in range(rng.randint(9, 14)):
            pid += 1
            amount = float(rng.choice([1500, 2000, 2500, 3200, 4100, 5000, 6750, 8000, 12000]))
            roll = rng.random()
            if day == REVERSAL_ONLY_DAY:
                status = "REVERSED" if roll < 0.18 else "SETTLED"
            else:
                status = ("SETTLED" if roll < 0.80 else "REVERSED" if roll < 0.88
                          else "CHARGEBACK" if roll < 0.94 else "PENDING")
            account = rng.choice(accounts)[0]
            agent = rng.choice(agents)[0]
            ts = f"{day.isoformat()}T{rng.randint(9, 20):02d}:{rng.randint(0, 59):02d}:00"
            channel = rng.choice(["UPI", "NACH", "CARD", "NETBANKING"])
            conn.execute("INSERT INTO payments VALUES (?,?,?,?,?,?,?)",
                         (f"P{pid:05d}", account, agent, amount, status, channel, ts))
            if status == "SETTLED":
                settled_total += amount
            else:
                reason = {"REVERSED": "NACH_BOUNCE", "CHARGEBACK": "CARD_DISPUTE",
                          "PENDING": "AWAITING_BANK_CONFIRMATION"}[status]
                logs.append((ts, "WARN", f"payments.webhook payment_id=P{pid:05d} status={status} "
                                         f"amount={amount:.2f} reason={reason}"))
            count += 1
        logs.append((f"{day.isoformat()}T23:55:00", "INFO",
                     f"finance.settlement day={day.isoformat()} settled_total={settled_total:.2f}"))

        # dialer activity, customer local time
        for _ in range(rng.randint(25, 35)):
            hour = rng.randint(7, 21)
            minute = rng.randint(0, 59)
            local = f"{hour:02d}:{minute:02d}"
            agent = rng.choice(agents[:8])[0]
            account = rng.choice(accounts)[0]
            attempt_ts = f"{day.isoformat()}T{local}:00"
            if not ("08:00" <= local < "19:00"):
                outcome, reason = "BLOCKED", "outside_calling_window"
                logs.append((attempt_ts, "INFO", f"dialer.call_blocked agent={agent} account={account} "
                                                 f"local_time={local} reason={reason} policy=BR-001"))
            else:
                outcome, reason = rng.choice(["CONNECTED", "NO_ANSWER", "CONNECTED"]), None
                logs.append((attempt_ts, "INFO", f"dialer.call_placed agent={agent} account={account} "
                                                 f"local_time={local} outcome={outcome}"))
            conn.execute("INSERT INTO call_attempts VALUES (?,?,?,?,?,?)",
                         (f"C{d:02d}{rng.randint(0, 99999):05d}", account, agent, attempt_ts, outcome, reason))

        # WhatsApp: payment_reminder template was edited on the 8th and is awaiting provider approval
        for _ in range(rng.randint(4, 7)):
            ts = f"{day.isoformat()}T{rng.randint(9, 18):02d}:{rng.randint(0, 59):02d}:00"
            account = rng.choice(accounts)[0]
            if day >= date(2026, 12, 8):
                logs.append((ts, "ERROR", f"whatsapp.send template=payment_reminder account={account} "
                                          f"error=TEMPLATE_NOT_APPROVED provider_status=PENDING_APPROVAL"))
            else:
                logs.append((ts, "INFO", f"whatsapp.send template=payment_reminder account={account} status=SENT"))

    # what the dashboard computed each night (it includes non-settled payments)
    for d in range(DAYS):
        day = (START + timedelta(days=d)).isoformat()
        row = conn.execute("SELECT COALESCE(SUM(amount),0) t, COUNT(*) n FROM payments WHERE date(paid_at)=?",
                           (day,)).fetchone()
        logs.append((f"{day}T23:58:00", "INFO",
                     f"dashboard.summary day={day} total_collected={row['t']:.2f} payment_count={row['n']}"))
    logs.append(("2026-12-11T10:15:00", "WARN", "dialer.latency p95_ms=1840 endpoint=/next-account"))

    conn.commit()
    conn.close()
    logs.sort(key=lambda r: r[0])
    with open(log_path, "w", encoding="utf-8") as fh:
        for ts, level, msg in logs:
            fh.write(f"{ts} {level} {msg}\n")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=os.path.join(HERE, "data", "collections.db"))
    ap.add_argument("--logs", default=os.path.join(HERE, "logs", "app.log"))
    args = ap.parse_args()
    build(args.db, args.logs)
    print(f"seeded {args.db} and {args.logs}")
