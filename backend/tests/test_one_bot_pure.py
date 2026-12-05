"""One bot (learners, channel, group and administrators) with the owner recognised by username. Stdlib only.
Run: python tests/_mini_runner.py tests.test_one_bot_pure   (from backend/, PYTHONPATH=.:..)"""
import ast
import re
from pathlib import Path

from app.administration import owner_rules as O
from bots.admin_bot.permissions import CALLBACK_PERMISSIONS, COMMAND_PERMISSIONS, required_permission
from bots.admin_bot.routing import classify, command_of, is_admin_callback, is_admin_command_text

ROOT = Path(__file__).resolve().parent.parent.parent
OWNER, STRANGER = 111, 222


def decide(telegram_id=OWNER, username="MayOwner", private=True, configured_id=None, configured_username="@MayOwner", bound_id=None):
    return O.decide(telegram_id=telegram_id, username=username, private=private, configured_id=configured_id, configured_username=configured_username, bound_id=bound_id)


# ---------------------------------------------------------------- the owner is named by username and bound by ID
def test_usernames_are_normalised_and_anything_that_cannot_be_a_telegram_username_matches_nobody():
    assert O.normalise_username(" @MayOwner ") == "mayowner" and O.normalise_username("may_owner1") == "may_owner1"
    for bad in ("", None, "@", "ab", "has space", "x" * 33, "bad-dash", "@@@@@@"):
        assert O.normalise_username(bad) == "", bad


def test_the_first_private_message_from_the_named_username_binds_the_owner():
    assert decide().action == "bind"
    assert decide(username="MAYOWNER").action == "bind" and decide(username="@mayowner").action == "bind"      # case and @ do not matter


def test_nobody_else_binds_and_a_group_message_never_binds():
    assert decide(telegram_id=STRANGER, username="someone_else").action == "none"
    assert decide(username=None).action == "none"                                                              # no username at all
    assert decide(private=False).action == "none"
    assert decide(configured_username="").action == "none" and decide(configured_username="ab").action == "none"   # nothing configured: nobody


def test_once_bound_only_the_numeric_id_decides_never_the_username():
    assert decide(bound_id=OWNER).action == "owner"
    assert decide(bound_id=OWNER, username="a_new_username").action == "owner"                                 # the owner renamed themselves: still the owner
    assert decide(bound_id=OWNER, username=None).action == "owner"
    taken = decide(telegram_id=STRANGER, bound_id=OWNER)                                                        # someone else took the old username
    assert taken.action == "none" and taken.why == "username_held_by_another_account"
    assert decide(telegram_id=STRANGER, username="x_unrelated", bound_id=OWNER).why == ""                      # an unrelated stranger is simply not the owner


def test_the_configured_id_is_the_authority_and_the_username_is_then_not_consulted():
    assert decide(configured_id=OWNER).action == "owner"
    assert decide(telegram_id=STRANGER, configured_id=OWNER).action == "none"                                   # even with the owner's username
    assert decide(telegram_id=STRANGER, username="MayOwner", configured_id=OWNER, bound_id=None).action == "none"
    assert decide(configured_id=OWNER, bound_id=STRANGER).action == "owner"                                     # a stale bound row never overrides the configured ID


# ---------------------------------------------------------------- what is administration and what is a learner update
def _student_commands() -> set[str]:
    src = (ROOT / "bots/student_bot/dispatcher.py").read_text()
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "COMMANDS" for t in node.targets):
            return {elt.elts[0].value for elt in node.value.elts}
    raise AssertionError("COMMANDS not found")


def test_a_command_a_learner_has_is_never_administration_even_for_the_owner():
    learner = _student_commands() | {"start", "help", "word", "channel"}
    assert {"start", "help", "word"} <= learner
    for c in learner - {"channel"}:
        assert c not in COMMAND_PERMISSIONS, c
        assert not classify(f"/{c} now", None, False), c
    assert classify("/stats", None, False) and classify("/stats@MayBot x", None, False) and classify("/vocab", None, False) and classify("/admin", None, False)
    assert command_of("/Stats@MayBot x") == "stats" and command_of("hello") == "" and command_of("/") == ""


def test_admin_buttons_are_administration_and_learner_buttons_are_not():
    assert classify(None, "rv:a:1", False) and classify(None, "pv:h:1", False) and classify(None, "ad:stats", False)
    for learner_button in ("pl:go", "pq:3:1", "m:menu", "s:t", "up:go", "w:1", "qs:q", "qa:1", "as:a:5:1", "ts:a:5:1", "dl:y"):
        assert not classify(None, learner_button, False), learner_button
        assert not is_admin_callback(learner_button)


def test_plain_text_is_administration_only_while_an_admin_flow_waits_for_it():
    assert not classify("a sentence a learner wrote", None, False)
    assert classify("because the bank rejected it", None, True)
    assert classify("/cancel", None, True) and not classify("/quiz", None, True)                              # a command is judged by its name, flow or not


def test_a_learner_typing_an_admin_command_is_recognised_as_probing_and_never_as_admin_by_itself():
    assert is_admin_command_text("/broadcast hello") and is_admin_command_text("/users") and not is_admin_command_text("/word") and not is_admin_command_text("hi")
    assert required_permission("/vocab", None) == "content.review" and required_permission("/word", None) == "admin.manage"      # /word is no admin command any more


def test_admin_and_learner_callback_prefixes_and_commands_do_not_collide():
    student = set()
    for f in (ROOT / "bots/student_bot").glob("*.py"):
        text = f.read_text()
        student |= set(re.findall(r'startswith\("([a-z]{1,3}):"\)', text)) | set(re.findall(r'F\.data == "([a-z]{1,3})(?::[a-z]+)?"', text))
        student |= set(re.findall(r'in_\(\{"([a-z]{1,3}):', text))
    for f, name in (("assign_rules", "CB"), ("test_rules", "CB"), ("report_rules", "DELETE_CB")):
        m = re.search(rf'^{name} = "([a-z]+)"', (ROOT / f"backend/app/cm/{f}.py").read_text(), re.M)
        student.add(m.group(1))
    assert {"pl", "pq", "m", "s", "up", "as", "ts", "dl"} <= student
    assert not (student & set(CALLBACK_PERMISSIONS)), student & set(CALLBACK_PERMISSIONS)
    admin_cmds = set()
    for f in (ROOT / "bots/admin_bot").glob("*handlers.py"):
        admin_cmds |= {c.strip().strip('"') for m in re.findall(r"Command\(([^)]*)\)", f.read_text()) for c in m.split(",")}
    learner_cmds = set()
    for f in (ROOT / "bots/student_bot").glob("*.py"):
        learner_cmds |= {c.strip().strip('"') for m in re.findall(r"Command\(([^)]*)\)", f.read_text()) for c in m.split(",")}
    assert admin_cmds and not (admin_cmds & (learner_cmds - {"channel"})), admin_cmds & learner_cmds       # /channel is the one admin command that lives in the learner package


def test_every_admin_command_in_the_permission_table_has_a_handler():
    handlers = "\n".join((ROOT / "bots/admin_bot" / n).read_text() for n in ("handlers.py", "ops_handlers.py", "billing_handlers.py"))
    for command in COMMAND_PERMISSIONS:
        assert f'"{command}"' in handlers or f'startswith("/{command}")' in handlers, command       # /import is a file caption, not a Command()


# ---------------------------------------------------------------- wiring (read as source: aiogram and the database are not installed here)
def test_the_dispatcher_mounts_the_admin_routers_behind_the_guard_before_the_learner_routers():
    d = (ROOT / "bots/student_bot/dispatcher.py").read_text()
    assert "guard(billing_router, ops_router, admin_vocab_router)" in d
    order = [d.index(x) for x in ("include_router(group_router)", "include_router(channel_admin_router)", "include_router(billing_router)", "include_router(ops_router)",
                                  "include_router(admin_vocab_router)", "include_router(legal_router)", "include_router(router)")]
    assert order == sorted(order)
    assert "telegram_admin_bot_token" not in d
    a = (ROOT / "bots/student_bot/admin_access.py").read_text()
    assert "observer.filter(IsAdminUpdate())" in a and "observer.middleware(AdminPermissionMiddleware())" in a and "r.callback_query" in a and "r.message" in a


def test_the_student_middleware_bypasses_learner_gates_only_for_administration_and_never_answers_a_prober():
    m = (ROOT / "bots/student_bot/middleware.py").read_text()
    assert "if not admin_update:" in m and m.index("if not admin_update:") < m.index("maintenance_mode") < m.index("is_suspended")
    assert "ident = await access.identify(session, user)" in m and "t.OWNER_BOUND" in m
    assert "admin_actor=ident.actor" in m and "admin_update=admin_update" in m
    a = (ROOT / "bots/student_bot/admin_access.py").read_text()
    assert "chat.type" not in a and "private=True" in a                       # the middleware only calls identify() for private chats; binding is private-only
    assert "owner_mod.bind_owner" in a and "await session.commit()" in a.split("if ident.bound_now:")[1]


def test_alerts_go_to_the_resolved_owner_through_the_one_bot_and_nothing_is_counted_when_nobody_is_bound():
    t = (ROOT / "backend/app/subscriptions/tasks.py").read_text()
    assert "resolve_owner_id(s)" in t and "owner_id is None" in t and "send_text(owner_id," in t and "telegram_admin_bot_token" not in t
    assert "bots.admin_bot.dispatcher" not in t


def test_every_place_that_decides_who_the_owner_is_uses_the_one_resolver():
    store = (ROOT / "backend/app/cm/store.py").read_text()
    assert "resolve_owner_id" in store.split("def role_for")[1].split("def set_admin")[0]
    assert "get_settings().super_admin_telegram_id" not in store
    assert "enforce_config=True" in (ROOT / "bots/student_bot/admin_access.py").read_text()


def test_the_second_bot_is_gone_and_its_leftovers_cannot_be_used_by_accident():
    assert not (ROOT / "bots/admin_bot/dispatcher.py").exists() and not (ROOT / "bots/admin_bot/middleware.py").exists()
    sw = (ROOT / "bots/set_webhook.py").read_text()
    assert "--retire-admin" in sw and "admin_main" not in sw and "/telegram/admin/webhook" not in sw
    main = (ROOT / "backend/app/main.py").read_text()
    assert "shutdown_admin_runtime" not in main and "owner_not_configured" in main
    for f in list((ROOT / "backend/app").rglob("*.py")) + list((ROOT / "bots").rglob("*.py")):
        assert "get_admin_runtime" not in f.read_text() or f.name == "test_one_bot_pure.py", f


def test_the_owner_table_matches_its_model_and_migration_0018():
    mig = (ROOT / "backend/alembic/versions/0018_bot_owner.py").read_text()
    mod = (ROOT / "backend/app/database/models/owner_models.py").read_text()
    assert 'revision = "0018"' in mig and 'down_revision = "0017"' in mig and "DROP TABLE IF EXISTS bot_owner" in mig
    assert "CHECK (id = 1)" in mig and 'CheckConstraint("id = 1", name="single_row")' in mod
    for col in ("telegram_id", "username", "bound_at"):
        assert f"    {col}: Mapped" in mod and f"        {col} " in mig
    assert "owner_models import" in (ROOT / "backend/app/database/models/__init__.py").read_text()
    cfg = (ROOT / "backend/app/core/config.py").read_text()
    assert 'owner_telegram_username: str = ""' in cfg


def test_the_owner_binding_is_race_safe_audited_and_makes_a_super_admin():
    src = (ROOT / "backend/app/administration/owner.py").read_text()
    body = src.split("def bind_owner")[1].split("def reset_owner")[0]
    assert "on_conflict_do_nothing" in body and "seed_super_admin" in body and '"admin.owner_bound"' in body and "inserted is None" in body
    assert '"admin.owner_reset"' in src.split("def reset_owner")[1]
