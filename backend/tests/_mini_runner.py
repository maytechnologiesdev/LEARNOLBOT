"""Minimal pytest stand-in so stdlib-only tests can run where pytest is not installed."""
import asyncio
import importlib
import inspect
import sys
import traceback
failed = 0; total = 0
for name in sys.argv[1:]:
    mod = importlib.import_module(name)
    for fn_name in sorted(n for n in dir(mod) if n.startswith("test_")):
        total += 1
        try:
            fn = getattr(mod, fn_name)
            asyncio.run(fn()) if inspect.iscoroutinefunction(fn) else fn()
        except Exception:
            failed += 1
            print("FAIL", name, fn_name); traceback.print_exc()
print(f"{total - failed}/{total} passed")
sys.exit(1 if failed else 0)
