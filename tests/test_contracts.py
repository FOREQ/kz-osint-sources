"""Офлайн контрактные и инвариантные проверки kz-osint-sources (Shift Left gate).

Запуск:
    python -m unittest tests/test_contracts.py -v

Проверяет без единого сетевого запроса:
1. Целостность реестра SOURCES в mcp/server.py (импорт, сигнатуры, docstrings, без дублей).
2. Бюджеты и полноту режимов full / --compact (<= 28 слотов) / --minimal (2 инструмента, < 2500 Б).
3. Полное покрытие источников в mcp/selfcheck.py (CHECKS + SKIPPED) и наличие README папок.
4. Синхронизацию чисел инструментов и таблицы модулей в README.md, SKILL.md и mcp/server.py.
5. Инварианты приватности (маскирование ИИН и телефонов, отказ от физлиц в КГД, без секретов).
6. Инвариант стиля текста из AGENTS.md (без буквы "е" с точками и без длинного тире).
7. Бюджет холодного старта загрузки инструментов (< 5 секунд, без сети на уровне import).
"""
from __future__ import annotations

import ast
import importlib
import inspect
import json
import os
import re
import subprocess
import sys
import time
import typing
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
MCP_DIR = ROOT / "mcp"
SOURCES_DIR = ROOT / "sources"

if str(MCP_DIR) not in sys.path:
    sys.path.insert(0, str(MCP_DIR))

import selfcheck  # noqa: E402
import server  # noqa: E402

COMPACT_HARD_LIMIT = 28
MINIMAL_SCHEMA_CHAR_LIMIT = 2500
COLD_LOAD_BUDGET_SEC = 5.0

FORBIDDEN_CHARS = ("\u0451", "\u0401", "\u2014")
SECRET_PATTERNS = (
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9]{20,}\b"),
    re.compile(r"""(?:DATA_EGOV_API_KEY|KGD_PORTAL_TOKEN)\s*=\s*["'][A-Za-z0-9_\-]{12,}["']"""),
)


class RegistryContractTests(unittest.TestCase):
    def test_sources_import_docstrings_and_type_hints(self) -> None:
        tools = server.load_tools()
        self.assertGreater(len(tools), 100)

        seen_prefixes: set[str] = set()
        seen_tools: set[str] = set()
        expected_total = 0

        for src in server.SOURCES:
            self.assertNotIn(src.prefix, seen_prefixes, f"Дублирующийся префикс в SOURCES: {src.prefix}")
            seen_prefixes.add(src.prefix)

            mod_path = SOURCES_DIR / src.folder / f"{src.module}.py"
            self.assertTrue(mod_path.exists(), f"Отсутствует файл модуля: {mod_path}")

            readme_path = SOURCES_DIR / src.folder / "README.md"
            self.assertTrue(readme_path.exists(), f"Отсутствует README папки: {readme_path}")

            mod = importlib.import_module(src.module)

            self.assertTrue(src.functions, f"Пустой список functions у {src.module}")
            for func_name in src.functions:
                expected_total += 1
                self.assertTrue(
                    hasattr(mod, func_name),
                    f"Функция {func_name} не найдена в модуле {src.folder}/{src.module}.py",
                )
                fn = getattr(mod, func_name)
                self.assertTrue(callable(fn), f"{src.module}.{func_name} не является вызываемым объектом")
                doc = inspect.getdoc(fn) or ""
                self.assertTrue(
                    len(doc.strip()) >= 10,
                    f"Слишком короткий или пустой docstring у {src.module}.{func_name}",
                )
                # Проверка, что type hints разрешаются без ошибок NameError/TypeError
                hints = typing.get_type_hints(fn)
                self.assertIsInstance(hints, dict)

        for tool_name, wrapper, description, _src in tools:
            self.assertNotIn(tool_name, seen_tools, f"Дублирующееся имя MCP-инструмента: {tool_name}")
            seen_tools.add(tool_name)
            self.assertTrue(callable(wrapper))
            self.assertTrue(description.strip())

        self.assertEqual(len(tools), expected_total)

    def test_compact_mode_budget_and_full_coverage(self) -> None:
        full_tools = server.load_tools()
        compact_tools = server.load_compact_tools()

        self.assertLessEqual(
            len(compact_tools),
            COMPACT_HARD_LIMIT,
            f"--compact превышает бюджет <= {COMPACT_HARD_LIMIT} слотов: получено {len(compact_tools)}",
        )
        names = [name for name, *_ in compact_tools]
        self.assertEqual(len(names), len(set(names)), "Дубли имен групп в --compact")

        # Считаем общее число действий во всех compact-диспетчерах: должно совпадать с full_tools
        total_actions = 0
        for grp, wrapper, _desc, _src in compact_tools:
            act_type = wrapper.__annotations__["action"]
            actions = typing.get_args(act_type)
            self.assertTrue(actions, f"Пустой список action в compact-группе {grp}")
            self.assertEqual(len(actions), len(set(actions)), f"Дубли action в compact-группе {grp}")
            total_actions += len(actions)

        self.assertEqual(
            total_actions,
            len(full_tools),
            f"Потеряны функции при сборке --compact: full={len(full_tools)}, compact_actions={total_actions}",
        )

    def test_minimal_mode_budget_and_catalog_coverage(self) -> None:
        minimal_tools = server.load_minimal_tools()
        self.assertEqual([t[0] for t in minimal_tools], ["kz_catalog", "kz_call"])

        desc_chars = sum(len(t[2]) for t in minimal_tools)
        self.assertLess(
            desc_chars,
            MINIMAL_SCHEMA_CHAR_LIMIT,
            f"Слишком длинное описание --minimal: {desc_chars} символов (лимит {MINIMAL_SCHEMA_CHAR_LIMIT})",
        )

    def test_selfcheck_covers_every_source_prefix(self) -> None:
        by_prefix = {src.prefix: src for src in server.SOURCES}
        covered = set(selfcheck.CHECKS) | set(selfcheck.SKIPPED)
        missing = sorted(set(by_prefix) - covered)
        extra = sorted(covered - set(by_prefix))

        self.assertEqual(missing, [], f"Источники не покрыты в mcp/selfcheck.py (CHECKS/SKIPPED): {missing}")
        self.assertEqual(extra, [], f"Лишние префиксы в mcp/selfcheck.py, отсутствующие в SOURCES: {extra}")

        server.load_tools()
        for prefix, (func_name, kwargs) in selfcheck.CHECKS.items():
            src = by_prefix[prefix]
            self.assertIn(
                func_name,
                src.functions,
                f"selfcheck CHECKS[{prefix!r}] вызывает {func_name!r}, которой нет в SOURCES.functions",
            )
            mod = importlib.import_module(src.module)
            fn = getattr(mod, func_name)
            sig = inspect.signature(fn)
            # Проверяем, что переданные в selfcheck аргументы реально принимаются функцией
            sig.bind(**kwargs)

    def test_every_sources_folder_has_readme_and_all_modules_registered(self) -> None:
        registered = {(src.folder, f"{src.module}.py") for src in server.SOURCES}
        for folder_dir in sorted(p for p in SOURCES_DIR.iterdir() if p.is_dir() and not p.name.startswith("_")):
            self.assertTrue(
                (folder_dir / "README.md").exists(),
                f"Отсутствует README.md в папке {folder_dir.relative_to(ROOT).as_posix()}",
            )
            for py_file in sorted(folder_dir.glob("*.py")):
                if py_file.name.startswith("_"):
                    continue
                self.assertIn(
                    (folder_dir.name, py_file.name),
                    registered,
                    f"Модуль {folder_dir.name}/{py_file.name} не зарегистрирован в mcp/server.py SOURCES",
                )

    def test_docs_and_skill_tool_counts_in_sync(self) -> None:
        n_sources = len(server.SOURCES)
        n_full = len(server.load_tools())
        n_compact = len(server.load_compact_tools())

        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn(
            f"Всего {n_full} инструмента по {n_sources} модулям ({n_compact} тематических инструмента в `--compact`)",
            readme,
            "Числа модулей/инструментов в README.md расходятся с mcp/server.py",
        )
        self.assertIn(f"| `python mcp/server.py` | {n_full} |", readme)
        self.assertIn(f"| `python mcp/server.py --compact` (`KZ_OSINT_COMPACT=1`) | {n_compact} |", readme)

        # Сверяем таблицу модулей в README.md с SOURCES
        table_rows = re.findall(r"^\|\s*`([^`]+\.py)`\s*\|\s*[^|]+\|\s*(\d+)\s*\|", readme, flags=re.M)
        by_readme = {path: int(cnt) for path, cnt in table_rows}
        by_code = {f"{src.folder}/{src.module}.py": len(src.functions) for src in server.SOURCES}
        self.assertEqual(
            by_readme,
            by_code,
            "Таблица модулей и числа функций в README.md не совпадают с mcp/server.py SOURCES",
        )

        skill = (ROOT / "skills" / "kz-factcheck" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn(
            f"все {n_full} функции сгруппированы в **{n_compact} инструмента**",
            skill,
            "Числа функций/инструментов в skills/kz-factcheck/SKILL.md расходятся с mcp/server.py",
        )

        server_src = (MCP_DIR / "server.py").read_text(encoding="utf-8")
        self.assertIn(
            f"всех {n_compact} тематических групп ({n_sources} источника, {n_full} инструмента)",
            server_src,
            "Счетчики в описании kz_catalog в mcp/server.py расходятся с фактическим SOURCES",
        )

    def test_no_unbounded_requests_or_disabled_tls_in_sources(self) -> None:
        missing_timeout: list[str] = []
        disabled_tls: list[str] = []
        http_methods = {"get", "post", "put", "delete", "head", "request"}

        for path in sorted(SOURCES_DIR.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            rel = path.relative_to(ROOT).as_posix()
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                if (
                    isinstance(node.func, ast.Attribute)
                    and node.func.attr in http_methods
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id in {"requests", "_http"}
                ):
                    timeout_kw = next((kw for kw in node.keywords if kw.arg == "timeout"), None)
                    if timeout_kw is None or (
                        isinstance(timeout_kw.value, ast.Constant) and timeout_kw.value.value is None
                    ):
                        missing_timeout.append(f"{rel}:{node.lineno} {node.func.value.id}.{node.func.attr}")
                for kw in node.keywords:
                    if kw.arg == "verify" and isinstance(kw.value, ast.Constant) and kw.value.value is False:
                        disabled_tls.append(f"{rel}:{node.lineno}")

        self.assertEqual(missing_timeout, [], f"Сетевые вызовы без timeout: {missing_timeout}")
        self.assertEqual(disabled_tls, [], f"Отключена проверка TLS (verify=False): {disabled_tls}")

    def test_cold_load_latency_budget(self) -> None:
        probe = (
            "import sys, time; "
            f"sys.path.insert(0, {str(MCP_DIR)!r}); "
            "import server; "
            "t0 = time.perf_counter(); "
            "server.load_tools(); server.load_compact_tools(); server.load_minimal_tools(); "
            "print(f'{time.perf_counter() - t0:.4f}')"
        )
        res = subprocess.run(
            [sys.executable, "-c", probe],
            env={**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"},
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        self.assertEqual(res.returncode, 0, f"Ошибка холодной загрузки в subprocess: {res.stderr}")
        elapsed = float(res.stdout.strip().splitlines()[-1])
        self.assertLess(
            elapsed,
            COLD_LOAD_BUDGET_SEC,
            f"Холодная загрузка инструментов заняла {elapsed:.2f} с (бюджет < {COLD_LOAD_BUDGET_SEC} с)",
        )


class PrivacyAndStyleInvariantTests(unittest.TestCase):
    def test_dialog_mask_personal_hides_iin_and_phones(self) -> None:
        server.load_tools()
        import dialog_egov  # type: ignore  # noqa: PLC0415

        samples = [
            "ИИН заявителя 000101300001, тел. +7 700 000 00 00",
            "Контакты: 8(701)111-22-33 и +77051234567, номер 991231400009.",
            "Перезвоните на 8 777 555 44 33 или 87021112233 по делу 880505300007",
        ]
        for raw in samples:
            masked = dialog_egov.mask_personal(raw)
            self.assertNotRegex(masked, r"\b\d{12}\b", f"Не скрыт 12-значный ИИН: {masked}")
            self.assertNotRegex(
                masked,
                r"(\+?7|8)[\s\-()]*7\d{2}[\s\-()]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}",
                f"Не скрыт телефон: {masked}",
            )
            self.assertIn("[телефон]", masked)

        # Обычные даты и номера законов не должны портиться
        safe = "Приказ от 18.12.2026 N 123 на сумму 45000 тенге"
        self.assertEqual(dialog_egov.mask_personal(safe), safe)

    def test_dialog_page_masks_html_and_rejects_foreign_host(self) -> None:
        server.load_tools()
        import dialog_egov  # type: ignore  # noqa: PLC0415

        with self.assertRaises(ValueError):
            dialog_egov.get_dialog_page("https://example.com/blogs/1")

        fake_html = (
            "<html><body><div class='blog-view-wrapper'>"
            "<p>Вопрос от гражданина, ИИН 000101300001, тел +7 (700) 123-45-67</p>"
            "<div class='answer_comment'>Ответ госоргана по заявке 42.</div>"
            "</div></body></html>"
        )
        fake_resp = mock.Mock(status_code=200, text=fake_html)
        fake_resp.raise_for_status.return_value = None
        fake_sess = mock.Mock()
        fake_sess.get.return_value = fake_resp

        with mock.patch.object(dialog_egov, "_s", return_value=fake_sess):
            text = dialog_egov.get_dialog_page("https://dialog.egov.kz/blogs/all-questions/1")
        self.assertNotIn("000101300001", text)
        self.assertNotIn("123-45-67", text)
        self.assertIn("[ИИН/БИН]", text)
        self.assertIn("[телефон]", text)
        self.assertIn("Ответ госоргана", text)

    def test_kgd_lookup_bin_blocks_individual_taxpayer(self) -> None:
        server.load_tools()
        import kgd  # type: ignore  # noqa: PLC0415

        for person_type in ("FL", "IP"):
            fake_resp = mock.Mock(status_code=200)
            fake_resp.raise_for_status.return_value = None
            fake_resp.json.return_value = [
                {"code": "000101300001", "type": person_type, "name": {"ru": "Частное Лицо"}}
            ]
            with mock.patch.object(kgd.requests, "get", return_value=fake_resp):
                res = kgd.lookup_bin("000101300001")
            self.assertFalse(res["found"], f"kgd.lookup_bin не должен выдавать тип {person_type}")
            self.assertNotIn("name_ru", res)

    def test_no_hardcoded_secrets_in_repo(self) -> None:
        targets = (
            list(ROOT.glob("*.md"))
            + list((ROOT / "mcp").glob("*.py"))
            + list((ROOT / "scripts").glob("*.py"))
            + list((ROOT / "sources").rglob("*.py"))
            + list((ROOT / "tests").glob("*.py"))
            + list((ROOT / "benchmarks").glob("*.py"))
            + list((ROOT / ".github" / "workflows").glob("*.yml"))
        )
        for path in targets:
            text = path.read_text(encoding="utf-8")
            for pat in SECRET_PATTERNS:
                self.assertIsNone(
                    pat.search(text),
                    f"Подозрительный секрет/токен в {path.relative_to(ROOT).as_posix()}",
                )

    def test_agents_text_style_no_yo_no_emdash(self) -> None:
        targets = (
            list(ROOT.glob("*.md"))
            + list((ROOT / "mcp").glob("*.py"))
            + list((ROOT / "scripts").glob("*.py"))
            + list((ROOT / "skills").rglob("*.md"))
            + list((ROOT / ".agents" / "skills").rglob("*.md"))
            + list((ROOT / "sources").rglob("*.py"))
            + list((ROOT / "sources").rglob("*.md"))
            + list((ROOT / "tests").glob("*.py"))
            + [
                ROOT / "benchmarks" / "kz_osint_bench.py",
                ROOT / "benchmarks" / "tasks.json",
                ROOT / "benchmarks" / "README.md",
            ]
            + list((ROOT / ".github" / "workflows").glob("*.yml"))
        )
        violations: list[str] = []
        for path in targets:
            text = path.read_text(encoding="utf-8")
            for ch in FORBIDDEN_CHARS:
                if ch in text:
                    violations.append(f"{path.relative_to(ROOT).as_posix()} (U+{ord(ch):04X})")
        self.assertEqual(
            violations,
            [],
            "Нарушение правила стиля AGENTS.md (без буквы 'е' с точками и без длинного тире): "
            + ", ".join(violations),
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
