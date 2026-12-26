"""The rows shown on the review page, and read back from its form.

A row is a dict of strings, so a statement that was just read and a form that
was sent back with mistakes render the same way. Nothing here is trusted: the
route validates every row before saving it.
"""

from datetime import date
from decimal import Decimal

from statements.categories import (
    describe,
    group_by_payee,
    is_card_repayment,
    payee_of,
    plain_payee,
    suggest_category,
)
from statements.repayments import suggest_targets

# The choice meaning "Not an expense".
SKIP = "skip"
FIELDS = ("kind", "payee", "date", "description", "amount", "choice")
# Saved expenses offered for an incoming amount, relative to its date.
DAYS_BEFORE = 90
DAYS_AFTER = 30
# Limits that keep a tampered form, or a very long history, cheap to show.
MAX_FIELD_LENGTH = 500  # longer than any field may be, so it still fails
MAX_PAYEE_LENGTH = 200
MAX_SAVED_TARGETS = 50


def rows_from_statement(statement, max_description_length):
    rows = []
    for t in statement.transactions:
        payee = plain_payee(t.payee)
        description = describe(payee, t.reference)
        rows.append(
            {
                "kind": t.direction,
                "payee": payee[:max_description_length],
                "date": t.date.isoformat(),
                "description": description[:max_description_length],
                "amount": f"{t.amount:.2f}",
                "choice": "",
            }
        )
    return rows


def rows_from_form(form, limit):
    """Return the submitted rows: at most limit + 1, so excess is detectable."""
    rows = []
    while len(rows) <= limit and f"kind-{len(rows)}" in form:
        row = {
            name: form.get(f"{name}-{len(rows)}", "")[:MAX_FIELD_LENGTH]
            for name in FIELDS
        }
        row["kind"] = "in" if row["kind"] == "in" else "out"
        row["payee"] = row["payee"][:MAX_PAYEE_LENGTH]
        rows.append(row)
    return rows


def swap_direction(rows):
    """Treat money out as money in and the reverse, clearing the choices."""
    return [
        {**row, "kind": "out" if row["kind"] == "in" else "in", "choice": ""}
        for row in rows
    ]


def _pence(value):
    try:
        number = Decimal(str(value))
        if not number.is_finite() or abs(number) > 10**9:
            return None
        return int(round(number * 100))
    except ArithmeticError:  # not a number, or an exponent too big to handle
        return None


def _iso_date(value):
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _label(day, payee, pence):
    when = f"{day.day} {day:%b %Y}" if day else "No date"
    return f"{when} · {payee} · £{(pence or 0) / 100:,.2f}"


def _saved_candidate(expense):
    amount = _pence(expense["amount"])
    outstanding = amount - _pence(expense["repaid"])
    payee = payee_of(expense["description"] or expense["category"])
    label = _label(_iso_date(expense["date"]), payee, amount)
    if outstanding != amount:
        label += f" (£{outstanding / 100:,.2f} outstanding)"
    return {
        "value": f"saved:{expense['id']}",
        "payee": payee,
        "amount": amount,
        "outstanding": outstanding,
        "label": label,
    }


def _split_rows(rows, history, past_repayments):
    """Return (payments, money in), each row with what its page entry needs."""
    seen_expenses = {(e["date"], _pence(e["amount"])) for e in history}
    seen_repayments = {(r["date"], _pence(r["amount"])) for r in past_repayments}

    payments, money_in = [], []
    for index, row in enumerate(rows):
        pence = _pence(row["amount"])
        view = {
            **row,
            "index": index,
            "pence": pence,
            "value": None if pence is None else pence / 100,
        }
        if row["kind"] == "out":
            view["duplicate"] = (row["date"], pence) in seen_expenses
            view["card"] = is_card_repayment(row["payee"])
            payments.append(view)
        else:
            view["duplicate"] = (row["date"], pence) in seen_repayments
            money_in.append(view)
    return payments, money_in


def _payee_groups(payments, history):
    """Return one question per payee, adding the suggestion to each payment."""
    groups = []
    for members in group_by_payee(payments):
        suggestion = suggest_category(members[0]["payee"], history)
        for member in members:
            member["suggestion"] = suggestion
        groups.append(
            {
                "payee": members[0]["payee"],
                "payments": members,
                "rows": ",".join(str(member["index"]) for member in members),
                "suggestion": suggestion,
                "split": len({member["choice"] for member in members}) > 1,
                "card": members[0]["card"],
            }
        )
    return groups


def _limit_targets(candidates, wanted):
    """Return at most MAX_SAVED_TARGETS, always including the wanted values."""
    room = MAX_SAVED_TARGETS - sum(c["value"] in wanted for c in candidates)
    shown = []
    for candidate in candidates:
        if candidate["value"] in wanted:
            shown.append(candidate)
        elif room > 0:
            shown.append(candidate)
            room -= 1
    return shown


def _offer_targets(money_in, payments, history):
    """Add to each incoming amount the expenses it could be repaying."""
    upload_targets = [
        {
            "value": f"new:{p['index']}",
            "payee": p["payee"],
            "amount": p["pence"] or 0,
            "outstanding": p["pence"] or 0,
            "label": _label(_iso_date(p["date"]), p["payee"], p["pence"]),
        }
        for p in payments
    ]
    saved = [(date.fromisoformat(e["date"]), _saved_candidate(e)) for e in history]

    for item in money_in:
        received = _iso_date(item["date"])
        eligible = []
        for day, candidate in saved:
            # A difference in days cannot overflow, unlike adding to a date.
            in_window = (
                received is not None
                and candidate["outstanding"] > 0
                and -DAYS_AFTER <= (received - day).days <= DAYS_BEFORE
            )
            if in_window or candidate["value"] == item["choice"]:
                eligible.append(candidate)

        candidates = upload_targets + eligible
        by_value = {c["value"]: c for c in candidates}
        suggested = suggest_targets(item["payee"], item["pence"], candidates)
        item["upload_targets"] = upload_targets
        item["saved_targets"] = _limit_targets(eligible, {item["choice"], *suggested})
        item["suggestions"] = [by_value[value] for value in suggested]


def build_view(rows, history, past_repayments):
    """Return what the review page needs beyond the rows themselves.

    history is the user's expenses, newest first, each with a repaid total.
    """
    payments, money_in = _split_rows(rows, history, past_repayments)
    groups = _payee_groups(payments, history)
    _offer_targets(money_in, payments, history)
    return {"payments": payments, "money_in": money_in, "groups": groups}
