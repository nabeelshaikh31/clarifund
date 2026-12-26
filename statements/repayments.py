"""Suggest which expense an incoming amount might be paying back."""

import re

# Words too common to show that two payees are the same merchant.
COMMON_WORDS = {
    "bank",
    "card",
    "faster",
    "from",
    "international",
    "limited",
    "london",
    "online",
    "payment",
    "received",
    "sent",
    "thank",
    "transfer",
}


def _words(text):
    return set(re.findall(r"[a-z]{4,}", text.casefold())) - COMMON_WORDS


def suggest_targets(payee, pence, candidates, limit=3):
    """Return the values of the likeliest candidates, best first.

    Each candidate has a value, payee, amount and outstanding (in pence).
    A shared merchant name ranks first, then the same amount, then a half,
    third or quarter of the expense to the nearest penny.
    """
    if not pence:
        return []

    ranked = []
    for position, candidate in enumerate(candidates):
        if candidate["outstanding"] <= 0:
            continue
        if _words(payee) & _words(candidate["payee"]):
            rank = 0
        elif pence == candidate["outstanding"]:
            rank = 1
        # Within half a penny of the exact share.
        elif any(abs(pence * n - candidate["amount"]) * 2 <= n for n in (2, 3, 4)):
            rank = 2
        else:
            continue
        ranked.append((rank, position, candidate["value"]))

    return [value for _, _, value in sorted(ranked)[:limit]]
