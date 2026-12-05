"""Parsing of admin-bot command arguments. Pure (no Telegram, no database), so every rule is unit-tested."""
from __future__ import annotations

import re
from datetime import date

from app.core.errors import ValidationFailure
from app.subscriptions import money, rules

_BOOL_TRUE = {"on", "true", "yes", "1", "enable", "enabled"}
_BOOL_FALSE = {"off", "false", "no", "0", "disable", "disabled"}
REFERENCE_PREFIX_RE = re.compile(r"^ML-\d{4}-\d{6}$")


def args_of(text: str | None) -> list[str]:
    parts = (text or "").split()
    return parts[1:] if parts else []


def parse_reference(raw: str) -> str:
    ref = (raw or "").strip().upper()
    if not REFERENCE_PREFIX_RE.match(ref):
        raise ValidationFailure("A payment reference looks like ML-2026-000001.")
    return ref


def parse_verify(text: str, today: date) -> tuple[str, str, int, date]:
    """'/verify ML-2026-000001 BANKREF 500 [2026-11-03]' -> (reference, bank_reference, amount_kobo, paid_on)."""
    args = args_of(text)
    usage = "Use: /verify <reference> <bank reference> <amount in naira> [date YYYY-MM-DD]\nExample: /verify ML-2026-000001 FT26307ABC123 500"
    if len(args) < 3 or len(args) > 4:
        raise ValidationFailure(usage)
    reference = parse_reference(args[0])
    bank_reference = rules.normalize_bank_reference(args[1])
    amount = money.naira_to_kobo(args[2].replace(",", "").lstrip("₦"))
    paid_on = today
    if len(args) == 4:
        try:
            paid_on = date.fromisoformat(args[3])
        except ValueError:
            raise ValidationFailure("The date must look like 2026-11-03.") from None
    return reference, bank_reference, amount, paid_on


def parse_bool(raw: str) -> bool:
    value = raw.strip().lower()
    if value in _BOOL_TRUE:
        return True
    if value in _BOOL_FALSE:
        return False
    raise ValidationFailure("Use on or off.")


def parse_setting_value(value_type: str, raw: str):
    """Text typed by the admin -> the typed value for SettingsService.set (which validates again)."""
    raw = raw.strip()
    try:
        if value_type == "bool":
            return parse_bool(raw)
        if value_type == "int":
            return int(raw)
        if value_type == "float":
            return float(raw)
        if value_type == "str":
            return raw
    except ValueError:
        raise ValidationFailure(f"That setting needs a {value_type} value.") from None
    raise ValidationFailure("That setting is a structured value; it cannot be changed from the bot.")


def parse_set(text: str) -> tuple[str, str]:
    parts = (text or "").split(maxsplit=2)
    if len(parts) < 3:
        raise ValidationFailure("Use: /set <setting> <value>   (see /system for the list)")
    return parts[1].strip().lower(), parts[2].strip()


def parse_logs_args(text: str) -> tuple[str, str | None]:
    """'/logs' -> ('audit', None); '/logs audit payment' -> ('audit', 'payment'); '/logs system' -> ('system', None)."""
    args = args_of(text)
    kinds = ("audit", "system", "jobs")
    if not args:
        return "audit", None
    first = args[0].lower()
    if first in kinds:
        return first, (args[1].lower() if len(args) > 1 else None)
    return "audit", first                                             # '/logs payment' filters the audit log


def parse_months(raw: str) -> int:
    if not raw.isdigit() or not 1 <= int(raw) <= 24:
        raise ValidationFailure("Months must be a number from 1 to 24.")
    return int(raw)
