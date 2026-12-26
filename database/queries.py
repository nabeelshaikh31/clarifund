"""Read-only query helpers. No Flask imports.

An expense's cost to the user is its amount less what others have paid back.
Totals use that net cost, in the expense's own category and month.
"""

from datetime import datetime

from database.db import get_db

# What has been paid back on the expense in the surrounding query.
_REPAID = (
    "(SELECT COALESCE(SUM(r.amount), 0) FROM repayments r "
    "WHERE r.expense_id = expenses.id)"
)
_NET_TOTAL = "ROUND(COALESCE(SUM(amount - " + _REPAID + "), 0), 2)"


def _date_filter(date_from, date_to):
    """Return the SQL clause and params limiting expenses to a date range.

    Applies only when both bounds are given. The clause is a constant; the
    dates are always passed as parameters.
    """
    if date_from and date_to:
        return " AND date BETWEEN ? AND ?", (date_from, date_to)
    return "", ()


def get_user_by_id(user_id):
    """Return a dict with name, email and member_since, or None if not found."""
    conn = get_db()
    try:
        row = conn.execute(
            "SELECT name, email, created_at FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    finally:
        conn.close()

    if row is None:
        return None

    created = datetime.strptime(row["created_at"][:10], "%Y-%m-%d")
    return {
        "name": row["name"],
        "email": row["email"],
        "member_since": created.strftime("%B %Y"),
    }


def get_summary_stats(user_id, date_from=None, date_to=None):
    """Return total_spent, transaction_count and top_category for the user."""
    clause, params = _date_filter(date_from, date_to)
    conn = get_db()
    try:
        totals = conn.execute(
            "SELECT " + _NET_TOTAL + " AS total, COUNT(*) AS cnt "
            "FROM expenses WHERE user_id = ?" + clause,
            (user_id, *params),
        ).fetchone()
        top = conn.execute(
            "SELECT category, "
            + _NET_TOTAL
            + " AS total FROM expenses WHERE user_id = ?"
            + clause
            + " GROUP BY category HAVING total > 0"
            + " ORDER BY total DESC, category ASC LIMIT 1",
            (user_id, *params),
        ).fetchone()
    finally:
        conn.close()

    if totals["cnt"] == 0:
        return {"total_spent": 0, "transaction_count": 0, "top_category": "—"}

    return {
        "total_spent": float(totals["total"]),
        "transaction_count": totals["cnt"],
        "top_category": top["category"] if top else "—",
    }


def get_recent_transactions(user_id, limit=10, date_from=None, date_to=None):
    """Return the user's newest expenses as a list of dicts.

    limit=None returns every matching expense. amount is what was paid;
    repaid is how much of it has come back.
    """
    clause, params = _date_filter(date_from, date_to)
    conn = get_db()
    try:
        rows = conn.execute(
            "SELECT id, date, description, category, amount, "
            + _REPAID
            + " AS repaid FROM expenses WHERE user_id = ?"
            + clause
            + " ORDER BY date DESC, id DESC LIMIT ?",
            # SQLite reads a negative limit as no limit.
            (user_id, *params, -1 if limit is None else limit),
        ).fetchall()
    finally:
        conn.close()

    return [
        {
            "id": row["id"],
            "date": row["date"],
            "description": row["description"],
            "category": row["category"],
            "amount": row["amount"],
            "repaid": round(row["repaid"], 2),
        }
        for row in rows
    ]


def get_category_breakdown(user_id, date_from=None, date_to=None):
    """Return per-category amount and integer pct (summing to 100), largest first."""
    clause, params = _date_filter(date_from, date_to)
    conn = get_db()
    try:
        rows = conn.execute(
            "SELECT category, "
            + _NET_TOTAL
            + " AS total FROM expenses WHERE user_id = ?"
            + clause
            + " GROUP BY category HAVING total > 0 ORDER BY total DESC, category ASC",
            (user_id, *params),
        ).fetchall()
    finally:
        conn.close()

    grand_total = sum(row["total"] for row in rows)
    if not rows or grand_total <= 0:
        return []

    breakdown = [
        {
            "name": row["category"],
            "amount": row["total"],
            "pct": int(round(row["total"] * 100 / grand_total)),
        }
        for row in rows
    ]
    breakdown[0]["pct"] += 100 - sum(item["pct"] for item in breakdown)
    return breakdown


def get_expense_history(user_id):
    """Return every expense of the user's, newest first, with its repaid total."""
    conn = get_db()
    try:
        rows = conn.execute(
            "SELECT id, date, amount, description, category, "
            + _REPAID
            + " AS repaid FROM expenses WHERE user_id = ? "
            "ORDER BY date DESC, id DESC",
            (user_id,),
        ).fetchall()
    finally:
        conn.close()
    return [dict(row) for row in rows]


def get_repayment_history(user_id):
    """Return the date and amount of every repayment the user has recorded."""
    conn = get_db()
    try:
        rows = conn.execute(
            "SELECT date, amount FROM repayments WHERE user_id = ?", (user_id,)
        ).fetchall()
    finally:
        conn.close()
    return [dict(row) for row in rows]


def get_repayments(expense_id, user_id):
    """Return the repayments on one of the user's expenses, oldest first."""
    conn = get_db()
    try:
        rows = conn.execute(
            "SELECT id, amount, date, description FROM repayments "
            "WHERE expense_id = ? AND user_id = ? ORDER BY date, id",
            (expense_id, user_id),
        ).fetchall()
    finally:
        conn.close()
    return [dict(row) for row in rows]
