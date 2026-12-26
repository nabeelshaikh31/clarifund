"""Tests for spec 10: statement upload and repayments.

Every name, reference and amount here is made up. Parser tests build word lists
by hand, so only TestOcr needs Tesseract.
"""

import ast
import logging
import importlib
import re
import shutil
import time
import zlib
import socket
import sqlite3
import tempfile
import threading
from datetime import date
from decimal import Decimal
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path

import pytest
import pytesseract
from PIL import Image, ImageDraw, ImageFont

import database.db as db
import database.queries as queries
from statements import (
    StatementError,
    isolation,
    read_statement,
    read_statement_isolated,
    review,
)
from statements.categories import group_by_payee, suggest_category
from statements.parser import parse
from statements.reader import Word
from statements.repayments import suggest_targets

TODAY = date(2026, 6, 15)
DEMO = {"email": "demo@clarifund.com", "password": "demo123"}


# ------------------------------------------------------------------ #
# Building statements                                                 #
# ------------------------------------------------------------------ #


def words(*lines):
    """Turn (top, cell, ...) lines into Words.

    A cell is (text, x) starting at x, or (text, x, "r") ending at x.
    """
    built = []
    for top, *cells in lines:
        for cell in cells:
            text, x = cell[0], cell[1]
            parts = text.split()
            width = sum(10 * len(p) for p in parts) + 8 * (len(parts) - 1)
            left = x - width if len(cell) == 3 else x
            for part in parts:
                built.append(Word(part, left, left + 10 * len(part), top, top + 20))
                left += 10 * len(part) + 8
    return built


def bank_statement(second_balance="835.00"):
    """Paid out / paid in columns, type codes and two-line entries."""
    return words(
        (
            0,
            ("Date", 40),
            ("Payment type and details", 300),
            ("£ Paid out", 1600, "r"),
            ("£ Paid in", 1960, "r"),
            ("£ Balance", 2320, "r"),
        ),
        (
            40,
            ("28 Feb 26", 40),
            ("BALANCE BROUGHT FORWARD", 345),
            ("1,000.00", 2320, "r"),
        ),
        (
            80,
            ("02 Mar 26", 40),
            ("DD", 250),
            ("TESCO STORES", 345),
            ("65.00", 1600, "r"),
            ("935.00", 2320, "r"),
        ),
        (120, ("05 Mar 26", 40), ("BP", 250), ("Sam Example", 345)),
        (
            160,
            ("Dinner split", 345),
            ("100.00", 1600, "r"),
            (second_balance, 2320, "r"),
        ),
        (200, ("CR", 250), ("ACME PAYROLL", 345), ("500.00", 1960, "r")),
        (
            240,
            ("28 Mar 26", 40),
            ("BALANCE CARRIED FORWARD", 345),
            ("1,335.00", 2320, "r"),
        ),
    )


def card_statement(total="31.00"):
    """One Amount column, two date columns, CR below the amount."""
    return words(
        (0, ("Transaction", 40), ("Process", 260)),
        (
            25,
            ("Date", 40),
            ("Date", 260),
            ("Transaction Details", 450),
            ("Foreign Spend", 1400),
            ("Amount £", 2100, "r"),
        ),
        (
            80,
            ("Mar3", 40),
            ("Mar3", 260),
            ("PAYMENT RECEIVED THANK YOU", 450),
            ("40.00", 2100, "r"),
        ),
        (105, ("CR", 2100, "r")),
        (
            140,
            ("Mar 5", 40),
            ("Mar 6", 260),
            ("CORNER CAFE", 450),
            ("12.00", 2100, "r"),
        ),
        (
            180,
            ("Mar 9", 40),
            ("Mar 9", 260),
            ("PHONE COMPANY", 450),
            ("19.00", 2100, "r"),
        ),
        (220, (f"Total new spend transactions for A PERSON", 40), (total, 2100, "r")),
    )


def app_bank_statement():
    """IN before OUT, a heading over three lines, and end-of-day balances."""
    return words(
        (0, ("END OF DAY", 2000)),
        (
            25,
            ("DATE", 40),
            ("TYPE", 300),
            ("TRANSACTION", 700),
            ("IN", 1700, "r"),
            ("OUT", 1900, "r"),
            ("ACCOUNT", 2000),
        ),
        (50, ("BALANCE", 2000)),
        (100, ("OPENING BALANCE", 300), ("£0.00", 2070, "r")),
        (
            140,
            ("01/04/2026", 40),
            ("FASTER PAYMENT", 300),
            ("Jo Example (Rent)", 700),
            ("£200.00", 1700, "r"),
            ("£200.00", 2070, "r"),
        ),
        (
            180,
            ("02/04/2026", 40),
            ("CARD PAYMENT", 300),
            ("HOTEL (€50.00, Rate: 1.2500)", 700),
            ("£40.00", 1900, "r"),
        ),
        (
            220,
            ("02/04/2026", 40),
            ("APPLE PAY", 300),
            ("CITY PARKING", 700),
            ("£5.50", 1900, "r"),
            ("£154.50", 2070, "r"),
        ),
    )


def other_bank_statement():
    """Different headings, newest first."""
    return words(
        (
            0,
            ("Date", 40),
            ("Description", 300),
            ("Money Out", 1400, "r"),
            ("Money In", 1700, "r"),
            ("Balance", 2000, "r"),
        ),
        (
            40,
            ("3 April 2026", 40),
            ("BOOKSHOP", 300),
            ("10.00", 1400, "r"),
            ("70.00", 2000, "r"),
        ),
        (
            80,
            ("2 April 2026", 40),
            ("FRIEND", 300),
            ("30.00", 1700, "r"),
            ("80.00", 2000, "r"),
        ),
        (
            120,
            ("1 April 2026", 40),
            ("GROCER", 300),
            ("50.00", 1400, "r"),
            ("50.00", 2000, "r"),
        ),
    )


def make_pdf(rows):
    """Return a one-page PDF. rows are (y, [(text, x, right_aligned)])."""
    stream = []
    for y, cells in rows:
        for text, x, right in cells:
            left = x - 6 * len(text) if right else x  # Courier 10pt is 6 wide
            escaped = text.replace("(", r"\(").replace(")", r"\)")
            stream.append(f"BT /F1 10 Tf {left} {800 - y} Td ({escaped}) Tj ET")
    content = "\n".join(stream).encode("cp1252")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 842] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(content), content),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier "
        b"/Encoding /WinAnsiEncoding >>",
    ]
    pdf, offsets = bytearray(b"%PDF-1.4\n"), []
    for number, body in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    xref = len(pdf)
    pdf += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for offset in offsets:
        pdf += b"%010d 00000 n \n" % offset
    pdf += b"trailer\n<< /Size %d /Root 1 0 R >>\n" % (len(objects) + 1)
    pdf += b"startxref\n%d\n%%%%EOF" % xref
    return bytes(pdf)


def sample_pdf():
    """Two payments (£60.00 and £12.50) and £30.00 coming in."""

    def row(y, when, details, out="", paid_in="", balance=""):
        cells = [(when, 30, False), (details, 110, False)]
        for text, right in ((out, 380), (paid_in, 460), (balance, 560)):
            if text:
                cells.append((text, right, True))
        return y, cells

    return make_pdf(
        [
            row(40, "Date", "Details", "Paid out", "Paid in", "Balance"),
            row(70, "01 Mar 25", "Balance brought forward", balance="500.00"),
            row(90, "03 Mar 25", "PIZZA PLACE", out="60.00", balance="440.00"),
            row(110, "04 Mar 25", "Robin Sample", paid_in="30.00", balance="470.00"),
            row(130, "05 Mar 25", "Zed Widgets", out="12.50", balance="457.50"),
        ]
    )


# ------------------------------------------------------------------ #
# Route helpers                                                       #
# ------------------------------------------------------------------ #


class FormFields(HTMLParser):
    """Collect what the browser would submit from the review form."""

    def __init__(self):
        super().__init__()
        self.fields, self.select = {}, None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "input" and attrs.get("name"):
            self.fields[attrs["name"]] = attrs.get("value") or ""
        elif tag == "select" and attrs.get("name"):
            self.select = attrs["name"]
            self.fields[self.select] = ""
        elif tag == "option" and self.select and "selected" in attrs:
            self.fields[self.select] = attrs["value"]

    def handle_endtag(self, tag):
        if tag == "select":
            self.select = None


def form_fields(html):
    parser = FormFields()
    parser.feed(html[html.index('id="review-form"') - 6 :])
    return parser.fields


def upload(client, data=None, name="statement.pdf"):
    return client.post(
        "/expenses/upload",
        data={"statement": (BytesIO(data or sample_pdf()), name)},
        content_type="multipart/form-data",
    )


def review_form(client):
    response = upload(client)
    assert response.status_code == 200
    return form_fields(response.get_data(as_text=True))


def save(client, fields, **changes):
    return client.post("/expenses/upload/save", data={**fields, **changes})


def rows_of(sql, *params):
    conn = db.get_db()
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def expense_count():
    return rows_of("SELECT COUNT(*) FROM expenses")[0][0]


def march_stats(user_id=1):
    return queries.get_summary_stats(user_id, "2025-03-01", "2025-03-31")


@pytest.fixture
def demo(client):
    client.post("/login", data=DEMO)
    return client


@pytest.fixture
def dinner(client):
    """A £60 Food expense belonging to the demo user."""
    return db.create_expense(1, 60.0, "Food", "2025-03-03", "PIZZA PLACE")


@pytest.fixture
def stranger_expense(client):
    other = db.create_user("Other", "other@example.com", "secret123")
    return db.create_expense(other, 80.0, "Bills", "2025-03-02", "Not yours")


# ------------------------------------------------------------------ #
# Parser                                                              #
# ------------------------------------------------------------------ #


def summarise(statement):
    return [
        (t.date.isoformat(), t.payee, t.reference, str(t.amount), t.direction)
        for t in statement.transactions
    ]


class TestParser:
    def test_bank_layout_with_codes_and_two_line_entries(self):
        statement = parse(bank_statement(), TODAY)

        assert summarise(statement) == [
            ("2026-03-02", "TESCO STORES", "", "65.00", "out"),
            ("2026-03-05", "Sam Example", "Dinner split", "100.00", "out"),
            ("2026-03-05", "ACME PAYROLL", "", "500.00", "in"),
        ]
        assert statement.check.status == "matches"
        assert not statement.single_amount

    def test_a_wrong_figure_fails_the_balance_check(self):
        statement = parse(bank_statement(second_balance="853.00"), TODAY)

        assert statement.check.status == "mismatch"
        assert statement.check.date == date(2026, 3, 5)

    def test_card_layout_with_merged_dates_and_cr_below(self):
        statement = parse(card_statement(), TODAY)

        assert summarise(statement) == [
            ("2026-03-03", "PAYMENT RECEIVED THANK YOU", "", "40.00", "in"),
            ("2026-03-05", "CORNER CAFE", "", "12.00", "out"),
            ("2026-03-09", "PHONE COMPANY", "", "19.00", "out"),
        ]
        assert statement.single_amount
        assert statement.check.status == "matches"

    def test_card_total_that_differs_is_a_mismatch(self):
        assert parse(card_statement(total="99.00"), TODAY).check.status == "mismatch"

    def test_stacked_heading_in_and_out_columns_and_brackets(self):
        statement = parse(app_bank_statement(), TODAY)

        assert summarise(statement) == [
            ("2026-04-01", "Jo Example", "Rent", "200.00", "in"),
            ("2026-04-02", "HOTEL", "€50.00, Rate: 1.2500", "40.00", "out"),
            ("2026-04-02", "CITY PARKING", "", "5.50", "out"),
        ]
        assert statement.check.status == "matches"

    def test_other_headings_listed_newest_first(self):
        statement = parse(other_bank_statement(), TODAY)

        assert [t.direction for t in statement.transactions] == ["out", "in", "out"]
        assert statement.check.status == "matches"

    def test_signed_amounts_from_a_bank_export(self):
        statement = parse(
            words(
                (0, ("Date", 40), ("Description", 300), ("Amount", 1400, "r")),
                (40, ("1 May 2026", 40), ("GROCER", 300), ("-50.00", 1400, "r")),
                (80, ("2 May 2026", 40), ("BAKER", 300), ("-4.00", 1400, "r")),
                (120, ("3 May 2026", 40), ("SALARY", 300), ("900.00", 1400, "r")),
            ),
            TODAY,
        )

        assert [t.direction for t in statement.transactions] == ["out", "out", "in"]
        assert statement.check.status == "unchecked"

    def test_dates_without_a_year_never_land_in_the_future(self):
        statement = parse(
            words(
                (0, ("Date", 40), ("Details", 300), ("Paid out", 1400, "r")),
                (40, ("20 Dec", 40), ("GROCER", 300), ("5.00", 1400, "r")),
                (80, ("2 Jun", 40), ("BAKER", 300), ("4.00", 1400, "r")),
            ),
            TODAY,
        )

        assert [t.date for t in statement.transactions] == [
            date(2025, 12, 20),
            date(2026, 6, 2),
        ]

    def test_missing_headings_are_reported(self):
        with pytest.raises(StatementError, match="column headings"):
            parse(words((0, ("Just some text", 40))), TODAY)

    def test_digital_pdf(self):
        statement = read_statement(sample_pdf(), TODAY)

        assert [
            (t.payee, str(t.amount), t.direction) for t in statement.transactions
        ] == [
            ("PIZZA PLACE", "60.00", "out"),
            ("Robin Sample", "30.00", "in"),
            ("Zed Widgets", "12.50", "out"),
        ]
        assert statement.check.status == "matches"


class TestSuggestions:
    def test_keyword_and_history(self):
        history = [{"description": "Sam Example - lunch", "category": "Food"}]

        assert suggest_category("SAM EXAMPLE", history) == "Food"
        assert suggest_category("TESCO STORES", []) == "Food"
        assert suggest_category("LEBARAMOBILE LIMITED", []) == "Bills"
        assert suggest_category("Bolton Widgets", []) is None

    def test_repayment_targets_ranked_merchant_amount_then_share(self):
        def candidate(value, payee, amount):
            return dict(value=value, payee=payee, amount=amount, outstanding=amount)

        candidates = [
            candidate("share", "Restaurant", 9000),
            candidate("equal", "Shop", 3000),
            candidate("merchant", "BRITISH AIRWAYS", 50000),
            candidate("no", "Taxi", 1234),
        ]

        assert suggest_targets("BRITISH A123", 3000, candidates) == [
            "merchant",
            "equal",
            "share",
        ]


@pytest.mark.skipif(not shutil.which("tesseract"), reason="Tesseract not installed")
class TestOcr:
    def test_screenshot_is_read(self):
        image = Image.new("RGB", (1200, 300), "white")
        draw = ImageDraw.Draw(image)
        font = ImageFont.load_default(size=28)
        rows = [
            ("Date", "Details", "Paid out", "Balance"),
            ("01 Mar 26", "BALANCE BROUGHT FORWARD", "", "100.00"),
            ("02 Mar 26", "GREEN GROCER", "25.50", "74.50"),
            ("03 Mar 26", "BLUE BAKERY", "4.50", "70.00"),
        ]
        for number, (when, details, out, balance) in enumerate(rows):
            y = 30 + 60 * number
            draw.text((30, y), when, fill="black", font=font)
            draw.text((250, y), details, fill="black", font=font)
            draw.text((950, y), out, fill="black", font=font, anchor="ra")
            draw.text((1150, y), balance, fill="black", font=font, anchor="ra")
        buffer = BytesIO()
        image.save(buffer, "PNG")

        statement = read_statement(buffer.getvalue(), TODAY)

        assert [(t.payee, t.amount) for t in statement.transactions] == [
            ("GREEN GROCER", Decimal("25.50")),
            ("BLUE BAKERY", Decimal("4.50")),
        ]
        assert statement.check.status == "matches"


# ------------------------------------------------------------------ #
# Upload routes                                                       #
# ------------------------------------------------------------------ #


@pytest.mark.parametrize(
    "method, path",
    [
        ("get", "/expenses/upload"),
        ("post", "/expenses/upload"),
        ("post", "/expenses/upload/save"),
        ("get", "/expenses/1/repayments"),
        ("post", "/expenses/1/repayments"),
        ("post", "/expenses/1/repayments/1/delete"),
    ],
)
def test_new_routes_need_a_login(client, method, path):
    response = getattr(client, method)(path)

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/login")


def test_profile_links_to_upload(demo):
    assert b'href="/expenses/upload"' in demo.get("/profile").data


class TestUpload:
    def test_reading_a_statement_saves_nothing(self, demo):
        before = expense_count()

        page = upload(demo).get_data(as_text=True)

        assert "PIZZA PLACE" in page and "Robin Sample" in page
        assert "Balance check passed" in page
        assert expense_count() == before

    @pytest.mark.parametrize(
        "data, name, message",
        [
            (b"hello", "notes.pdf", "Upload a PDF, PNG or JPEG"),
            (b"%PDF-1.4 broken", "broken.pdf", "PDF couldn"),
            (b"\x89PNG\r\n\x1a\nbroken", "broken.png", "image couldn"),
            (make_pdf([(40, [("Hello", 30, False)])]), "letter.pdf", "find the Date"),
            (make_pdf([]), "scan.pdf", "no text"),
        ],
    )
    def test_unreadable_files_show_a_message(self, demo, data, name, message):
        response = upload(demo, data, name)

        assert response.status_code == 200
        assert message in response.get_data(as_text=True)

    def test_no_file(self, demo):
        response = demo.post("/expenses/upload", data={})

        assert b"Choose a file" in response.data

    def test_oversized_file(self, demo):
        response = upload(demo, b"%PDF" + b"0" * (6 * 1024 * 1024))

        assert response.status_code == 413
        assert b"too big" in response.data

    def test_save_adds_only_the_payments_marked_as_expenses(self, demo):
        fields = review_form(demo)
        before = expense_count()

        response = save(demo, fields, **{"choice-0": "Food", "choice-2": "skip"})

        assert response.status_code == 302
        assert "date_from=2025-03-03" in response.headers["Location"]
        assert expense_count() == before + 1
        assert march_stats()["total_spent"] == 60.0

    def test_edits_on_the_summary_are_what_is_saved(self, demo):
        fields = review_form(demo)

        save(
            demo,
            fields,
            **{
                "choice-0": "Entertainment",
                "choice-2": "skip",
                "amount-0": "61.25",
                "date-0": "2025-03-09",
                "description-0": "Edited",
            },
        )

        row = rows_of("SELECT * FROM expenses WHERE description = 'Edited'")[0]
        assert (row["amount"], row["date"], row["category"]) == (
            61.25,
            "2025-03-09",
            "Entertainment",
        )

    @pytest.mark.parametrize(
        "changes",
        [
            {"choice-2": ""},
            {"choice-2": "Gambling"},
            {"amount-2": "-1"},
            {"amount-2": "nan"},
            {"date-2": "someday"},
        ],
    )
    def test_one_bad_row_saves_nothing(self, demo, changes):
        fields = review_form(demo)
        before = expense_count()

        response = save(
            demo, fields, **{"choice-0": "Food", "choice-2": "Other", **changes}
        )

        assert response.status_code == 200
        page = response.get_data(as_text=True)
        assert "Zed Widgets" in page
        assert form_fields(page)["choice-0"] == "Food"
        assert expense_count() == before

    def test_the_same_review_cannot_be_saved_twice(self, demo):
        fields = review_form(demo)
        choices = {"choice-0": "Food", "choice-2": "Other"}
        save(demo, fields, **choices)
        after_first = expense_count()

        response = save(demo, fields, **choices)

        assert response.headers["Location"].endswith("/expenses/upload")
        assert expense_count() == after_first

    def test_re_upload_flags_duplicates_and_suggests_the_last_category(self, demo):
        fields = review_form(demo)
        save(demo, fields, **{"choice-0": "Food", "choice-2": "Health"})

        page = upload(demo).get_data(as_text=True)

        assert "Possible duplicate" in page
        assert "Health (suggested)" in page

    def test_swapping_direction(self, demo):
        fields = review_form(demo)

        response = save(demo, fields, action="swap", single_amount="1")

        swapped = form_fields(response.get_data(as_text=True))
        assert [swapped[f"kind-{i}"] for i in range(3)] == ["in", "out", "in"]

    def test_statement_text_is_escaped(self, demo):
        fields = review_form(demo)

        response = save(demo, fields, **{"payee-0": "<script>x</script>"})

        assert b"<script>x" not in response.data

    def test_too_many_rows_are_refused(self, demo):
        fields = review_form(demo)
        many = {f"kind-{i}": "out" for i in range(151)}

        assert save(demo, fields, **many).status_code == 400


# ------------------------------------------------------------------ #
# Repayments                                                          #
# ------------------------------------------------------------------ #


class TestRepaymentsFromUpload:
    CHOICES = {"choice-0": "Food", "choice-2": "Other"}

    def test_linking_to_a_payment_in_the_same_upload(self, demo):
        fields = review_form(demo)

        save(demo, fields, **self.CHOICES, **{"choice-1": "new:0"})

        assert march_stats()["total_spent"] == 42.5
        food = queries.get_category_breakdown(1, "2025-03-01", "2025-03-31")[0]
        assert (food["name"], food["amount"]) == ("Food", 30.0)

    def test_linking_to_a_saved_expense(self, demo, dinner):
        fields = review_form(demo)

        save(
            demo,
            fields,
            **{"choice-0": "skip", "choice-2": "skip", "choice-1": f"saved:{dinner}"},
        )

        assert march_stats()["total_spent"] == 30.0

    def test_not_spending_related_changes_nothing(self, demo):
        fields = review_form(demo)

        save(demo, fields, **self.CHOICES)

        assert march_stats()["total_spent"] == 72.5
        assert rows_of("SELECT * FROM repayments") == []

    def test_only_the_outstanding_part_is_recorded(self, demo, dinner):
        db.add_repayment(1, dinner, 45.0, "2025-03-04", None)
        fields = review_form(demo)

        save(
            demo,
            fields,
            **{"choice-0": "skip", "choice-2": "skip", "choice-1": f"saved:{dinner}"},
        )

        assert march_stats()["total_spent"] == 0
        assert march_stats()["top_category"] == "—"
        assert march_stats()["transaction_count"] == 1

    @pytest.mark.parametrize(
        "target", ["new:2", "new:99", "saved:999999", "saved:x", "junk"]
    )
    def test_bad_links_save_nothing(self, demo, target):
        fields = review_form(demo)
        before = expense_count()

        response = save(
            demo, fields, **{"choice-0": "Food", "choice-2": "skip", "choice-1": target}
        )

        assert response.status_code == 200
        assert expense_count() == before

    def test_cannot_link_to_someone_elses_expense(self, demo, stranger_expense):
        fields = review_form(demo)
        before = expense_count()

        response = save(
            demo,
            fields,
            **self.CHOICES,
            **{"choice-1": f"saved:{stranger_expense}"},
        )

        assert response.status_code == 200
        assert expense_count() == before
        assert rows_of("SELECT * FROM repayments") == []


class TestRepaymentsByHand:
    def add(self, client, expense_id, amount, **extra):
        return client.post(
            f"/expenses/{expense_id}/repayments",
            data={"amount": amount, "date": "2025-04-20", **extra},
        )

    def test_add_reduces_the_expense_month_and_remove_restores_it(self, demo, dinner):
        self.add(demo, dinner, "30", description="cash")

        assert march_stats()["total_spent"] == 30.0
        page = demo.get("/profile?date_from=2025-03-01&date_to=2025-03-31")
        assert "Paid £60.00, repaid £30.00" in page.get_data(as_text=True)

        repayment = rows_of("SELECT id FROM repayments")[0]["id"]
        demo.post(f"/expenses/{dinner}/repayments/{repayment}/delete")

        assert march_stats()["total_spent"] == 60.0

    def test_more_than_outstanding_is_refused(self, demo, dinner):
        self.add(demo, dinner, "50")

        response = self.add(demo, dinner, "10.01")

        assert "Only £10.00 outstanding" in response.get_data(as_text=True)
        assert len(rows_of("SELECT * FROM repayments")) == 1

    def test_pennies_add_up_exactly(self, demo):
        expense = db.create_expense(1, 0.3, "Other", "2025-03-03", None)
        for _ in range(3):
            self.add(demo, expense, "0.10")

        assert len(rows_of("SELECT * FROM repayments")) == 3

    @pytest.mark.parametrize("amount", ["0", "-5", "nan", "1.001", ""])
    def test_bad_amounts(self, demo, dinner, amount):
        self.add(demo, dinner, amount)

        assert rows_of("SELECT * FROM repayments") == []

    def test_someone_elses_expense_is_404(self, demo, stranger_expense):
        assert demo.get(f"/expenses/{stranger_expense}/repayments").status_code == 404
        assert self.add(demo, stranger_expense, "1").status_code == 404
        assert rows_of("SELECT * FROM repayments") == []

    def test_someone_elses_repayment_cannot_be_removed(self, demo, stranger_expense):
        owner = rows_of("SELECT user_id FROM expenses WHERE id = ?", stranger_expense)
        db.add_repayment(owner[0]["user_id"], stranger_expense, 5.0, "2025-03-04", None)
        repayment = rows_of("SELECT id FROM repayments")[0]["id"]

        response = demo.post(
            f"/expenses/{stranger_expense}/repayments/{repayment}/delete"
        )

        assert response.status_code == 404
        assert len(rows_of("SELECT * FROM repayments")) == 1

    def test_expense_cannot_be_edited_below_what_was_repaid(self, demo, dinner):
        self.add(demo, dinner, "30")

        response = demo.post(
            f"/expenses/{dinner}/edit",
            data={"amount": "29.99", "category": "Food", "date": "2025-03-03"},
        )

        assert "£30.00 has been repaid" in response.get_data(as_text=True)
        assert march_stats()["total_spent"] == 30.0
        assert not db.update_expense(dinner, 1, 29.99, "Food", "2025-03-03", None)

    def test_deleting_the_expense_removes_its_repayments(self, demo, dinner):
        self.add(demo, dinner, "30")
        assert b"1 repayment" in demo.get(f"/expenses/{dinner}/delete").data

        demo.post(f"/expenses/{dinner}/delete")

        assert rows_of("SELECT * FROM repayments") == []


# ------------------------------------------------------------------ #
# More helpers                                                        #
# ------------------------------------------------------------------ #

ROOT = Path(__file__).resolve().parents[1]


def paged_pdf(pages):
    """Like make_pdf, but each item of pages is the rows of one page."""
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(len(pages)))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier "
        b"/Encoding /WinAnsiEncoding >>",
    ]
    for number, rows in enumerate(pages):
        stream = []
        for y, cells in rows:
            for text, x, right in cells:
                left = x - 6 * len(text) if right else x
                escaped = text.replace("(", r"\(").replace(")", r"\)")
                stream.append(f"BT /F1 10 Tf {left} {800 - y} Td ({escaped}) Tj ET")
        content = "\n".join(stream).encode("cp1252")
        objects.append(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 842] "
            b"/Resources << /Font << /F1 3 0 R >> >> /Contents %d 0 R >>"
            % (5 + 2 * number)
        )
        objects.append(
            b"<< /Length %d >>\nstream\n%s\nendstream" % (len(content), content)
        )
    pdf, offsets = bytearray(b"%PDF-1.4\n"), []
    for number, body in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    xref = len(pdf)
    pdf += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for offset in offsets:
        pdf += b"%010d 00000 n \n" % offset
    pdf += b"trailer\n<< /Size %d /Root 1 0 R >>\n" % (len(objects) + 1)
    pdf += b"startxref\n%d\n%%%%EOF" % xref
    return bytes(pdf)


def table(y, *cells):
    """A make_pdf row. A cell is (text, x) or (text, x, "r")."""
    return y, [(c[0], c[1], len(c) == 3) for c in cells if c[0]]


def statement_rows(entries):
    """One page of (date, details, paid out, paid in), with no balances."""
    rows = [
        table(
            40,
            ("Date", 30),
            ("Details", 110),
            ("Paid out", 380, "r"),
            ("Paid in", 460, "r"),
        )
    ]
    for number, (when, details, out, paid_in) in enumerate(entries):
        rows.append(
            table(
                55 + 15 * number,
                (when, 30),
                (details, 110),
                (out, 380, "r"),
                (paid_in, 460, "r"),
            )
        )
    return rows


def statement_pdf(*entries):
    return paged_pdf([statement_rows(entries)])


def numbered_pdf(count):
    """count payments of £1.00, forty to a page, headings on every page."""
    entries = [("03 Mar 25", f"Shop{n}", "1.00", "") for n in range(count)]
    return paged_pdf([statement_rows(entries[i : i + 40]) for i in range(0, count, 40)])


def review_page(client, data=None):
    response = upload(client, data)
    assert response.status_code == 200
    return response.get_data(as_text=True)


def text_of(response):
    return " ".join(response.get_data(as_text=True).split())


def table_row(page, index):
    """Return the summary table row that holds this statement row."""
    for chunk in page.split("<tr>"):
        if f'name="choice-{index}"' in chunk:
            return chunk.split("</tr>")[0]
    raise AssertionError(f"No summary row {index}")


def options(page, name):
    select = re.search(rf'<select[^>]*name="{name}"[^>]*>(.*?)</select>', page, re.S)
    assert select, f"No select called {name}"
    return re.findall(r'<option\s+value="([^"]*)"', select[1])


class Steps(HTMLParser):
    """Collect the one-question-at-a-time fieldsets of the review page."""

    def __init__(self):
        super().__init__()
        self.steps, self.current = [], None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "fieldset" and "step" in (attrs.get("class") or "").split():
            self.current = {
                "kind": attrs.get("data-kind"),
                "split": "data-split" in attrs,
                "buttons": [],
                "text": "",
            }
        elif tag == "button" and self.current:
            self.current["buttons"].append(
                (attrs.get("data-value"), attrs.get("class") or "")
            )

    def handle_data(self, data):
        if self.current:
            self.current["text"] += data

    def handle_endtag(self, tag):
        if tag == "fieldset" and self.current:
            self.current["text"] = " ".join(self.current["text"].split())
            self.steps.append(self.current)
            self.current = None


def steps_of(page, kind):
    parser = Steps()
    parser.feed(page)
    return [step for step in parser.steps if step["kind"] == kind]


def database_snapshot():
    return {
        name: [tuple(r) for r in rows_of(f"SELECT * FROM {name} ORDER BY id")]
        for name in ("users", "expenses", "repayments")
    }


@pytest.fixture
def fresh_user(client):
    """A logged-in user with no expenses, so totals are only the test's own."""
    user_id = db.create_user("Fresh", "fresh@example.com", "secret123")
    client.post("/login", data={"email": "fresh@example.com", "password": "secret123"})
    return user_id


# ------------------------------------------------------------------ #
# Database changes                                                    #
# ------------------------------------------------------------------ #


class TestSchema:
    def test_repayments_table_has_the_specified_columns_and_keys(self, client):
        columns = {
            r["name"]: (r["type"], r["notnull"], r["pk"])
            for r in rows_of("PRAGMA table_info(repayments)")
        }
        keys = {
            (r["from"], r["table"], r["to"], r["on_delete"])
            for r in rows_of("PRAGMA foreign_key_list(repayments)")
        }
        sql = rows_of("SELECT sql FROM sqlite_master WHERE name = 'repayments'")

        assert columns == {
            "id": ("INTEGER", 0, 1),
            "user_id": ("INTEGER", 1, 0),
            "expense_id": ("INTEGER", 1, 0),
            "amount": ("REAL", 1, 0),
            "date": ("TEXT", 1, 0),
            "description": ("TEXT", 0, 0),
            "created_at": ("TEXT", 0, 0),
        }
        assert keys == {
            ("user_id", "users", "id", "NO ACTION"),
            ("expense_id", "expenses", "id", "CASCADE"),
        }
        assert "AUTOINCREMENT" in sql[0]["sql"]

    def test_expenses_table_is_unchanged(self, client):
        names = {r["name"] for r in rows_of("PRAGMA table_info(expenses)")}

        assert names == {
            "id",
            "user_id",
            "amount",
            "category",
            "date",
            "description",
            "created_at",
        }

    def test_init_db_adds_the_table_to_an_existing_database(self, client):
        conn = db.get_db()
        conn.execute("DROP TABLE repayments")
        conn.commit()
        conn.close()
        before = [tuple(r) for r in rows_of("SELECT * FROM expenses ORDER BY id")]

        db.init_db()
        db.init_db()

        assert rows_of("SELECT * FROM repayments") == []
        after = [tuple(r) for r in rows_of("SELECT * FROM expenses ORDER BY id")]
        assert after == before


class TestDatabaseHelpers:
    NEW = {
        "amount": 5.0,
        "category": "Food",
        "expense_date": "2025-03-01",
        "description": None,
        "row": 0,
    }

    def repayment(self, target, amount=1.0):
        return {
            "amount": amount,
            "repaid_date": "2025-03-04",
            "description": None,
            "target": target,
        }

    @pytest.mark.parametrize("source", ["stranger", "missing", "unsaved row"])
    def test_save_statement_rolls_back_everything_on_a_bad_target(
        self, stranger_expense, source
    ):
        target = {
            "stranger": ("saved", stranger_expense),
            "missing": ("saved", 999999),
            "unsaved row": ("new", 7),
        }[source]
        before = database_snapshot()

        with pytest.raises(db.RepaymentError):
            db.save_statement(
                1, [self.NEW], [self.repayment(("new", 0)), self.repayment(target)]
            )

        assert database_snapshot() == before

    def test_save_statement_rolls_back_when_an_insert_fails(self, client):
        before = database_snapshot()

        with pytest.raises(sqlite3.IntegrityError):
            db.save_statement(1, [self.NEW, {**self.NEW, "amount": None, "row": 1}], [])

        assert database_snapshot() == before

    def test_add_and_delete_repayment_are_filtered_by_user(self, stranger_expense):
        owner = rows_of("SELECT user_id FROM expenses WHERE id = ?", stranger_expense)[
            0
        ]["user_id"]

        assert not db.add_repayment(1, stranger_expense, 5.0, "2025-03-04", None)
        assert rows_of("SELECT * FROM repayments") == []

        assert db.add_repayment(owner, stranger_expense, 5.0, "2025-03-04", None)
        repayment = rows_of("SELECT id FROM repayments")[0]["id"]
        assert not db.delete_repayment(repayment, stranger_expense, 1)
        assert len(rows_of("SELECT * FROM repayments")) == 1
        assert queries.get_repayments(stranger_expense, 1) == []
        assert len(queries.get_repayments(stranger_expense, owner)) == 1

    def test_expense_can_be_edited_down_to_exactly_what_was_repaid(self, demo, dinner):
        db.add_repayment(1, dinner, 30.0, "2025-03-04", None)

        response = demo.post(
            f"/expenses/{dinner}/edit",
            data={"amount": "30.00", "category": "Food", "date": "2025-03-03"},
        )

        assert response.status_code == 302
        assert march_stats()["total_spent"] == 0

    def test_simultaneous_repayments_never_exceed_the_expense(self, dinner):
        start, results = threading.Barrier(6), []

        def repay():
            start.wait()
            results.append(db.add_repayment(1, dinner, 30.0, "2025-03-04", None))

        threads = [threading.Thread(target=repay) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert sorted(results) == [False] * 4 + [True] * 2
        assert rows_of("SELECT SUM(amount) FROM repayments")[0][0] == 60.0

    def test_expense_history_has_what_suggestions_need_and_only_own_rows(
        self, dinner, stranger_expense
    ):
        db.add_repayment(1, dinner, 20.0, "2025-03-04", None)

        history = {e["id"]: e for e in queries.get_expense_history(1)}

        assert stranger_expense not in history
        wanted = ("date", "amount", "repaid", "description", "category")
        assert [history[dinner][key] for key in wanted] == [
            "2025-03-03",
            60.0,
            20.0,
            "PIZZA PLACE",
            "Food",
        ]


# ------------------------------------------------------------------ #
# Net cost                                                            #
# ------------------------------------------------------------------ #


class TestNetCost:
    def test_top_category_breakdown_and_recent_use_net_cost(self, fresh_user):
        food = db.create_expense(fresh_user, 100.0, "Food", "2025-03-03", "A")
        db.create_expense(fresh_user, 60.0, "Bills", "2025-03-02", "B")
        db.add_repayment(fresh_user, food, 70.0, "2025-05-01", None)

        stats = queries.get_summary_stats(fresh_user)
        breakdown = queries.get_category_breakdown(fresh_user)
        recent = queries.get_recent_transactions(
            fresh_user, date_from="2025-03-01", date_to="2025-03-31"
        )

        assert (stats["total_spent"], stats["top_category"]) == (90.0, "Bills")
        assert [(c["name"], c["amount"], c["pct"]) for c in breakdown] == [
            ("Bills", 60.0, 67),
            ("Food", 30.0, 33),
        ]
        assert [(t["amount"], t["repaid"]) for t in recent] == [
            (100.0, 70.0),
            (60.0, 0),
        ]

    def test_later_repayment_does_not_touch_the_month_it_arrived_in(self, fresh_user):
        expense = db.create_expense(fresh_user, 60.0, "Food", "2025-03-03", None)
        db.add_repayment(fresh_user, expense, 30.0, "2025-04-20", None)

        april = queries.get_summary_stats(fresh_user, "2025-04-01", "2025-04-30")

        assert (april["total_spent"], april["transaction_count"]) == (0, 0)

    def test_fully_repaid_expense_stays_but_its_category_is_left_out(
        self, client, fresh_user
    ):
        paid_back = db.create_expense(fresh_user, 60.0, "Food", "2025-03-03", None)
        db.create_expense(fresh_user, 10.0, "Bills", "2025-03-02", None)
        db.add_repayment(fresh_user, paid_back, 60.0, "2025-03-04", None)

        page = text_of(client.get("/profile"))

        assert [c["name"] for c in queries.get_category_breakdown(fresh_user)] == [
            "Bills"
        ]
        assert queries.get_summary_stats(fresh_user)["transaction_count"] == 2
        assert "£0.00" in page
        assert "Paid £60.00, repaid £60.00" in page

    def test_profile_shows_net_cost_only_on_repaid_expenses(self, client, fresh_user):
        db.create_expense(fresh_user, 10.0, "Bills", "2025-03-02", None)
        assert "repaid £" not in text_of(client.get("/profile"))

        dinner_id = db.create_expense(fresh_user, 60.0, "Food", "2025-03-03", None)
        db.add_repayment(fresh_user, dinner_id, 25.0, "2025-03-04", None)
        page = text_of(client.get("/profile"))

        assert "£35.00" in page
        assert "£45.00" in page, "total should be net of the repayment"
        assert page.count("Paid £") == 1
        assert f'href="/expenses/{dinner_id}/repayments"' in page

    def test_upload_link_shows_for_a_user_with_no_expenses(self, client, fresh_user):
        page = client.get("/profile").get_data(as_text=True)

        assert "No expenses yet" in page
        assert 'href="/expenses/upload"' in page


# ------------------------------------------------------------------ #
# Reading rules                                                       #
# ------------------------------------------------------------------ #


def one_payment(
    date_heading="Date",
    details_heading="Details",
    out_heading="Paid out",
    when="2 Mar 2026",
):
    return parse(
        words(
            (0, (date_heading, 40), (details_heading, 300), (out_heading, 1400, "r")),
            (40, (when, 40), ("GROCER", 300), ("5.00", 1400, "r")),
        ),
        TODAY,
    )


GROCER = [("2026-03-02", "GROCER", "", "5.00", "out")]


class TestHeadings:
    @pytest.mark.parametrize("heading", ["Date", "Transaction date"])
    def test_date_heading_wording(self, heading):
        assert summarise(one_payment(date_heading=heading)) == GROCER

    @pytest.mark.parametrize(
        "heading",
        [
            "Details",
            "Description",
            "Transaction",
            "Transaction details",
            "Payment type and details",
        ],
    )
    def test_details_heading_wording(self, heading):
        assert summarise(one_payment(details_heading=heading)) == GROCER

    @pytest.mark.parametrize(
        "heading",
        [
            "Paid out",
            "Money out",
            "Out",
            "Debit",
            "Withdrawals",
            "PAID OUT (£)",
            "money  OUT £",
        ],
    )
    def test_money_out_heading_wording(self, heading):
        assert summarise(one_payment(out_heading=heading)) == GROCER

    @pytest.mark.parametrize(
        "heading", ["Paid in", "Money in", "In", "Credit", "Deposits"]
    )
    def test_money_in_heading_wording(self, heading):
        statement = parse(
            words(
                (
                    0,
                    ("Date", 40),
                    ("Details", 300),
                    ("Paid out", 1400, "r"),
                    (heading, 1700, "r"),
                ),
                (40, ("2 Mar 2026", 40), ("GROCER", 300), ("5.00", 1400, "r")),
                (80, ("3 Mar 2026", 40), ("FRIEND", 300), ("9.00", 1700, "r")),
            ),
            TODAY,
        )

        assert [t.direction for t in statement.transactions] == ["out", "in"]

    @pytest.mark.parametrize("heading", ["Balance", "End of day account balance"])
    def test_balance_heading_wording(self, heading):
        statement = parse(
            words(
                (
                    0,
                    ("Date", 40),
                    ("Details", 300),
                    ("Paid out", 1400, "r"),
                    (heading, 2300, "r"),
                ),
                (40, ("BALANCE BROUGHT FORWARD", 300), ("100.00", 2300, "r")),
                (
                    80,
                    ("2 Mar 2026", 40),
                    ("GROCER", 300),
                    ("5.00", 1400, "r"),
                    ("95.00", 2300, "r"),
                ),
            ),
            TODAY,
        )

        assert statement.check.status == "matches"
        assert [str(t.amount) for t in statement.transactions] == ["5.00"]

    def test_amount_heading_makes_a_single_amount_statement(self):
        statement = one_payment(out_heading="Amount")

        assert summarise(statement) == GROCER
        assert statement.single_amount

    def test_columns_may_be_in_any_order(self):
        statement = parse(
            words(
                (0, ("Money out", 200, "r"), ("Description", 400), ("Date", 900)),
                (40, ("5.00", 200, "r"), ("GROCER", 400), ("2 Mar 2026", 900)),
            ),
            TODAY,
        )

        assert summarise(statement) == GROCER

    def test_transaction_date_is_used_over_a_posting_date(self):
        statement = parse(
            words(
                (
                    0,
                    ("Posting date", 40),
                    ("Transaction date", 300),
                    ("Details", 600),
                    ("Paid out", 1400, "r"),
                ),
                (
                    40,
                    ("4 Mar 2026", 40),
                    ("2 Mar 2026", 300),
                    ("GROCER", 600),
                    ("5.00", 1400, "r"),
                ),
            ),
            TODAY,
        )

        assert summarise(statement) == GROCER

    def test_foreign_spend_column_and_quoted_amounts_are_not_read(self):
        statement = parse(
            words(
                (
                    0,
                    ("Date", 40),
                    ("Details", 300),
                    ("Foreign Spend", 1400),
                    ("Amount", 2100, "r"),
                ),
                (
                    40,
                    ("2 Mar 2026", 40),
                    ("HOTEL USD 55.00", 300),
                    ("99.99", 1530, "r"),
                    ("40.00", 2100, "r"),
                ),
            ),
            TODAY,
        )

        assert [(t.payee, str(t.amount)) for t in statement.transactions] == [
            ("HOTEL USD 55.00", "40.00")
        ]


class TestDates:
    @pytest.mark.parametrize(
        "when", ["12 Mar 26", "12 March 2026", "12/03/2026", "12 Mar", "Mar 12"]
    )
    def test_date_formats_are_read_day_first(self, when):
        assert one_payment(when=when).transactions[0].date == date(2026, 3, 12)

    @pytest.mark.parametrize(
        "heading_line",
        [
            "Statement period 15 December 2024 to 14 January 2025",
            "Statement date 14 Jan 25",
        ],
    )
    def test_year_comes_from_the_statement_across_december(self, heading_line):
        statement = parse(
            words(
                (-80, (heading_line, 40)),
                (0, ("Date", 40), ("Details", 300), ("Paid out", 1400, "r")),
                (40, ("20 Dec", 40), ("GROCER", 300), ("5.00", 1400, "r")),
                (80, ("5 Jan", 40), ("BAKER", 300), ("4.00", 1400, "r")),
            ),
            TODAY,
        )

        assert [t.date for t in statement.transactions] == [
            date(2024, 12, 20),
            date(2025, 1, 5),
        ]


class TestRowRules:
    @pytest.mark.parametrize("code", ["DD", "BP", "VIS", ")))"])
    def test_payment_type_code_is_not_part_of_the_payee(self, code):
        statement = parse(
            words(
                (0, ("Date", 40), ("Details", 300), ("Paid out", 1400, "r")),
                (
                    40,
                    ("2 Mar 2026", 40),
                    (code, 220),
                    ("GROCER", 300),
                    ("5.00", 1400, "r"),
                ),
            ),
            TODAY,
        )

        assert summarise(statement) == GROCER

    def test_entries_over_several_lines_without_codes(self):
        statement = parse(
            words(
                (0, ("Date", 40), ("Details", 300), ("Paid out", 1400, "r")),
                (40, ("2 Mar 2026", 40), ("LANDLORD", 300)),
                (80, ("Flat 7", 300)),
                (120, ("March rent", 300), ("500.00", 1400, "r")),
                (160, ("GROCER", 300), ("5.00", 1400, "r")),
            ),
            TODAY,
        )

        assert summarise(statement) == [
            ("2026-03-02", "LANDLORD", "Flat 7 March rent", "500.00", "out"),
            ("2026-03-02", "GROCER", "", "5.00", "out"),
        ]

    def test_balance_and_total_rows_are_never_imported(self):
        labels = [
            "Balance brought forward",
            "Balance carried forward",
            "Previous balance",
            "New balance",
            "Total paid out",
            "TOTALS",
            "Closing balance",
        ]
        lines = [
            (80 + 40 * number, (label, 300), ("9.00", 1400, "r"))
            for number, label in enumerate(labels)
        ]

        statement = parse(
            words(
                (0, ("Date", 40), ("Details", 300), ("Paid out", 1400, "r")),
                (40, ("2 Mar 2026", 40), ("GROCER", 300), ("5.00", 1400, "r")),
                *lines,
            ),
            TODAY,
        )

        assert summarise(statement) == GROCER

    def test_identical_payments_are_all_kept(self):
        statement = parse(
            words(
                (0, ("Date", 40), ("Details", 300), ("Paid out", 1400, "r")),
                (40, ("2 Mar 2026", 40), ("GROCER", 300), ("5.00", 1400, "r")),
                (80, ("2 Mar 2026", 40), ("GROCER", 300), ("5.00", 1400, "r")),
            ),
            TODAY,
        )

        assert summarise(statement) == GROCER * 2

    def test_headings_repeated_on_each_page(self):
        statement = read_statement(numbered_pdf(41), TODAY)

        assert [t.payee for t in statement.transactions] == [
            f"Shop{n}" for n in range(41)
        ]

    def test_negative_credit_among_positive_charges_is_money_in(self):
        statement = parse(
            words(
                (0, ("Date", 40), ("Details", 300), ("Amount", 1400, "r")),
                (40, ("1 May 2026", 40), ("CAFE", 300), ("12.00", 1400, "r")),
                (80, ("2 May 2026", 40), ("PHONE", 300), ("19.00", 1400, "r")),
                (120, ("3 May 2026", 40), ("REFUND", 300), ("-40.00", 1400, "r")),
            ),
            TODAY,
        )

        assert [(t.direction, str(t.amount)) for t in statement.transactions] == [
            ("out", "12.00"),
            ("out", "19.00"),
            ("in", "40.00"),
        ]


class TestBalanceCheck:
    @pytest.mark.parametrize(
        "opening, paid, after",
        [
            ("25.00D", "5.00", "30.00D"),
            ("25.00DR", "5.00", "30.00DR"),
            ("25.00 D", "5.00", "30.00 D"),
            ("25.00 DR", "5.00", "30.00 DR"),
            ("10.00", "25.00", "15.00 D"),
        ],
    )
    def test_balance_marked_d_or_dr_is_overdrawn(self, opening, paid, after):
        statement = parse(
            words(
                (
                    0,
                    ("Date", 40),
                    ("Details", 300),
                    ("Paid out", 1400, "r"),
                    ("Balance", 2000, "r"),
                ),
                (40, ("BALANCE BROUGHT FORWARD", 300), (opening, 2000, "r")),
                (
                    80,
                    ("2 Mar 2026", 40),
                    ("GROCER", 300),
                    (paid, 1400, "r"),
                    (after, 2000, "r"),
                ),
            ),
            TODAY,
        )

        assert statement.check.status == "matches"

    @pytest.mark.parametrize("label", ["Opening balance", "Closing balance"])
    def test_one_balance_alone_cannot_be_checked(self, label):
        payment = (40, ("2 Mar 2026", 40), ("GROCER", 300), ("5.00", 1400, "r"))
        top = 20 if label.startswith("Opening") else 80

        statement = parse(
            words(
                (0, ("Date", 40), ("Details", 300), ("Paid out", 1400, "r")),
                *sorted([payment, (top, (label, 300), ("95.00", 1400, "r"))]),
            ),
            TODAY,
        )

        assert statement.check.status == "unchecked"

    @pytest.mark.parametrize(
        "previous, charge, paid, new, status",
        [
            ("40.00", "31.00", "40.00", "31.00", "matches"),
            ("40.00", "31.00", "40.00", "99.00", "mismatch"),
            # 0.1 + 0.2 is not 0.3 in floating point.
            ("0.10", "0.20", "", "0.30", "matches"),
        ],
    )
    def test_card_previous_and_new_balance(self, previous, charge, paid, new, status):
        lines = [
            (0, ("Previous balance", 40), (previous, 2100, "r")),
            (40, ("New balance", 40), (new, 2100, "r")),
            (120, ("Date", 40), ("Details", 300), ("Amount", 2100, "r")),
            (160, ("2 Mar 2026", 40), ("CAFE", 300), (charge, 2100, "r")),
        ]
        if paid:
            lines += [
                (200, ("3 Mar 2026", 40), ("THANK YOU", 300), (paid, 2100, "r")),
                (240, ("CR", 2100, "r")),
            ]

        statement = parse(words(*lines), TODAY)

        assert statement.check.status == status
        assert all(isinstance(t.amount, Decimal) for t in statement.transactions)


# ------------------------------------------------------------------ #
# The three layouts, as a PDF and as a screenshot                     #
# ------------------------------------------------------------------ #

BANK_LAYOUT = [
    table(
        40,
        ("Date", 20),
        ("Payment type and details", 110),
        ("£ Paid out", 380, "r"),
        ("£ Paid in", 460, "r"),
        ("£ Balance", 560, "r"),
    ),
    table(
        60, ("28 Feb 26", 20), ("BALANCE BROUGHT FORWARD", 110), ("1,000.00", 560, "r")
    ),
    table(
        75,
        ("02 Mar 26", 20),
        ("DD", 84),
        ("TESCO STORES", 110),
        ("65.00", 380, "r"),
        ("935.00", 560, "r"),
    ),
    table(90, ("05 Mar 26", 20), ("BP", 84), ("Sam Example", 110)),
    table(105, ("Dinner split", 110), ("100.00", 380, "r"), ("835.00", 560, "r")),
    table(120, ("CR", 84), ("ACME PAYROLL", 110), ("500.00", 460, "r")),
    table(
        135,
        ("28 Mar 26", 20),
        ("BALANCE CARRIED FORWARD", 110),
        ("1,335.00", 560, "r"),
    ),
]

CARD_LAYOUT = [
    table(40, ("Transaction", 20), ("Process", 110)),
    table(
        52,
        ("Date", 20),
        ("Date", 110),
        ("Transaction Details", 190),
        ("Foreign Spend", 400),
        ("Amount £", 560, "r"),
    ),
    table(
        70,
        ("Mar3", 20),
        ("Mar3", 110),
        ("PAYMENT RECEIVED THANK YOU", 190),
        ("40.00", 560, "r"),
    ),
    table(82, ("CR", 560, "r")),
    table(
        97,
        ("Mar 5", 20),
        ("Mar 6", 110),
        ("CORNER CAFE (REF 4417)", 190),
        ("12.00", 560, "r"),
    ),
    table(
        112,
        ("Mar 9", 20),
        ("Mar 9", 110),
        ("PHONE COMPANY", 190),
        ("19.00", 560, "r"),
    ),
    table(
        127,
        ("Total new spend transactions for A PERSON", 20),
        ("31.00", 560, "r"),
    ),
]

OTHER_LAYOUT = [
    table(
        40,
        ("DATE", 20),
        ("TYPE", 90),
        ("TRANSACTION", 210),
        ("IN", 400, "r"),
        ("OUT", 460, "r"),
        ("BALANCE", 560, "r"),
    ),
    table(55, ("OPENING BALANCE", 90), ("£0.00", 560, "r")),
    table(
        70,
        ("01/04/2026", 20),
        ("FASTER PAYMENT", 90),
        ("Jo Example (Rent)", 210),
        ("£200.00", 400, "r"),
        ("£200.00", 560, "r"),
    ),
    table(
        85,
        ("02/04/2026", 20),
        ("CARD PAYMENT", 90),
        ("HOTEL (USD 55.00)", 210),
        ("£40.00", 460, "r"),
        ("£160.00", 560, "r"),
    ),
    table(
        100,
        ("02/04/2026", 20),
        ("APPLE PAY", 90),
        ("CITY PARKING", 210),
        ("£5.50", 460, "r"),
        ("£154.50", 560, "r"),
    ),
]

LAYOUTS = {
    "bank": (
        BANK_LAYOUT,
        [
            ("2026-03-02", "TESCO STORES", "", "65.00", "out"),
            ("2026-03-05", "Sam Example", "Dinner split", "100.00", "out"),
            ("2026-03-05", "ACME PAYROLL", "", "500.00", "in"),
        ],
    ),
    "card": (
        CARD_LAYOUT,
        [
            ("2026-03-03", "PAYMENT RECEIVED THANK YOU", "", "40.00", "in"),
            ("2026-03-05", "CORNER CAFE", "REF 4417", "12.00", "out"),
            ("2026-03-09", "PHONE COMPANY", "", "19.00", "out"),
        ],
    ),
    "other": (
        OTHER_LAYOUT,
        [
            ("2026-04-01", "Jo Example", "Rent", "200.00", "in"),
            ("2026-04-02", "HOTEL", "USD 55.00", "40.00", "out"),
            ("2026-04-02", "CITY PARKING", "", "5.50", "out"),
        ],
    ),
}


def screenshot_font(size):
    """Return a common system font, as real screenshots would use."""
    for name in ("Arial.ttf", "arial.ttf", "DejaVuSans.ttf", "Helvetica.ttc"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def screenshot(rows, shaded_headings=False):
    """Draw make_pdf rows as a PNG at four pixels to the point."""
    image = Image.new("L", (2400, 4 * rows[-1][0] + 120), 255)
    draw = ImageDraw.Draw(image)
    if shaded_headings:
        for x in range(0, 2400, 6):
            for y in range(4 * rows[0][0] - 8, 4 * rows[0][0] + 40, 6):
                draw.point((x, y), fill=110)
    font = screenshot_font(32)
    for y, cells in rows:
        for text, x, right in cells:
            anchor = "ra" if right else "la"
            draw.text((4 * x, 4 * y), text, fill=0, font=font, anchor=anchor)
    buffer = BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


@pytest.mark.parametrize("layout", LAYOUTS)
def test_digital_pdf_of_each_layout(layout):
    rows, expected = LAYOUTS[layout]

    statement = read_statement(paged_pdf([rows]), TODAY)

    assert summarise(statement) == expected
    assert statement.check.status == "matches"


@pytest.mark.skipif(not shutil.which("tesseract"), reason="Tesseract not installed")
class TestOcrLayouts:
    @pytest.mark.parametrize("layout", LAYOUTS)
    def test_screenshot_gives_the_same_result_as_the_pdf(self, layout):
        rows, expected = LAYOUTS[layout]

        statement = read_statement(screenshot(rows), TODAY)

        assert summarise(statement) == expected
        assert statement.check.status == "matches"

    def test_headings_on_dotted_shading_are_read(self):
        rows, expected = LAYOUTS["bank"]

        statement = read_statement(screenshot(rows, shaded_headings=True), TODAY)

        assert summarise(statement) == expected


class TestImageUpload:
    """The image route with Tesseract replaced, so these always run."""

    def image_bytes(self, format="PNG", size=(800, 300)):
        buffer = BytesIO()
        Image.new("RGB", size, "white").save(buffer, format)
        return buffer.getvalue()

    @pytest.mark.parametrize("format", ["PNG", "JPEG"])
    def test_image_is_greyscaled_enlarged_and_reviewed(self, demo, monkeypatch, format):
        seen = []
        found = bank_statement()

        def fake_ocr(image, **kwargs):
            seen.append((image.mode, image.width, kwargs.get("timeout")))
            return {
                "text": [w.text for w in found],
                "left": [w.x0 for w in found],
                "width": [w.x1 - w.x0 for w in found],
                "top": [w.top for w in found],
                "height": [w.bottom - w.top for w in found],
                "conf": [90] * len(found),
            }

        monkeypatch.setattr(pytesseract, "image_to_data", fake_ocr)

        page = upload(demo, self.image_bytes(format), "shot").get_data(as_text=True)

        assert "TESCO STORES" in page and "Balance check passed" in page
        mode, width, timeout = seen[0]
        assert mode == "L"
        assert width > 800
        assert timeout and timeout > 0

    @pytest.mark.parametrize(
        "error, message",
        [
            (RuntimeError("Tesseract process timeout"), "took too long"),
            (pytesseract.TesseractNotFoundError(), "Upload a PDF instead"),
            (pytesseract.TesseractError(1, "bad"), "couldn&#39;t be read"),
        ],
    )
    def test_ocr_failures_show_a_message(self, demo, monkeypatch, error, message):
        def fail(*args, **kwargs):
            raise error

        monkeypatch.setattr(pytesseract, "image_to_data", fail)
        before = database_snapshot()

        response = upload(demo, self.image_bytes(), "shot.png")

        assert response.status_code == 200
        assert message in response.get_data(as_text=True)
        assert database_snapshot() == before

    def test_image_with_too_many_pixels_is_refused(self, demo):
        buffer = BytesIO()
        Image.new("L", (5000, 4001), 255).save(buffer, "PNG")

        response = upload(demo, buffer.getvalue(), "huge.png")

        assert response.status_code == 200
        assert "too large" in response.get_data(as_text=True)

    @pytest.mark.parametrize("format", ["PNG", "JPEG"])
    def test_truncated_image_shows_a_message(self, demo, format):
        data = self.image_bytes(format)

        response = upload(demo, data[: len(data) // 2], "cut")

        assert response.status_code == 200
        assert "image couldn" in response.get_data(as_text=True)


# ------------------------------------------------------------------ #
# Upload form, limits and bad files                                   #
# ------------------------------------------------------------------ #


class TestUploadForm:
    def test_form_has_the_specified_parts(self, demo):
        response = demo.get("/expenses/upload")
        page = text_of(response)

        assert response.status_code == 200
        assert 'enctype="multipart/form-data"' in page
        assert 'name="csrf_token"' in page
        assert page.count('type="file"') == 1
        accept = re.search(r'accept="([^"]*)"', page)[1]
        assert set(accept.split(",")) == {".pdf", ".png", ".jpg", ".jpeg"}
        for wording in ("Read statement", "5 MB", "not kept", "column headings"):
            assert wording in page, wording
        assert re.search(r'<a href="/profile"[^>]*>\s*Cancel', page)
        assert "css/expenses.css" in page

    @pytest.mark.parametrize("name", ["statement.png", "statement.txt", "noextension"])
    def test_type_comes_from_the_first_bytes_not_the_name(self, demo, name):
        response = upload(demo, sample_pdf(), name)

        assert "PIZZA PLACE" in response.get_data(as_text=True)

    def test_other_file_type_with_an_allowed_name_is_refused(self, demo):
        response = upload(demo, b"GIF89a\x01\x00\x01\x00", "picture.png")

        assert "Upload a PDF, PNG or JPEG" in response.get_data(as_text=True)

    def test_password_protected_pdf(self, demo):
        zeros = b"<" + b"00" * 32 + b">"
        locked = make_pdf([(40, [("Secret", 30, False)])]).replace(
            b"/Root 1 0 R >>",
            b"/Root 1 0 R /Encrypt << /Filter /Standard /V 1 /R 2 /P -4 /O "
            + zeros
            + b" /U "
            + zeros
            + b" >> /ID [<00> <00>] >>",
        )

        response = upload(demo, locked, "locked.pdf")

        assert response.status_code == 200
        assert "password-protected" in response.get_data(as_text=True)

    @pytest.mark.parametrize(
        "data, message",
        [
            (
                make_pdf([table(40, ("Date", 30), ("Details", 110))]),
                # The form's own note also says "column headings".
                "find the Date",
            ),
            (statement_pdf(), "No transactions"),
            (b"%PDF-1.4 broken", "damaged"),
        ],
        ids=["no money column", "headings only", "corrupt"],
    )
    def test_statement_without_what_is_needed(self, demo, data, message):
        response = upload(demo, data)

        assert response.status_code == 200
        assert message in response.get_data(as_text=True)

    def test_ten_pages_are_read_and_eleven_refused(self, demo):
        pages = [
            statement_rows([("03 Mar 25", f"Shop{n}", "1.00", "")]) for n in range(11)
        ]

        assert "Shop9" in review_page(demo, paged_pdf(pages[:10]))
        response = upload(demo, paged_pdf(pages))

        assert "more than 10 pages" in response.get_data(as_text=True)

    def test_more_than_150_transactions_are_refused_at_upload(self, demo):
        response = upload(demo, numbered_pdf(151))
        page = response.get_data(as_text=True)

        assert response.status_code == 200
        assert "more than 150 transactions" in page
        assert 'id="review-form"' not in page

    def test_150_transactions_with_long_descriptions_can_be_saved(self, demo):
        fields = form_fields(review_page(demo, numbered_pdf(150)))
        for number in range(150):
            fields[f"choice-{number}"] = "Food"
            fields[f"description-{number}"] = "£" * 200
        before = expense_count()

        response = save(demo, fields)

        assert response.status_code == 302
        assert expense_count() == before + 150

    def test_file_just_under_the_size_limit_is_not_called_too_big(self, demo):
        response = upload(demo, b"x" * (5 * 1024 * 1024 - 4096))

        assert response.status_code == 200
        assert "Upload a PDF, PNG or JPEG" in response.get_data(as_text=True)


class TestCsrfHappyPath:
    def token(self, response):
        page = response.get_data(as_text=True)
        return re.search(r'name="csrf_token" value="([0-9a-f]+)"', page)[1]

    def log_in(self, client):
        client.application.config["CSRF_ENABLED"] = True
        token = self.token(client.get("/login"))
        client.post("/login", data={**DEMO, "csrf_token": token})
        return self.token(client.get("/expenses/upload"))

    def test_upload_and_save_work_with_the_token_from_each_page(self, client):
        token = self.log_in(client)
        before = expense_count()

        page = client.post(
            "/expenses/upload",
            data={
                "statement": (BytesIO(sample_pdf()), "s.pdf"),
                "csrf_token": token,
            },
            content_type="multipart/form-data",
        ).get_data(as_text=True)
        response = save(
            client, form_fields(page), **{"choice-0": "Food", "choice-2": "Other"}
        )

        assert response.status_code == 302
        assert expense_count() == before + 2

    def test_oversized_file_still_gets_the_friendly_message(self, client):
        token = self.log_in(client)

        response = client.post(
            "/expenses/upload",
            data={
                "csrf_token": token,
                "statement": (BytesIO(b"%PDF" + b"0" * (6 * 1024 * 1024)), "big.pdf"),
            },
            content_type="multipart/form-data",
        )

        assert response.status_code == 413
        assert b"too big" in response.data


class TestPrivacy:
    def test_extracted_rows_are_not_stored_in_database_or_cookie(self, demo):
        before = database_snapshot()

        fields = review_form(demo)
        save(demo, fields, **{"choice-0": "Food", "choice-2": ""})

        assert database_snapshot() == before
        with demo.session_transaction() as session:
            stored = str(dict(session))
        for text in ("PIZZA PLACE", "Robin Sample", "Zed Widgets"):
            assert text not in stored

    def test_uploaded_file_is_not_left_on_disk(self, demo, tmp_path, monkeypatch):
        scratch = tmp_path / "scratch"
        scratch.mkdir()
        monkeypatch.setattr(tempfile, "tempdir", str(scratch))
        monkeypatch.chdir(scratch)

        review_form(demo)

        assert list(scratch.iterdir()) == []

    def test_statement_contents_are_not_logged(self, demo, caplog, capfd):
        caplog.set_level(logging.INFO)

        fields = review_form(demo)
        save(demo, fields, **{"choice-0": "Food", "choice-2": "Other"})

        output = capfd.readouterr()
        logged = caplog.text + output.out + output.err
        for text in ("PIZZA PLACE", "Robin Sample", "Zed Widgets"):
            assert text not in logged

    def test_upload_and_save_never_use_the_network(self, demo, monkeypatch):
        def refuse(*args, **kwargs):
            raise AssertionError("The statement upload opened a network connection")

        monkeypatch.setattr(socket.socket, "connect", refuse)
        monkeypatch.setattr(socket.socket, "connect_ex", refuse)
        monkeypatch.setattr(socket, "getaddrinfo", refuse)

        response = save(
            demo, review_form(demo), **{"choice-0": "Food", "choice-2": "Other"}
        )

        assert response.status_code == 302

    def test_privacy_page_describes_statement_handling(self, client):
        page = text_of(client.get("/privacy"))

        assert "statement" in page
        assert "read on our server" in page
        assert "third party" in page
        assert "not kept" in page


# ------------------------------------------------------------------ #
# The review page                                                     #
# ------------------------------------------------------------------ #


class TestReviewPage:
    def test_each_payee_is_one_step_with_every_choice(self, demo):
        page = review_page(
            demo,
            statement_pdf(
                ("03 Mar 25", "PIZZA PLACE", "20.00", ""),
                ("04 Mar 25", "Zed Widgets", "5.00", ""),
                ("05 Mar 25", "Pizza Place", "30.00", ""),
            ),
        )

        steps = steps_of(page, "payee")

        assert len(steps) == 2
        for step in steps:
            values = [value for value, _ in step["buttons"] if value]
            assert sorted(values) == sorted(db.CATEGORIES + ["skip"])
            assert "Not an expense" in step["text"]
        pizza, widgets = steps
        for wording in ("2025-03-03", "2025-03-05", "£20.00", "£30.00"):
            assert wording in pizza["text"]
        assert "Choose separately" in pizza["text"]
        assert "Choose separately" not in widgets["text"]
        assert re.search(r"<button[^>]*step-back[^>]*>\s*Back", page)

    def test_payees_are_grouped_ignoring_case_and_extra_spaces(self):
        payments = [
            {"payee": "Pizza Place"},
            {"payee": "  PIZZA   PLACE "},
            {"payee": "Zed Widgets"},
        ]

        assert [len(group) for group in group_by_payee(payments)] == [2, 1]

    def test_one_payee_can_be_saved_under_two_categories(self, demo):
        fields = form_fields(
            review_page(
                demo,
                statement_pdf(
                    ("03 Mar 25", "PIZZA PLACE", "20.00", ""),
                    ("05 Mar 25", "PIZZA PLACE", "30.00", ""),
                ),
            )
        )
        split = {"choice-0": "Food", "choice-1": "Entertainment"}

        failed = save(demo, fields, **split, **{"amount-1": "-1"})
        assert steps_of(failed.get_data(as_text=True), "payee")[0]["split"]

        save(demo, fields, **split)
        saved = rows_of(
            "SELECT category FROM expenses WHERE description = 'PIZZA PLACE' "
            "ORDER BY date"
        )
        assert [r["category"] for r in saved] == ["Food", "Entertainment"]

    def test_summary_has_an_editable_row_for_every_amount(self, demo):
        page = review_page(demo)
        fields = form_fields(page)

        for number in range(3):
            for name in ("date", "description", "amount", "choice"):
                assert f"{name}-{number}" in fields
        assert options(page, "choice-0") == ["", *db.CATEGORIES, "skip"]
        for total in ("paid", "repaid", "net"):
            assert f'data-total="{total}"' in page
        assert re.search(r'<button type="submit"[^>]*>\s*Save', page)
        assert "as read" in page

    def test_nothing_is_preselected_and_money_in_defaults_to_not_spending(self, demo):
        page = review_page(demo)
        fields = form_fields(page)

        assert [fields[f"choice-{i}"] for i in range(3)] == ["", "", ""]
        assert options(page, "choice-1")[0] == ""
        assert "Not spending-related" in table_row(page, 1)

    def test_money_in_and_balance_rows_are_not_offered_as_expenses(self, demo):
        page = review_page(demo)

        assert "brought forward" not in page.lower()
        assert "kind-3" not in form_fields(page)
        assert not set(options(page, "choice-1")) & set(db.CATEGORIES)
        assert [s["text"].split()[0] for s in steps_of(page, "payee")] == [
            "PIZZA",
            "Zed",
        ]

    def test_money_in_cannot_be_saved_as_an_expense(self, demo):
        fields = review_form(demo)
        before = database_snapshot()

        response = save(
            demo,
            fields,
            **{"choice-0": "Food", "choice-2": "Other", "choice-1": "Food"},
        )

        assert response.status_code == 200
        assert database_snapshot() == before

    def test_each_incoming_amount_has_a_step_explaining_the_choices(self, demo):
        page = review_page(demo)

        steps = steps_of(page, "money")

        assert len(steps) == 1
        for wording in (
            "Not spending-related",
            "Repayment or refund of",
            "isn't recorded in Clarifund",
        ):
            assert wording in steps[0]["text"], wording
        assert "Mark the rest as not spending-related" in page
        assert not re.search(r"<select[^>]*\bmultiple\b", page)

    def test_page_loads_its_own_css_and_script(self, demo):
        page = review_page(demo)

        for path in ("/static/css/upload.css", "/static/js/upload.js"):
            assert path in page
            assert demo.get(path).status_code == 200
        assert all(
            src.startswith("/static/")
            for src in re.findall(r'<script[^>]*src="([^"]+)"', page)
        )

    def test_saved_description_is_payee_and_reference(self, demo):
        fields = form_fields(review_page(demo, paged_pdf([BANK_LAYOUT])))

        save(demo, fields, **{"choice-0": "Food", "choice-1": "Other"})

        saved = rows_of("SELECT description FROM expenses WHERE amount = 100")
        assert re.fullmatch(r"Sam Example\s*-\s*Dinner split", saved[0][0])

    def test_long_description_is_cut_to_the_limit(self, demo):
        reference = [
            ("", f"reference part {n} abcdefghij klmnop", "", "") for n in range(8)
        ]
        fields = form_fields(
            review_page(
                demo,
                statement_pdf(
                    ("03 Mar 25", "ACME SUPPLIES", "", ""),
                    *reference,
                    ("", "final words", "9.00", ""),
                ),
            )
        )

        response = save(demo, fields, **{"choice-0": "Shopping"})

        assert response.status_code == 302
        saved = rows_of("SELECT description FROM expenses WHERE amount = 9")[0][0]
        assert saved.startswith("ACME SUPPLIES")
        assert len(saved) == 200

    def test_single_amount_statement_offers_a_swap(self, demo):
        card = review_page(demo, paged_pdf([CARD_LAYOUT]))
        two_columns = review_page(demo)

        assert 'value="swap"' in card
        assert "single Amount column" in " ".join(card.split())
        assert 'value="swap"' not in two_columns

    @pytest.mark.parametrize(
        "balance_after, passed, failed",
        [("440.00", True, False), ("441.00", False, True)],
    )
    def test_balance_result_warns_but_never_blocks_saving(
        self, demo, balance_after, passed, failed
    ):
        data = make_pdf(
            [
                table(
                    40,
                    ("Date", 30),
                    ("Details", 110),
                    ("Paid out", 380, "r"),
                    ("Balance", 560, "r"),
                ),
                table(
                    70,
                    ("01 Mar 25", 30),
                    ("Balance brought forward", 110),
                    ("500.00", 560, "r"),
                ),
                table(
                    90,
                    ("03 Mar 25", 30),
                    ("PIZZA PLACE", 110),
                    ("60.00", 380, "r"),
                    (balance_after, 560, "r"),
                ),
            ]
        )
        page = review_page(demo, data)

        response = save(demo, form_fields(page), **{"choice-0": "Food"})

        assert ("Balance check passed" in page) is passed
        assert ("Balance check failed" in page) is failed
        if failed:
            assert "2025-03-03" in " ".join(page.split()).split("differing on")[1][:20]
        assert response.status_code == 302

    def test_statement_without_balances_says_it_could_not_check(self, demo):
        page = review_page(
            demo, statement_pdf(("03 Mar 25", "PIZZA PLACE", "20.00", ""))
        )

        assert "Balance check" in page
        assert "Balance check passed" not in page
        assert "Balance check failed" not in page


class TestSuggestionsAndWarnings:
    def test_last_used_category_is_highlighted_not_preselected(self, demo):
        db.create_expense(1, 1.0, "Food", "2025-01-01", "Zed Widgets")
        db.create_expense(1, 2.0, "Health", "2025-02-01", "zed  widgets - ref 1")

        page = review_page(demo)

        assert "Health (suggested)" in table_row(page, 2)
        widgets = steps_of(page, "payee")[1]
        assert [v for v, css in widgets["buttons"] if "is-suggested" in css] == [
            "Health"
        ]
        assert form_fields(page)["choice-2"] == ""

    def test_another_users_history_is_not_suggested_or_flagged(self, demo):
        other = db.create_user("Other", "other@example.com", "secret123")
        db.create_expense(other, 12.5, "Health", "2025-03-05", "Zed Widgets")

        row = table_row(review_page(demo), 2)

        assert "(suggested)" not in row
        assert "Possible duplicate" not in row

    @pytest.mark.parametrize(
        "payee, category",
        [
            ("TFL TRAVEL", "Transport"),
            ("NETFLIX", "Entertainment"),
            ("VANGUARD", "Investment"),
            ("OXFAM SHOP", "Charity"),
            ("RYANAIR", "Holiday"),
        ],
    )
    def test_keyword_suggestion(self, payee, category):
        assert suggest_category(payee, []) == category

    def test_history_beats_the_keyword_match(self):
        history = [{"description": "TESCO STORES", "category": "Shopping"}]

        assert suggest_category("Tesco Stores", history) == "Shopping"

    @pytest.mark.parametrize(
        "when, amount, flagged",
        [
            ("2025-03-05", 12.5, True),
            ("2025-03-06", 12.5, False),
            ("2025-03-05", 12.51, False),
        ],
    )
    def test_duplicate_means_same_date_and_amount(self, demo, when, amount, flagged):
        db.create_expense(1, amount, "Other", when, "Typed by hand")

        page = review_page(demo)

        assert ("Possible duplicate" in table_row(page, 2)) is flagged
        assert "Possible duplicate" not in table_row(page, 0)

    def test_user_may_still_save_a_possible_duplicate(self, demo, dinner):
        fields = review_form(demo)

        save(demo, fields, **{"choice-0": "Food", "choice-2": "skip"})

        same = rows_of(
            "SELECT * FROM expenses WHERE date = '2025-03-03' AND amount = 60"
        )
        assert len(same) == 2

    def test_incoming_amount_matching_a_saved_repayment_is_flagged(self, demo):
        older = db.create_expense(1, 90.0, "Food", "2025-02-01", "Lunch")
        db.add_repayment(1, older, 30.0, "2025-03-04", None)

        page = review_page(demo)

        assert "Possible duplicate" in table_row(page, 1)

    def test_card_repayment_is_marked(self, demo):
        page = review_page(
            demo,
            statement_pdf(
                ("03 Mar 25", "AMERICAN EXPRESS", "100.00", ""),
                ("04 Mar 25", "Zed Widgets", "5.00", ""),
            ),
        )

        card, widgets = steps_of(page, "payee")

        assert "Card repayment? Counting it may double your spending" in card["text"]
        assert "Card repayment?" in table_row(page, 0)
        assert "Card repayment?" not in widgets["text"] + table_row(page, 1)

    def test_saved_expenses_offered_are_in_the_window_and_outstanding(
        self, demo, stranger_expense
    ):
        def add(when):
            return db.create_expense(1, 40.0, "Food", when, f"On {when}")

        first, last = add("2024-12-04"), add("2025-04-03")
        too_old, too_new = add("2024-12-03"), add("2025-04-04")
        repaid = add("2025-03-01")
        db.add_repayment(1, repaid, 40.0, "2025-03-02", None)

        offered = options(review_page(demo), "choice-1")

        assert {f"saved:{first}", f"saved:{last}", "new:0", "new:2"} <= set(offered)
        for hidden in (too_old, too_new, repaid, stranger_expense):
            assert f"saved:{hidden}" not in offered

    def test_likely_target_is_suggested_but_not_selected(self, demo, dinner):
        page = review_page(demo)

        money = steps_of(page, "money")[0]

        suggested = [v for v, css in money["buttons"] if "is-suggested" in css]
        assert f"saved:{dinner}" in suggested  # 30.00 is half of 60.00
        assert form_fields(page)["choice-1"] == ""

    @pytest.mark.parametrize(
        "expense, received, suggested",
        [
            (1000, 500, True),
            (1001, 501, True),
            (1000, 333, True),
            (10000, 2500, True),
            (1000, 200, False),
            (1000, 501, False),
            (1000, 251, False),
        ],
    )
    def test_even_share_is_to_the_nearest_penny(self, expense, received, suggested):
        candidate = dict(value="x", payee="Zz", amount=expense, outstanding=expense)

        assert bool(suggest_targets("Qq", received, [candidate])) is suggested


# ------------------------------------------------------------------ #
# Saving                                                              #
# ------------------------------------------------------------------ #


class TestSaveRules:
    BOTH = {"choice-0": "Food", "choice-2": "Other"}

    def test_flash_counts_and_redirect_covers_every_affected_date(self, demo):
        old = db.create_expense(1, 40.0, "Bills", "2025-01-10", "Older")
        fields = review_form(demo)

        response = save(demo, fields, **self.BOTH, **{"choice-1": f"saved:{old}"})

        assert response.status_code == 302
        location = response.headers["Location"]
        assert location.startswith("/profile?")
        assert "date_from=2025-01-10" in location
        assert "date_to=2025-03-05" in location
        assert "2 expenses and 1 repayment added" in text_of(demo.get(location))

    def test_nothing_marked_saves_nothing_and_can_be_corrected(self, demo):
        fields = review_form(demo)
        before = database_snapshot()

        response = save(demo, fields, **{"choice-0": "skip", "choice-2": "skip"})

        assert response.status_code == 200
        assert database_snapshot() == before
        assert save(demo, fields, **self.BOTH).status_code == 302

    def test_invalid_row_keeps_the_users_values_for_another_try(self, demo):
        fields = review_form(demo)
        edits = {
            "choice-0": "Health",
            "choice-2": "Other",
            "description-0": "My edit",
            "date-0": "2025-03-08",
            "amount-0": "61.00",
        }

        failed = save(demo, fields, **edits, **{"description-2": "x" * 201})
        kept = form_fields(failed.get_data(as_text=True))

        assert failed.status_code == 200
        assert {name: kept[name] for name in edits} == edits
        assert save(demo, kept, **{"description-2": "ok"}).status_code == 302
        assert rows_of("SELECT * FROM expenses WHERE description = 'My edit'")

    @pytest.mark.parametrize(
        "changes",
        [
            {"amount-1": "-30"},
            {"amount-1": "30.001"},
            {"date-1": "2025-02-30"},
            {"description-1": "x" * 201},
        ],
    )
    def test_bad_incoming_row_saves_nothing(self, demo, changes):
        fields = review_form(demo)
        before = database_snapshot()

        response = save(demo, fields, **self.BOTH, **{"choice-1": "new:0"}, **changes)

        assert response.status_code == 200
        assert database_snapshot() == before

    def test_extreme_incoming_date_does_not_cause_a_server_error(self, demo):
        fields = review_form(demo)
        before = database_snapshot()

        response = save(
            demo,
            fields,
            **{"choice-0": "Food", "choice-2": "", "date-1": "0001-01-01"},
        )

        assert response.status_code == 200
        assert database_snapshot() == before

    @pytest.mark.parametrize("target", ["new:1", "full"])
    def test_link_to_money_in_or_a_fully_repaid_expense_saves_nothing(
        self, demo, dinner, target
    ):
        if target == "full":
            db.add_repayment(1, dinner, 60.0, "2025-03-04", None)
            target = f"saved:{dinner}"
        fields = review_form(demo)
        before = database_snapshot()

        response = save(demo, fields, **self.BOTH, **{"choice-1": target})

        assert response.status_code == 200
        assert 'id="review-form"' in response.get_data(as_text=True)
        assert database_snapshot() == before

    def test_capped_repayment_records_the_rest_and_says_so(self, demo, dinner):
        db.add_repayment(1, dinner, 45.0, "2025-03-02", None)
        fields = review_form(demo)

        response = save(demo, fields, **self.BOTH, **{"choice-1": f"saved:{dinner}"})

        amounts = rows_of("SELECT amount FROM repayments ORDER BY date")
        assert [r[0] for r in amounts] == [45.0, 15.0]
        page = text_of(demo.get(response.headers["Location"]))
        assert "recorded only up to what was outstanding" in page

    def two_incoming(self, client, first, second):
        fields = form_fields(
            review_page(
                client,
                statement_pdf(
                    ("03 Mar 25", "PIZZA PLACE", "60.00", ""),
                    ("04 Mar 25", "Robin Sample", "", first),
                    ("05 Mar 25", "Alex Sample", "", second),
                ),
            )
        )
        return save(
            client,
            fields,
            **{"choice-0": "Food", "choice-1": "new:0", "choice-2": "new:0"},
        )

    def test_second_link_to_one_expense_gets_only_what_is_left(self, demo):
        assert self.two_incoming(demo, "40.00", "40.00").status_code == 302

        amounts = rows_of("SELECT amount FROM repayments ORDER BY date")
        assert [r[0] for r in amounts] == [40.0, 20.0]

    def test_link_after_the_expense_is_filled_saves_nothing(self, demo):
        before = database_snapshot()

        assert self.two_incoming(demo, "60.00", "10.00").status_code == 200
        assert database_snapshot() == before

    def test_reduction_stays_in_the_expense_month(self, demo):
        february = db.create_expense(1, 60.0, "Food", "2025-02-10", "Feb meal")
        fields = review_form(demo)

        save(demo, fields, **self.BOTH, **{"choice-1": f"saved:{february}"})

        stats = queries.get_summary_stats(1, "2025-02-01", "2025-02-28")
        assert stats["total_spent"] == 30.0
        assert march_stats()["total_spent"] == 72.5

    def test_user_id_in_the_form_is_ignored(self, demo, stranger_expense):
        other = rows_of("SELECT user_id FROM expenses WHERE id = ?", stranger_expense)[
            0
        ][0]
        fields = review_form(demo)

        save(demo, fields, **self.BOTH, **{"choice-1": "new:0", "user_id": other})

        theirs = rows_of("SELECT id FROM expenses WHERE user_id = ?", other)
        assert [r["id"] for r in theirs] == [stranger_expense]
        assert rows_of("SELECT user_id FROM repayments")[0][0] == 1


# ------------------------------------------------------------------ #
# Repayments page                                                     #
# ------------------------------------------------------------------ #


class TestRepaymentsPage:
    def add(self, client, expense_id, **data):
        return client.post(
            f"/expenses/{expense_id}/repayments",
            data={"amount": "5", "date": "2025-04-20", **data},
        )

    def test_page_shows_figures_repayments_remove_buttons_and_form(self, demo, dinner):
        db.add_repayment(1, dinner, 25.0, "2025-03-04", "cash from Sam")
        repayment = rows_of("SELECT id FROM repayments")[0]["id"]

        response = demo.get(f"/expenses/{dinner}/repayments")
        page = text_of(response)

        assert response.status_code == 200
        for wording in ("£60.00", "£25.00", "£35.00", "cash from Sam", "2025-03-04"):
            assert wording in page, wording
        assert f'action="/expenses/{dinner}/repayments/{repayment}/delete"' in page
        for name in ("amount", "date", "description", "csrf_token"):
            assert f'name="{name}"' in page

    @pytest.mark.parametrize("note, stored", [("", None), ("x" * 200, "x" * 200)])
    def test_note_is_optional_up_to_the_limit(self, demo, dinner, note, stored):
        response = self.add(demo, dinner, description=note)

        assert response.status_code == 302
        row = rows_of("SELECT * FROM repayments")[0]
        assert (row["user_id"], row["amount"], row["date"], row["description"]) == (
            1,
            5.0,
            "2025-04-20",
            stored,
        )

    @pytest.mark.parametrize(
        "data",
        [
            {"date": ""},
            {"date": "someday"},
            {"date": "2025-02-30"},
            {"date": "20/04/2025"},
            {"description": "x" * 201},
            {"amount": "lots"},
        ],
    )
    def test_invalid_entry_adds_nothing(self, demo, dinner, data):
        response = self.add(demo, dinner, **data)

        assert response.status_code == 200
        assert b"form-error" in response.data
        assert rows_of("SELECT * FROM repayments") == []

    def test_exact_outstanding_is_allowed_and_then_nothing_more(self, demo, dinner):
        assert self.add(demo, dinner, amount="60.00").status_code == 302

        response = self.add(demo, dinner, amount="0.01")

        assert "Only £0.00 outstanding" in response.get_data(as_text=True)
        assert len(rows_of("SELECT * FROM repayments")) == 1

    @pytest.mark.parametrize("expense_id", [999999, 10**30])
    def test_missing_expense_is_404(self, demo, expense_id):
        assert demo.get(f"/expenses/{expense_id}/repayments").status_code == 404
        assert self.add(demo, expense_id).status_code == 404
        assert (
            demo.post(f"/expenses/{expense_id}/repayments/1/delete").status_code == 404
        )

    def test_missing_or_mismatched_repayment_is_404(self, demo, dinner):
        second = db.create_expense(1, 20.0, "Food", "2025-03-04", None)
        db.add_repayment(1, second, 5.0, "2025-03-05", None)
        repayment = rows_of("SELECT id FROM repayments")[0]["id"]

        for repayment_id in (999999, 10**30, repayment):
            response = demo.post(f"/expenses/{dinner}/repayments/{repayment_id}/delete")
            assert response.status_code == 404
        assert len(rows_of("SELECT * FROM repayments")) == 1

    def test_another_users_repayment_via_own_expense_is_404(
        self, demo, dinner, stranger_expense
    ):
        owner = rows_of("SELECT user_id FROM expenses WHERE id = ?", stranger_expense)[
            0
        ][0]
        db.add_repayment(owner, stranger_expense, 5.0, "2025-03-04", None)
        repayment = rows_of("SELECT id FROM repayments")[0]["id"]

        response = demo.post(f"/expenses/{dinner}/repayments/{repayment}/delete")

        assert response.status_code == 404
        assert len(rows_of("SELECT * FROM repayments")) == 1

    def test_logged_out_posts_change_nothing(self, client, dinner):
        db.add_repayment(1, dinner, 5.0, "2025-03-04", None)
        repayment = rows_of("SELECT id FROM repayments")[0]["id"]
        before = database_snapshot()

        self.add(client, dinner)
        client.post(f"/expenses/{dinner}/repayments/{repayment}/delete")

        assert database_snapshot() == before

    def test_deleting_one_expense_keeps_other_repayments(self, demo, dinner):
        second = db.create_expense(1, 20.0, "Food", "2025-03-04", None)
        db.add_repayment(1, dinner, 5.0, "2025-03-05", None)
        db.add_repayment(1, second, 6.0, "2025-03-05", None)

        demo.post(f"/expenses/{dinner}/delete")

        remaining = rows_of("SELECT expense_id, amount FROM repayments")
        assert [tuple(r) for r in remaining] == [(second, 6.0)]


# ------------------------------------------------------------------ #
# Implementation rules                                                #
# ------------------------------------------------------------------ #


def test_statements_package_imports_no_flask_or_database():
    forbidden = {"flask", "werkzeug", "database", "sqlite3", "app"}
    for path in (ROOT / "statements").glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            assert not forbidden & {n.split(".")[0] for n in names}, path.name


@pytest.mark.parametrize("name", ["parser.py", "reader.py"])
def test_parsing_logic_names_no_bank(name):
    source = (ROOT / "statements" / name).read_text(encoding="utf-8").lower()

    assert not re.search(
        r"hsbc|amex|american express|starling|barclays|lloyds|monzo|natwest", source
    )


@pytest.mark.parametrize(
    "name", ["upload_statement.html", "review_statement.html", "repayments.html"]
)
def test_new_templates_follow_the_template_rules(name):
    source = (ROOT / "templates" / name).read_text(encoding="utf-8")

    assert source.startswith('{% extends "base.html" %}')
    assert "<style" not in source and "style=" not in source
    assert not re.search(r'(href|src|action)="/', source)


@pytest.mark.parametrize("name", ["upload.css", "expenses.css", "profile.css"])
def test_stylesheets_use_variables_not_hex_colours(name):
    source = (ROOT / "static" / "css" / name).read_text(encoding="utf-8")

    assert not re.search(r":[^;{}]*#[0-9a-fA-F]{3,8}\b", source)


@pytest.mark.parametrize("package", ["pdfplumber", "pytesseract", "Pillow"])
def test_new_dependencies_are_pinned(package):
    source = (ROOT / "requirements.txt").read_text(encoding="utf-8")

    assert re.search(rf"^{package}==\d", source, re.MULTILINE)


# ------------------------------------------------------------------ #
# Protection against hostile input                                    #
# ------------------------------------------------------------------ #


def inflating_pdf(megabytes):
    """A small PDF whose page content expands to this many megabytes."""
    packer = zlib.compressobj(9)
    content = bytearray()
    for _ in range(megabytes):
        content += packer.compress(b" " * (1024 * 1024))
    content += packer.flush()
    return (
        b"%%PDF-1.4\n1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n"
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 842] "
        b"/Contents 4 0 R >>\nendobj\n"
        b"4 0 obj\n<< /Length %d /Filter /FlateDecode >>\nstream\n%s\n"
        b"endstream\nendobj\ntrailer\n<< /Root 1 0 R >>\n%%%%EOF"
    ) % (len(content), bytes(content))


class TestIsolatedReading:
    def test_gives_the_same_statement_as_reading_here(self):
        assert read_statement_isolated(sample_pdf(), TODAY) == read_statement(
            sample_pdf(), TODAY
        )

    def test_passes_on_the_message_for_a_bad_file(self):
        with pytest.raises(StatementError, match="Upload a PDF, PNG or JPEG"):
            read_statement_isolated(b"not a statement", TODAY)

    def test_gives_up_after_the_time_limit(self, monkeypatch):
        monkeypatch.setattr(isolation, "READ_TIMEOUT_SECONDS", 0.01)

        with pytest.raises(StatementError, match="took too long"):
            read_statement_isolated(sample_pdf(), TODAY)

    def test_stops_a_file_that_needs_too_much_memory(self):
        with pytest.raises(StatementError, match="too much memory"):
            read_statement_isolated(inflating_pdf(800), TODAY)

    def test_the_app_isolates_by_default(self, client):
        import app as app_module

        fresh = importlib.reload(app_module)

        assert fresh.app.config["ISOLATE_STATEMENT_READING"] is True

    def test_upload_through_the_separate_process(self, demo):
        demo.application.config["ISOLATE_STATEMENT_READING"] = True

        page = upload(demo).get_data(as_text=True)

        assert "PIZZA PLACE" in page and "Balance check passed" in page


class TestInputLimits:
    @pytest.mark.parametrize(
        "text",
        [
            [f"w{i}" for i in range(3200)],
            ["x" + "()" * 60000],
            ["jan" * 20000],
        ],
        ids=["many words on a line", "many brackets", "one long month word"],
    )
    def test_slow_inputs_are_cut_short(self, text):
        found = [Word(t, 20 * i, 20 * i + 10, 0, 20) for i, t in enumerate(text)]
        payment = words(
            (40, ("Date", 40), ("Details", 300), ("Paid out", 1400, "r")),
            (80, ("1 May 2026", 40), (text[0], 300), ("5.00", 1400, "r")),
        )
        started = time.monotonic()

        with pytest.raises(StatementError):
            parse(found, TODAY)
        statement = parse(payment, TODAY)

        assert time.monotonic() - started < 5
        assert len(statement.transactions[0].payee) <= 200

    def test_too_many_words(self):
        found = [Word("a", 0, 10, i, i + 10) for i in range(20_001)]

        with pytest.raises(StatementError, match="too much text"):
            parse(found, TODAY)

    def test_too_many_characters_on_a_pdf_page(self):
        rows = [(20 + i * 3, [("x" * 90, 30, False)]) for i in range(250)]

        with pytest.raises(StatementError, match="too much text"):
            read_statement(make_pdf(rows), TODAY)

    def test_review_form_fields_are_cut_short(self):
        row = review.rows_from_form(
            {"kind-0": "in", "payee-0": "p" * 9000, "amount-0": "1" * 9000}, 150
        )[0]

        assert len(row["payee"]) == 200
        assert len(row["amount"]) == 500

    def test_a_huge_amount_exponent_is_not_a_server_error(self, demo):
        fields = review_form(demo)

        response = save(demo, fields, **{"amount-0": "1E+1000000000"})

        assert response.status_code == 200

    def test_saved_expenses_offered_are_limited_but_keep_the_chosen_one(self):
        history = [
            dict(
                id=i,
                date="2025-03-01",
                amount=10.0,
                repaid=0,
                category="Food",
                description=f"Shop {i}",
            )
            for i in range(1, 121)
        ]
        row = dict(
            kind="in",
            payee="Robin",
            date="2025-03-05",
            description="Robin",
            amount="3.00",
            choice="saved:120",
        )

        item = review.build_view([row], history, [])["money_in"][0]

        offered = [c["value"] for c in item["saved_targets"]]
        assert len(offered) == 50
        assert "saved:120" in offered

    def test_only_the_upload_page_gets_the_file_too_big_message(self, demo):
        big = {"description": "x" * (6 * 1024 * 1024)}

        response = demo.post("/expenses/add", data=big)

        assert response.status_code == 413
        assert b"Upload statement" not in response.data


class TestSaveOnce:
    CHOICES = {"choice-0": "Food", "choice-2": "Other"}

    def test_replaying_the_old_cookie_cannot_save_again(self, demo):
        fields = review_form(demo)
        cookie = demo.get_cookie("session").value
        save(demo, fields, **self.CHOICES)
        after_first = expense_count()

        demo.set_cookie("session", cookie)
        response = save(demo, fields, **self.CHOICES)

        assert response.headers["Location"].endswith("/expenses/upload")
        assert expense_count() == after_first

    def test_two_reviews_open_at_once_can_both_be_saved(self, demo):
        first, second = review_form(demo), review_form(demo)
        before = expense_count()

        save(demo, first, **self.CHOICES)
        save(demo, second, **self.CHOICES)

        assert expense_count() == before + 4

    @pytest.mark.parametrize("upload_id", ["", "abc", "g" * 32])
    def test_a_missing_or_malformed_id_saves_nothing(self, demo, upload_id):
        fields = review_form(demo)
        before = expense_count()

        save(demo, fields, **self.CHOICES, upload_id=upload_id)

        assert expense_count() == before

    def test_a_failed_save_does_not_use_up_the_id(self, demo):
        fields = review_form(demo)
        before = expense_count()
        save(demo, fields, **{"choice-0": "Food", "choice-1": "saved:999999"})

        save(demo, fields, **self.CHOICES)

        assert expense_count() == before + 2

    def test_extra_errors_are_counted(self, demo):
        fields = review_form(demo)
        rows = {}
        for i in range(8):
            rows.update({f"kind-{i}": "out", f"choice-{i}": ""})

        page = save(demo, fields, **rows).get_data(as_text=True)

        assert "And 3 more to fix" in page


# ------------------------------------------------------------------ #
# Statement years, card balances and payee names                      #
# ------------------------------------------------------------------ #


def yearless_card(heading_line):
    return words(
        (0, (heading_line, 40)),
        (40, ("Date", 40), ("Date", 260), ("Details", 450), ("Amount", 2100, "r")),
        (80, ("5 May", 40), ("6 May", 260), ("CAFE", 450), ("4.00", 2100, "r")),
    )


@pytest.mark.parametrize(
    "heading_line",
    ["21 Mar 22 Mar", "Mar 21 Mar 22", "Aug21 Aug21", "3 Mar 12.50"],
)
def test_neighbouring_dates_are_not_read_as_a_statement_year(heading_line):
    statement = parse(yearless_card(heading_line), TODAY)

    assert statement.transactions[0].date == date(2026, 5, 5)


@pytest.mark.parametrize("mark, new", [("DR", "104.00"), ("CR", "-96.00")])
def test_card_balance_marks(mark, new):
    statement = parse(
        words(
            (0, ("Previous balance", 40), ("100.00", 2100, "r"), (mark, 2150)),
            (40, ("Date", 40), ("Details", 450), ("Amount", 2100, "r")),
            (80, ("5 May 2026", 40), ("CAFE", 450), ("4.00", 2100, "r")),
            (120, ("New balance", 40), (new.lstrip("-"), 2100, "r")),
        ),
        TODAY,
    )

    assert statement.check.status == ("matches" if mark == "DR" else "mismatch")


def test_a_payee_containing_the_separator_keeps_its_category(demo):
    statement = parse(
        words(
            (0, ("Date", 40), ("Details", 300), ("Paid out", 1400, "r")),
            (40, ("1 May 2026", 40), ("Smith - Jones", 300), ("5.00", 1400, "r")),
        ),
        TODAY,
    )
    row = review.rows_from_statement(statement, 200)[0]
    history = [{"description": row["description"], "category": "Health"}]

    assert suggest_category(row["payee"], history) == "Health"
