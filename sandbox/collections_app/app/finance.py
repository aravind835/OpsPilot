"""Finance settlement report: the books of record for collected money."""


def settled_total(conn, day):
    row = conn.execute(
        "SELECT COALESCE(SUM(amount), 0) AS total, COUNT(*) AS n "
        "FROM payments WHERE date(paid_at) = ? AND status = 'SETTLED'",
        (day,),
    ).fetchone()
    return {"day": day, "settled_total": round(row["total"], 2), "settled_count": row["n"]}
