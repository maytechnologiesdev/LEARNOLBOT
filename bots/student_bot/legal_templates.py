"""Terms of Use and Privacy Notice shown by /terms and /privacy (spec N7 item 2). Pure functions, every dynamic value escaped.

DRAFT TEXT written by the build for the owner to read, edit and approve (N0 exit criterion). It is not legal advice:
have a Nigerian data-protection lawyer review it before launch (NDPA 2023). Keep it true to what the code does."""
from __future__ import annotations

from app.core.messaging import escape_html as esc

NOTICE_VERSION = "2026-11-draft-1"       # bump when the wording changes


def _contact(contact: str) -> str:
    return esc(contact) if contact.strip() else "the MAY TECHNOLOGIES admin account on Telegram"


def privacy_text(contact: str = "") -> str:
    return (
        "<b>Privacy Notice</b>\n\n"
        "<b>Who we are.</b> MAY LEARNOL is run by MAY TECHNOLOGIES (Nigeria).\n\n"
        "<b>What we keep.</b> Your Telegram numeric ID and the username you had when you joined; your level, delivery time and "
        "timezone; the words you were sent; your quiz answers and progress; sentences you send for AI feedback; and, if you "
        "upgrade, your payment reference and subscription dates.\n\n"
        "<b>Why.</b> To run your daily words, quizzes, revision and Pro plan, to keep the service safe, and to fix problems.\n\n"
        "<b>Who sees it.</b> Only MAY TECHNOLOGIES administrators. If you ask for Pro, your Telegram ID and request details are "
        "shared privately with the payment administrator so your payment can be checked. Sentences you send for AI feedback are "
        "processed by Google's Gemini service; we do not send your Telegram ID or username with them. We do not sell your data.\n\n"
        "<b>How long.</b> While your account is active. Payment and audit records are kept for as long as the law requires. "
        "In the MAY LEARNOL groups, your answers, test attempts, statistics and reports are kept for 12 months and then removed; only totals that do not say who answered remain. "
        "Send /report to see your last 30 days, and /deletemydata to have your group records deleted at any time.\n\n"
        "<b>Your rights</b> under the Nigeria Data Protection Act 2023: to ask what we hold, to correct it, to have it deleted, "
        "and to complain to the Nigeria Data Protection Commission. To use them, contact "
        f"{_contact(contact)}.\n\n"
        "If you are under 18, please use MAY LEARNOL with the knowledge of a parent or guardian.\n\n"
        f"<i>Version {NOTICE_VERSION}. See also /terms.</i>"
    )


def terms_text(contact: str = "") -> str:
    return (
        "<b>Terms of Use</b>\n\n"
        "1. MAY LEARNOL helps you learn English vocabulary. It is for your personal learning.\n"
        "2. Words are checked by people before you see them, and AI feedback is automatic, so both can contain mistakes. "
        "Please tell us when you find one.\n"
        "3. <b>Pro.</b> Pro is paid for manually. After an administrator checks your payment you receive a personal activation "
        "code. A code works once, only for your Telegram account, and only for a limited time. Do not share or sell codes. "
        "Use /upgrade to see the current price and how to pay.\n"
        "4. Please do not misuse the bot: no attacks, spam, guessing other people's codes, or sending harmful or unlawful "
        "content. We may suspend accounts that do.\n"
        "5. We may change or pause the service, and we may update these terms. The version is shown below.\n"
        f"6. Questions or payment problems: {_contact(contact)}.\n\n"
        f"<i>Version {NOTICE_VERSION}. See also /privacy.</i>"
    )
