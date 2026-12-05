"""Web admin accounts (sync Session): seed, authenticate, change password."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.administration.audit import audit
from app.administration.permissions import DEFAULT_ROLES, SUPER_ADMIN_ROLE
from app.admin_web import security
from app.core.errors import ValidationFailure
from app.core.logging import get_logger
from app.database.models import AdminWebAccount
from app.subscriptions.rules import Actor

log = get_logger("admin_web")


norm = security.norm_username


def seed_web_admin(session: Session, username: str, initial_password: str) -> None:
    """Create the Super Admin web account once. An existing account is never touched (so a restart cannot reset it)."""
    name = norm(username)
    if not name or session.scalar(select(AdminWebAccount.id).where(AdminWebAccount.username == name)) is not None:
        return
    if not initial_password:
        log.error("admin_web_no_account", extra={"detail": "set ADMIN_WEB_INITIAL_PASSWORD once to create the admin login"})
        return
    security.validate_new_password(initial_password)
    session.add(AdminWebAccount(username=name, password_hash=security.hash_password(initial_password), role_name=SUPER_ADMIN_ROLE))
    session.flush()
    audit(session, "system", "admin_web.account_created", name)


def actor_for(account: AdminWebAccount) -> Actor:
    perms = frozenset(DEFAULT_ROLES.get(account.role_name, []))
    return Actor(id=f"web:{account.username}", permissions=perms, is_super=account.role_name == SUPER_ADMIN_ROLE)


def authenticate(session: Session, username: str, password: str, now: datetime | None = None) -> AdminWebAccount | None:
    """None on ANY failure (same answer for wrong user, wrong password, inactive or locked)."""
    now = now or datetime.now(timezone.utc)
    acct = session.scalar(select(AdminWebAccount).where(AdminWebAccount.username == norm(username)).with_for_update())
    ok = security.verify_password(acct.password_hash if acct else None, password or "")
    if acct is None or not acct.is_active:
        return None
    if security.login_locked(acct.locked_until, now):
        return None
    if not ok:
        acct.failed_logins, acct.locked_until = security.after_failed_login(acct.failed_logins, now)
        if acct.locked_until:
            audit(session, "system", "admin_web.login_locked", acct.username)
        return None
    acct.failed_logins, acct.locked_until, acct.last_login_at = 0, None, now
    audit(session, f"web:{acct.username}", "admin_web.login", acct.username)
    return acct


def change_password(session: Session, account: AdminWebAccount, current: str, new: str, confirm: str) -> None:
    if not security.verify_password(account.password_hash, current):
        raise ValidationFailure("Your current password is not correct.")
    if new != confirm:
        raise ValidationFailure("The new passwords do not match.")
    security.validate_new_password(new)
    account.password_hash = security.hash_password(new)
    account.session_version += 1          # signs every other session out
    audit(session, f"web:{account.username}", "admin_web.password_change", account.username)
