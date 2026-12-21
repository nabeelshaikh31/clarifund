from database import queries

DEMO = {"email": "demo@clarifund.com", "password": "demo123"}


def login(client, **creds):
    return client.post("/login", data=creds or DEMO)


def register_and_login(client):
    client.post(
        "/register",
        data={
            "name": "New Person",
            "email": "new@example.com",
            "password": "secret123",
            "confirm_password": "secret123",
        },
    )
    return login(client, email="new@example.com", password="secret123")


def test_guest_redirected_to_login(client):
    resp = client.get("/profile")
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/login")


def test_logged_in_renders_account_details(client):
    login(client)
    resp = client.get("/profile")
    assert resp.status_code == 200
    assert b"Demo User" in resp.data
    assert b"demo@clarifund.com" in resp.data
    assert b"Member since" in resp.data
    assert b"coming in Step 4" not in resp.data


def test_seeded_totals_and_top_category(client):
    login(client)
    html = client.get("/profile").data.decode()
    assert "£344.24" in html
    assert "Top category" in html
    assert html.index("Bills") < html.index("Shopping")


def test_amounts_use_pound_sign(client):
    login(client)
    html = client.get("/profile").data.decode()
    assert "£120.00" in html
    assert "$" not in html and "₹" not in html


def test_recent_expenses_newest_first(client):
    login(client)
    html = client.get("/profile").data.decode()
    assert html.index("Dinner out") < html.index("Electricity bill")


def test_empty_state_for_new_user(client):
    register_and_login(client)
    resp = client.get("/profile")
    assert resp.status_code == 200
    assert b"No expenses yet" in resp.data


def test_user_does_not_see_other_users_expenses(client):
    register_and_login(client)
    resp = client.get("/profile")
    assert b"Electricity bill" not in resp.data


def test_stale_session_redirects_and_clears(client):
    with client.session_transaction() as sess:
        sess["user_id"] = 9999
    resp = client.get("/profile")
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/login")
    with client.session_transaction() as sess:
        assert "user_id" not in sess


def test_nav_profile_link_only_when_logged_in(client):
    assert b'href="/profile"' not in client.get("/").data
    login(client)
    assert b'href="/profile"' in client.get("/").data


def test_profile_helpers_for_demo_user(client):
    stats = queries.get_summary_stats(1)
    assert stats["transaction_count"] == 8
    assert round(stats["total_spent"], 2) == 344.24
    assert stats["top_category"] == "Bills"

    breakdown = queries.get_category_breakdown(1)
    assert breakdown[0]["name"] == "Bills"
    assert sum(c["pct"] for c in breakdown) == 100

    recent = queries.get_recent_transactions(1, limit=3)
    assert len(recent) == 3
    assert recent[0]["date"] >= recent[1]["date"] >= recent[2]["date"]


def test_login_redirects_to_profile(client):
    resp = login(client)
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/profile")


def test_logged_in_user_skips_login_and_register(client):
    login(client)
    for path in ("/login", "/register"):
        resp = client.get(path)
        assert resp.status_code == 302
        assert resp.headers["Location"].endswith("/profile")
