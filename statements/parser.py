"""Turn the words on a statement into transactions.

There is no bank detection. Everything is driven by the column headings, so
supporting a new wording means adding it to HEADINGS. All distances are
measured against the typical word height, because PDF points and image pixels
are different sizes.
"""

import calendar
import re
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal
from statistics import median

from statements.reader import StatementError

# Heading wording, lower case with everything but letters removed.
HEADINGS = {
    "date": ("date", "transactiondate", "dateoftransaction", "transdate"),
    "details": (
        "details",
        "description",
        "transaction",
        "transactions",
        "transactiondetails",
        "paymenttypeanddetails",
        "paymentdetails",
        "narrative",
        "merchant",
        "particulars",
        "payee",
    ),
    "out": (
        "paidout",
        "moneyout",
        "out",
        "debit",
        "debits",
        "debitamount",
        "withdrawal",
        "withdrawals",
        "withdrawn",
    ),
    "in": (
        "paidin",
        "moneyin",
        "in",
        "credit",
        "credits",
        "creditamount",
        "deposit",
        "deposits",
    ),
    "amount": ("amount", "value"),
    "balance": (
        "balance",
        "endofdayaccountbalance",
        "endofdaybalance",
        "accountbalance",
        "runningbalance",
    ),
    # Columns that must never be read as details or amounts.
    "ignored": (
        "processdate",
        "processingdate",
        "posteddate",
        "postingdate",
        "valuedate",
        "type",
        "paymenttype",
        "transactiontype",
        "foreignspend",
        "foreignamount",
        "exchangerate",
    ),
}
HEADING_KINDS = {word: kind for kind, words in HEADINGS.items() for word in words}
MONEY_KINDS = ("out", "in", "amount", "balance")

PAYMENT_CODES = {
    "ATM",
    "BACS",
    "BGC",
    "BP",
    "CHQ",
    "CPT",
    "CR",
    "DD",
    "DEB",
    "DR",
    "FPI",
    "FPO",
    "OBP",
    "POS",
    "SO",
    "TFR",
    "VIS",
    ")))",
}

OPENING_MARKERS = (
    "broughtforward",
    "openingbalance",
    "startbalance",
    "startingbalance",
    "balanceforward",
)
CLOSING_MARKERS = ("carriedforward", "closingbalance", "endbalance", "endingbalance")

MONEY = re.compile(
    r"^(?P<sign>[-+])?[£Ef]?(?P<sign2>-)?"
    r"(?P<number>(?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2})"
    r"(?P<mark>CR|DR|D|-)?$"
)

MONTH_NAMES = "jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec"
MONTH = rf"(?P<month>{MONTH_NAMES})[a-z]*\.?"
MONTHS = {name: number for number, name in enumerate(MONTH_NAMES.split("|"), 1)}
DATE_FLAGS = re.IGNORECASE | re.ASCII
MONTH_AND_YEAR = re.compile(rf"\b{MONTH}\s+(?P<year>20\d\d)\b", DATE_FLAGS)
DATE_PATTERNS = tuple(
    re.compile(pattern, DATE_FLAGS)
    for pattern in (
        rf"(?P<day>\d{{1,2}})(?:st|nd|rd|th)?[\s\-]*{MONTH}"
        r"(?:[\s\-,]*(?P<year>\d{4}|\d{2})(?!\d))?",
        rf"{MONTH}[\s\-]*(?P<day>\d{{1,2}})(?![\d:.])(?:[\s,]+(?P<year>\d{{4}}))?",
        r"(?P<day>\d{1,2})[/.\-](?P<month>\d{1,2})[/.\-](?P<year>\d{4}|\d{2})(?!\d)",
        r"(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})(?!\d)",
    )
)

HEADINGS_NOT_FOUND = (
    "Couldn't find the Date, Details and amount column headings. "
    "Upload a statement page or screenshot that shows them."
)
NOTHING_FOUND = "No transactions were found on that statement."
TOO_MUCH_TEXT = "That statement has too much text. Upload it in smaller parts."
CHECK_STATUSES = ("matches", "mismatch", "unchecked")

# Limits on untrusted input. Some steps below slow down much faster than their
# input grows, so the input is bounded before any of them run.
MAX_WORDS = 20_000
MAX_WORD_LENGTH = 100
MAX_PAYEE_LENGTH = 200
MAX_HEADING_WORDS = 6  # in one heading
MAX_HEADER_LINE_WORDS = 40  # a longer line is not a row of headings


@dataclass(frozen=True)
class Transaction:
    date: date
    payee: str
    reference: str
    amount: Decimal  # always positive
    direction: str  # "out" or "in"


@dataclass(frozen=True)
class Check:
    status: str  # "matches", "mismatch" or "unchecked"
    date: date | None = None  # where it first differs


@dataclass(frozen=True)
class Statement:
    transactions: list
    check: Check
    single_amount: bool  # one Amount column, so the direction was inferred
    column_count: int


@dataclass(frozen=True)
class Column:
    kind: str
    x0: float
    x1: float


@dataclass
class Row:
    """A transaction as read, before its direction is settled."""

    date: date
    details: list
    value: Decimal
    column: str
    credit: bool = False
    balance: Decimal | None = None


def parse_variants(variants, today):
    """Parse each reading of a file in turn and return the best result.

    Stops as soon as one passes its balance check.
    """
    best = None
    error = StatementError(NOTHING_FOUND)
    try:
        for words in variants:
            try:
                result = parse(words, today)
            except StatementError as problem:
                error = problem
                continue
            if result.check.status == "matches":
                return result
            if best is None or _score(result) > _score(best):
                best = result
    except StatementError:
        # A later reading failed (a timeout, say) but an earlier one worked.
        if best is None:
            raise
    if best is None:
        raise error
    return best


def _score(statement):
    return statement.column_count, len(statement.transactions)


def parse(words, today):
    """Return the Statement described by these words."""
    if len(words) > MAX_WORDS:
        raise StatementError(TOO_MUCH_TEXT)
    words = [
        cleaned
        for word in words
        if (cleaned := _clean(replace(word, text=word.text[:MAX_WORD_LENGTH])))
    ]
    if not words:
        raise StatementError(HEADINGS_NOT_FOUND)
    unit = median(word.bottom - word.top for word in words)
    lines = _group_lines(words, unit)
    headers = _find_headers(lines, unit)
    if not headers:
        raise StatementError(HEADINGS_NOT_FOUND)

    rows, events, summary, totals = _read_rows(lines, headers, unit, today)
    if not rows:
        raise StatementError(NOTHING_FOUND)

    columns = headers[min(headers)][1]
    kinds = {column.kind for column in columns}
    single_amount = "amount" in kinds and "out" not in kinds

    transactions = [_to_transaction(row) for row in rows]
    if single_amount:
        transactions = _set_directions(rows, transactions)
    check = _check_balances(transactions, rows, events, summary, totals)

    if single_amount and check.status == "mismatch":
        swapped = [
            replace(t, direction="in" if t.direction == "out" else "out")
            for t in transactions
        ]
        swapped_check = _check_balances(swapped, rows, events, summary, totals)
        if swapped_check.status == "matches":
            transactions, check = swapped, swapped_check

    return Statement(transactions, check, single_amount, len(kinds))


# ------------------------------------------------------------------ #
# Words and lines                                                     #
# ------------------------------------------------------------------ #


def _clean(word):
    """Return the word without table rules and OCR specks, or None."""
    text = word.text.replace("−", "-").strip("_|~—‘’“”'\"[]{}")
    if not re.search(r"\d-$", text):
        text = text.rstrip("-–")
    return replace(word, text=text) if text else None


def _group_lines(words, unit):
    """Return the words as lines, top to bottom, each ordered left to right."""

    def middle(word):
        return (word.top + word.bottom) / 2

    lines = []
    for word in sorted(words, key=lambda w: (w.page, middle(w))):
        line = lines[-1] if lines else None
        if (
            line
            and line[0].page == word.page
            and abs(middle(word) - middle(line[0])) < 0.6 * unit
        ):
            line.append(word)
        else:
            lines.append([word])
    return [sorted(line, key=lambda w: w.x0) for line in lines]


def _letters(text):
    return re.sub(r"[^a-z]", "", text.lower())


def _money(text):
    """Return (value, mark) if the text is an amount of money, else None."""
    match = MONEY.match(text)
    if not match:
        return None
    value = Decimal(match["number"].replace(",", ""))
    mark = match["mark"] or ""
    if "-" in (match["sign"], match["sign2"], mark):
        value = -value
    return value, mark


# ------------------------------------------------------------------ #
# Column headings                                                     #
# ------------------------------------------------------------------ #


def _heading_kind(key):
    if key in HEADING_KINDS:
        return HEADING_KINDS[key]
    # Allow one stray letter, such as a £ sign misread as E.
    for shorter in (key[1:], key[:-1]):
        if len(shorter) >= 4 and shorter in HEADING_KINDS:
            return HEADING_KINDS[shorter]
    return None


def _stacks(window, unit):
    """Group words into heading cells, which may run over several lines."""
    phrases = []
    for number, line in enumerate(window):
        phrase = [line[0]]
        for word in line[1:]:
            if word.x0 - phrase[-1].x1 > unit:
                phrases.append((number, phrase))
                phrase = [word]
            else:
                phrase.append(word)
        phrases.append((number, phrase))

    stacks = []
    for number, phrase in phrases:
        x0, x1 = phrase[0].x0, max(word.x1 for word in phrase)
        for stack in stacks:
            if number not in stack["lines"] and x0 < stack["x1"] and x1 > stack["x0"]:
                stack["lines"].add(number)
                stack["words"] += phrase
                stack["x0"] = min(stack["x0"], x0)
                stack["x1"] = max(stack["x1"], x1)
                break
        else:
            stacks.append(
                {"lines": {number}, "words": list(phrase), "x0": x0, "x1": x1}
            )
    return stacks


def _match_headings(words):
    """Longest-match runs of words against HEADINGS.

    Returns (matches, everything_matched), where each match is
    (kind, letters, words).
    """
    letters = [_letters(word.text) for word in words]
    matches, complete, start = [], True, 0
    while start < len(words):
        for end in range(min(len(words), start + MAX_HEADING_WORDS), start, -1):
            key = "".join(letters[start:end])
            kind = _heading_kind(key)
            if kind:
                matches.append((kind, len(key), words[start:end]))
                start = end
                break
        else:
            complete = complete and not letters[start]
            start += 1
    return matches, complete


def _columns(window, unit):
    """Return (columns, letters matched) if these lines are a header, or None."""
    # Headings never include amounts, but balance rows often include "balance".
    if any(_money(word.text) for line in window for word in line):
        return None

    found, matched_letters = [], 0
    for stack in _stacks(window, unit):
        matches, complete = _match_headings(stack["words"])
        # Over several lines, stray words mean this is not just a header.
        if len(window) > 1 and not complete:
            return None
        for kind, length, words in matches:
            if len(matches) == 1:
                x0, x1 = stack["x0"], stack["x1"]
            else:
                x0 = min(word.x0 for word in words)
                x1 = max(word.x1 for word in words)
            found.append(Column(kind, x0, x1))
            matched_letters += length

    columns, seen = [], set()
    for column in sorted(found, key=lambda c: c.x0):
        # A second "Date" column is a process date and must not be read.
        if column.kind != "ignored" and column.kind in seen:
            column = replace(column, kind="ignored")
        seen.add(column.kind)
        columns.append(column)

    if {"date", "details"} <= seen and seen & {"out", "amount"}:
        return columns, matched_letters
    return None


def _find_headers(lines, unit):
    """Return {first line number: (end line number, columns)} for each header."""
    candidates = []
    for start in range(len(lines)):
        for size in (1, 2, 3):
            window = lines[start : start + size]
            if len(window) < size or len(window[-1]) > MAX_HEADER_LINE_WORDS:
                break
            if size > 1:
                above, below = window[-2], window[-1]
                gap = min(w.top for w in below) - max(w.bottom for w in above)
                if above[0].page != below[0].page or gap > 2 * unit:
                    break
            header = _columns(window, unit)
            if header:
                columns, letters = header
                kinds = {c.kind for c in columns} - {"ignored"}
                score = (len(kinds), letters, -size, -start)
                candidates.append((score, start, start + size, columns))

    headers, used = {}, set()
    for _, start, end, columns in sorted(candidates, key=lambda c: c[0], reverse=True):
        if used.isdisjoint(range(start, end)):
            used.update(range(start, end))
            headers[start] = (end, columns)
    return headers


# ------------------------------------------------------------------ #
# Dates                                                               #
# ------------------------------------------------------------------ #


def _date_parts(match):
    month = match["month"]
    month = int(month) if month.isdigit() else MONTHS[month[:3].lower()]
    year = match["year"]
    if year is not None:
        year = int(year) + (2000 if len(year) == 2 else 0)
    return year, month, int(match["day"])


def _make_date(year, month, day):
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _resolve_date(match, statement_date, today):
    """Return the matched date, working out the year if it isn't printed."""
    year, month, day = _date_parts(match)
    if year is not None:
        return _make_date(year, month, day)
    # The latest such day that is not after the statement (or today).
    latest = statement_date + timedelta(days=7) if statement_date else today
    for candidate_year in range(latest.year, latest.year - 5, -1):
        candidate = _make_date(candidate_year, month, day)
        if candidate and candidate <= latest:
            return candidate
    return None


def _is_statement_year(match, text):
    """Return True if a matched date's year can be trusted to date the statement."""
    if len(match["year"]) == 4:
        return True
    # "3 Mar 12.50" is a date followed by an amount.
    if re.match(r"[.,]\d", text[match.end() :]):
        return False
    # "21 Mar 22 Mar" is two dates side by side, so with a month name a short
    # year only counts on a line that says it is about the statement.
    return match["month"].isdigit() or bool(
        re.search(r"statement|period|closing", text, re.IGNORECASE)
    )


def _statement_date(lines, today):
    """Return the latest dated thing printed with a year, or None."""
    found = []
    for line in lines:
        text = " ".join(word.text for word in line)
        for pattern in DATE_PATTERNS:
            for match in pattern.finditer(text):
                year, month, day = _date_parts(match)
                if year is not None and _is_statement_year(match, text):
                    found.append(_make_date(year, month, day))
        for match in MONTH_AND_YEAR.finditer(text):
            month = MONTHS[match["month"][:3].lower()]
            year = int(match["year"])
            found.append(date(year, month, calendar.monthrange(year, month)[1]))
    # Ignore far-off dates such as a card's expiry.
    limit = today + timedelta(days=60)
    return max((d for d in found if d and d <= limit), default=None)


def _split_date(words, statement_date, today):
    """Return (date or None, the words that are not part of it)."""
    text = " ".join(word.text for word in words)
    for pattern in DATE_PATTERNS:
        match = pattern.match(text)
        if match:
            found = _resolve_date(match, statement_date, today)
            if found:
                rest, position = [], 0
                for word in words:
                    if position >= match.end():
                        rest.append(word)
                    position += len(word.text) + 1
                return found, rest
    return None, words


# ------------------------------------------------------------------ #
# Table rows                                                          #
# ------------------------------------------------------------------ #


def _money_column(word, columns, unit):
    """Return the money column this word's right edge lines up with, or None."""
    money_columns = sorted(
        (c for c in columns if c.kind in MONEY_KINDS), key=lambda c: c.x1
    )
    gaps = [b.x1 - a.x1 for a, b in zip(money_columns, money_columns[1:])]
    tolerance = max(3 * unit, min(gaps, default=0) / 2)
    nearest = min(money_columns, key=lambda c: abs(c.x1 - word.x1))
    return nearest if abs(nearest.x1 - word.x1) <= tolerance else None


def _split_line(line, columns, unit):
    """Sort a line's words into amounts, date words, details and a CR mark."""
    text_columns = [c for c in columns if c.kind not in MONEY_KINDS]
    amounts, date_words, detail_words, credit = [], [], [], False

    for word in line:
        money = _money(word.text)
        column = _money_column(word, columns, unit)
        if money and column:
            value, mark = money
            credit = credit or mark == "CR"
            if column.kind == "balance" and mark in ("D", "DR"):
                value = -abs(value)
            amounts.append((column.kind, value, word))
            continue
        if word.text.upper() == "CR" and column:
            credit = True
            continue
        if (
            word.text.upper() in ("D", "DR")
            and amounts
            and amounts[-1][0] == "balance"
            and word.x0 - amounts[-1][2].x1 < 2 * unit
        ):
            kind, value, amount_word = amounts[-1]
            amounts[-1] = (kind, -abs(value), amount_word)
            continue

        under = [c for c in text_columns if c.x0 <= word.x0 + 1.5 * unit]
        kind = under[-1].kind if under else text_columns[0].kind
        if kind == "date":
            date_words.append(word)
        elif kind == "details":
            detail_words.append(word)

    return amounts, date_words, detail_words, credit


def _payment_code(words, unit):
    """Return True if the first word is a payment type code set apart."""
    return (
        len(words) > 1
        and words[0].text.upper() in PAYMENT_CODES
        and words[1].x0 - words[0].x1 > 0.9 * unit
    )


def _last_money(line):
    """Return (value, mark) of the line's last amount, or None.

    A CR, D or DR printed as a separate word counts as the mark.
    """
    found = [money for word in line if (money := _money(word.text))]
    if not found:
        return None
    value, mark = found[-1]
    last_word = line[-1].text.upper()
    return value, mark or (last_word if last_word in ("CR", "D", "DR") else "")


class _TableReader:
    """Reads a statement line by line, one method for each kind of line."""

    def __init__(self, unit, statement_date, today):
        self.unit = unit
        self.statement_date = statement_date
        self.today = today
        self.rows = []
        self.events = []  # ("row", index, date) or ("balance", value, date)
        self.summary = {}  # a card's previous and new balance
        self.totals = []  # a card's printed total of new spending
        self.columns = None
        self.current_date = None
        self.pending = None  # details lines of the transaction being read

    def start_table(self, columns):
        self.columns = columns
        self.pending = None

    def read(self, line):
        letters = _letters("".join(word.text for word in line))
        # A card's summary box can sit anywhere, including above the table.
        if "previousbalance" in letters or "newbalance" in letters:
            self._read_summary(line, letters)
        elif self.columns is not None:
            self._read_table_line(line, letters)

    def _read_summary(self, line, letters):
        money = _last_money(line)
        if money:
            value, mark = money
            key = "previous" if "previousbalance" in letters else "new"
            # On a card DR is money owed, and CR means the card is in credit.
            self.summary[key] = -abs(value) if mark == "CR" else value
        self.pending = None

    def _read_table_line(self, line, letters):
        amounts, date_words, detail_words, credit = _split_line(
            line, self.columns, self.unit
        )
        line_date, rest = _split_date(date_words, self.statement_date, self.today)
        detail_words = sorted(rest + detail_words, key=lambda w: w.x0)

        if any(marker in letters for marker in OPENING_MARKERS + CLOSING_MARKERS):
            self._read_balance_marker(line, line_date)
            return

        has_code = _payment_code(detail_words, self.unit)
        if has_code:
            detail_words = detail_words[1:]
        details = " ".join(word.text for word in detail_words)

        dated = line_date or has_code
        if not dated and _letters(details).startswith("total"):
            self._read_total(letters, amounts)
        elif credit and not amounts and not details and not line_date:
            # "CR" alone on the line below an amount belongs to that amount.
            if self.rows:
                self.rows[-1].credit = True
        else:
            self._read_payment(line_date, has_code, details, amounts, credit)

    def _read_balance_marker(self, line, line_date):
        """An opening, closing, brought or carried forward balance."""
        self.current_date = line_date or self.current_date
        money = _last_money(line)
        if money:
            value, mark = money
            if mark in ("D", "DR"):  # overdrawn
                value = -abs(value)
            self.events.append(("balance", value, self.current_date))
        self.pending = None

    def _read_total(self, letters, amounts):
        if any(k in letters for k in ("spend", "transactions", "new")):
            self.totals += [v for kind, v, _ in amounts if kind != "balance"]
        self.pending = None

    def _read_payment(self, line_date, has_code, details, amounts, credit):
        """A line of a transaction. The line with the amount completes it."""
        self.current_date = line_date or self.current_date
        if line_date or has_code or self.pending is None:
            self.pending = []
        if details:
            self.pending.append(details)

        moved = [(kind, v) for kind, v, _ in amounts if kind != "balance"]
        if len(moved) == 1 and self.pending and self.current_date and moved[0][1]:
            column, value = moved[0]
            self.rows.append(
                Row(self.current_date, self.pending, value, column, credit)
            )
            self.events.append(("row", len(self.rows) - 1, self.current_date))
            self.pending = None
        elif moved:
            self.pending = None

        balances = [v for kind, v, _ in amounts if kind == "balance"]
        if balances:
            self._record_balance(balances[-1])

    def _record_balance(self, balance):
        last_is_row = self.events and self.events[-1][0] == "row"
        if last_is_row and self.rows[-1].balance is None:
            self.rows[-1].balance = balance
        else:
            self.events.append(("balance", balance, self.current_date))


def _read_rows(lines, headers, unit, today):
    """Return (rows, balance events, card summary, spend totals)."""
    reader = _TableReader(unit, _statement_date(lines, today), today)
    number = 0
    while number < len(lines):
        if number in headers:
            number, columns = headers[number]
            reader.start_table(columns)
            continue
        reader.read(lines[number])
        number += 1
    return reader.rows, reader.events, reader.summary, reader.totals


# ------------------------------------------------------------------ #
# Payees, directions and the balance check                            #
# ------------------------------------------------------------------ #


def _to_transaction(row):
    payee = row.details[0].strip()[:MAX_PAYEE_LENGTH]
    rest = list(row.details[1:])
    # Trailing brackets hold a reference or an exchange rate.
    while match := re.search(r"\s*\(([^()]*)\)\s*$", payee):
        if match.start() == 0:
            break
        rest.insert(0, match.group(1))
        payee = payee[: match.start()]
    direction = "in" if row.column == "in" or row.credit else "out"
    return Transaction(row.date, payee, " ".join(rest), abs(row.value), direction)


def _set_directions(rows, transactions):
    """Decide which way money went when there is a single Amount column."""
    if any(row.credit for row in rows):
        money_in = [row.credit or row.value < 0 for row in rows]
    else:
        negatives = sum(row.value < 0 for row in rows)
        # Bank exports show spending as negative; card statements show the
        # occasional credit as negative among positive charges.
        spending_is_negative = negatives and negatives >= len(rows) - negatives
        money_in = [(row.value < 0) != bool(spending_is_negative) for row in rows]
    return [
        replace(t, direction="in" if is_in else "out")
        for t, is_in in zip(transactions, money_in)
    ]


def _check_balances(transactions, rows, events, summary, totals):
    """Check what was read against the figures the statement prints."""

    def signed(t):
        return t.amount if t.direction == "in" else -t.amount

    dates = [t.date for t in transactions]
    newest_first = dates[0] > dates[-1] and dates == sorted(dates, reverse=True)

    running, compared, last_date = None, 0, None
    for kind, item, when in reversed(events) if newest_first else events:
        if kind == "row":
            transaction, printed = transactions[item], rows[item].balance
            if running is not None:
                running += signed(transaction)
                if printed is not None:
                    compared += 1
                    if running != printed:
                        return Check("mismatch", transaction.date)
            if printed is not None:
                running = printed
            last_date = transaction.date
        else:
            if running is not None:
                compared += 1
                if running != item:
                    return Check("mismatch", last_date or when)
            running = item
    if compared:
        return Check("matches")

    spent = sum((t.amount for t in transactions if t.direction == "out"), Decimal(0))
    received = sum((t.amount for t in transactions if t.direction == "in"), Decimal(0))
    if "previous" in summary and "new" in summary:
        owed = summary["previous"] + spent - received
        return Check("matches" if owed == summary["new"] else "mismatch")
    if totals:
        return Check("matches" if sum(totals, Decimal(0)) == spent else "mismatch")
    return Check("unchecked")
