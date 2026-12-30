"""Единая быстрая оффлайн-проверка репозитория (Shift Left gate).

Запуск из корня репозитория:
    python scripts/verify.py

Выполняет без сетевых запросов:
1. Компиляцию всех .py файлов (py_compile).
2. Проверку --list во всех 3 режимах MCP-сервера (full, --compact, --minimal) и замер бюджетов.
3. Полный прогон tests/ через unittest discover.
"""
from __future__ import annotations

import json
import os
import py_compile
import subprocess
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")


def _step(title: str) -> None:
    print(f"\n=== {title} ===")


def check_py_compile() -> None:
    _step("1. py_compile")
    files: list[Path] = []
    for folder in ("mcp", "sources", "scripts", "tests", "benchmarks"):
        base = ROOT / folder
        if base.exists():
            files.extend(sorted(p for p in base.rglob("*.py") if "runs" not in p.parts))
    for path in files:
        py_compile.compile(str(path), doraise=True)
    print(f"OK: скомпилировано {len(files)} файлов Python.")


def check_server_modes() -> None:
    _step("2. MCP server --list и бюджеты режимов")
    sys.path.insert(0, str(ROOT / "mcp"))
    import server  # noqa: PLC0415

    t0 = time.perf_counter()
    full_tools = server.load_tools()
    compact_tools = server.load_compact_tools()
    minimal_tools = server.load_minimal_tools()
    load_sec = time.perf_counter() - t0

    minimal_desc = sum(len(t[2]) for t in minimal_tools)
    compact_desc = sum(len(t[2]) for t in compact_tools)
    full_desc = sum(len(t[2]) for t in full_tools)
    print(
        f"Загрузка за {load_sec:.2f} с | "
        f"sources={len(server.SOURCES)} | "
        f"full={len(full_tools)} ({full_desc} chars) | "
        f"compact={len(compact_tools)} ({compact_desc} chars) | "
        f"minimal={len(minimal_tools)} ({minimal_desc} chars)"
    )

    child_env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    for extra_args in ([], ["--compact"], ["--minimal"]):
        cmd = [sys.executable, str(ROOT / "mcp" / "server.py"), *extra_args, "--list"]
        res = subprocess.run(cmd, env=child_env, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if res.returncode != 0:
            raise RuntimeError(f"Команда {' '.join(cmd)} завершилась с кодом {res.returncode}:\n{res.stderr}")
        last_line = next((ln for ln in reversed(res.stdout.splitlines()) if ln.strip()), "")
        mode = extra_args[0] if extra_args else "--full"
        print(f"OK {mode:10} -> {last_line}")


def run_tests() -> None:
    _step("3. Офлайн-тесты (unittest discover -s tests)")
    suite = unittest.defaultTestLoader.discover(start_dir=str(ROOT / "tests"), pattern="test_*.py")
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    if not result.wasSuccessful():
        raise SystemExit(1)


def main() -> int:
    started = time.perf_counter()
    check_py_compile()
    check_server_modes()
    run_tests()
    summary = {
        "status": "PASS",
        "elapsed_sec": round(time.perf_counter() - started, 2),
    }
    print("\n=== Итог verify.py ===")
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
