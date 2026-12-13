"""On-screen daily collection report (no export available today)."""


def daily_report(conn, day):
    rows = conn.execute(
        "SELECT p.id, p.account_id, a.customer_name, p.amount, p.status, p.channel, p.agent_id "
        "FROM payments p JOIN accounts a ON a.id = p.account_id "
        "WHERE date(p.paid_at) = ? AND p.status = 'SETTLED' ORDER BY p.paid_at",
        (day,),
    ).fetchall()
    return [dict(r) for r in rows]
