"""Автономный раннер тестов без pytest (на случай недоступности pypi).

Запуск:  python tests/run_tests.py
Тот же набор проверок, что и pytest; conftest.py готовит окружение.
"""
import importlib
import sys
import traceback
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

sys.path.insert(0, str(Path(__file__).resolve().parent))
import conftest  # noqa: E402,F401  (выставляет env и пути)

MODULES = ["test_aggregator", "test_store", "test_app"]

passed = failed = 0
for mname in MODULES:
    mod = importlib.import_module(mname)
    for fn in sorted(dir(mod)):
        if fn.startswith("test_"):
            try:
                getattr(mod, fn)()
                print(f"PASS  {mname}.{fn}")
                passed += 1
            except Exception as e:  # noqa: BLE001
                failed += 1
                print(f"FAIL  {mname}.{fn}  ->  {e!r}")
                traceback.print_exc()

print(f"\n=== {passed} passed, {failed} failed ===")
sys.exit(1 if failed else 0)
