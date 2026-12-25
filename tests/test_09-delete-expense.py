"""Tests for spec 09: delete expense (GET and POST /expenses/<id>/delete).

The `client` fixture (conftest.py) points the database at a temporary file, so
`app` is never imported here.
"""

import html as html_lib
import re
from datetime import date
from html.parser import HTMLParser

import pytest
from flask import message_flashed

import database.db as db
import database.queries as queries

TODAY = date.today()
SUCCESS = "Expense deleted."
EMAIL = "deleter@example.com"
OTHER_EMAIL = "bystander@example.com"
PASSWORD = "secret123"
HUGE_ID = 99999999999999999999
DELETE_HREF = re.compile(r"^/expenses/(\d+)/delete$")
EDIT_HREF = re.compile(r"^/expenses/(\d+)/edit$")

ORIGINAL = {
    "amount": 1234.5,
    "category": "Entertainment",
    "date": "2025-03-09",
    "description": "Duplicate concert ticket",
}


# ------------------------------------------------------------------ #
# Helpers                                                             #
# ------------------------------------------------------------------ #


def delete_url(expense_id):
    return f"/expenses/{expense_id}/delete"


def query(sql, params=()):
    conn = db.get_db()
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def snapshot():
    return [tuple(row) for row in query("SELECT * FROM expenses ORDER BY id")]


def expense_ids():
    return {row["id"] for row in query("SELECT id FROM expenses")}


def add_row(user_id, **overrides):
    values = {**ORIGINAL, **overrides}
    return db.create_expense(
        user_id,
        values["amount"],
        values["category"],
        values["date"],
        values["description"],
    )


def login(client, email):
    resp = client.post("/login", data={"email": email, "password": PASSWORD})
    assert resp.status_code == 302, "Login should succeed"


def get_html(client, url="/profile", **params):
    resp = client.get(url, query_string=params or None)
    assert resp.status_code == 200, f"Expected 200 from {url}, got {resp.status_code}"
    return resp.data.decode()


def post_delete(client, target_id, **data):
    """Confirm a delete and check it redirects to the profile."""
    resp = client.post(delete_url(target_id), data=data)
    assert resp.status_code in (302, 303), f"Expected redirect, got {resp.status_code}"
    assert resp.headers["Location"].endswith("/profile")
    return resp


def send(client, method, url):
    return getattr(client, method)(url)


class PageParser(HTMLParser):
    """Collects forms, fields and the text of selected elements."""

    TEXT_TAGS = ("a", "button", "h1", "title")

    def __init__(self):
        super().__init__()
        self.elements = {tag: [] for tag in self.TEXT_TAGS}
        self.forms = []
        self.fields = {}
        self._open = {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            self.forms.append(attrs)
        if tag in ("input", "select", "textarea") and attrs.get("name"):
            self.fields[attrs["name"]] = attrs
        if tag in self.TEXT_TAGS:
            self._open[tag] = {"attrs": attrs, "text": ""}

    def handle_endtag(self, tag):
        item = self._open.pop(tag, None)
        if item is None:
            return
        item["text"] = " ".join(item["text"].split())
        self.elements[tag].append(item)

    def handle_data(self, data):
        for item in self._open.values():
            item["text"] += data


def parse(page):
    parser = PageParser()
    parser.feed(page)
    return parser


def texts(page, tag):
    return [item["text"] for item in parse(page).elements[tag]]


def links_matching(page, pattern):
    """Return (expense id, accessible name) for every link matching pattern."""
    found = []
    for link in parse(page).elements["a"]:
        match = pattern.match(link["attrs"].get("href", ""))
        if match:
            name = link["attrs"].get("aria-label") or link["text"]
            found.append((int(match.group(1)), name))
    return found


def delete_links(page):
    return links_matching(page, DELETE_HREF)


def section_with(page, marker):
    for section in re.findall(r"<section\b.*?</section>", page, re.S):
        if marker in section:
            return section
    return ""


def summary_of(page):
    """Return (total, count, top category) from the profile summary."""
    section = section_with(page, "Total spent")
    assert section, "Expected the spending summary to be rendered"
    total = re.search(r"£[\d,]+\.\d{2}", section)
    count = re.search(r"Expenses\s*</dt>\s*<dd[^>]*>\s*(\d+)", section)
    top = re.search(r"Top category\s*</dt>\s*<dd[^>]*>\s*(.*?)\s*</dd>", section, re.S)
    assert total and count and top, "Expected total, count and top category"
    return total.group(0), int(count.group(1)), top.group(1)


def recent_rows(page):
    """Return the cell contents of each row under Recent expenses."""
    section = section_with(page, "Recent expenses")
    rows = [
        re.findall(r"<td[^>]*>\s*(.*?)\s*</td>", row, re.S)
        for row in re.findall(r"<tr\b.*?</tr>", section, re.S)
    ]
    return [row for row in rows if row]


def breakdown_rows(page):
    section = section_with(page, "Where your money goes")
    return re.findall(r"<li\b.*?</li>", section, re.S)


# ------------------------------------------------------------------ #
# Fixtures                                                            #
# ------------------------------------------------------------------ #


@pytest.fixture
def user_id(client, tmp_path):
    """A logged-in user."""
    assert db.DB_PATH.startswith(str(tmp_path)), "Tests must use a temporary DB"
    new_id = db.create_user("Deleting User", EMAIL, PASSWORD)
    login(client, EMAIL)
    return new_id


@pytest.fixture
def expense_id(user_id):
    """An expense owned by the logged-in user."""
    return add_row(user_id)


@pytest.fixture
def other_expense_id(client):
    """An expense owned by somebody else."""
    other = db.create_user("Other User", OTHER_EMAIL, PASSWORD)
    return add_row(other, description="private-purchase", amount=77.77)


@pytest.fixture
def flashes():
    """Record every (message, category) flashed during the test."""
    recorded = []

    def record(sender, message, category, **extra):
        recorded.append((message, category))

    with message_flashed.connected_to(record):
        yield recorded


# ------------------------------------------------------------------ #
# Auth guard                                                          #
# ------------------------------------------------------------------ #


class TestAuthGuard:
    @pytest.mark.parametrize("method", ["get", "post"])
    @pytest.mark.parametrize("target", ["existing", "missing", "huge"])
    def test_delete_guest_redirected_to_login_before_lookup(
        self, client, other_expense_id, method, target
    ):
        ids = {"existing": other_expense_id, "missing": 999999, "huge": HUGE_ID}
        before = snapshot()

        resp = send(client, method, delete_url(ids[target]))

        assert resp.status_code == 302, "Guests must be redirected, never 404"
        assert resp.headers["Location"].endswith("/login")
        assert b"private-purchase" not in resp.data
        assert snapshot() == before, "A guest must not be able to delete"

    @pytest.mark.parametrize("method", ["get", "post"])
    def test_delete_after_logout_redirects_and_keeps_row(
        self, client, expense_id, method
    ):
        client.get("/logout")
        before = snapshot()

        resp = send(client, method, delete_url(expense_id))

        assert resp.status_code == 302
        assert resp.headers["Location"].endswith("/login")
        assert snapshot() == before

    @pytest.mark.parametrize("method", ["get", "post"])
    def test_delete_stale_session_redirects_to_login(
        self, client, other_expense_id, method
    ):
        with client.session_transaction() as sess:
            sess["user_id"] = 9999
        before = snapshot()

        resp = send(client, method, delete_url(other_expense_id))

        assert resp.status_code == 302
        assert resp.headers["Location"].endswith("/login")
        assert snapshot() == before

    def test_delete_guest_post_with_csrf_enabled_removes_nothing(
        self, client, other_expense_id
    ):
        client.application.config["CSRF_ENABLED"] = True
        before = snapshot()

        resp = client.post(delete_url(other_expense_id))

        # The spec asks for both a login redirect and a 400 for a missing
        # token, without saying which wins for a guest.
        assert resp.status_code in (302, 400)
        assert snapshot() == before


# ------------------------------------------------------------------ #
# Ownership and missing expenses                                      #
# ------------------------------------------------------------------ #


class TestNotFound:
    @pytest.mark.parametrize("method", ["get", "post"])
    def test_delete_other_users_expense_gives_404_and_keeps_it(
        self, client, user_id, other_expense_id, method
    ):
        before = snapshot()

        resp = send(client, method, delete_url(other_expense_id))

        assert resp.status_code == 404
        assert b"private-purchase" not in resp.data
        assert b"77.77" not in resp.data
        assert snapshot() == before

    @pytest.mark.parametrize("method", ["get", "post"])
    @pytest.mark.parametrize(
        "missing",
        [0, 999999, 2**63 - 1, 2**63, HUGE_ID],
        ids=["zero", "unused", "max-sqlite", "over-max-sqlite", "huge"],
    )
    def test_delete_missing_or_oversized_id_gives_404(
        self, client, expense_id, method, missing
    ):
        before = snapshot()

        resp = send(client, method, delete_url(missing))

        assert resp.status_code == 404
        assert snapshot() == before

    @pytest.mark.parametrize("method", ["get", "post"])
    @pytest.mark.parametrize("bad", ["abc", "-1", "1.5", "1%20OR%201=1"])
    def test_delete_non_integer_id_gives_404(self, client, expense_id, method, bad):
        before = snapshot()

        resp = send(client, method, delete_url(bad))

        assert resp.status_code == 404
        assert snapshot() == before

    @pytest.mark.parametrize("method", ["get", "post"])
    def test_delete_missing_and_foreign_responses_are_identical(
        self, client, user_id, other_expense_id, method
    ):
        foreign = send(client, method, delete_url(other_expense_id))
        missing = send(client, method, delete_url(999999))

        assert foreign.status_code == missing.status_code == 404
        assert foreign.data == missing.data, "Responses must not reveal which ids exist"


# ------------------------------------------------------------------ #
# Confirmation page (GET)                                             #
# ------------------------------------------------------------------ #


class TestConfirmationPage:
    def test_get_shows_heading_warning_and_expense_details(self, client, expense_id):
        page = get_html(client, delete_url(expense_id))

        assert texts(page, "h1") == ["Delete expense"]
        assert "cannot be undone" in page.lower()
        for value in (
            "2025-03-09",
            "Entertainment",
            "Duplicate concert ticket",
            "£1,234.50",
        ):
            assert value in page, f"Expected {value} on the confirmation page"

    def test_get_shows_only_the_requested_expense(self, client, user_id, expense_id):
        second = add_row(
            user_id, amount=3, category="Bills", date="2024-01-02", description="Water"
        )

        page = get_html(client, delete_url(second))

        for value in ("2024-01-02", "Bills", "Water", "£3.00"):
            assert value in page
        assert "Duplicate concert ticket" not in page
        assert "£1,234.50" not in page

    @pytest.mark.parametrize("description", [None, ""], ids=["null", "empty"])
    def test_get_empty_description_shows_dash(self, client, user_id, description):
        new_id = add_row(user_id, description=description)

        page = html_lib.unescape(get_html(client, delete_url(new_id)))

        assert re.search(r">\s*—\s*<", page), "Expected a dash for the description"
        assert not re.search(r">\s*None\s*<", page)

    def test_get_escapes_saved_description(self, client, user_id):
        attack = '"><script>alert(1)</script>'
        new_id = add_row(user_id, description=attack)

        page = get_html(client, delete_url(new_id))

        assert "<script>alert(1)</script>" not in page
        assert attack in html_lib.unescape(page), "The text itself should be shown"

    def test_get_form_posts_to_delete_url_with_token_and_button(
        self, client, expense_id
    ):
        page = get_html(client, delete_url(expense_id))
        parsed = parse(page)
        (form,) = parsed.forms

        assert form.get("method", "").lower() == "post"
        assert form.get("action") == delete_url(expense_id)
        assert parsed.fields.get("csrf_token", {}).get("value"), "Expected CSRF token"
        assert "Delete expense" in texts(page, "button")

    def test_get_form_never_submits_user_id_or_expense_id(self, client, expense_id):
        fields = parse(get_html(client, delete_url(expense_id))).fields

        assert "user_id" not in fields
        assert "id" not in fields
        assert "expense_id" not in fields

    def test_get_cancel_link_returns_to_profile_with_expense_kept(
        self, client, expense_id
    ):
        before = snapshot()
        page = get_html(client, delete_url(expense_id))
        cancel = [
            link for link in parse(page).elements["a"] if link["text"] == "Cancel"
        ]

        assert len(cancel) == 1
        assert cancel[0]["attrs"].get("href") == "/profile"
        profile = get_html(client, cancel[0]["attrs"]["href"])
        assert [i for i, _ in delete_links(profile)] == [expense_id]
        assert snapshot() == before

    def test_get_extends_base_and_loads_expense_styles(self, client, expense_id):
        page = get_html(client, delete_url(expense_id))

        assert 'class="navbar"' in page and "Clarifund" in page
        assert "/static/css/expenses.css" in page
        assert "<style" not in page
        assert not re.search(r"\sstyle\s*=", page)
        assert not re.search(r"\son\w+\s*=", page), "No inline JavaScript"
        assert "confirm(" not in page

    @pytest.mark.parametrize("method", ["get", "head"])
    def test_safe_requests_never_delete(self, client, expense_id, method, flashes):
        before = snapshot()

        for _ in range(3):
            resp = send(client, method, delete_url(expense_id))
            assert resp.status_code == 200

        assert snapshot() == before
        assert (SUCCESS, "success") not in flashes

    @pytest.mark.parametrize("method", ["put", "patch", "delete"])
    def test_unsupported_method_gives_405_and_keeps_row(
        self, client, expense_id, method
    ):
        before = snapshot()

        resp = send(client, method, delete_url(expense_id))

        assert resp.status_code == 405
        assert snapshot() == before


# ------------------------------------------------------------------ #
# Successful delete (POST)                                            #
# ------------------------------------------------------------------ #


class TestDelete:
    def test_post_removes_only_that_row(
        self, client, user_id, expense_id, other_expense_id
    ):
        add_row(user_id, description="sibling")
        expected = [row for row in snapshot() if row[0] != expense_id]

        post_delete(client, expense_id)

        assert snapshot() == expected, "Exactly the target row must be removed"

    def test_post_removes_one_of_two_identical_entries(self, client, user_id):
        first = add_row(user_id)
        second = add_row(user_id)

        post_delete(client, second)

        assert first in expense_ids()
        assert second not in expense_ids()

    def test_post_keeps_the_user_account(self, client, user_id, expense_id):
        post_delete(client, expense_id)

        assert db.get_user_by_id(user_id) is not None
        get_html(client)

    def test_post_flashes_success_shown_once(self, client, expense_id, flashes):
        post_delete(client, expense_id)

        assert (SUCCESS, "success") in flashes
        assert SUCCESS in get_html(client)
        assert SUCCESS not in get_html(client), "The message must not persist"

    def test_post_twice_gives_404_and_removes_nothing_else(
        self, client, user_id, expense_id, flashes
    ):
        add_row(user_id, description="sibling")
        post_delete(client, expense_id)
        after_first = snapshot()
        flashes.clear()

        resp = client.post(delete_url(expense_id))

        assert resp.status_code == 404
        assert snapshot() == after_first
        assert (SUCCESS, "success") not in flashes

    @pytest.mark.parametrize(
        "url", ["/expenses/{}/delete", "/expenses/{}/edit"], ids=["delete", "edit"]
    )
    def test_get_after_delete_gives_404(self, client, expense_id, url):
        post_delete(client, expense_id)

        assert client.get(url.format(expense_id)).status_code == 404

    def test_post_ignores_ids_in_form_data(
        self, client, user_id, expense_id, other_expense_id
    ):
        sibling = add_row(user_id, description="sibling")
        other_user = query(
            "SELECT user_id FROM expenses WHERE id = ?", (other_expense_id,)
        )[0]["user_id"]

        post_delete(
            client,
            expense_id,
            user_id=str(other_user),
            id=str(sibling),
            expense_id=str(other_expense_id),
        )

        ids = expense_ids()
        assert expense_id not in ids
        assert {sibling, other_expense_id} <= ids

    def test_post_forged_user_id_cannot_delete_foreign_expense(
        self, client, user_id, other_expense_id
    ):
        owner = query("SELECT user_id FROM expenses WHERE id = ?", (other_expense_id,))[
            0
        ]["user_id"]
        before = snapshot()

        resp = client.post(delete_url(other_expense_id), data={"user_id": str(owner)})

        assert resp.status_code == 404
        assert snapshot() == before


# ------------------------------------------------------------------ #
# CSRF                                                                #
# ------------------------------------------------------------------ #


class TestCsrf:
    @pytest.mark.parametrize(
        "data",
        [{}, {"csrf_token": ""}, {"csrf_token": "wrong-token"}, {"csrf_token": "é"}],
        ids=["missing", "empty", "wrong", "non-ascii"],
    )
    def test_post_bad_csrf_token_gives_400_and_keeps_row(
        self, client, expense_id, data
    ):
        client.application.config["CSRF_ENABLED"] = True
        get_html(client, delete_url(expense_id))
        before = snapshot()

        resp = client.post(delete_url(expense_id), data=data)

        assert resp.status_code == 400
        assert snapshot() == before

    def test_post_another_sessions_token_gives_400(self, client, expense_id):
        client.application.config["CSRF_ENABLED"] = True
        get_html(client, delete_url(expense_id))
        stranger = client.application.test_client()
        foreign = parse(get_html(stranger, "/login")).fields["csrf_token"]["value"]
        before = snapshot()

        resp = client.post(delete_url(expense_id), data={"csrf_token": foreign})

        assert resp.status_code == 400
        assert snapshot() == before

    def test_post_token_from_confirmation_page_is_accepted(self, client, expense_id):
        client.application.config["CSRF_ENABLED"] = True
        page = get_html(client, delete_url(expense_id))
        token = parse(page).fields["csrf_token"]["value"]

        post_delete(client, expense_id, csrf_token=token)

        assert expense_id not in expense_ids()


# ------------------------------------------------------------------ #
# Profile page                                                        #
# ------------------------------------------------------------------ #


class TestProfile:
    def test_every_row_has_delete_link_next_to_its_edit_link(self, client, user_id):
        ids = {
            add_row(user_id, description=f"row-{i}", amount=i + 1): f"row-{i}"
            for i in range(3)
        }

        page = get_html(client)

        assert sorted(i for i, _ in delete_links(page)) == sorted(ids)
        rows = recent_rows(page)
        assert len(rows) == 3
        for row in rows:
            ((delete_id, _),) = delete_links(row[-1])
            ((edit_id, _),) = links_matching(row[-1], EDIT_HREF)
            assert delete_id == edit_id
            assert ids[delete_id] in row, "The link must belong to its own row"

    def test_delete_links_have_distinct_names_identifying_their_row(
        self, client, user_id
    ):
        add_row(user_id, amount=10, date="2025-01-01", description="alpha")
        add_row(user_id, amount=20, date="2025-02-02", description="beta")

        names = [name for _, name in delete_links(get_html(client))]

        assert len(names) == len(set(names)) == 2
        for name in names:
            assert "Delete" in name
            assert name.strip() != "Delete", "A bare 'Delete' does not identify the row"

    def test_profile_does_not_link_to_other_users_expenses(
        self, client, expense_id, other_expense_id
    ):
        links = delete_links(get_html(client))

        assert [i for i, _ in links] == [expense_id]

    def test_profile_delete_control_uses_no_javascript_or_inline_styles(
        self, client, expense_id
    ):
        page = get_html(client)
        (row,) = recent_rows(page)

        assert "<style" not in page
        assert "style=" not in row[-1]
        assert not re.search(r"\son\w+\s*=", row[-1])
        assert "confirm(" not in page

    def test_delete_updates_rows_total_count_top_category_and_breakdown(
        self, client, user_id
    ):
        add_row(user_id, amount=10, category="Food", description="keep-food")
        add_row(user_id, amount=5, category="Transport", description="keep-bus")
        target = add_row(user_id, amount=100, category="Bills", description="mistake")
        assert summary_of(get_html(client)) == ("£115.00", 3, "Bills")

        post_delete(client, target)
        page = get_html(client)

        assert summary_of(page) == ("£15.00", 2, "Food")
        breakdown = breakdown_rows(page)
        assert len(breakdown) == 2
        assert "Food" in breakdown[0] and "£10.00" in breakdown[0]
        assert "Transport" in breakdown[1] and "£5.00" in breakdown[1]
        assert sorted(row[2] for row in recent_rows(page)) == ["keep-bus", "keep-food"]

    def test_delete_only_expense_shows_empty_state(self, client, expense_id):
        post_delete(client, expense_id)

        page = get_html(client)

        assert "No expenses yet" in page
        assert delete_links(page) == []
        assert "Duplicate concert ticket" not in page

    def test_delete_within_date_filter_updates_filtered_totals(self, client, user_id):
        target = add_row(user_id, amount=40, date="2025-03-09")
        add_row(user_id, amount=2, date="2025-04-17", description="april")
        march = {"date_from": "2025-03-01", "date_to": "2025-03-31"}
        assert summary_of(get_html(client, **march))[:2] == ("£40.00", 1)

        post_delete(client, target)

        assert summary_of(get_html(client, **march))[:2] == ("£0.00", 0)
        assert summary_of(get_html(client))[:2] == ("£2.00", 1)

    def test_older_expense_is_deletable_after_narrowing_the_filter(
        self, client, user_id
    ):
        old = add_row(user_id, date="2000-01-01", description="ancient-one")
        for i in range(10):
            add_row(user_id, date=TODAY.isoformat(), description=f"recent-{i}")
        assert old not in [i for i, _ in delete_links(get_html(client))]

        page = get_html(client, date_from="2000-01-01", date_to="2000-01-31")
        assert [i for i, _ in delete_links(page)] == [old]
        post_delete(client, old)

        assert old not in expense_ids()


# ------------------------------------------------------------------ #
# database/db.py helper                                               #
# ------------------------------------------------------------------ #


class TestHelper:
    def test_delete_expense_owned_returns_one_and_removes_row(
        self, user_id, expense_id, other_expense_id
    ):
        expected = [row for row in snapshot() if row[0] != expense_id]

        assert db.delete_expense(expense_id, user_id) == 1
        assert snapshot() == expected

    @pytest.mark.parametrize("target", ["foreign", "missing", "huge"])
    def test_delete_expense_not_owned_returns_zero_and_keeps_rows(
        self, user_id, other_expense_id, target
    ):
        ids = {"foreign": other_expense_id, "missing": 999999, "huge": HUGE_ID}
        before = snapshot()

        assert db.delete_expense(ids[target], user_id) == 0
        assert snapshot() == before

    def test_delete_expense_twice_returns_zero_second_time(self, user_id, expense_id):
        assert db.delete_expense(expense_id, user_id) == 1
        assert db.delete_expense(expense_id, user_id) == 0

    def test_delete_helper_is_not_in_read_only_queries_module(self):
        assert not hasattr(queries, "delete_expense")
