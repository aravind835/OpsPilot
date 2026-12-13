"""Aggregates shown on the Collections dashboard."""


def collection_summary(conn, day):
    """Totals for one business day, as displayed on the dashboard tile."""
    rows = conn.execute(
        "SELECT amount, status FROM payments WHERE date(paid_at) = ?",
        (day,),
    ).fetchall()
    total = sum(row["amount"] for row in rows)
    return {
        "day": day,
        "total_collected": round(total, 2),
        "payment_count": len(rows),
    }
