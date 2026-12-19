import pytest
from werkzeug.security import check_password_hash

from tests.conftest import fetch_users

VALID = {
    "name": "Test User",
    "email": "test@example.com",
    "password": "secret123",
    "confirm_password": "secret123",
}


def post(client, **overrides):
    return client.post("/register", data={**VALID, **overrides})


def test_get_renders_form(client):
    resp = client.get("/register")
    assert resp.status_code == 200
    assert b'name="confirm_password"' in resp.data


def test_valid_registration_redirects_and_stores_hash(client):
    resp = post(client)
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/login")

    users = fetch_users()
    assert len(users) == 2  # demo user + new user
    new = users[-1]
    assert new["email"] == "test@example.com"
    assert new["password_hash"] != "secret123"
    assert check_password_hash(new["password_hash"], "secret123")


def test_success_message_shown_on_login(client):
    resp = post(client)
    page = client.get(resp.headers["Location"])
    assert b"Account created" in page.data


def test_password_mismatch(client):
    resp = post(client, confirm_password="different")
    assert resp.status_code == 200
    assert b"Passwords do not match" in resp.data
    assert len(fetch_users()) == 1


def test_duplicate_email_repeated(client):
    assert post(client).status_code == 302
    for _ in range(2):
        resp = post(client)
        assert resp.status_code == 200
        assert b"Email already registered" in resp.data
    assert len(fetch_users()) == 2


def test_duplicate_email_different_case(client):
    post(client)
    resp = post(client, email="  TEST@Example.com ")
    assert resp.status_code == 200
    assert b"Email already registered" in resp.data
    assert len(fetch_users()) == 2


def test_duplicate_of_seeded_demo_user(client):
    resp = post(client, email="demo@clarifund.com")
    assert b"Email already registered" in resp.data
    assert len(fetch_users()) == 1


@pytest.mark.parametrize("field", ["name", "email", "password", "confirm_password"])
def test_empty_field(client, field):
    resp = post(client, **{field: ""})
    assert resp.status_code == 200
    assert b"All fields are required" in resp.data
    assert len(fetch_users()) == 1


def test_form_keeps_name_and_email_not_password(client):
    resp = post(client, confirm_password="different")
    assert b'value="Test User"' in resp.data
    assert b'value="test@example.com"' in resp.data
    assert b"secret123" not in resp.data


def test_unsupported_method(client):
    assert client.put("/register").status_code == 405
