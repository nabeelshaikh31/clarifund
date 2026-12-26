import database.db as db
from database.queries import (
    get_category_breakdown,
    get_recent_transactions,
    get_summary_stats,
    get_user_by_id,
)


def _add_expenses(user_id, items):
    conn = db.get_db()
    try:
        conn.executemany(
            "INSERT INTO expenses (user_id, amount, category, date, description) "
            "VALUES (?, ?, ?, '2026-01-01', 'test')",
            [(user_id, amount, category) for category, amount in items],
        )
        conn.commit()
    finally:
        conn.close()


# ------------------------------------------------------------------ #
# get_user_by_id                                                      #
# ------------------------------------------------------------------ #


def test_get_user_by_id_returns_profile_dict(client):
    user = get_user_by_id(1)
    assert user["name"] == "Demo User"
    assert user["email"] == "demo@clarifund.com"
    month, year = user["member_since"].split()
    assert month.isalpha() and len(year) == 4 and year.isdigit()


def test_get_user_by_id_missing_returns_none(client):
    assert get_user_by_id(9999) is None


# ------------------------------------------------------------------ #
# get_summary_stats                                                   #
# ------------------------------------------------------------------ #


def test_seeded_user_summary(client):
    stats = get_summary_stats(1)
    assert round(stats["total_spent"], 2) == 344.24
    assert stats["transaction_count"] == 8
    assert stats["top_category"] == "Bills"


def test_summary_for_user_with_no_expenses(client):
    user_id = db.create_user("Empty User", "empty@clarifund.com", "password123")
    assert get_summary_stats(user_id) == {
        "total_spent": 0,
        "transaction_count": 0,
        "top_category": "—",
    }


def test_summary_ignores_other_users_expenses(client):
    user_id = db.create_user("Other User", "other@clarifund.com", "password123")
    _add_expenses(user_id, [("Food", 10.50)])

    other = get_summary_stats(user_id)
    assert round(other["total_spent"], 2) == 10.50
    assert other["transaction_count"] == 1
    assert other["top_category"] == "Food"

    seeded = get_summary_stats(1)
    assert round(seeded["total_spent"], 2) == 344.24
    assert seeded["transaction_count"] == 8


# ------------------------------------------------------------------ #
# get_recent_transactions                                             #
# ------------------------------------------------------------------ #


def test_transactions_newest_first_with_expected_keys(client):
    rows = get_recent_transactions(1)
    assert len(rows) == 8
    for row in rows:
        assert set(row.keys()) == {
            "id",
            "date",
            "description",
            "category",
            "amount",
            "repaid",
        }
    dates = [r["date"] for r in rows]
    assert dates == sorted(dates, reverse=True)
    assert round(sum(r["amount"] for r in rows), 2) == 344.24


def test_transactions_limit_respected(client):
    assert len(get_recent_transactions(1, limit=3)) == 3
    assert get_recent_transactions(1, limit=3) == get_recent_transactions(1)[:3]


def test_transactions_empty_for_user_with_no_expenses(client):
    user_id = db.create_user("New User", "new@clarifund.com", "password123")
    assert get_recent_transactions(user_id) == []


def test_transactions_exclude_other_users(client):
    user_id = db.create_user("Other", "other@clarifund.com", "password123")
    _add_expenses(user_id, [("Food", 9.99)])

    mine = get_recent_transactions(1)
    theirs = get_recent_transactions(user_id)
    assert len(mine) == 8
    assert [r["amount"] for r in theirs] == [9.99]


# ------------------------------------------------------------------ #
# get_category_breakdown                                              #
# ------------------------------------------------------------------ #


def test_seeded_user_breakdown(client):
    result = get_category_breakdown(1)
    assert len(result) == 7
    assert result[0]["name"] == "Bills"
    assert result[0]["amount"] == 120.00
    amounts = [item["amount"] for item in result]
    assert amounts == sorted(amounts, reverse=True)
    assert all(isinstance(item["pct"], int) for item in result)
    assert sum(item["pct"] for item in result) == 100
    assert round(sum(amounts), 2) == 344.24


def test_breakdown_rounding_remainder_goes_to_largest(client):
    user_id = db.create_user("Round", "round@clarifund.com", "pw12345")
    # Three equal thirds round to 33 each (99); the missing 1 goes to the first.
    _add_expenses(user_id, [("Food", 10.0), ("Bills", 10.0), ("Holiday", 10.0)])
    result = get_category_breakdown(user_id)
    assert [item["name"] for item in result] == ["Bills", "Food", "Holiday"]
    assert [item["pct"] for item in result] == [34, 33, 33]


def test_breakdown_rounding_overshoot_is_reduced(client):
    user_id = db.create_user("Over", "over@clarifund.com", "pw12345")
    # Six equal sixths round to 17 each (102); the extra 2 comes off the first.
    _add_expenses(user_id, [(c, 10.0) for c in "ABCDEF"])
    result = get_category_breakdown(user_id)
    assert [item["pct"] for item in result] == [15, 17, 17, 17, 17, 17]
    assert sum(item["pct"] for item in result) == 100


def test_breakdown_empty_for_user_with_no_expenses(client):
    user_id = db.create_user("Empty", "empty2@clarifund.com", "pw12345")
    assert get_category_breakdown(user_id) == []


def test_breakdown_excludes_other_users(client):
    user_id = db.create_user("Other", "other@clarifund.com", "pw12345")
    _add_expenses(user_id, [("Gifts", 50.0)])
    assert get_category_breakdown(user_id) == [
        {"name": "Gifts", "amount": 50.0, "pct": 100}
    ]
    assert "Gifts" not in [item["name"] for item in get_category_breakdown(1)]
