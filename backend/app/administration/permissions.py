"""Permission strings and default roles. Hooks for later phases exist now (N1 deferred note)."""
from __future__ import annotations

SUPER_ADMIN_ROLE = "super_admin"

PERMISSIONS: dict[str, str] = {
    "admin.manage": "Create/disable admins and roles",
    "settings.read": "View system settings",
    "settings.write": "Change system settings",
    "audit.read": "View audit logs",
    "incidents.read": "View incidents",
    "incidents.manage": "Assign, resolve and replay incidents",
    "users.read": "View learner records",
    "users.manage": "Edit learner records",
    "content.review": "Review and publish vocabulary",
    "payments.verify": "Verify bank payments",
    "codes.issue": "Issue activation codes",
    "notifications.send": "Send announcements",
    "analytics.read": "View analytics",
}

# Separation of duties: nobody except Super Admin holds both payments.verify and codes.issue.
DEFAULT_ROLES: dict[str, list[str]] = {
    SUPER_ADMIN_ROLE: list(PERMISSIONS),
    "finance_verifier": ["payments.verify", "users.read"],
    "code_issuer": ["codes.issue", "users.read"],
    "content_manager": ["content.review", "analytics.read"],
}


def super_admin_allowed(role_name: str, telegram_id: int, configured_super_id: int | None) -> bool:
    """The Super Admin role is valid ONLY for the Telegram ID in SUPER_ADMIN_TELEGRAM_ID (N6: the configured ID is the
    authority, checked on every update). Rotating the ID in .env therefore revokes the old owner at once, even though the
    old admin_users row still exists. Fails closed when the setting is empty. Other roles are unaffected."""
    if role_name != SUPER_ADMIN_ROLE:
        return True
    return configured_super_id is not None and telegram_id == configured_super_id
