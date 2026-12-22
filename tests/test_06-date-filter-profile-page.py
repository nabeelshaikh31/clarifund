"""Tests for spec 06: date filter on GET /profile.

All dates are derived from today's date. The `client` fixture (conftest.py)
points the database at a temporary file, so `app` is never imported here.
"""

import re
from datetime import date, timedelta
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

import pytest

import database.db as db
from database.queries import (
    get_category_breakdown,
    get_recent_transactions,
    get_summary_stats,
)

TODAY = date.today()
MONTH_START = TODAY.replace(day=1)
NEXT_MONTH_START = (MONTH_START + timedelta(days=32)).replace(day=1)
MONTH_END = NEXT_MONTH_START - timedelta(days=1)

PRESET_LABELS = ("This Month", "Last 3 Months", "Last 6 Months", "All Time")
RANGE_ERROR = "Start date must be before end date."

EMAIL = "filter@example.com"
PASSWORD = "secret123"


# ------------------------------------------------------------------ #
# Helpers                                                             #
# ------------------------------------------------------------------ #

def days_ago(days):
    return TODAY - timedelta(days=days)


def add_expense(user_id, day, amount, category, description):
    conn = db.get_db()
    try:
        conn.execute(
            "INSERT INTO expenses (user_id, amount, category, date, description) "
            "VALUES (?, ?, ?, ?, ?)",
            (user_id, amount, category, day.isoformat(), description),
        )
        conn.commit()
    finally:
        conn.close()


def snapshot_expenses():
    conn = db.get_db()
    try:
        return [tuple(r) for r in conn.execute("SELECT * FROM expenses ORDER BY id")]
    finally:
        conn.close()


def get_html(client, url="/profile", **params):
    resp = client.get(url, query_string=params or None)
    assert resp.status_code == 200, f"Expected 200, got {resp.status_code}"
    return resp.data.decode()


def in_range(client, start, end):
    return get_html(client, date_from=start.isoformat(), date_to=end.isoformat())


def section_with(html, marker):
    """Return the <section> containing marker, or "" if there is none."""
    for section in re.findall(r"<section\b.*?</section>", html, re.S):
        if marker in section:
            return section
    return ""


def summary_of(html):
    section = section_with(html, "Total spent")
    assert section, "Expected the spending summary to be rendered"
    total = re.search(r"£[\d,]+\.\d{2}", section)
    count = re.search(r"Expenses\s*</dt>\s*<dd[^>]*>\s*(\d+)", section)
    top = re.search(r"Top category\s*</dt>\s*<dd[^>]*>\s*(.*?)\s*</dd>", section, re.S)
    assert total and count and top, "Expected total, count and top category"
    return total.group(0), int(count.group(1)), top.group(1)


def transactions_of(html):
    return section_with(html, "Recent expenses")


def categories_of(html):
    return section_with(html, "Where your money goes")


class PageParser(HTMLParser):
    """Collects links, and every form together with the elements inside it."""

    def __init__(self):
        super().__init__()
        self.links = []
        self.forms = []
        self._link = None
        self._form = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a":
            self._link = {"attrs": attrs, "text": ""}
        if tag == "form":
            self._form = []
        if self._form is not None:
            self._form.append((tag, attrs))

    def handle_endtag(self, tag):
        if tag == "a" and self._link is not None:
            self._link["text"] = " ".join(self._link["text"].split())
            self.links.append(self._link)
            self._link = None
        if tag == "form" and self._form is not None:
            self.forms.append(self._form)
            self._form = None

    def handle_data(self, data):
        if self._link is not None:
            self._link["text"] += data


def parse(html):
    parser = PageParser()
    parser.feed(html)
    return parser


def preset_links(html):
    links = {
        link["text"]: link["attrs"]
        for link in parse(html).links
        if link["text"] in PRESET_LABELS
    }
    assert set(links) == set(PRESET_LABELS), f"Missing presets, found {set(links)}"
    return links


def preset_query(html, label):
    query = urlsplit(preset_links(html)[label]["href"]).query
    return {key: values[0] for key, values in parse_qs(query).items()}


def click_preset(client, label):
    href = preset_links(get_html(client))[label]["href"]
    return get_html(client, href)


def state_of(attrs):
    """Everything about an element that could mark it active."""
    state = {k: v for k, v in attrs.items() if k not in ("href", "value")}
    state["class"] = frozenset((state.get("class") or "").split())
    return state


def highlighted_presets(html):
    """Return the labels whose markup differs from the other presets."""
    states = {label: state_of(a) for label, a in preset_links(html).items()}
    values = list(states.values())
    return [label for label, state in states.items() if values.count(state) == 1]


def range_form(html):
    for form in parse(html).forms:
        if any(a.get("name") == "date_from" for _, a in form):
            return form
    pytest.fail("Expected a form with a date_from field")


def input_value(html, name):
    for _, attrs in range_form(html):
        if attrs.get("name") == name:
            return attrs.get("value") or ""
    pytest.fail(f"Expected an input named {name}")


# ------------------------------------------------------------------ #
# Fixtures                                                            #
# ------------------------------------------------------------------ #

@pytest.fixture
def user_id(client):
    """A logged-in user with no expenses."""
    new_id = db.create_user("Filter User", EMAIL, PASSWORD)
    resp = client.post("/login", data={"email": EMAIL, "password": PASSWORD})
    assert resp.status_code == 302, "Login should succeed"
    return new_id


@pytest.fixture
def spread(user_id):
    """Expenses spread over time, each with a unique category and amount."""
    add_expense(user_id, TODAY, 11.00, "CatToday", "exp-today")
    add_expense(user_id, days_ago(45), 22.00, "CatRecent", "exp-45-days")
    add_expense(user_id, days_ago(130), 44.00, "CatMiddle", "exp-130-days")
    add_expense(user_id, days_ago(400), 88.00, "CatOld", "exp-400-days")
    return user_id


@pytest.fixture
def window(user_id):
    """A past custom range with expenses on and just outside both bounds."""
    start, end = days_ago(420), days_ago(390)
    one = timedelta(days=1)
    add_expense(user_id, start - one, 500.00, "CatBefore", "exp-before")
    add_expense(user_id, start, 10.00, "CatStart", "exp-on-start")
    add_expense(user_id, days_ago(400), 70.00, "CatMid", "exp-mid")
    add_expense(user_id, end, 20.00, "CatEnd", "exp-on-end")
    add_expense(user_id, end + one, 900.00, "CatAfter", "exp-after")
    return user_id, start, end


def assert_unfiltered_spread(html):
    assert summary_of(html) == ("£165.00", 4, "CatOld")
    for text in ("exp-today", "exp-45-days", "exp-130-days", "exp-400-days"):
        assert text in transactions_of(html), f"{text} should be listed"
    for name in ("CatToday", "CatRecent", "CatMiddle", "CatOld"):
        assert name in categories_of(html), f"{name} should be in the breakdown"


# ------------------------------------------------------------------ #
# Auth guard                                                          #
# ------------------------------------------------------------------ #

@pytest.mark.parametrize(
    "params",
    [
        {"date_from": days_ago(30).isoformat(), "date_to": TODAY.isoformat()},
        {"date_from": TODAY.isoformat(), "date_to": days_ago(30).isoformat()},
        {"date_from": "not-a-date"},
    ],
    ids=["valid-range", "reversed-range", "malformed"],
)
def test_profile_filter_guest_redirected_to_login(client, params):
    resp = client.get("/profile", query_string=params)
    assert resp.status_code == 302, "Guests must be redirected"
    assert resp.headers["Location"].endswith("/login")


def test_profile_filter_stale_session_redirected_to_login(client):
    with client.session_transaction() as sess:
        sess["user_id"] = 9999
    resp = client.get(
        "/profile",
        query_string={"date_from": TODAY.isoformat(), "date_to": TODAY.isoformat()},
    )
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/login")


# ------------------------------------------------------------------ #
# Filter bar                                                          #
# ------------------------------------------------------------------ #

class TestFilterBar:
    def test_presets_link_to_profile(self, client, user_id):
        links = preset_links(get_html(client))
        for label, attrs in links.items():
            assert urlsplit(attrs["href"]).path == "/profile", label

    def test_all_time_link_has_no_query_params_even_when_filtered(
        self, client, user_id
    ):
        for html in (get_html(client), in_range(client, days_ago(9), TODAY)):
            assert preset_links(html)["All Time"]["href"] == "/profile"

    def test_this_month_link_covers_current_calendar_month(self, client, user_id):
        assert preset_query(get_html(client), "This Month") == {
            "date_from": MONTH_START.isoformat(),
            "date_to": MONTH_END.isoformat(),
        }

    # The spec does not fix the exact start day, so a tolerance is allowed.
    @pytest.mark.parametrize(
        "label, min_days, max_days",
        [("Last 3 Months", 58, 93), ("Last 6 Months", 149, 185)],
    )
    def test_rolling_preset_link_ends_today(
        self, client, user_id, label, min_days, max_days
    ):
        query = preset_query(get_html(client), label)
        assert set(query) == {"date_from", "date_to"}
        assert query["date_to"] == TODAY.isoformat()
        length = (TODAY - date.fromisoformat(query["date_from"])).days
        assert min_days <= length <= max_days, f"{label} spans {length} days"

    def test_range_form_submits_dates_to_profile_by_get(self, client, user_id):
        form = range_form(get_html(client))
        form_attrs = form[0][1]
        assert (form_attrs.get("method") or "get").lower() == "get"
        assert urlsplit(form_attrs.get("action") or "/profile").path == "/profile"
        date_inputs = {a.get("name") for t, a in form if a.get("type") == "date"}
        assert date_inputs == {"date_from", "date_to"}
        assert "Apply" in get_html(client)

    def test_filter_bar_appears_above_summary(self, client, spread):
        html = get_html(client)
        assert html.index("This Month") < html.index("Total spent")


# ------------------------------------------------------------------ #
# Unfiltered view and presets                                         #
# ------------------------------------------------------------------ #

class TestPresets:
    def test_no_params_shows_all_expenses(self, client, spread):
        assert_unfiltered_spread(get_html(client))

    def test_all_time_removes_active_filter(self, client, spread):
        filtered = in_range(client, days_ago(9), TODAY)
        assert summary_of(filtered) == ("£11.00", 1, "CatToday")
        href = preset_links(filtered)["All Time"]["href"]
        assert_unfiltered_spread(get_html(client, href))

    def test_this_month_includes_only_current_month(self, client, user_id):
        one = timedelta(days=1)
        add_expense(user_id, MONTH_START - one, 500.00, "CatPrev", "exp-prev")
        add_expense(user_id, MONTH_START, 10.00, "CatFirst", "exp-month-start")
        add_expense(user_id, MONTH_END, 20.00, "CatLast", "exp-month-end")
        add_expense(user_id, NEXT_MONTH_START, 900.00, "CatNext", "exp-next")

        html = click_preset(client, "This Month")

        assert summary_of(html) == ("£30.00", 2, "CatLast")
        for section in (transactions_of(html), categories_of(html)):
            assert "CatFirst" in section and "CatLast" in section
            assert "CatPrev" not in section and "CatNext" not in section

    def test_this_month_shows_all_seeded_demo_expenses(self, client):
        client.post(
            "/login", data={"email": "demo@clarifund.com", "password": "demo123"}
        )
        assert summary_of(click_preset(client, "This Month")) == (
            "£344.24", 8, "Bills",
        )

    @pytest.mark.parametrize(
        "label, total, top, shown, hidden",
        [
            (
                "Last 3 Months", "£33.00", "CatRecent",
                ["CatToday", "CatRecent"], ["CatMiddle", "CatOld"],
            ),
            (
                "Last 6 Months", "£77.00", "CatMiddle",
                ["CatToday", "CatRecent", "CatMiddle"], ["CatOld"],
            ),
        ],
    )
    def test_rolling_preset_filters_all_sections(
        self, client, spread, label, total, top, shown, hidden
    ):
        html = click_preset(client, label)
        assert summary_of(html) == (total, len(shown), top)
        for section in (transactions_of(html), categories_of(html)):
            for name in shown:
                assert name in section, f"{name} should be in {label}"
            for name in hidden:
                assert name not in section, f"{name} should not be in {label}"

    @pytest.mark.parametrize("label", ["Last 3 Months", "Last 6 Months"])
    def test_rolling_preset_window_is_inclusive_and_ends_today(
        self, client, user_id, label
    ):
        start = date.fromisoformat(
            preset_query(get_html(client), label)["date_from"]
        )
        one = timedelta(days=1)
        add_expense(user_id, start - one, 500.00, "CatBefore", "exp-before")
        add_expense(user_id, start, 10.00, "CatStart", "exp-on-start")
        add_expense(user_id, TODAY, 20.00, "CatToday", "exp-today")
        add_expense(user_id, TODAY + one, 900.00, "CatFuture", "exp-future")

        html = click_preset(client, label)

        assert summary_of(html) == ("£30.00", 2, "CatToday")
        assert "exp-on-start" in html and "exp-today" in html
        assert "exp-before" not in html and "exp-future" not in html


# ------------------------------------------------------------------ #
# Custom range                                                        #
# ------------------------------------------------------------------ #

class TestCustomRange:
    def test_custom_range_is_inclusive_in_all_sections(self, client, window):
        _, start, end = window
        html = in_range(client, start, end)

        assert summary_of(html) == ("£100.00", 3, "CatMid")
        for name in ("CatStart", "CatMid", "CatEnd"):
            assert name in transactions_of(html)
            assert name in categories_of(html)
        for name in ("CatBefore", "CatAfter"):
            assert name not in transactions_of(html)
            assert name not in categories_of(html)

    def test_single_day_range_is_valid(self, client, window):
        _, start, _ = window
        html = in_range(client, start, start)
        assert RANGE_ERROR not in html
        assert summary_of(html) == ("£10.00", 1, "CatStart")

    def test_custom_range_prefills_date_fields(self, client, window):
        _, start, end = window
        html = in_range(client, start, end)
        assert input_value(html, "date_from") == start.isoformat()
        assert input_value(html, "date_to") == end.isoformat()

    def test_range_with_no_expenses_shows_zero_state(self, client, spread):
        html = in_range(client, days_ago(900), days_ago(800))

        total, count, _ = summary_of(html)
        assert (total, count) == ("£0.00", 0)
        for name in ("CatToday", "CatRecent", "CatMiddle", "CatOld"):
            assert name not in html, f"{name} is outside the selected range"

    def test_user_without_any_expenses_sees_zero_state_when_filtered(
        self, client, user_id
    ):
        total, count, _ = summary_of(in_range(client, days_ago(30), TODAY))
        assert (total, count) == ("£0.00", 0)

    def test_recent_list_keeps_limit_and_order_within_range(self, client, user_id):
        for i in range(12):
            add_expense(user_id, days_ago(100 + i), 1.00, "CatMany", f"row-{i:02d}")
        add_expense(user_id, TODAY, 50.00, "CatOutside", "exp-outside")

        html = in_range(client, days_ago(200), days_ago(50))

        listed = re.findall(r"row-\d{2}", transactions_of(html))
        assert listed == [f"row-{i:02d}" for i in range(10)], "10 newest in range"
        assert summary_of(html) == ("£12.00", 12, "CatMany")

    def test_filtered_view_excludes_other_users(self, client, spread):
        other = db.create_user("Other", "other@example.com", PASSWORD)
        add_expense(other, TODAY, 999.00, "CatOther", "exp-other-user")

        html = in_range(client, days_ago(9), TODAY)

        assert summary_of(html) == ("£11.00", 1, "CatToday")
        assert "CatOther" not in html and "exp-other-user" not in html

    def test_filtered_amounts_use_pound_sign(self, client, window):
        _, start, end = window
        html = in_range(client, start, end)
        for amount in ("£10.00", "£70.00", "£20.00"):
            assert amount in transactions_of(html)
            assert amount in categories_of(html)
        assert "$" not in html and "₹" not in html

    def test_filtering_does_not_modify_expenses(self, client, window):
        _, start, end = window
        before = snapshot_expenses()
        in_range(client, start, end)
        in_range(client, end, start)
        assert snapshot_expenses() == before


# ------------------------------------------------------------------ #
# Validation and fallback                                             #
# ------------------------------------------------------------------ #

class TestValidation:
    def test_reversed_range_flashes_error_and_shows_everything(self, client, spread):
        html = in_range(client, TODAY, days_ago(1))
        assert RANGE_ERROR in html
        assert_unfiltered_spread(html)
        assert highlighted_presets(html) == ["All Time"]

    def test_reversed_range_error_does_not_persist(self, client, spread):
        in_range(client, TODAY, days_ago(1))
        assert RANGE_ERROR not in get_html(client)

    @pytest.mark.parametrize(
        "bad",
        [
            "not-a-date",
            "",
            TODAY.strftime("%d/%m/%Y"),
            TODAY.strftime("%Y/%m/%d"),
            f"{TODAY.year}-13-01",
            f"{TODAY.year}-02-30",
            f"{TODAY.isoformat()}T00:00:00",
            "' OR '1'='1",
            "2000-01-01'; DROP TABLE expenses; --",
            "9" * 2000,
        ],
        ids=[
            "text", "empty", "day-first", "slashes", "month-13", "feb-30",
            "datetime", "sql-or", "sql-drop", "very-long",
        ],
    )
    @pytest.mark.parametrize("field", ["date_from", "date_to", "both"])
    def test_malformed_date_falls_back_to_unfiltered(
        self, client, spread, field, bad
    ):
        params = {
            "date_from": days_ago(9).isoformat(),
            "date_to": TODAY.isoformat(),
        }
        for key in list(params) if field == "both" else [field]:
            params[key] = bad
        before = snapshot_expenses()

        html = get_html(client, **params)

        assert_unfiltered_spread(html)
        assert RANGE_ERROR not in html, "Malformed dates fall back silently"
        assert snapshot_expenses() == before

    @pytest.mark.parametrize("field", ["date_from", "date_to"])
    def test_single_bound_falls_back_to_unfiltered(self, client, spread, field):
        html = get_html(client, **{field: days_ago(9).isoformat()})
        assert_unfiltered_spread(html)
        assert RANGE_ERROR not in html


# ------------------------------------------------------------------ #
# Active state                                                        #
# ------------------------------------------------------------------ #

class TestActiveState:
    def test_unfiltered_view_highlights_all_time(self, client, user_id):
        assert highlighted_presets(get_html(client)) == ["All Time"]

    @pytest.mark.parametrize("label", PRESET_LABELS)
    def test_clicked_preset_is_the_only_one_highlighted(
        self, client, spread, label
    ):
        assert highlighted_presets(click_preset(client, label)) == [label]

    def test_custom_range_highlights_range_form_not_a_preset(self, client, window):
        _, start, end = window
        plain = get_html(client)
        custom = in_range(client, start, end)

        assert highlighted_presets(custom) == [], "No preset matches this range"
        assert [state_of(a) for _, a in range_form(custom)] != [
            state_of(a) for _, a in range_form(plain)
        ], "The custom range controls should look active"


# ------------------------------------------------------------------ #
# Query helpers                                                       #
# ------------------------------------------------------------------ #

class TestQueryHelpers:
    def test_summary_stats_respects_inclusive_range(self, window):
        user_id, start, end = window
        stats = get_summary_stats(user_id, start.isoformat(), end.isoformat())
        assert stats["total_spent"] == pytest.approx(100.00)
        assert stats["transaction_count"] == 3
        assert stats["top_category"] == "CatMid"

    def test_recent_transactions_respects_range_order_and_limit(self, window):
        user_id, start, end = window
        bounds = {"date_from": start.isoformat(), "date_to": end.isoformat()}
        rows = get_recent_transactions(user_id, **bounds)
        assert [r["description"] for r in rows] == [
            "exp-on-end", "exp-mid", "exp-on-start",
        ]
        assert get_recent_transactions(user_id, limit=2, **bounds) == rows[:2]

    def test_category_breakdown_recalculates_percentages(self, window):
        user_id, start, end = window
        result = get_category_breakdown(user_id, start.isoformat(), end.isoformat())
        assert [(c["name"], c["pct"]) for c in result] == [
            ("CatMid", 70), ("CatEnd", 20), ("CatStart", 10),
        ]

    def test_helpers_return_empty_results_for_empty_range(self, spread):
        bounds = (days_ago(900).isoformat(), days_ago(800).isoformat())
        stats = get_summary_stats(spread, *bounds)
        assert stats["total_spent"] == 0
        assert stats["transaction_count"] == 0
        assert get_recent_transactions(
            spread, date_from=bounds[0], date_to=bounds[1]
        ) == []
        assert get_category_breakdown(spread, *bounds) == []

    @pytest.mark.parametrize("bound", ["date_from", "date_to"])
    def test_helpers_ignore_a_single_bound(self, spread, bound):
        kwargs = {bound: days_ago(9).isoformat()}
        assert get_summary_stats(spread, **kwargs) == get_summary_stats(spread)
        assert get_recent_transactions(spread, **kwargs) == get_recent_transactions(
            spread
        )
        assert get_category_breakdown(spread, **kwargs) == get_category_breakdown(
            spread
        )
