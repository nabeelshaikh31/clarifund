import os
import sqlite3
from datetime import date

from werkzeug.security import generate_password_hash

# Set DB_PATH when deploying so the database lives on persistent storage.
DB_PATH = os.environ.get("DB_PATH") or os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "expense_tracker.db",
)

CATEGORIES = [
    "Food",
    "Transport",
    "Bills",
    "Health",
    "Entertainment",
    "Shopping",
    "Investment",
    "Charity",
    "Family",
    "Holiday",
    "Other",
]

# The largest id SQLite can store.
MAX_ROW_ID = 2**63 - 1

# What has been repaid on an expense, and what is still unpaid, in whole pence
# so that float rounding can never let repayments add up to more than it.
_REPAID_PENCE = (
    "(SELECT COALESCE(SUM(CAST(ROUND(r.amount * 100) AS INTEGER)), 0) "
    "FROM repayments r WHERE r.expense_id = expenses.id)"
)
_OUTSTANDING_PENCE = "CAST(ROUND(expenses.amount * 100) AS INTEGER) - " + _REPAID_PENCE


class RepaymentError(ValueError):
    """A repayment points at an expense that cannot take it."""


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    conn = get_db()
    try:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                name          TEXT NOT NULL,
                email         TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                created_at    TEXT DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS expenses (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id     INTEGER NOT NULL REFERENCES users(id),
                amount      REAL NOT NULL,
                category    TEXT NOT NULL,
                date        TEXT NOT NULL,
                description TEXT,
                created_at  TEXT DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS repayments (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id     INTEGER NOT NULL REFERENCES users(id),
                expense_id  INTEGER NOT NULL
                            REFERENCES expenses(id) ON DELETE CASCADE,
                amount      REAL NOT NULL,
                date        TEXT NOT NULL,
                description TEXT,
                created_at  TEXT DEFAULT (datetime('now'))
            );

            CREATE INDEX IF NOT EXISTS idx_repayments_expense
                ON repayments(expense_id);

            -- Statement reviews already saved, so none is saved twice.
            CREATE TABLE IF NOT EXISTS uploads (
                user_id     INTEGER NOT NULL REFERENCES users(id),
                upload_id   TEXT NOT NULL,
                created_at  TEXT DEFAULT (datetime('now')),
                PRIMARY KEY (user_id, upload_id)
            );
            """)
        conn.commit()
    finally:
        conn.close()


def create_user(name, email, password):
    """Insert a new user and return its id.

    Raises sqlite3.IntegrityError if the email is already registered.
    """
    conn = get_db()
    try:
        cursor = conn.execute(
            "INSERT INTO users (name, email, password_hash) VALUES (?, ?, ?)",
            (name, email, generate_password_hash(password)),
        )
        conn.commit()
        return cursor.lastrowid
    finally:
        conn.close()


def _insert_expense(conn, user_id, amount, category, expense_date, description):
    cursor = conn.execute(
        "INSERT INTO expenses (user_id, amount, category, date, description) "
        "VALUES (?, ?, ?, ?, ?)",
        (user_id, amount, category, expense_date, description),
    )
    return cursor.lastrowid


def create_expense(user_id, amount, category, expense_date, description):
    """Insert a new expense and return its id."""
    conn = get_db()
    try:
        expense_id = _insert_expense(
            conn, user_id, amount, category, expense_date, description
        )
        conn.commit()
        return expense_id
    finally:
        conn.close()


def get_expense(expense_id, user_id):
    """Return this user's expense row, or None if there is no such expense."""
    # sqlite3 raises OverflowError for ids it cannot store.
    if expense_id > MAX_ROW_ID:
        return None
    conn = get_db()
    try:
        return conn.execute(
            "SELECT * FROM expenses WHERE id = ? AND user_id = ?",
            (expense_id, user_id),
        ).fetchone()
    finally:
        conn.close()


def update_expense(expense_id, user_id, amount, category, expense_date, description):
    """Update this user's expense and return the number of rows changed.

    Nothing changes if the new amount is less than what has been repaid.
    """
    conn = get_db()
    try:
        cursor = conn.execute(
            "UPDATE expenses SET amount = ?, category = ?, date = ?, description = ? "
            "WHERE id = ? AND user_id = ? "
            "AND CAST(ROUND(? * 100) AS INTEGER) >= " + _REPAID_PENCE,
            (amount, category, expense_date, description, expense_id, user_id, amount),
        )
        conn.commit()
        return cursor.rowcount
    finally:
        conn.close()


def delete_expense(expense_id, user_id):
    """Delete this user's expense and return the number of rows removed."""
    # sqlite3 raises OverflowError for ids it cannot store.
    if expense_id > MAX_ROW_ID:
        return 0
    conn = get_db()
    try:
        cursor = conn.execute(
            "DELETE FROM expenses WHERE id = ? AND user_id = ?",
            (expense_id, user_id),
        )
        conn.commit()
        return cursor.rowcount
    finally:
        conn.close()


def _insert_repayment(conn, user_id, expense_id, pence, repaid_date, description):
    conn.execute(
        "INSERT INTO repayments (user_id, expense_id, amount, date, description) "
        "VALUES (?, ?, ?, ?, ?)",
        (user_id, expense_id, pence / 100, repaid_date, description),
    )


def _find_outstanding(conn, expense_id, user_id):
    """Return this user's expense date and unpaid pence, or None."""
    if expense_id > MAX_ROW_ID:
        return None
    return conn.execute(
        "SELECT date, " + _OUTSTANDING_PENCE + " AS pence FROM expenses "
        "WHERE id = ? AND user_id = ?",
        (expense_id, user_id),
    ).fetchone()


def add_repayment(user_id, expense_id, amount, repaid_date, description):
    """Record a repayment and return True, or False if it is more than is owed."""
    pence = round(amount * 100)
    conn = get_db()
    try:
        # Take the write lock before reading, so two requests cannot both fit.
        conn.execute("BEGIN IMMEDIATE")
        expense = _find_outstanding(conn, expense_id, user_id)
        if expense is None or pence > expense["pence"]:
            conn.rollback()
            return False
        _insert_repayment(conn, user_id, expense_id, pence, repaid_date, description)
        conn.commit()
        return True
    finally:
        conn.close()


def delete_repayment(repayment_id, expense_id, user_id):
    """Delete this user's repayment and return the number of rows removed."""
    if repayment_id > MAX_ROW_ID or expense_id > MAX_ROW_ID:
        return 0
    conn = get_db()
    try:
        cursor = conn.execute(
            "DELETE FROM repayments WHERE id = ? AND expense_id = ? AND user_id = ?",
            (repayment_id, expense_id, user_id),
        )
        conn.commit()
        return cursor.rowcount
    finally:
        conn.close()


class AlreadySavedError(Exception):
    """This statement review has been saved before."""


def save_statement(user_id, expenses, repayments, upload_id=None):
    """Insert a reviewed statement: everything, or nothing if any part fails.

    expenses are dicts of create_expense() arguments plus their "row" number.
    repayments have amount, repaid_date, description and target, which is
    ("new", row) for an expense in this call or ("saved", expense id).

    A repayment larger than what is unpaid is cut down to it. Returns the
    number of expenses and repayments added, how many were cut down, and the
    dates of the expenses affected. Raises RepaymentError for a target that is
    missing, belongs to someone else or is already fully repaid, and
    AlreadySavedError if this upload_id has been saved before.
    """
    new_ids, dates, capped = {}, [], 0
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        if upload_id is not None:
            # In the same transaction, so of two identical requests only one
            # can save.
            cursor = conn.execute(
                "INSERT OR IGNORE INTO uploads (user_id, upload_id) VALUES (?, ?)",
                (user_id, upload_id),
            )
            if not cursor.rowcount:
                raise AlreadySavedError

        for expense in expenses:
            new_ids[expense["row"]] = _insert_expense(
                conn,
                user_id,
                expense["amount"],
                expense["category"],
                expense["expense_date"],
                expense["description"],
            )
            dates.append(expense["expense_date"])

        for repayment in sorted(repayments, key=lambda r: r["repaid_date"]):
            source, reference = repayment["target"]
            expense_id = new_ids.get(reference) if source == "new" else reference
            target = None
            if expense_id is not None:
                target = _find_outstanding(conn, expense_id, user_id)
            if target is None:
                raise RepaymentError("A linked expense could not be found.")
            if target["pence"] <= 0:
                raise RepaymentError("A linked expense is already fully repaid.")

            pence = round(repayment["amount"] * 100)
            if pence > target["pence"]:
                pence, capped = target["pence"], capped + 1
            _insert_repayment(
                conn,
                user_id,
                expense_id,
                pence,
                repayment["repaid_date"],
                repayment["description"],
            )
            dates.append(target["date"])

        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return {
        "expenses": len(expenses),
        "repayments": len(repayments),
        "capped": capped,
        "dates": dates,
    }


def get_user_by_email(email):
    """Return the users row for this email, or None if not registered."""
    conn = get_db()
    try:
        return conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
    finally:
        conn.close()


def get_user_by_id(user_id):
    """Return the users row for this id, or None if it doesn't exist."""
    conn = get_db()
    try:
        return conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    finally:
        conn.close()


def seed_db():
    # The demo password is public, so deployments set SEED_DEMO_USER=0.
    if os.environ.get("SEED_DEMO_USER") == "0":
        return

    conn = get_db()
    try:
        if conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] > 0:
            return

        cursor = conn.execute(
            "INSERT INTO users (name, email, password_hash) VALUES (?, ?, ?)",
            ("Demo User", "demo@clarifund.com", generate_password_hash("demo123")),
        )
        user_id = cursor.lastrowid

        today = date.today()
        samples = [
            (1, "Bills", 120.00, "Electricity bill"),
            (3, "Food", 42.50, "Groceries"),
            (5, "Transport", 18.00, "Metro card top-up"),
            (8, "Health", 35.00, "Pharmacy"),
            (12, "Entertainment", 25.00, "Movie night"),
            (15, "Shopping", 64.99, "New headphones case"),
            (18, "Other", 10.00, "Misc"),
            (22, "Food", 28.75, "Dinner out"),
        ]
        conn.executemany(
            "INSERT INTO expenses (user_id, amount, category, date, description) "
            "VALUES (?, ?, ?, ?, ?)",
            [
                (
                    user_id,
                    amount,
                    category,
                    today.replace(day=day).isoformat(),
                    description,
                )
                for day, category, amount, description in samples
            ],
        )
        conn.commit()
    finally:
        conn.close()
