"""Static guard (no DB needed): migration 0001 builds some tables from the live models with create_all.
A table built that way must never be altered by a later migration, because it already has the new
columns on a fresh database ("column already exists"). This is how 0004 and 0006 once broke."""
import ast
import re
from pathlib import Path

VERSIONS = Path(__file__).resolve().parent.parent / "alembic" / "versions"


def _model_built_tables() -> set[str]:
    tree = ast.parse((VERSIONS / "0001_foundation.py").read_text())
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "_N1_MODEL_TABLES" for t in node.targets):
            return {e.value for e in node.value.elts}
    raise AssertionError("_N1_MODEL_TABLES not found")


def test_no_later_migration_alters_a_model_built_table():
    frozen = _model_built_tables()
    assert frozen, "expected 0001 to build some tables from the models"
    for path in sorted(VERSIONS.glob("*.py")):
        if path.name.startswith("0001"):
            continue
        src = path.read_text()
        for node in ast.walk(ast.parse(src)):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", "") in ("add_column", "create_index", "alter_column", "drop_column"):
                a = node.args[0] if node.args else None
                table = a.value if isinstance(a, ast.Constant) else None
                if getattr(node.func, "attr", "") == "create_index" and len(node.args) > 1 and isinstance(node.args[1], ast.Constant):
                    table = node.args[1].value
                assert table not in frozen, f"{path.name} alters {table}, which 0001 builds from the live models"
        for table in re.findall(r"ALTER TABLE\s+(\w+)", src, flags=re.I):
            assert table not in frozen, f"{path.name} runs ALTER TABLE {table}, which 0001 builds from the live models"


def test_incident_tables_are_written_out_explicitly_in_0001():
    tree = ast.parse((VERSIONS / "0001_foundation.py").read_text())
    literals = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)}   # comments excluded
    assert {"incidents", "incident_events"} <= literals
    assert not {"last_alerted_at", "user_message", "update_kind"} & literals   # later columns stay out of 0001
