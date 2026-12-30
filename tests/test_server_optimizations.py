"""Офлайн-тесты оптимизаций MCP-сервера (протокол, эргономика LLM, токены, надежность, скорость).

Запуск:
    python -m unittest tests/test_server_optimizations.py -v
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import threading
import time
import typing
import unittest
from pathlib import Path
from unittest import mock

import anyio
import requests

ROOT = Path(__file__).resolve().parent.parent
MCP_DIR = ROOT / "mcp"
if str(MCP_DIR) not in sys.path:
    sys.path.insert(0, str(MCP_DIR))

import server  # noqa: E402


class ProtocolAndDoctorTests(unittest.TestCase):
    def test_tool_annotations_across_modes(self) -> None:
        # Проверяем, что build_server проставляет ToolAnnotations в compact, minimal и full
        for mode_label, args in (("compact", ["--compact"]), ("minimal", ["--minimal"]), ("full", [])):
            proc = subprocess.Popen(
                [sys.executable, str(MCP_DIR / "server.py"), *args],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
            )
            try:
                assert proc.stdin is not None and proc.stdout is not None
                proc.stdin.write(json.dumps({
                    "jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                               "clientInfo": {"name": "ann-test", "version": "1.0"}},
                }) + "\n")
                proc.stdin.flush()
                self.assertEqual(json.loads(proc.stdout.readline()).get("id"), 1)
                proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
                proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}) + "\n")
                proc.stdin.flush()
                tools = json.loads(proc.stdout.readline())["result"]["tools"]
                by_name = {t["name"]: t for t in tools}

                if mode_label == "compact":
                    kase_ann = by_name["kase"].get("annotations") or {}
                    zan_ann = by_name["zan"].get("annotations") or {}
                    self.assertTrue(kase_ann.get("readOnlyHint"))
                    self.assertFalse(kase_ann.get("destructiveHint"))
                    self.assertTrue(kase_ann.get("idempotentHint"))
                    self.assertFalse(zan_ann.get("readOnlyHint"))
                    self.assertFalse(zan_ann.get("destructiveHint"))
                elif mode_label == "minimal":
                    cat_ann = by_name["kz_catalog"].get("annotations") or {}
                    call_ann = by_name["kz_call"].get("annotations") or {}
                    self.assertTrue(cat_ann.get("readOnlyHint"))
                    self.assertFalse(cat_ann.get("openWorldHint"))
                    self.assertFalse(call_ann.get("readOnlyHint"))
                else:
                    find_ann = by_name["zan_find_npa"].get("annotations") or {}
                    full_ann = by_name["zan_get_npa_full_text"].get("annotations") or {}
                    kase_ann = by_name["kase_find_issuer"].get("annotations") or {}
                    self.assertTrue(find_ann.get("readOnlyHint"))
                    self.assertFalse(find_ann.get("openWorldHint"))
                    self.assertFalse(full_ann.get("readOnlyHint"))
                    self.assertTrue(kase_ann.get("readOnlyHint"))
                    self.assertTrue(kase_ann.get("openWorldHint"))
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                for s in (proc.stdin, proc.stdout, proc.stderr):
                    if s is not None:
                        s.close()

    def test_doctor_cli_outputs_valid_json_without_leaking_secrets(self) -> None:
        secret = "SUPER_SECRET_TOKEN_VALUE_987654"
        env = {
            **os.environ,
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
            "DATA_EGOV_API_KEY": secret,
        }
        res = subprocess.run(
            [sys.executable, str(MCP_DIR / "server.py"), "--doctor"],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertNotIn(secret, res.stdout)
        data = json.loads(res.stdout)
        self.assertTrue(data["env"]["DATA_EGOV_API_KEY_set"])
        self.assertEqual(data["sources_count"], len(server.SOURCES))
        self.assertEqual(data["modes"]["compact"]["tools"], len(server.load_compact_tools()))
        self.assertLessEqual(data["modes"]["compact"]["tools"], 28)
        self.assertEqual(data["modes"]["minimal"]["tools"], 2)


class ErgonomicsAndTruncationTests(unittest.TestCase):
    def test_type_coercion_preserves_leading_zero_strings(self) -> None:
        # int / float / bool / list
        self.assertEqual(server._coerce_value("148575", int), 148575)
        self.assertEqual(server._coerce_value("148575", typing.Optional[int]), 148575)
        self.assertAlmostEqual(server._coerce_value("43,2382", float), 43.2382)
        self.assertIs(server._coerce_value("true", bool), True)
        self.assertIs(server._coerce_value("да", bool), True)
        self.assertIs(server._coerce_value("нет", bool), False)
        self.assertEqual(server._coerce_value('["ЗАК", "ПРИК"]', list[str]), ["ЗАК", "ПРИК"])
        self.assertEqual(server._coerce_value('["ЗАК", "ПРИК"]', list[str] | str | None), ["ЗАК", "ПРИК"])
        self.assertEqual(server._coerce_value("ЗАК", list[str]), ["ЗАК"])
        # Ведущие нули в БИН / int | str НЕ должны теряться
        self.assertEqual(server._coerce_value("000740000728", str), "000740000728")
        self.assertEqual(server._coerce_value("000740000728", int | str), "000740000728")

    def test_trim_doc_cuts_on_word_boundary(self) -> None:
        text = "Поиск проектов и заключений комплексной госэкспертизы по названию объекта"
        trimmed = server._trim_doc(text, limit=40)
        self.assertLessEqual(len(trimmed), 40)
        self.assertTrue(trimmed.endswith("..."))
        self.assertNotIn("комплексн...", trimmed)

    def test_fuzzy_hints_in_compact_and_minimal(self) -> None:
        compact = {name: fn for name, fn, *_ in server.load_compact_tools()}
        with self.assertRaises(server.ToolFailure) as ctx1:
            anyio.run(lambda: compact["zan"](action="find_np"))
        self.assertIn("find_npa", str(ctx1.exception))

        minimal = {name: fn for name, fn, *_ in server.load_minimal_tools()}
        with self.assertRaises(server.ToolFailure) as ctx2:
            anyio.run(lambda: minimal["kz_call"](tool="zan_find_np"))
        self.assertIn("zan_find_npa", str(ctx2.exception))

    def test_structured_json_truncation_keeps_valid_json(self) -> None:
        big_list = [{"id": i, "title": f"Запись номер {i} с длинным описанием объекта"} for i in range(100)]
        with mock.patch.object(server, "MAX_CHARS", 400):
            out_list = server._to_text(big_list)
        self.assertLessEqual(len(out_list), 400)
        parsed_list = json.loads(out_list)
        self.assertTrue(parsed_list["_truncated"])
        self.assertEqual(parsed_list["_total"], 100)
        self.assertEqual(parsed_list["_shown"], len(parsed_list["items"]))
        self.assertGreater(parsed_list["_shown"], 0)

        big_dict = {"query": "test", "total": 100, "items": big_list}
        with mock.patch.object(server, "MAX_CHARS", 450):
            out_dict = server._to_text(big_dict)
        self.assertLessEqual(len(out_dict), 450)
        parsed_dict = json.loads(out_dict)
        self.assertTrue(parsed_dict["_truncated"])
        self.assertEqual(parsed_dict["_truncated_field"], "items")
        self.assertEqual(parsed_dict["_total"], 100)
        self.assertEqual(parsed_dict["_shown"], len(parsed_dict["items"]))
        self.assertGreater(parsed_dict["_shown"], 0)

        # Регрессия: если даже 1-й элемент больше MAX_CHARS, не отдаем пустой items=[], а делаем текстовый fallback
        huge_single = [{"id": 1, "blob": "X" * 1000}]
        with mock.patch.object(server, "MAX_CHARS", 300):
            out_huge = server._to_text(huge_single)
        self.assertIn("Ответ обрезан: показано 300 из", out_huge)
        self.assertIn("XXXX", out_huge)


class ReliabilityCacheAndLazyTests(unittest.TestCase):
    def setUp(self) -> None:
        server.clear_cache()
        self.src = next(s for s in server.SOURCES if s.prefix == "kase")

    def tearDown(self) -> None:
        server.clear_cache()

    def test_transient_503_retries_once_but_404_and_ssl_do_not(self) -> None:
        calls = {"n": 0}

        def flaky_503(query: str) -> dict:
            """Функция с временной ошибкой 503."""
            calls["n"] += 1
            if calls["n"] == 1:
                resp = mock.Mock(status_code=503)
                raise requests.exceptions.HTTPError("503", response=resp)
            return {"ok": True, "query": query}

        _, wrap_503, _ = server.make_tool(self.src, "flaky_503", flaky_503)
        with mock.patch.object(server, "RETRY_COUNT", 1), mock.patch.object(server, "RETRY_BACKOFF", 0.01):
            res = anyio.run(lambda: wrap_503(query="KZTK"))
        self.assertEqual(calls["n"], 2)
        self.assertIn('"ok":true', res)

        # 404 и SSLError НЕ должны ретраиться
        for exc_factory in (
            lambda: requests.exceptions.HTTPError("404", response=mock.Mock(status_code=404)),
            lambda: requests.exceptions.SSLError("bad cert"),
        ):
            cnt = {"n": 0}

            def fail_fn(query: str) -> dict:
                """Функция с нетранзиентной ошибкой."""
                cnt["n"] += 1
                raise exc_factory()

            _, wrap_fail, _ = server.make_tool(self.src, "fail_fn", fail_fn)
            with mock.patch.object(server, "RETRY_COUNT", 2), mock.patch.object(server, "RETRY_BACKOFF", 0.01):
                with self.assertRaises(server.ToolFailure):
                    anyio.run(lambda: wrap_fail(query="KZTK"))
            self.assertEqual(cnt["n"], 1)

    def test_ttl_cache_coalescing_and_debug_log(self) -> None:
        calls = {"n": 0}

        def slow_ro(query: str) -> dict:
            """Медленный read-only запрос."""
            calls["n"] += 1
            time.sleep(0.05)
            return {"query": query, "count": calls["n"]}

        _, wrap_ro, _ = server.make_tool(self.src, "slow_ro", slow_ro)

        async def run_parallel() -> tuple[str, str, str]:
            out: list[str] = []

            async def worker():
                out.append(await wrap_ro(query="HSBK"))

            async with anyio.create_task_group() as tg:
                tg.start_soon(worker)
                tg.start_soon(worker)
            # Третий вызов уже идет из TTL-кэша
            third = await wrap_ro(query="HSBK")
            return out[0], out[1], third

        stderr_buf = io.StringIO()
        with mock.patch.dict(os.environ, {"KZ_OSINT_DEBUG": "1"}), \
             mock.patch.object(server, "CACHE_TTL", 60.0), \
             contextlib.redirect_stderr(stderr_buf):
            r1, r2, r3 = anyio.run(run_parallel)

        self.assertEqual(calls["n"], 1, "Параллельные и повторный вызовы должны схлопнуться в 1 запрос")
        self.assertEqual(r1, r2)
        self.assertEqual(r2, r3)

        log_lines = [json.loads(ln) for ln in stderr_buf.getvalue().splitlines() if ln.strip()]
        self.assertGreaterEqual(len(log_lines), 3)
        self.assertTrue(any(entry.get("cache_hit") is True for entry in log_lines))

    def test_write_calls_and_empty_results_are_never_cached(self) -> None:
        calls = {"n": 0}

        def save_fn(query: str, save_to: str | None = None) -> dict:
            """Функция с опциональным save_to."""
            calls["n"] += 1
            return {"n": calls["n"]}

        _, wrap_save, _ = server.make_tool(self.src, "save_fn", save_fn)
        with mock.patch.object(server, "CACHE_TTL", 60.0):
            r1 = anyio.run(lambda: wrap_save(query="x", save_to="/tmp/a.txt"))
            r2 = anyio.run(lambda: wrap_save(query="x", save_to="/tmp/a.txt"))
        self.assertEqual(calls["n"], 2)
        self.assertNotEqual(r1, r2)

        empty_calls = {"n": 0}

        def empty_fn(query: str) -> list:
            """Функция с пустым ответом."""
            empty_calls["n"] += 1
            return []

        _, wrap_empty, _ = server.make_tool(self.src, "empty_fn", empty_fn)
        with mock.patch.object(server, "CACHE_TTL", 60.0):
            anyio.run(lambda: wrap_empty(query="none"))
            anyio.run(lambda: wrap_empty(query="none"))
        self.assertEqual(empty_calls["n"], 2, "Пустые ответы не должны кэшироваться")

    def test_coalescing_recovers_on_leader_error_and_isolates_event_loops(self) -> None:
        # 1. Leader падает с ошибкой: из двух оставшихся waiters ровно один становится новым leader (итого 2 вызова)
        calls = {"n": 0}

        def fail_once_then_ok(query: str) -> dict:
            """Первая попытка падает, вторая успешна."""
            calls["n"] += 1
            time.sleep(0.04)
            if calls["n"] == 1:
                raise ValueError("first attempt failed")
            return {"ok": True, "n": calls["n"]}

        _, wrap_flaky, _ = server.make_tool(self.src, "fail_once_then_ok", fail_once_then_ok)

        async def run_three() -> tuple[int, list[str]]:
            errors = 0
            results: list[str] = []

            async def worker():
                nonlocal errors
                try:
                    results.append(await wrap_flaky(query="COALESCE"))
                except server.ToolFailure:
                    errors += 1

            async with anyio.create_task_group() as tg:
                tg.start_soon(worker)
                tg.start_soon(worker)
                tg.start_soon(worker)
            return errors, results

        with mock.patch.object(server, "CACHE_TTL", 60.0), mock.patch.object(server, "RETRY_COUNT", 0):
            err_cnt, ok_list = anyio.run(run_three)
        self.assertEqual(err_cnt, 1)
        self.assertEqual(len(ok_list), 2)
        self.assertEqual(calls["n"], 2, "После падения leader оставшиеся 2 задачи должны схлопнуться в 1 повторный вызов")

        # 2. Два разных потока со своими event loop не должны зависать в deadlock
        def slow_loop_fn(query: str) -> dict:
            """Запрос из разных потоков."""
            time.sleep(0.06)
            return {"q": query}

        _, wrap_loops, _ = server.make_tool(self.src, "slow_loop_fn", slow_loop_fn)
        thread_results: list[str] = []

        def run_in_thread() -> None:
            with mock.patch.object(server, "CACHE_TTL", 60.0):
                thread_results.append(anyio.run(lambda: wrap_loops(query="THREADS")))

        t1 = threading.Thread(target=run_in_thread)
        t2 = threading.Thread(target=run_in_thread)
        t1.start()
        t2.start()
        t1.join(timeout=3.0)
        t2.join(timeout=3.0)
        self.assertFalse(t1.is_alive(), "Поток 1 завис")
        self.assertFalse(t2.is_alive(), "Поток 2 завис (deadlock между разными event loops)")
        self.assertEqual(len(thread_results), 2)

    def test_minimal_mode_is_truly_lazy_in_fresh_process(self) -> None:
        probe = (
            "import anyio, json, sys; "
            f"sys.path.insert(0, {str(MCP_DIR)!r}); "
            "import server; "
            "tools = {n: fn for n, fn, *_ in server.load_minimal_tools()}; "
            "cat = anyio.run(lambda: tools['kz_catalog']('')); "
            "loaded = [m for m in ('openpyxl', 'pyproj', 'bs4', 'kgd', 'developers_kz', 'truststore') if m in sys.modules]; "
            "print(json.dumps({'has_developers': 'developers' in cat, 'loaded': loaded}))"
        )
        res = subprocess.run(
            [sys.executable, "-c", probe],
            env={**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"},
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        info = json.loads(res.stdout.strip().splitlines()[-1])
        self.assertTrue(info["has_developers"])
        self.assertEqual(info["loaded"], [], f"--minimal не должен грузить тяжелые модули на старте: {info['loaded']}")

    def test_selfcheck_enables_truststore_before_calls(self) -> None:
        import selfcheck

        called: list[str] = []
        with (
            mock.patch.object(server, "_ensure_truststore", side_effect=lambda: called.append("truststore")),
            mock.patch.object(server, "load_tools", side_effect=lambda: called.append("load_tools")),
            mock.patch.object(selfcheck, "CHECKS", {}),
            mock.patch.object(selfcheck, "SKIPPED", {}),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            rc = selfcheck.main([])
        self.assertEqual(rc, 0)
        self.assertEqual(called, ["truststore", "load_tools"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
