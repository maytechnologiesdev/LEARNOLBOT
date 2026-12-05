"""N5 tests that need PostgreSQL (TEST_DATABASE_URL_SYNC). Written with the code; NOT run in the build sandbox (no Postgres).

Covers the phase's DB-level exit criteria: end-to-end /upgrade -> verify -> issue -> /activate, every failure path,
concurrency, uniqueness, rate limiting, expiry and "plaintext codes never in the database".
"""
import threading
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, text

from app.activation.service import ActivationService
from app.core.config import get_settings
from app.core.errors import ValidationFailure
from app.core.settings_service import SettingsService
from app.database.models import (ActivationAttempt, ActivationCode, ActivationLockout, AdminNotification, PaymentRequest, Subscription,
                                 SubscriptionEvent, User)
from app.payments.service import PaymentService
from app.subscriptions.codes import hash_code
from app.subscriptions.rules import Actor
from app.subscriptions.service import SubscriptionService, seed_billing

pytestmark = pytest.mark.db
SUPER = Actor("web:MAYTECHNOLOGIES", frozenset(), True)
VERIFIER = Actor("admin:1", frozenset({"payments.verify", "codes.issue"}))
ISSUER = Actor("admin:2", frozenset({"codes.issue"}))
TODAY = datetime.now(timezone.utc).date()


@pytest.fixture
def s(factory):
    with factory() as session:
        SettingsService(session).ensure_defaults()
        seed_billing(session)
        session.commit()
        yield session


def _learner(s, tg=1001):
    u = User(telegram_id=tg, username_snapshot=f"u{tg}")
    s.add(u)
    s.flush()
    return u


def _verified(s, tg=1001, bank="TRX000001"):
    _learner(s, tg)
    req, _ = PaymentService(s).create_request(tg)
    PaymentService(s).verify(VERIFIER, req.id, bank_reference=bank, amount_kobo=req.amount_kobo, paid_on=TODAY)
    return req


def test_end_to_end_upgrade_to_pro(s):
    req = _verified(s)
    assert req.reference.startswith("ML-") and req.amount_kobo == 50000 and req.months == 3
    issued = ActivationService(s).issue(SUPER, req.id)
    res = ActivationService(s).activate(1001, issued.plaintext)
    assert res.outcome == "ok" and SubscriptionService(s).is_pro(1001)
    assert s.get(PaymentRequest, req.id).status == "activated"
    assert ActivationService(s).activate(1001, issued.plaintext).outcome == "failed"      # one-time


def test_upgrade_is_idempotent_and_price_is_snapshotted(s):
    _learner(s)
    a, created = PaymentService(s).create_request(1001)
    b, again = PaymentService(s).create_request(1001)
    assert created and not again and a.id == b.id
    SubscriptionService(s).set_price(SUPER, "750")
    assert s.get(PaymentRequest, a.id).amount_kobo == 50000                                  # old request keeps its price
    assert SubscriptionService(s).pro_plan().price_kobo == 75000


def test_new_request_notifies_admin(s):
    _learner(s)
    PaymentService(s).create_request(1001)
    assert s.scalar(select(AdminNotification).where(AdminNotification.kind == "payment_request")) is not None


def test_code_cannot_be_issued_before_verification(s):
    _learner(s)
    req, _ = PaymentService(s).create_request(1001)
    with pytest.raises(ValidationFailure):
        ActivationService(s).issue(SUPER, req.id)
    assert s.scalar(select(ActivationCode.id)) is None


def test_duplicate_bank_reference_refused(s):
    _verified(s, 1001, "TRX000001")
    _learner(s, 1002)
    req2, _ = PaymentService(s).create_request(1002)
    with pytest.raises(ValidationFailure):
        PaymentService(s).verify(VERIFIER, req2.id, bank_reference="trx000001", amount_kobo=50000, paid_on=TODAY)


def test_separation_of_duties(s):
    req = _verified(s)
    with pytest.raises(ValidationFailure):
        ActivationService(s).issue(VERIFIER, req.id)
    assert ActivationService(s).issue(ISSUER, req.id).plaintext
    SettingsService(s).set("separation_of_duties", False, "test")
    assert ActivationService(s).issue(VERIFIER, req.id).reissued


def test_code_only_for_the_right_learner_and_within_48_hours(s):
    req = _verified(s)
    _learner(s, 2002)
    code = ActivationService(s).issue(SUPER, req.id).plaintext
    assert ActivationService(s).activate(2002, code).outcome == "failed"
    late = datetime.now(timezone.utc) + timedelta(hours=49)
    assert ActivationService(s).activate(1001, code, now=late).outcome == "failed"
    assert ActivationService(s).activate(1001, code).outcome == "ok"                          # failed tries did not consume it


def test_reissue_revokes_the_old_code(s):
    req = _verified(s)
    first = ActivationService(s).issue(SUPER, req.id).plaintext
    second = ActivationService(s).issue(SUPER, req.id)
    assert second.reissued and ActivationService(s).activate(1001, first).outcome == "failed"
    assert ActivationService(s).activate(1001, second.plaintext).outcome == "ok"


def test_brute_force_locks_alerts_admin_and_is_logged_without_the_code(s):
    req = _verified(s)
    good = ActivationService(s).issue(SUPER, req.id).plaintext
    outcomes = [ActivationService(s).activate(1001, f"OLAAAA{i:04d}"[:10].replace("0", "2").replace("1", "3")).outcome for i in range(5)]
    assert outcomes[:4] == ["failed"] * 4 and outcomes[4] == "locked"
    assert ActivationService(s).activate(1001, good).outcome == "locked"                      # even the RIGHT code is refused while locked
    lock = s.scalar(select(ActivationLockout))
    assert lock.status == "open" and lock.failed_count == 5
    alert = s.scalar(select(AdminNotification).where(AdminNotification.kind == "code_limit"))
    assert alert is not None and alert.ref_id == str(lock.id)
    assert len(s.scalars(select(AdminNotification).where(AdminNotification.kind == "code_limit")).all()) == 1   # one alert, not one per attempt
    cols = " ".join(c.name for c in ActivationAttempt.__table__.columns)
    assert "code" not in cols


def test_admin_reset_lets_the_learner_try_again(s):
    req = _verified(s)
    good = ActivationService(s).issue(SUPER, req.id).plaintext
    for _ in range(5):
        ActivationService(s).activate(1001, "OLBBBBBBBB")
    lock = s.scalar(select(ActivationLockout))
    ActivationService(s).reset_lockout(SUPER, lock.id, "student contacted support")
    assert s.get(ActivationLockout, lock.id).status == "reset"
    assert ActivationService(s).activate(1001, good).outcome == "ok"
    with pytest.raises(ValidationFailure):
        ActivationService(s).reset_lockout(SUPER, lock.id)                                    # already reset


def test_limit_is_settings_driven(s):
    _verified(s)
    SettingsService(s).set("activation_max_failed_attempts", 2, "test")
    assert ActivationService(s).activate(1001, "OLBBBBBBBB").outcome == "failed"
    assert ActivationService(s).activate(1001, "OLBBBBBBBB").outcome == "locked"


def test_failed_activation_does_not_consume_the_code_when_a_step_blows_up(factory, s, monkeypatch):
    req = _verified(s)
    code = ActivationService(s).issue(SUPER, req.id).plaintext
    s.commit()

    def boom(*a, **k):
        raise RuntimeError("simulated failure inside the activation transaction")
    monkeypatch.setattr(SubscriptionService, "apply_months", boom)
    with factory() as s2:
        with pytest.raises(RuntimeError):
            ActivationService(s2).activate(1001, code)
        s2.rollback()
    with factory() as s3:
        row = s3.scalar(select(ActivationCode))
        assert row.status == "issued" and s3.scalar(select(Subscription.id)) is None


def test_concurrent_activations_of_one_code_succeed_once(factory, s):
    req = _verified(s)
    code = ActivationService(s).issue(SUPER, req.id).plaintext
    s.commit()
    results, barrier = [], threading.Barrier(4)

    def run():
        with factory() as session:
            barrier.wait()
            try:
                results.append(ActivationService(session).activate(1001, code).outcome)
                session.commit()
            except Exception:  # noqa: BLE001 a loser may fail on a lock/unique conflict; that is also "did not succeed"
                session.rollback()
                results.append("error")
    threads = [threading.Thread(target=run) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count("ok") == 1
    with factory() as check:
        assert len(check.scalars(select(Subscription)).all()) == 1


def test_stacking_extends_and_expiry_keeps_history(s):
    _learner(s)
    sub1 = SubscriptionService(s).manual_grant(SUPER, 1001, 3, "launch pilot cohort")
    first = sub1.expires_at
    sub2 = SubscriptionService(s).manual_grant(SUPER, 1001, 3, "second grant for test")
    assert sub2.id == sub1.id and sub2.expires_at > first
    later = sub2.expires_at + timedelta(seconds=1)
    assert SubscriptionService(s).expire_due(later) and SubscriptionService(s).expire_due(later) == []      # idempotent
    assert not SubscriptionService(s).is_pro(1001, later)
    assert s.scalar(select(SubscriptionEvent).where(SubscriptionEvent.event_type == "expired")) is not None
    assert s.scalar(select(Subscription).where(Subscription.status == "expired")) is not None             # history kept


def test_manual_grant_needs_super_admin_and_a_reason(s):
    _learner(s)
    with pytest.raises(ValidationFailure):
        SubscriptionService(s).manual_grant(VERIFIER, 1001, 3, "a perfectly good reason")
    with pytest.raises(ValidationFailure):
        SubscriptionService(s).manual_grant(SUPER, 1001, 3, "")


def test_plaintext_codes_never_in_the_database(s):
    req = _verified(s)
    code = ActivationService(s).issue(SUPER, req.id).plaintext
    s.flush()
    tables = s.execute(text("SELECT table_name, column_name FROM information_schema.columns WHERE table_schema='public' "
                            "AND data_type IN ('text','character varying','jsonb')")).all()
    for table, col in tables:
        hit = s.execute(text(f'SELECT 1 FROM "{table}" WHERE "{col}"::text ILIKE :p LIMIT 1'), {"p": f"%{code}%"}).first()
        assert hit is None, f"plaintext code found in {table}.{col}"
    assert s.scalar(select(ActivationCode.code_hash)) == hash_code(get_settings().activation_code_pepper, code)


def test_audit_entries_for_each_privileged_action(s):
    req = _verified(s)
    ActivationService(s).issue(SUPER, req.id)
    actions = {r[0] for r in s.execute(text("SELECT action FROM admin_audit_logs"))}
    assert {"payment.request_created", "payment.verify", "code.issue"} <= actions
