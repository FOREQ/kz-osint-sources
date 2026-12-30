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
        compact_chars = sum(len(d) for _, _, d, _ in server.load_compact_tools())
        self.assertLess(compact_chars, 24000, f"Compact schema слишком раздулась: {compact_chars} chars")

    def test_to_text_prunes_nulls_and_empty_strings_preserving_falsy_semantics(self) -> None:
        sample = {
            "found": False,
            "count": 0,
            "score": 0.0,
            "red_flags": [],
            "errors": {},
            "website": None,
            "tags": "",
            "nested": {"a": 1, "b": None, "c": "", "d": False},
            "items": [{"name": "OK", "extra": None, "note": ""}],
            "rows": [["header", None, ""]],
            "pair": ({"k": 1, "drop": None}, ""),
        }
        snapshot = json.dumps(sample, sort_keys=True)
        parsed = json.loads(server._to_text(sample))
        # Исходный словарь не должен мутироваться
        self.assertEqual(json.dumps(sample, sort_keys=True), snapshot)
        self.assertIs(parsed["found"], False)
        self.assertEqual(parsed["count"], 0)
        self.assertEqual(parsed["score"], 0.0)
        self.assertEqual(parsed["red_flags"], [])
        self.assertEqual(parsed["errors"], {})
        self.assertNotIn("website", parsed)
        self.assertNotIn("tags", parsed)
        self.assertEqual(parsed["nested"], {"a": 1, "d": False})
        self.assertEqual(parsed["items"], [{"name": "OK"}])
        # Позиционные None/'' внутри списков и кортежей сохраняются (таблицы XLSX)
        self.assertEqual(parsed["rows"], [["header", None, ""]])
        self.assertEqual(parsed["pair"], [{"k": 1}, ""])

        # Словарь, где все значения None/'', схлопывается в {} и помечается как пустой ответ в make_tool
        src = next(s for s in server.SOURCES if s.prefix == "kase")

        def all_empty(q: str) -> dict:
            """Тестовая функция с пустыми полями."""
            return {"a": None, "b": ""}

        _, wrap_empty, _ = server.make_tool(src, "all_empty", all_empty)
        res_empty = anyio.run(lambda: wrap_empty(q="test"))
        self.assertIn(server.EMPTY_RESULT, res_empty)

        # Прунинг работает и перед структурным усечением
        big_sparse = [{"id": i, "drop_me": None, "empty_s": "", "val": "X" * 30} for i in range(40)]
        with mock.patch.object(server, "MAX_CHARS", 400):
            truncated_out = server._to_text(big_sparse)
        parsed_trunc = json.loads(truncated_out)
        self.assertTrue(parsed_trunc["_truncated"])
        self.assertNotIn("drop_me", parsed_trunc["items"][0])
        self.assertNotIn("empty_s", parsed_trunc["items"][0])

    def test_format_sig_and_compact_descriptions_quality(self) -> None:
        def sample_fn(req: str, opt_none: str | None = None, opt_empty: str = "", offset: int = 0, raw: bool = False):
            return None

        sig_str = server._format_sig(sample_fn)
        self.assertEqual(sig_str, "(req, opt_none?, opt_empty?, offset=0, raw=False)")

        bad_stubs = {"", "Запрос:", "Запрос", "Параметры:", "Шаги:"}
        compact = server.load_compact_tools()
        by_group = {name: (fn, desc) for name, fn, desc, _ in compact}
        for grp, (_fn, desc) in by_group.items():
            for line in desc.splitlines():
                if line.startswith("- ") and ": " in line:
                    summary = line.split(": ", 1)[1].strip()
                    self.assertNotIn(summary, bad_stubs, f"Сломанное описание в {grp}: {line!r}")
                    self.assertFalse(summary.endswith(":"), f"Обрыв на двоеточии в {grp}: {line!r}")

        # Проверяем, что примечания составных групп не теряют важные статусы доступа
        self.assertIn("без токена", by_group["data_egov"][1])
        self.assertIn("get_kato", by_group["stat"][1])
        self.assertIn("list_rcuts", by_group["stat"][1])

    def test_compact_action_references_in_instructions_and_skill_match_literal_schema(self) -> None:
        import re

        compact_enums: dict[str, set[str]] = {}
        for grp, fn, _desc, _src in server.load_compact_tools():
            ann = fn.__annotations__["action"]
            compact_enums[grp] = set(typing.get_args(ann))

        # 1. Проверяем все явные group(action="...") в SKILL.md
        skill_text = (ROOT / "skills" / "kz-factcheck" / "SKILL.md").read_text(encoding="utf-8")
        for grp, act in re.findall(r'\b([a-z_]+)\(action=["\']([a-z0-9_]+)["\']', skill_text):
            self.assertIn(grp, compact_enums, f"Неизвестная компактная группа {grp!r} в SKILL.md")
            self.assertIn(
                act,
                compact_enums[grp],
                f"Несуществующий action={act!r} для {grp} в SKILL.md; допустимы: {sorted(compact_enums[grp])}",
            )

        # 2. Проверяем все перечисления group(act1, act2, ...) в INSTRUCTIONS
        for grp, args_blob in re.findall(r"\b([a-z_]+)\(([^)\n]+)\)", server.INSTRUCTIONS):
            if grp not in compact_enums or "включая" in args_blob or "action=" in args_blob:
                continue
            for token in re.split(r"[,/]", args_blob):
                act = token.strip().split()[0].strip("'\"")
                if not act or "=" in act or act.startswith("<"):
                    continue
                self.assertIn(
                    act,
                    compact_enums[grp],
                    f"Несуществующий action={act!r} для {grp} в INSTRUCTIONS; допустимы: {sorted(compact_enums[grp])}",
                )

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

    def test_http_keep_alive_session_and_mock_delegation(self) -> None:
        server._ensure_source_paths()
        import _http  # noqa: PLC0415
        import requests  # noqa: PLC0415

        s1 = _http.get_session()
        s2 = _http.get_session()
        self.assertIs(s1, s2, "На одном потоке должна переиспользоваться та же Session")

        other_sessions: list[object] = []

        def worker() -> None:
            other_sessions.append(_http.get_session())

        t = threading.Thread(target=worker)
        t.start()
        t.join(timeout=3.0)
        self.assertEqual(len(other_sessions), 1)
        self.assertIsNot(s1, other_sessions[0], "Разные потоки должны получать изолированные Session")

        fake_resp = mock.Mock(status_code=200)
        with mock.patch.object(requests, "get", return_value=fake_resp) as m_get:
            self.assertTrue(_http.is_mocked(requests, "get"))
            got = _http.get("https://example.kz/test", timeout=5, requests_mod=requests)
        self.assertIs(got, fake_resp)
        m_get.assert_called_once_with("https://example.kz/test", timeout=5)

        # Проверяем делегирование в requests.request, запрет timeout=None и отключение cookies
        with mock.patch.object(requests, "request", return_value=fake_resp) as m_req:
            got2 = _http.get("https://example.kz/test2", timeout=5, requests_mod=requests)
        self.assertIs(got2, fake_resp)
        m_req.assert_called_once_with("GET", "https://example.kz/test2", timeout=5)
        with self.assertRaises(ValueError):
            _http.get("https://example.kz/test3", timeout=None, requests_mod=requests)  # type: ignore[arg-type]
        self.assertEqual(tuple(s1.cookies.get_policy().allowed_domains()), ())

    def test_ardfm_disk_cache_roundtrip_and_mock_bypass(self) -> None:
        import tempfile  # noqa: PLC0415

        server._ensure_source_paths()
        import ardfm  # noqa: PLC0415

        with tempfile.TemporaryDirectory(prefix="kz_ardfm_cache_") as tmp:
            with mock.patch.object(ardfm, "_DISK_CACHE_DIR", Path(tmp)):
                ardfm._CACHE.clear()
                sample = {"title": "Test", "total": 1, "entries": [{"name": "X"}]}
                ardfm._cache_set("unit_test_key", sample, disk=True)
                ardfm._CACHE.clear()
                loaded = ardfm._cache_get("unit_test_key", disk=True)
                self.assertEqual(loaded, sample)

                # TTL=0 и поврежденный JSON безопасно игнорируются
                with mock.patch.object(ardfm, "_DISK_CACHE_TTL", 0.0):
                    ardfm._CACHE.clear()
                    self.assertIsNone(ardfm._cache_get("unit_test_key", disk=True))
                ardfm._disk_cache_path("unit_test_key").write_text("{corrupt", encoding="utf-8")
                ardfm._CACHE.clear()
                self.assertIsNone(ardfm._cache_get("unit_test_key", disk=True))

                # Переменная KZ_OSINT_ARDFM_DISK_CACHE=0 отключает дисковый кэш
                with mock.patch.dict(os.environ, {"KZ_OSINT_ARDFM_DISK_CACHE": "0"}):
                    self.assertFalse(ardfm._disk_cache_enabled())

                # При подмене requests.get дисковый кэш должен автоматически обходиться
                with mock.patch.object(ardfm.requests, "get"):
                    ardfm._CACHE.clear()
                    self.assertIsNone(ardfm._cache_get("unit_test_key", disk=True))

    def test_dfo_download_file_closes_response_and_company_reports_order(self) -> None:
        import tempfile  # noqa: PLC0415

        server._ensure_source_paths()
        import dfo_opi  # noqa: PLC0415

        # 1. download_file всегда закрывает response даже при raise_for_status
        bad_resp = mock.Mock()
        bad_resp.raise_for_status.side_effect = RuntimeError("HTTP 500")
        with mock.patch.object(dfo_opi.requests, "get", return_value=bad_resp):
            with tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(RuntimeError):
                    dfo_opi.download_file("https://opi.dfo.kz/file.pdf", tmp)
        bad_resp.close.assert_called_once()

        # 2. company_reports сохраняет порядок типов и не мутирует исходные словари
        orig_types = [
            {"PluginId": "A", "ReportsCount": 1},
            {"PluginId": "B", "ReportsCount": 2},
        ]
        with (
            mock.patch.object(dfo_opi, "find_company", return_value=[{"object_id": "123"}]),
            mock.patch.object(dfo_opi, "get_report_types", return_value=orig_types),
            mock.patch.object(dfo_opi, "get_reports", side_effect=lambda oid, pid: [{"ReportId": pid}]),
        ):
            out = dfo_opi.company_reports("941240000193")
        self.assertEqual([t["PluginId"] for t in out["report_types"]], ["A", "B"])
        self.assertEqual(out["report_types"][0]["reports"], [{"ReportId": "A"}])
        self.assertNotIn("reports", orig_types[0])

    def test_eqazyna_get_state_org_parallel_survives_partial_group_error(self) -> None:
        server._ensure_source_paths()
        import eqazyna  # noqa: PLC0415

        fake_profile = {
            "bin": "000740000728",
            "name": "АО Тест",
            "registry": {"capital": 1000, "gosParticipation": 100},
            "finance": [{"year": 2025, "revenue": 100, "profit": 10, "assets": 500}],
        }

        def fake_html(url: str, params=None) -> str:
            grp = (params or {}).get("Group")
            if grp == "capital":
                raise eqazyna.requests.ConnectionError("transient")
            if grp == "links":
                return '<button data-url="Kind=Subordinated"><span class="goc-count">1</span></button>'
            if (params or {}).get("Kind") == "Subordinated":
                return '<div class="goc-tree-i"><a href="/ru/object/card/12345/view">Дочка</a><span class="goc-mono">990140000001</span></div>'
            return '<dl class="goc-kv"><dt>БИН</dt><dd>000740000728</dd></dl>'

        with (
            mock.patch.object(eqazyna, "_get_json", return_value=fake_profile),
            mock.patch.object(eqazyna, "_get_html", side_effect=fake_html),
        ):
            res = eqazyna.get_state_org("310049881270000000")
        self.assertEqual(res["bin"], "000740000728")
        self.assertEqual(res["governance"]["subordinates_count"], 1)
        self.assertEqual(len(res["governance"]["subordinates"]), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
