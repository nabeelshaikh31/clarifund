import re

import pytest

import database.db as db
from tests.conftest import fetch_users

DEMO = {"email": "demo@clarifund.com", "password": "demo123"}
EXPENSE = {"amount": "5.00", "category": "Food", "date": "2025-01-02"}


@pytest.fixture
def csrf_client(client):
    client.application.config["CSRF_ENABLED"] = True
    return client


def token_from(client, path):
    html = client.get(path).get_data(as_text=True)
    return re.search(r'name="csrf_token" value="([0-9a-f]+)"', html).group(1)


def expense_count():
    conn = db.get_db()
    try:
        return conn.execute("SELECT COUNT(*) FROM expenses").fetchone()[0]
    finally:
        conn.close()


def log_in(client):
    token = token_from(client, "/login")
    return client.post("/login", data={**DEMO, "csrf_token": token})


@pytest.mark.parametrize(
    "path", [
        "/login",
        "/register",
        "/expenses/add",
        "/expenses/1/edit",
        "/expenses/1/delete",
        "/expenses/1/repayments",
        "/expenses/1/repayments/1/delete",
        "/expenses/upload",
        "/expenses/upload/save",
    ]
)
@pytest.mark.parametrize("extra", [{}, {"csrf_token": "wrong"}, {"csrf_token": "é"}])
def test_post_without_valid_token_is_rejected(csrf_client, path, extra):
    log_in(csrf_client)
    before = expense_count(), len(fetch_users())

    response = csrf_client.post(path, data={**EXPENSE, **extra})

    assert response.status_code == 400
    assert (expense_count(), len(fetch_users())) == before


def test_add_expense_with_valid_token_saves(csrf_client):
    assert log_in(csrf_client).status_code == 302
    token = token_from(csrf_client, "/expenses/add")
    before = expense_count()

    response = csrf_client.post("/expenses/add", data={**EXPENSE, "csrf_token": token})

    assert response.status_code == 302
    assert expense_count() == before + 1


def test_login_replaces_the_earlier_session(csrf_client):
    with csrf_client.session_transaction() as session:
        session["leftover"] = "x"

    log_in(csrf_client)

    with csrf_client.session_transaction() as session:
        assert "leftover" not in session
