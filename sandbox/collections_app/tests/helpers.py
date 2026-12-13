import sqlite3

from app.db import init_schema


def memory_db(payments=()):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    init_schema(conn)
    conn.execute("INSERT INTO accounts VALUES ('AC1','Test Customer','+910000000000','Asia/Kolkata',1000)")
    for i, (amount, status) in enumerate(payments, start=1):
        conn.execute("INSERT INTO payments VALUES (?,?,?,?,?,?,?)",
                     (f"P{i}", "AC1", "AG1", amount, status, "UPI", "2026-12-10T10:00:00"))
    conn.commit()
    return conn
