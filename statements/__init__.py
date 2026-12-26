"""Reading uploaded bank and card statements. No Flask or database imports."""

from statements.isolation import read_statement_isolated
from statements.parser import CHECK_STATUSES, parse_variants
from statements.reader import StatementError, read_words

__all__ = [
    "CHECK_STATUSES",
    "StatementError",
    "read_statement",
    "read_statement_isolated",
]


def read_statement(data, today):
    """Return the Statement in these file bytes, or raise StatementError.

    This runs in the current process. The web app uses read_statement_isolated.
    """
    return parse_variants(read_words(data), today)
