"""Tests for spec 08: edit expense (GET and POST /expenses/<id>/edit).

The `client` fixture (conftest.py) points the database at a temporary file, so
`app` is never imported here.
"""

import html as html_lib
import re
from datetime import date, timedelta
from html.parser import HTMLParser

import pytest
from flask import message_flashed

import database.db as db

TODAY = date.today()
SUCCESS = "Expense updated."
EMAIL = "editor@example.com"
OTHER_EMAIL = "other@example.com"
PASSWORD = "secret123"
CREATED_AT = "2001-02-03 04:05:06"
HUGE_ID = 99999999999999999999
EDIT_HREF = re.compile(r"^/expenses/(\d+)/edit$")

ORIGINAL = {
    "amount": 12.5,
    "category": "Food",
    "date": "2025-03-09",
    "description": "Original lunch",
}


# ------------------------------------------------------------------ #
# Helpers                                                             #
# ------------------------------------------------------------------ #


def edit_url(expense_id):
    return f"/expenses/{expense_id}/edit"


def payload(**overrides):
    """A valid edit that changes every field. Pass None to leave a field out."""
    data = {
        "amount": "45.67",
        "category": "Transport",
        "date": "2025-04-17",
        "description": "Train ticket",
    }
    data.update(overrides)
    return {key: value for key, value in data.items() if value is not None}


def query(sql, params=()):
    conn = db.get_db()
    try:
        rows = conn.execute(sql, params).fetchall()
        conn.commit()
        return rows
    finally:
        conn.close()


def row_of(expense_id):
    (row,) = query("SELECT * FROM expenses WHERE id = ?", (expense_id,))
    return dict(row)


def snapshot():
    return [tuple(row) for row in query("SELECT * FROM expenses ORDER BY id")]


def add_row(user_id, **overrides):
    """Insert an expense with a fixed, old created_at and return its id."""
    values = {**ORIGINAL, **overrides}
    new_id = db.create_expense(
        user_id,
        values["amount"],
        values["category"],
        values["date"],
        values["description"],
    )
    query("UPDATE expenses SET created_at = ? WHERE id = ?", (CREATED_AT, new_id))
    return new_id


def login(client, email):
    resp = client.post("/login", data={"email": email, "password": PASSWORD})
    assert resp.status_code == 302, "Login should succeed"


def get_html(client, url="/profile", **params):
    resp = client.get(url, query_string=params or None)
    assert resp.status_code == 200, f"Expected 200 from {url}, got {resp.status_code}"
    return resp.data.decode()


def post_valid(client, expense_id, /, **overrides):
    resp = client.post(edit_url(expense_id), data=payload(**overrides))
    assert resp.status_code in (
        302,
        303,
    ), f"Valid submission should redirect, got {resp.status_code}"
    assert resp.headers["Location"].endswith("/profile")
    return resp


def assert_rejected(client, flashes, expense_id, data):
    """Post data and check it was refused; return the re-rendered page."""
    before = snapshot()
    resp = client.post(edit_url(expense_id), data=data)

    assert resp.status_code == 200, f"Form should re-render, got {resp.status_code}"
    assert snapshot() == before, "Nothing may be saved on a validation error"

    errors = [message for message, category in flashes if category == "error"]
    assert errors, f"Expected a flash with category 'error', got {flashes}"
    assert all(category != "success" for _, category in flashes)

    page = resp.data.decode()
    assert errors[0] in html_lib.unescape(page), "The error should be shown"
    assert "Edit expense" in page, "The edit form should be re-rendered"
    return page


class PageParser(HTMLParser):
    """Collects forms, fields, options and the text of selected elements."""

    TEXT_TAGS = ("a", "button", "option", "h1", "p", "title", "th")

    def __init__(self):
        super().__init__()
        self.elements = {tag: [] for tag in self.TEXT_TAGS}
        self.forms = []
        self.fields = {}
        self.cells = []
        self.options = []
        self._open = {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            self.forms.append(attrs)
        if tag == "td":
            self.cells.append(attrs)
        if tag in ("input", "select", "textarea") and attrs.get("name"):
            self.fields[attrs["name"]] = {"tag": tag, **attrs}
        if tag in self.TEXT_TAGS:
            self._open[tag] = {"attrs": attrs, "text": ""}

    def handle_endtag(self, tag):
        item = self._open.pop(tag, None)
        if item is None:
            return
        item["text"] = " ".join(item["text"].split())
        self.elements[tag].append(item)
        if tag == "option":
            self.options.append(item)

    def handle_data(self, data):
        for item in self._open.values():
            item["text"] += data


def parse(page):
    parser = PageParser()
    parser.feed(page)
    return parser


def texts(page, tag):
    return [item["text"] for item in parse(page).elements[tag]]


def field(page, name):
    fields = parse(page).fields
    assert name in fields, f"Expected a form field named {name}"
    return fields[name]


def selected_category(page):
    chosen = [
        option["attrs"].get("value", option["text"])
        for option in parse(page).options
        if "selected" in option["attrs"]
    ]
    assert len(chosen) <= 1, "At most one category may be selected"
    return chosen[0] if chosen else ""


def form_values(page):
    """What a browser would submit for the form as rendered."""
    return {
        "amount": field(page, "amount").get("value", ""),
        "category": selected_category(page),
        "date": field(page, "date").get("value", ""),
        "description": field(page, "description").get("value", ""),
    }


def edit_links(page):
    """Return (expense id, accessible name) for every edit link on the page."""
    found = []
    for link in parse(page).elements["a"]:
        match = EDIT_HREF.match(link["attrs"].get("href", ""))
        if match:
            name = link["attrs"].get("aria-label") or link["text"]
            found.append((int(match.group(1)), name))
    return found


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
    new_id = db.create_user("Editing User", EMAIL, PASSWORD)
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
    def test_guest_redirected_to_login_before_lookup(
        self, client, other_expense_id, method, target
    ):
        ids = {"existing": other_expense_id, "missing": 999999, "huge": HUGE_ID}
        before = snapshot()
        kwargs = {"data": payload()} if method == "post" else {}

        resp = getattr(client, method)(edit_url(ids[target]), **kwargs)

        assert resp.status_code == 302, "Guests must be redirected, never 404"
        assert resp.headers["Location"].endswith("/login")
        assert b"private-purchase" not in resp.data
        assert snapshot() == before, "A guest must not be able to save"

    @pytest.mark.parametrize("method", ["get", "post"])
    def test_stale_session_redirected_to_login(self, client, other_expense_id, method):
        with client.session_transaction() as sess:
            sess["user_id"] = 9999
        before = snapshot()
        kwargs = {"data": payload()} if method == "post" else {}

        resp = getattr(client, method)(edit_url(other_expense_id), **kwargs)

        assert resp.status_code == 302
        assert resp.headers["Location"].endswith("/login")
        assert snapshot() == before

    def test_logged_out_user_cannot_edit_own_expense(self, client, expense_id):
        client.get("/logout")
        before = snapshot()

        resp = client.post(edit_url(expense_id), data=payload())

        assert resp.status_code == 302
        assert resp.headers["Location"].endswith("/login")
        assert snapshot() == before


# ------------------------------------------------------------------ #
# Ownership and missing expenses                                      #
# ------------------------------------------------------------------ #


class TestNotFound:
    @pytest.mark.parametrize("method", ["get", "post"])
    def test_other_users_expense_gives_404_and_is_unchanged(
        self, client, user_id, other_expense_id, method
    ):
        before = snapshot()
        kwargs = {"data": payload()} if method == "post" else {}

        resp = getattr(client, method)(edit_url(other_expense_id), **kwargs)

        assert resp.status_code == 404
        assert b"private-purchase" not in resp.data
        assert b"77.77" not in resp.data
        assert snapshot() == before

    def test_other_users_expense_with_invalid_input_gives_404(
        self, client, user_id, other_expense_id
    ):
        before = snapshot()

        resp = client.post(edit_url(other_expense_id), data=payload(amount="-1"))

        assert resp.status_code == 404, "Ownership is not revealed by validation"
        assert snapshot() == before

    @pytest.mark.parametrize("method", ["get", "post"])
    @pytest.mark.parametrize(
        "missing",
        [0, 999999, 2**63 - 1, 2**63, HUGE_ID],
        ids=["zero", "unused", "max-sqlite", "over-max-sqlite", "huge"],
    )
    def test_missing_or_oversized_id_gives_404(
        self, client, expense_id, method, missing
    ):
        before = snapshot()
        kwargs = {"data": payload()} if method == "post" else {}

        resp = getattr(client, method)(edit_url(missing), **kwargs)

        assert resp.status_code == 404
        assert snapshot() == before

    @pytest.mark.parametrize("bad", ["abc", "-1", "1.5", "1%20OR%201=1"])
    def test_non_integer_id_gives_404(self, client, expense_id, bad):
        assert client.get(edit_url(bad)).status_code == 404

    def test_missing_and_foreign_expense_responses_are_identical(
        self, client, user_id, other_expense_id
    ):
        foreign = client.get(edit_url(other_expense_id))
        missing = client.get(edit_url(999999))

        assert foreign.status_code == missing.status_code == 404
        assert foreign.data == missing.data, "Responses must not reveal which ids exist"


# ------------------------------------------------------------------ #
# GET form                                                            #
# ------------------------------------------------------------------ #


class TestForm:
    def test_form_is_filled_with_saved_values(self, client, expense_id):
        page = get_html(client, edit_url(expense_id))

        assert form_values(page) == {
            "amount": "12.50",
            "category": "Food",
            "date": "2025-03-09",
            "description": "Original lunch",
        }

    @pytest.mark.parametrize(
        "stored, shown",
        [
            (0.01, "0.01"),
            (7, "7.00"),
            (0.1 + 0.2, "0.30"),
            (1234.5, "1234.50"),
            (1000000, "1000000.00"),
        ],
    )
    def test_form_amount_has_two_decimal_places(self, client, user_id, stored, shown):
        new_id = add_row(user_id, amount=stored)

        page = get_html(client, edit_url(new_id))

        assert field(page, "amount").get("value") == shown

    def test_form_null_description_is_empty(self, client, user_id):
        new_id = add_row(user_id, description=None)

        page = get_html(client, edit_url(new_id))

        assert field(page, "description").get("value", "") == ""

    def test_form_escapes_saved_description(self, client, user_id):
        attack = '"><script>alert(1)</script>'
        new_id = add_row(user_id, description=attack)

        page = get_html(client, edit_url(new_id))

        assert "<script>alert(1)</script>" not in page
        assert field(page, "description").get("value") == attack

    def test_form_shows_the_requested_expense(self, client, user_id, expense_id):
        second = add_row(
            user_id, amount=3, category="Bills", date="2024-01-02", description="Two"
        )

        page = get_html(client, edit_url(second))

        assert form_values(page) == {
            "amount": "3.00",
            "category": "Bills",
            "date": "2024-01-02",
            "description": "Two",
        }

    def test_form_headings_and_submit_label(self, client, expense_id):
        page = get_html(client, edit_url(expense_id))
        (title,) = texts(page, "title")

        assert "Edit expense" in title
        assert texts(page, "h1") == ["Edit expense"]
        assert "Save changes" in texts(page, "button")
        assert "Add expense" not in texts(page, "button")
        assert "Record what you spent" not in page, "Subtitle should be overridden"

    def test_form_posts_to_edit_url_with_csrf_token(self, client, expense_id):
        page = get_html(client, edit_url(expense_id))
        (form,) = parse(page).forms

        assert form.get("method", "").lower() == "post"
        assert form.get("action") == edit_url(expense_id)
        assert field(page, "csrf_token").get("value")

    def test_form_never_submits_user_id_or_expense_id(self, client, expense_id):
        fields = parse(get_html(client, edit_url(expense_id))).fields

        assert "user_id" not in fields
        assert "id" not in fields
        assert "expense_id" not in fields

    def test_form_has_the_same_fields_as_add_form(self, client, expense_id):
        edit_fields = parse(get_html(client, edit_url(expense_id))).fields
        add_fields = parse(get_html(client, "/expenses/add")).fields

        def shape(fields):
            return {
                name: {k: v for k, v in attrs.items() if k != "value"}
                for name, attrs in fields.items()
            }

        assert shape(edit_fields) == shape(add_fields)

    def test_form_extends_base_without_inline_styles_or_delete(
        self, client, expense_id
    ):
        page = get_html(client, edit_url(expense_id))

        assert 'class="navbar"' in page and "Clarifund" in page
        assert "<style" not in page
        assert not re.search(r"\sstyle\s*=", page)
        assert "/delete" not in page

    def test_form_cancel_link_returns_to_profile_without_changes(
        self, client, expense_id
    ):
        before = snapshot()
        page = get_html(client, edit_url(expense_id))

        cancel = [
            link for link in parse(page).elements["a"] if link["text"] == "Cancel"
        ]
        assert len(cancel) == 1
        assert cancel[0]["attrs"].get("href") == "/profile"
        get_html(client, cancel[0]["attrs"]["href"])
        assert snapshot() == before


class TestAddPageUnchanged:
    def test_add_page_keeps_its_wording_and_action(self, client, user_id):
        page = get_html(client, "/expenses/add")
        (title,) = texts(page, "title")
        (form,) = parse(page).forms

        assert title == "Add expense — Clarifund"
        assert texts(page, "h1") == ["Add expense"]
        assert "Record what you spent" in texts(page, "p")
        assert form.get("action") == "/expenses/add"
        assert "Add expense" in texts(page, "button")
        assert "Save changes" not in page
        assert "Edit expense" not in page

    def test_add_after_viewing_edit_form_creates_new_row(self, client, expense_id):
        original = row_of(expense_id)
        get_html(client, edit_url(expense_id))
        count = len(snapshot())

        resp = client.post("/expenses/add", data=payload())

        assert resp.status_code == 302
        assert len(snapshot()) == count + 1, "Add should still insert a new row"
        assert row_of(expense_id) == original


# ------------------------------------------------------------------ #
# Successful update                                                   #
# ------------------------------------------------------------------ #


class TestSave:
    def test_valid_post_updates_all_editable_columns(self, client, user_id, expense_id):
        post_valid(client, expense_id)

        assert row_of(expense_id) == {
            "id": expense_id,
            "user_id": user_id,
            "amount": pytest.approx(45.67),
            "category": "Transport",
            "date": "2025-04-17",
            "description": "Train ticket",
            "created_at": CREATED_AT,
        }

    def test_valid_post_does_not_create_or_touch_other_rows(
        self, client, user_id, expense_id, other_expense_id
    ):
        sibling = add_row(user_id, description="sibling")
        count = len(snapshot())
        untouched = (row_of(sibling), row_of(other_expense_id))

        post_valid(client, expense_id)

        assert len(snapshot()) == count, "Saving must not create a second expense"
        assert (row_of(sibling), row_of(other_expense_id)) == untouched

    def test_valid_post_flashes_success_shown_once(self, client, expense_id, flashes):
        post_valid(client, expense_id)

        assert (SUCCESS, "success") in flashes
        assert SUCCESS in get_html(client)
        assert SUCCESS not in get_html(client), "The message must not persist"

    def test_repeated_submission_is_idempotent(self, client, expense_id):
        post_valid(client, expense_id)
        first = snapshot()

        post_valid(client, expense_id)

        assert snapshot() == first

    def test_saving_the_form_unchanged_keeps_the_row(self, client, expense_id):
        before = row_of(expense_id)
        values = form_values(get_html(client, edit_url(expense_id)))

        resp = client.post(edit_url(expense_id), data=values)

        assert resp.status_code == 302
        assert row_of(expense_id) == before

    def test_ids_and_created_at_in_form_data_are_ignored(
        self, client, user_id, expense_id, other_expense_id
    ):
        other_before = row_of(other_expense_id)
        other_user = other_before["user_id"]

        post_valid(
            client,
            expense_id,
            user_id=str(other_user),
            id=str(other_expense_id),
            expense_id=str(other_expense_id),
            created_at="1990-01-01 00:00:00",
        )

        row = row_of(expense_id)
        assert row["user_id"] == user_id
        assert row["created_at"] == CREATED_AT
        assert row["description"] == "Train ticket"
        assert row_of(other_expense_id) == other_before

    @pytest.mark.parametrize(
        "amount, stored",
        [("0.01", 0.01), ("1", 1.0), ("12.5", 12.5), ("1000000", 1000000.0)],
    )
    def test_valid_amount_is_accepted(self, client, expense_id, amount, stored):
        post_valid(client, expense_id, amount=amount)

        assert row_of(expense_id)["amount"] == pytest.approx(stored)

    @pytest.mark.parametrize("category", db.CATEGORIES)
    def test_every_category_is_accepted(self, client, expense_id, category):
        post_valid(client, expense_id, category=category)

        assert row_of(expense_id)["category"] == category

    @pytest.mark.parametrize(
        "day",
        ["1999-12-31", "2024-02-29", (TODAY + timedelta(days=800)).isoformat()],
        ids=["old", "leap-day", "future"],
    )
    def test_past_and_future_dates_are_accepted(self, client, expense_id, day):
        post_valid(client, expense_id, date=day)

        assert row_of(expense_id)["date"] == day

    @pytest.mark.parametrize(
        "description",
        ["", "   ", " \t ", None],
        ids=["empty", "spaces", "whitespace", "field-omitted"],
    )
    def test_blank_description_is_stored_as_null(self, client, expense_id, description):
        post_valid(client, expense_id, description=description)

        assert row_of(expense_id)["description"] is None

    @pytest.mark.parametrize(
        "raw, stored",
        [
            ("   Coffee beans  ", "Coffee beans"),
            ("x" * 200, "x" * 200),
            ("  " + "x" * 200 + "  ", "x" * 200),
            ("'); DROP TABLE expenses; --", "'); DROP TABLE expenses; --"),
            ('Café – crème £5 "quoted"', 'Café – crème £5 "quoted"'),
        ],
        ids=["stripped", "200", "200-after-strip", "sql-injection", "unicode"],
    )
    def test_description_is_stored_like_on_add(self, client, expense_id, raw, stored):
        post_valid(client, expense_id, description=raw)

        assert row_of(expense_id)["description"] == stored


# ------------------------------------------------------------------ #
# Validation errors                                                   #
# ------------------------------------------------------------------ #


class TestValidation:
    @pytest.mark.parametrize(
        "amount",
        [
            None,
            "",
            "   ",
            "0",
            "-5",
            "abc",
            "£10",
            "1,000",
            "1_000",
            "nan",
            "sNaN",
            "inf",
            "-inf",
            "12.345",
            "0.001",
            "1000000.01",
            "1e7",
            "9" * 400,
        ],
        ids=[
            "missing",
            "empty",
            "spaces",
            "zero",
            "negative",
            "text",
            "pound-sign",
            "comma",
            "underscore",
            "nan",
            "signalling-nan",
            "inf",
            "negative-inf",
            "three-decimals",
            "sub-penny",
            "just-over-max",
            "exponent-over-max",
            "very-long",
        ],
    )
    def test_invalid_amount_is_rejected(self, client, expense_id, flashes, amount):
        assert_rejected(client, flashes, expense_id, payload(amount=amount))

    @pytest.mark.parametrize(
        "category",
        [None, "", "Groceries", "food", "' OR '1'='1"],
        ids=["missing", "empty", "unknown", "wrong-case", "sql"],
    )
    def test_invalid_category_is_rejected(self, client, expense_id, flashes, category):
        assert_rejected(client, flashes, expense_id, payload(category=category))

    @pytest.mark.parametrize(
        "bad",
        [
            None,
            "",
            "not-a-date",
            "31/01/2025",
            "2025-1-5",
            "2025-13-01",
            "2025-02-29",
            "2025-01-01T00:00:00",
        ],
        ids=[
            "missing",
            "empty",
            "text",
            "day-first",
            "unpadded",
            "month-13",
            "non-leap-feb-29",
            "datetime",
        ],
    )
    def test_invalid_date_is_rejected(self, client, expense_id, flashes, bad):
        assert_rejected(client, flashes, expense_id, payload(date=bad))

    def test_description_over_200_characters_is_rejected(
        self, client, expense_id, flashes
    ):
        long_text = "x" * 201

        page = assert_rejected(
            client, flashes, expense_id, payload(description=long_text)
        )

        assert field(page, "description").get("value") == long_text

    @pytest.mark.parametrize(
        "bad_field, bad_value",
        [
            ("amount", "12.345"),
            ("category", "Groceries"),
            ("date", "not-a-date"),
        ],
    )
    def test_error_shows_submitted_values_not_saved_ones(
        self, client, expense_id, flashes, bad_field, bad_value
    ):
        entered = payload(**{bad_field: bad_value})

        page = assert_rejected(client, flashes, expense_id, entered)

        if bad_field != "category":
            assert selected_category(page) == "Transport"
        else:
            assert selected_category(page) != "Food", "Saved value must not return"
        for name in ("amount", "date", "description"):
            assert field(page, name).get("value") == entered[name]

    def test_error_keeps_cleared_description_empty(self, client, expense_id, flashes):
        page = assert_rejected(
            client, flashes, expense_id, payload(amount="0", description="")
        )

        assert field(page, "description").get("value", "") == ""

    def test_error_form_still_posts_to_same_expense(self, client, expense_id, flashes):
        page = assert_rejected(client, flashes, expense_id, payload(amount="0"))
        (form,) = parse(page).forms
        assert form.get("action") == edit_url(expense_id)

        post_valid(client, expense_id)

        assert row_of(expense_id)["description"] == "Train ticket"


# ------------------------------------------------------------------ #
# CSRF                                                                #
# ------------------------------------------------------------------ #


class TestCsrf:
    @pytest.mark.parametrize(
        "token", [None, "", "wrong-token"], ids=["missing", "empty", "wrong"]
    )
    def test_bad_csrf_token_gives_400_and_saves_nothing(
        self, client, expense_id, token
    ):
        client.application.config["CSRF_ENABLED"] = True
        get_html(client, edit_url(expense_id))
        before = snapshot()

        resp = client.post(edit_url(expense_id), data=payload(csrf_token=token))

        assert resp.status_code == 400
        assert snapshot() == before

    def test_token_from_the_edit_form_is_accepted(self, client, expense_id):
        client.application.config["CSRF_ENABLED"] = True
        page = get_html(client, edit_url(expense_id))
        token = field(page, "csrf_token")["value"]

        post_valid(client, expense_id, csrf_token=token)

        assert row_of(expense_id)["description"] == "Train ticket"


# ------------------------------------------------------------------ #
# Profile page                                                        #
# ------------------------------------------------------------------ #


class TestProfile:
    def test_every_recent_row_has_an_edit_link_to_that_expense(self, client, user_id):
        ids = {
            add_row(user_id, description=f"row-{i}", amount=i + 1): f"row-{i}"
            for i in range(3)
        }

        page = get_html(client)

        links = edit_links(page)
        assert sorted(i for i, _ in links) == sorted(ids)
        rows = recent_rows(page)
        assert len(rows) == 3
        for row in rows:
            ((linked_id, _),) = edit_links(row[-1])
            assert ids[linked_id] in row, "The link must belong to its own row"
            form = get_html(client, edit_url(linked_id))
            assert field(form, "description").get("value") == ids[linked_id]

    def test_edit_links_have_distinct_names_identifying_their_row(
        self, client, user_id
    ):
        add_row(
            user_id, amount=10, category="Food", date="2025-01-01", description="alpha"
        )
        add_row(
            user_id, amount=20, category="Bills", date="2025-02-02", description="beta"
        )

        names = [name for _, name in edit_links(get_html(client))]

        assert len(names) == len(set(names)) == 2
        for name in names:
            assert "Edit" in name
            assert name.strip() != "Edit", "A bare 'Edit' does not identify the row"

    def test_actions_column_has_heading_and_data_label(self, client, expense_id):
        page = get_html(client)
        parsed = parse(page)

        assert "Actions" in texts(page, "th")
        assert len(texts(page, "th")) == 5
        assert len(parsed.cells) == 5
        assert parsed.cells[-1].get("data-label") == "Actions"

    def test_empty_filtered_table_spans_five_columns(self, client, expense_id):
        page = get_html(client, date_from="1990-01-01", date_to="1990-01-31")

        assert [cell.get("colspan") for cell in parse(page).cells] == ["5"]
        assert edit_links(page) == []

    def test_profile_has_no_delete_link_or_inline_edit_styles(self, client, expense_id):
        page = get_html(client)

        assert "/delete" not in page
        assert "<style" not in page
        (row,) = recent_rows(page)
        assert "style=" not in row[-1]

    def test_profile_does_not_link_to_other_users_expenses(
        self, client, expense_id, other_expense_id
    ):
        links = edit_links(get_html(client))

        assert [i for i, _ in links] == [expense_id]

    def test_older_expense_is_editable_after_narrowing_the_filter(
        self, client, user_id
    ):
        old = add_row(user_id, date="2000-01-01", description="ancient-one")
        for i in range(10):
            add_row(user_id, date=TODAY.isoformat(), description=f"recent-{i}")

        assert old not in [i for i, _ in edit_links(get_html(client))]
        page = get_html(client, date_from="2000-01-01", date_to="2000-01-31")
        assert [i for i, _ in edit_links(page)] == [old]

    def test_edit_updates_row_totals_top_category_and_breakdown(self, client, user_id):
        add_row(user_id, amount=10, category="Food", description="keep")
        target = add_row(user_id, amount=100, category="Bills", description="typo")
        assert summary_of(get_html(client)) == ("£110.00", 2, "Bills")

        post_valid(
            client,
            target,
            amount="1.50",
            category="Transport",
            date="2025-03-10",
            description="fixed",
        )
        page = get_html(client)

        assert summary_of(page) == ("£11.50", 2, "Food")
        breakdown = breakdown_rows(page)
        assert len(breakdown) == 2
        assert "Food" in breakdown[0] and "£10.00" in breakdown[0]
        assert "Transport" in breakdown[1] and "£1.50" in breakdown[1]
        assert all("Bills" not in item for item in breakdown)
        rows = [row[:4] for row in recent_rows(page)]
        assert ["2025-03-10", "Transport", "fixed", "£1.50"] in rows
        assert all("typo" not in row for row in rows)

    def test_cleared_description_shows_dash(self, client, expense_id):
        post_valid(client, expense_id, description="")

        (row,) = recent_rows(get_html(client))

        assert row[2] == "—"

    def test_changing_date_moves_expense_out_of_active_filter(self, client, expense_id):
        march = {"date_from": "2025-03-01", "date_to": "2025-03-31"}
        assert summary_of(get_html(client, **march))[1] == 1

        post_valid(client, expense_id, date="2025-04-17")

        assert summary_of(get_html(client, **march))[:2] == ("£0.00", 0)
        april = get_html(client, date_from="2025-04-01", date_to="2025-04-30")
        assert summary_of(april)[:2] == ("£45.67", 1)


# ------------------------------------------------------------------ #
# database/db.py helpers                                              #
# ------------------------------------------------------------------ #


class TestHelpers:
    def test_get_expense_returns_the_owners_row(self, user_id, expense_id):
        row = db.get_expense(expense_id, user_id)

        assert row["id"] == expense_id
        assert row["user_id"] == user_id
        assert (row["amount"], row["category"], row["date"], row["description"]) == (
            12.5,
            "Food",
            "2025-03-09",
            "Original lunch",
        )

    def test_get_expense_missing_or_foreign_returns_none(
        self, user_id, other_expense_id
    ):
        assert db.get_expense(other_expense_id, user_id) is None
        assert db.get_expense(999999, user_id) is None

    def test_update_expense_returns_one_and_updates_row(self, user_id, expense_id):
        changed = db.update_expense(
            expense_id, user_id, 9.99, "Health", "2025-05-05", None
        )

        assert changed == 1
        row = row_of(expense_id)
        assert (row["amount"], row["category"], row["date"], row["description"]) == (
            9.99,
            "Health",
            "2025-05-05",
            None,
        )
        assert row["user_id"] == user_id
        assert row["created_at"] == CREATED_AT

    @pytest.mark.parametrize("target", ["foreign", "missing"])
    def test_update_expense_not_owned_returns_zero_and_changes_nothing(
        self, user_id, other_expense_id, target
    ):
        target_id = other_expense_id if target == "foreign" else 999999
        before = snapshot()

        changed = db.update_expense(
            target_id, user_id, 9.99, "Health", "2025-05-05", "hijack"
        )

        assert changed == 0
        assert snapshot() == before
