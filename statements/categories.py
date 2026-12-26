"""Group payments by payee and suggest a category for each.

Suggestions are only highlighted; the user always confirms.
"""

import re

# Checked in order, so "uber eats" is food before "uber" is transport.
CATEGORY_KEYWORDS = (
    (
        "Food",
        "tesco sainsbury asda aldi lidl waitrose morrisons co-op greggs pret "
        "mcdonald kfc nando starbucks costa deliveroo uber_eats just_eat "
        "restaurant cafe coffee pizza",
    ),
    (
        "Transport",
        "tfl trainline national_express flix uber bolt parking railway rail "
        "shell esso petrol taxi",
    ),
    (
        "Bills",
        "rent estates council lebara vodafone ee o2 giffgaff thames_water "
        "octopus_energy british_gas edf broadband virgin_media electricity "
        "insurance",
    ),
    ("Health", "pharmacy boots superdrug dentist dental optician gym"),
    ("Entertainment", "netflix spotify cinema odeon vue disney steam theatre"),
    ("Shopping", "amazon argos ikea primark zara h&m asos currys john_lewis decathlon"),
    ("Investment", "vanguard trading_212 freetrade moneybox hargreaves_lansdown"),
    ("Charity", "oxfam unicef justgiving cancer_research british_heart red_cross"),
    ("Holiday", "ryanair easyjet british_airways airbnb booking.com expedia hotel"),
)

# Paying one of these off is not new spending if the card's own statement is
# uploaded too.
CARD_ISSUERS = re.compile(
    r"american\s*express|\bamex\b|barclaycard|capital\s*one|\bmbna\b|vanquis"
    r"|credit\s*card",
    re.IGNORECASE,
)


# A saved description is "payee - reference", and suggestions read the payee
# back from it, so a payee must not contain the separator itself.
SEPARATOR = " - "


def plain_payee(payee):
    return payee.replace(SEPARATOR, " ")


def describe(payee, reference):
    return f"{payee}{SEPARATOR}{reference}" if reference else payee


def payee_of(description):
    return description.split(SEPARATOR)[0]


def payee_key(payee):
    """Return the payee with case, spacing and punctuation removed."""
    return re.sub(r"[\W_]", "", payee.casefold())


def group_by_payee(payments):
    """Return lists of payments with the same payee, in order of appearance."""
    groups = {}
    for payment in payments:
        groups.setdefault(payee_key(payment["payee"]), []).append(payment)
    return list(groups.values())


def _keyword_match(payee):
    text = payee.casefold()
    for category, keywords in CATEGORY_KEYWORDS:
        for keyword in keywords.split():
            pattern = r"\b" + re.escape(keyword.replace("_", " "))
            # Short words must match whole: "bolt" is not "Bolton".
            if len(keyword) <= 4:
                pattern += r"\b"
            if re.search(pattern, text):
                return category
    return None


def suggest_category(payee, history):
    """Return the category last used for this payee, else a keyword match.

    history is the user's past expenses, newest first.
    """
    key = payee_key(payee)
    for expense in history:
        saved_payee = payee_of(expense["description"] or "")
        if key and payee_key(saved_payee) == key:
            return expense["category"]
    return _keyword_match(payee)


def is_card_repayment(payee):
    return bool(CARD_ISSUERS.search(payee))
