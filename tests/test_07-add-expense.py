"""Tests for spec 07: add expense (GET and POST /expenses/add).

The `client` fixture (conftest.py) points the database at a temporary file, so
`app` is never imported here.
"""

import html as html_lib
import re
import sqlite3
from datetime import date, timedelta
from html.parser import HTMLParser

import pytest
from flask import message_flashed

import database.db as db

TODAY = date.today()
ADD_URL = "/expenses/add"
SUCCESS = "Expense added."
EMAIL = "adder@example.com"
PASSWORD = "secret123"


# ------------------------------------------------------------------ #
# Helpers                                                             #
# ------------------------------------------------------------------ #

def payload(**overrides):
    """A valid form submission. Pass a field as None to leave it out."""
    data = {
        "amount": "12.34",
        "category": "Food",
        "date": TODAY.isoformat(),
        "description": "Lunch",
    }
    data.update(overrides)
    return {key: value for key, value in data.items() if value is not None}


def all_expenses():
    conn = db.get_db()
    try:
        return conn.execute("SELECT * FROM expenses ORDER BY id").fetchall()
    finally:
        conn.close()


def expenses_of(user_id):
    return [row for row in all_expenses() if row["user_id"] == user_id]


def snapshot():
    return [tuple(row) for row in all_expenses()]


def get_html(client, url="/profile", **params):
    resp = client.get(url, query_string=params or None)
    assert resp.status_code == 200, f"Expected 200 from {url}, got {resp.status_code}"
    return resp.data.decode()


def post_valid(client, **overrides):
    resp = client.post(ADD_URL, data=payload(**overrides))
    assert resp.status_code in (302, 303), (
        f"Valid submission should redirect, got {resp.status_code}"
    )
    assert resp.headers["Location"].endswith("/profile")
    return resp


def assert_rejected(client, flashes, data):
    """Post data and check it was refused; return the re-rendered page."""
    before = snapshot()
    resp = client.post(ADD_URL, data=data)

    assert resp.status_code == 200, f"Form should re-render, got {resp.status_code}"
    assert snapshot() == before, "Nothing may be saved on a validation error"

    errors = [message for message, category in flashes if category == "error"]
    assert errors, f"Expected a flash with category 'error', got {flashes}"
    assert all(category != "success" for _, category in flashes)

    page = resp.data.decode()
    assert errors[0] in html_lib.unescape(page), "The error should be shown"
    return page


class PageParser(HTMLParser):
    """Collects links, forms, fields, labels, buttons and select options."""

    def __init__(self):
        super().__init__()
        self.links = []
        self.forms = []
        self.fields = {}
        self.labels = []
        self.buttons = []
        self.options = {}
        self._open = {}
        self._select = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            self.forms.append(attrs)
        if tag in ("input", "select", "textarea") and attrs.get("name"):
            self.fields[attrs["name"]] = {"tag": tag, **attrs}
            if "label" in self._open:
                self._open["label"]["wraps"].append(attrs["name"])
        if tag == "select":
            self._select = attrs.get("name")
            self.options[self._select] = []
        if tag in ("a", "label", "button", "option"):
            self._open[tag] = {"attrs": attrs, "text": "", "wraps": []}

    def handle_endtag(self, tag):
        if tag == "select":
            self._select = None
        item = self._open.pop(tag, None)
        if item is None:
            return
        item["text"] = " ".join(item["text"].split())
        if tag == "a":
            self.links.append(item)
        elif tag == "label":
            self.labels.append(item)
        elif tag == "button":
            self.buttons.append(item)
        elif tag == "option" and self._select:
            self.options[self._select].append(item)

    def handle_data(self, data):
        for item in self._open.values():
            item["text"] += data


def parse(page):
    parser = PageParser()
    parser.feed(page)
    return parser


def field(page, name):
    fields = parse(page).fields
    assert name in fields, f"Expected a form field named {name}"
    return fields[name]


def option_value(option):
    return option["attrs"].get("value", option["text"])


def selected_category(page):
    chosen = [
        option_value(option)
        for option in parse(page).options.get("category", [])
        if "selected" in option["attrs"]
    ]
    return chosen[0] if chosen else ""


def add_links(page):
    return [link for link in parse(page).links if link["attrs"].get("href") == ADD_URL]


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
    """Return the cell texts of each row under Recent expenses."""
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
    """A logged-in user with no expenses."""
    assert db.DB_PATH.startswith(str(tmp_path)), "Tests must use a temporary DB"
    new_id = db.create_user("Adding User", EMAIL, PASSWORD)
    resp = client.post("/login", data={"email": EMAIL, "password": PASSWORD})
    assert resp.status_code == 302, "Login should succeed"
    return new_id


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

@pytest.mark.parametrize("method", ["get", "post"])
def test_add_expense_guest_redirected_to_login(client, method):
    before = snapshot()
    kwargs = {"data": payload()} if method == "post" else {}

    resp = getattr(client, method)(ADD_URL, **kwargs)

    assert resp.status_code == 302, "Guests must be redirected"
    assert resp.headers["Location"].endswith("/login")
    assert snapshot() == before, "A guest must not be able to save"


@pytest.mark.parametrize("method", ["get", "post"])
def test_add_expense_stale_session_cleared_and_redirected(client, method):
    with client.session_transaction() as sess:
        sess["user_id"] = 9999
    before = snapshot()
    kwargs = {"data": payload()} if method == "post" else {}

    resp = getattr(client, method)(ADD_URL, **kwargs)

    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/login")
    with client.session_transaction() as sess:
        assert "user_id" not in sess, "The stale session should be cleared"
    assert snapshot() == before


def test_add_expense_user_id_in_form_is_ignored(client, user_id):
    other = db.create_user("Other", "other@example.com", PASSWORD)

    post_valid(client, user_id=str(other))

    assert len(expenses_of(user_id)) == 1, "Expense belongs to the session user"
    assert expenses_of(other) == []


# ------------------------------------------------------------------ #
# GET form                                                            #
# ------------------------------------------------------------------ #

class TestForm:
    def test_form_extends_base_and_posts_to_add_expense(self, client, user_id):
        page = get_html(client, ADD_URL)

        assert 'class="navbar"' in page and "Clarifund" in page
        forms = parse(page).forms
        assert len(forms) == 1
        assert forms[0].get("method", "").lower() == "post"
        assert forms[0].get("action") == ADD_URL

    def test_form_amount_field_attributes(self, client, user_id):
        page = get_html(client, ADD_URL)
        amount = field(page, "amount")

        assert amount.get("type") == "number"
        assert amount.get("step") == "0.01"
        assert amount.get("min") == "0.01"
        assert "required" in amount
        assert any(
            "£" in label["text"]
            and (
                "amount" in label["wraps"]
                or label["attrs"].get("for") == amount.get("id")
            )
            for label in parse(page).labels
        ), "The amount should be labelled with £"

    def test_form_category_select_lists_all_categories(self, client, user_id):
        page = get_html(client, ADD_URL)
        category = field(page, "category")
        options = parse(page).options["category"]

        assert category["tag"] == "select"
        assert "required" in category
        assert option_value(options[0]) == ""
        assert options[0]["text"] == "Choose a category"
        assert len(db.CATEGORIES) == 7
        assert [option_value(o) for o in options[1:]] == db.CATEGORIES
        assert selected_category(page) == "", "No category is preselected"

    def test_form_date_defaults_to_today(self, client, user_id):
        before = date.today()
        page = get_html(client, ADD_URL)
        after = date.today()
        date_field = field(page, "date")

        assert date_field.get("type") == "date"
        assert "required" in date_field
        assert date_field.get("value") in {before.isoformat(), after.isoformat()}

    def test_form_description_is_optional_with_maxlength(self, client, user_id):
        description = field(get_html(client, ADD_URL), "description")

        assert description.get("type", "text") == "text"
        assert description.get("maxlength") == "200"
        assert "required" not in description

    def test_form_has_submit_button_and_cancel_link(self, client, user_id):
        parsed = parse(get_html(client, ADD_URL))

        assert any(
            button["text"] == "Add expense"
            and button["attrs"].get("type", "submit") == "submit"
            for button in parsed.buttons
        ), "Expected an 'Add expense' submit button"
        assert any(
            link["text"] == "Cancel" and link["attrs"].get("href") == "/profile"
            for link in parsed.links
        ), "Expected a Cancel link to the profile"

    def test_form_has_no_inline_styles(self, client, user_id):
        page = get_html(client, ADD_URL)

        assert "<style" not in page
        assert not re.search(r"\sstyle\s*=", page)

    def test_form_get_saves_nothing(self, client, user_id):
        before = snapshot()
        get_html(client, ADD_URL)
        assert snapshot() == before


# ------------------------------------------------------------------ #
# Successful submission                                               #
# ------------------------------------------------------------------ #

class TestSave:
    def test_valid_post_inserts_one_row_with_entered_values(self, client, user_id):
        before = len(all_expenses())

        post_valid(
            client,
            amount="45.67",
            category="Transport",
            date="2025-03-09",
            description="Train ticket",
        )

        assert len(all_expenses()) == before + 1
        (row,) = expenses_of(user_id)
        assert row["amount"] == pytest.approx(45.67)
        assert row["category"] == "Transport"
        assert row["date"] == "2025-03-09"
        assert row["description"] == "Train ticket"

    def test_valid_post_flashes_success_shown_once_on_profile(
        self, client, user_id, flashes
    ):
        post_valid(client)

        assert (SUCCESS, "success") in flashes
        assert SUCCESS in get_html(client)
        assert SUCCESS not in get_html(client), "The message must not persist"

    def test_refreshing_profile_after_add_does_not_duplicate(self, client, user_id):
        resp = post_valid(client)

        for _ in range(3):
            get_html(client, resp.headers["Location"])

        assert len(expenses_of(user_id)) == 1

    @pytest.mark.parametrize(
        "amount, stored",
        [
            ("0.01", 0.01),
            ("1", 1.0),
            ("12.5", 12.5),
            ("12.50", 12.5),
            ("999999.99", 999999.99),
            ("1000000", 1000000.0),
            ("1000000.00", 1000000.0),
        ],
    )
    def test_valid_amount_is_accepted(self, client, user_id, amount, stored):
        post_valid(client, amount=amount)

        (row,) = expenses_of(user_id)
        assert row["amount"] == pytest.approx(stored)

    @pytest.mark.parametrize("category", db.CATEGORIES)
    def test_every_category_is_accepted(self, client, user_id, category):
        post_valid(client, category=category)

        (row,) = expenses_of(user_id)
        assert row["category"] == category

    @pytest.mark.parametrize(
        "day",
        [
            "1999-12-31",
            "2024-02-29",
            (TODAY + timedelta(days=1)).isoformat(),
            (TODAY + timedelta(days=800)).isoformat(),
        ],
        ids=["old", "leap-day", "tomorrow", "far-future"],
    )
    def test_past_and_future_dates_are_accepted(self, client, user_id, day):
        post_valid(client, date=day)

        (row,) = expenses_of(user_id)
        assert row["date"] == day

    @pytest.mark.parametrize(
        "description",
        ["", "   ", " \t ", None],
        ids=["empty", "spaces", "whitespace", "field-omitted"],
    )
    def test_blank_description_is_stored_as_null(self, client, user_id, description):
        post_valid(client, description=description)

        (row,) = expenses_of(user_id)
        assert row["description"] is None

    def test_description_is_stripped(self, client, user_id):
        post_valid(client, description="   Coffee beans  ")

        (row,) = expenses_of(user_id)
        assert row["description"] == "Coffee beans"

    @pytest.mark.parametrize(
        "raw",
        ["x" * 200, "   " + "x" * 200 + "   "],
        ids=["exactly-200", "200-after-strip"],
    )
    def test_description_of_200_characters_is_accepted(self, client, user_id, raw):
        post_valid(client, description=raw)

        (row,) = expenses_of(user_id)
        assert row["description"] == "x" * 200

    @pytest.mark.parametrize(
        "text",
        ["'); DROP TABLE expenses; --", "O'Brien \"quoted\"", "Café – crème £5"],
        ids=["sql-injection", "quotes", "unicode"],
    )
    def test_special_characters_are_stored_literally(self, client, user_id, text):
        post_valid(client, description=text)

        (row,) = expenses_of(user_id)
        assert row["description"] == text

    def test_html_in_description_is_escaped_on_profile(self, client, user_id):
        post_valid(client, description="<script>alert(1)</script>")

        page = get_html(client)

        assert "<script>alert(1)</script>" not in page
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page


# ------------------------------------------------------------------ #
# Validation errors                                                   #
# ------------------------------------------------------------------ #

class TestValidation:
    @pytest.mark.parametrize(
        "amount",
        [
            None, "", "   ", "0", "0.00", "-0", "-5", "-0.01", "abc", "£10",
            "1,000", "12.3.4", "nan", "NaN", "sNaN", "inf", "-inf", "Infinity",
            "12.345", "0.001", "1000000.01", "1000001", "1e7", "9" * 400,
        ],
        ids=[
            "missing", "empty", "spaces", "zero", "zero-decimal", "negative-zero",
            "negative", "negative-penny", "text", "pound-sign", "comma",
            "two-points", "nan", "nan-mixed-case", "signalling-nan", "inf",
            "negative-inf", "infinity", "three-decimals", "sub-penny",
            "just-over-max", "over-max", "exponent-over-max", "very-long",
        ],
    )
    def test_invalid_amount_is_rejected(self, client, user_id, flashes, amount):
        assert_rejected(client, flashes, payload(amount=amount))

    @pytest.mark.parametrize(
        "category",
        [None, "", "Groceries", "food", "Choose a category", "' OR '1'='1"],
        ids=["missing", "empty", "unknown", "wrong-case", "placeholder", "sql"],
    )
    def test_invalid_category_is_rejected(self, client, user_id, flashes, category):
        assert_rejected(client, flashes, payload(category=category))

    @pytest.mark.parametrize(
        "bad",
        [
            None, "", "not-a-date", "31/01/2025", "2025/01/31", "2025-13-01",
            "2025-02-30", "2025-02-29", "2025-01-01T00:00:00",
            "2025-01-01'; DROP TABLE expenses; --",
        ],
        ids=[
            "missing", "empty", "text", "day-first", "slashes", "month-13",
            "feb-30", "non-leap-feb-29", "datetime", "sql",
        ],
    )
    def test_invalid_date_is_rejected(self, client, user_id, flashes, bad):
        assert_rejected(client, flashes, payload(date=bad))

    def test_description_over_200_characters_is_rejected(
        self, client, user_id, flashes
    ):
        long_text = "x" * 201

        page = assert_rejected(client, flashes, payload(description=long_text))

        assert field(page, "description").get("value") == long_text

    @pytest.mark.parametrize(
        "bad_field, bad_value",
        [
            ("amount", "-5"),
            ("category", "Groceries"),
            ("date", "not-a-date"),
        ],
    )
    def test_error_keeps_other_entered_values(
        self, client, user_id, flashes, bad_field, bad_value
    ):
        entered = payload(
            amount="78.90",
            category="Health",
            date="2025-04-17",
            description="Dentist visit",
        )
        entered[bad_field] = bad_value

        page = assert_rejected(client, flashes, entered)

        if bad_field != "amount":
            assert field(page, "amount").get("value") == "78.90"
        if bad_field != "category":
            assert selected_category(page) == "Health"
        if bad_field != "date":
            assert field(page, "date").get("value") == "2025-04-17"
        assert field(page, "description").get("value") == "Dentist visit"

    def test_error_keeps_invalid_amount_as_entered(self, client, user_id, flashes):
        page = assert_rejected(client, flashes, payload(amount="12.345"))

        assert field(page, "amount").get("value") == "12.345"

    def test_error_escapes_re_rendered_values(self, client, user_id, flashes):
        attack = '"><script>alert(1)</script>'

        page = assert_rejected(
            client, flashes, payload(amount="0", description=attack)
        )

        assert "<script>alert(1)</script>" not in page
        assert field(page, "description").get("value") == attack


# ------------------------------------------------------------------ #
# Profile page                                                        #
# ------------------------------------------------------------------ #

class TestProfile:
    def test_profile_links_to_form_when_no_expenses(self, client, user_id):
        page = get_html(client)

        assert "No expenses yet" in page
        assert any("Add expense" in link["text"] for link in add_links(page))

    def test_profile_links_to_form_when_expenses_exist(self, client, user_id):
        post_valid(client)

        page = get_html(client)

        assert "No expenses yet" not in page
        assert any("Add expense" in link["text"] for link in add_links(page))

    def test_new_expenses_update_totals_count_and_breakdown(self, client, user_id):
        post_valid(client, amount="1200.50", category="Bills", description="Rent")
        post_valid(client, amount="20.00", category="Food", description="Dinner")
        post_valid(client, amount="5.25", category="Food", description="Snack")

        page = get_html(client)

        assert summary_of(page) == ("£1,225.75", 3, "Bills")
        breakdown = breakdown_rows(page)
        assert len(breakdown) == 2
        assert "Bills" in breakdown[0] and "£1,200.50" in breakdown[0]
        assert "Food" in breakdown[1] and "£25.25" in breakdown[1]

    def test_new_expense_appears_in_recent_expenses_with_pound_sign(
        self, client, user_id
    ):
        post_valid(client, amount="9.5", category="Shopping", description="Socks")

        (row,) = recent_rows(get_html(client))

        for expected in ("Shopping", "Socks", "£9.50"):
            assert expected in row

    def test_expense_without_description_shows_dash(self, client, user_id):
        post_valid(client, description="")

        (row,) = recent_rows(get_html(client))

        assert "—" in row
        assert "None" not in row

    def test_old_expense_counts_in_totals_but_not_in_ten_newest(
        self, client, user_id
    ):
        for i in range(10):
            db.create_expense(
                user_id, 1.00, "Food", TODAY.isoformat(), f"recent-{i}"
            )
        post_valid(
            client, amount="50.00", category="Health",
            date="2000-01-01", description="ancient-one",
        )

        page = get_html(client)

        assert summary_of(page) == ("£60.00", 11, "Health")
        assert len(recent_rows(page)) == 10
        assert all("ancient-one" not in row for row in recent_rows(page))
        assert any("Health" in row for row in breakdown_rows(page))

    def test_new_expense_respects_active_date_filter(self, client, user_id):
        post_valid(
            client, amount="15.00", category="Food",
            date="2025-06-15", description="inside-range",
        )
        post_valid(
            client, amount="99.00", category="Bills",
            date="2025-08-01", description="outside-range",
        )

        page = get_html(client, date_from="2025-06-01", date_to="2025-06-30")

        assert summary_of(page) == ("£15.00", 1, "Food")
        assert "inside-range" in page
        assert "outside-range" not in page

    def test_new_expense_is_not_visible_to_other_users(self, client, user_id):
        post_valid(client, description="private-purchase")
        db.create_user("Other", "other@example.com", PASSWORD)
        client.get("/logout")
        client.post(
            "/login", data={"email": "other@example.com", "password": PASSWORD}
        )

        page = get_html(client)

        assert "private-purchase" not in page
        assert "No expenses yet" in page


# ------------------------------------------------------------------ #
# create_expense helper                                               #
# ------------------------------------------------------------------ #

class TestCreateExpense:
    def test_create_expense_inserts_one_row_and_returns_its_id(self, user_id):
        before = len(all_expenses())

        new_id = db.create_expense(user_id, 3.5, "Other", "2025-01-02", "Stamp")

        assert len(all_expenses()) == before + 1
        (row,) = expenses_of(user_id)
        assert row["id"] == new_id
        assert (
            row["amount"], row["category"], row["date"], row["description"]
        ) == (3.5, "Other", "2025-01-02", "Stamp")

    def test_create_expense_stores_none_description_as_null(self, user_id):
        db.create_expense(user_id, 3.5, "Other", "2025-01-02", None)

        (row,) = expenses_of(user_id)
        assert row["description"] is None

    def test_create_expense_unknown_user_raises_integrity_error(self, client):
        before = snapshot()

        with pytest.raises(sqlite3.IntegrityError):
            db.create_expense(9999, 3.5, "Other", "2025-01-02", None)

        assert snapshot() == before
