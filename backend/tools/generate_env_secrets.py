"""Print every random secret the app needs. Stdlib only.

    python backend/tools/generate_env_secrets.py

Copy each line into .env. Run it again for production so production secrets are never ones you have pasted into
a chat or ticket. NEVER change ACTIVATION_CODE_PEPPER after codes have been issued: every issued code stops working.
"""
import secrets

NAMES = (
    "INTERNAL_SIGNING_SECRET",
    "MASTER_ENCRYPTION_KEY",
    "ACTIVATION_CODE_PEPPER",
    "TELEGRAM_STUDENT_WEBHOOK_SECRET",      # A-Z a-z 0-9 _ -  (1-256 chars): token_urlsafe satisfies this
    "TELEGRAM_ADMIN_WEBHOOK_SECRET",
    "ADMIN_WEB_SESSION_SECRET",
    "POSTGRES_PASSWORD",                    # owner role: used only by the `migrate` service
    "APP_DB_PASSWORD",                      # limited runtime role (scripts/db_roles.sql)
    "REDIS_PASSWORD",
)

if __name__ == "__main__":
    for name in NAMES:
        print(f"{name}={secrets.token_urlsafe(48)}")
    print(f"ADMIN_WEB_INITIAL_PASSWORD={secrets.token_urlsafe(18)}")
