"""Money helpers. Amounts are stored as integer KOBO (N1 = 100 kobo); people only ever see naira. Stdlib only."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from app.core.errors import ValidationFailure

NAIRA = "\u20a6"
MAX_PRICE_NAIRA = 1_000_000


def naira_to_kobo(value: str | int | float | Decimal) -> int:
    """'500' / '1,250.50' / '\u20a6500' -> kobo. Rejects negatives, NaN and more than two decimal places."""
    text = str(value).strip().upper().replace(",", "").replace(NAIRA, "").replace("NGN", "")
    if text.startswith("N") and not text.startswith("NAN"):
        text = text[1:]
    try:
        amount = Decimal(text)
    except InvalidOperation:
        raise ValidationFailure("Enter the amount in naira, for example 500.") from None
    if not amount.is_finite() or amount < 0:
        raise ValidationFailure("Enter a valid amount in naira.")
    kobo = amount * 100
    if kobo != kobo.to_integral_value():
        raise ValidationFailure("Use at most two decimal places.")
    return int(kobo)


def validate_price_kobo(kobo: int) -> int:
    if kobo < 100 or kobo > MAX_PRICE_NAIRA * 100:
        raise ValidationFailure(f"The price must be between {NAIRA}1 and {NAIRA}{MAX_PRICE_NAIRA:,}.")
    return kobo


def naira_plain(kobo: int) -> str:
    """50000 -> '500', 125050 -> '1250.50' (for form fields)."""
    whole, rem = divmod(int(kobo), 100)
    return str(whole) if rem == 0 else f"{whole}.{rem:02d}"


def format_naira(kobo: int) -> str:
    """50000 -> '\u20a6500', 125050 -> '\u20a61,250.50'."""
    whole, rem = divmod(int(kobo), 100)
    return f"{NAIRA}{whole:,}" if rem == 0 else f"{NAIRA}{whole:,}.{rem:02d}"
