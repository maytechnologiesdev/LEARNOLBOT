"""Seed permissions, default roles and the Super Admin from configuration."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.administration.audit import audit
from app.administration.permissions import DEFAULT_ROLES, PERMISSIONS, SUPER_ADMIN_ROLE, super_admin_allowed
from app.database.models import AdminPermission, AdminRole, AdminUser


def seed_rbac(session: Session) -> None:
    """Idempotent: safe to run on every startup."""
    perms = {p.code: p for p in session.scalars(select(AdminPermission))}
    for code, desc in PERMISSIONS.items():
        if code not in perms:
            perms[code] = AdminPermission(code=code, description=desc)
            session.add(perms[code])
    session.flush()
    roles = {r.name: r for r in session.scalars(select(AdminRole))}
    for name, codes in DEFAULT_ROLES.items():
        role = roles.get(name) or AdminRole(name=name)
        if name not in roles:
            session.add(role)
            roles[name] = role
        role.permissions = [perms[c] for c in codes]
    session.flush()


def seed_super_admin(session: Session, telegram_id: int | None) -> AdminUser | None:
    if telegram_id is None:
        return None
    seed_rbac(session)
    role = session.scalar(select(AdminRole).where(AdminRole.name == SUPER_ADMIN_ROLE))
    existing = session.scalar(select(AdminUser).where(AdminUser.telegram_id == telegram_id))
    if existing:
        return existing
    user = AdminUser(telegram_id=telegram_id, display_name="Super Admin", role_id=role.id)
    session.add(user)
    session.flush()
    audit(session, "system", "admin.seed_super_admin", f"admin:{telegram_id}", None, {"role": SUPER_ADMIN_ROLE})
    return user


def admin_has_permission(session: Session, telegram_id: int, permission: str) -> bool:
    user = session.scalar(select(AdminUser).where(AdminUser.telegram_id == telegram_id, AdminUser.is_active.is_(True)))
    return bool(user and any(p.code == permission for p in user.role.permissions))


def load_actor(session: Session, telegram_id: int, configured_super_id: int | None = None, *, enforce_config: bool = False):
    """Telegram admin -> Actor (permissions from the role). None when not an active admin.
    With enforce_config=True (the admin bot) a Super Admin row only counts if it matches SUPER_ADMIN_TELEGRAM_ID."""
    from app.subscriptions.rules import Actor

    user = session.scalar(select(AdminUser).where(AdminUser.telegram_id == telegram_id, AdminUser.is_active.is_(True)))
    if user is None:
        return None
    if enforce_config and not super_admin_allowed(user.role.name, telegram_id, configured_super_id):
        return None
    return Actor(id=f"admin:{telegram_id}", permissions=frozenset(p.code for p in user.role.permissions),
                 is_super=user.role.name == SUPER_ADMIN_ROLE)
