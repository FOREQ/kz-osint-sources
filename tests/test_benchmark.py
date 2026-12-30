"""Офлайн-тесты бенчмарка и Blinded Skill A/B Eval (benchmarks/kz_osint_bench.py).

Запуск:
    python -m unittest tests/test_benchmark.py -v

Без сети и без вызовов LLM проверяет:
1. Схему benchmarks/tasks.json (20 core + 8 extended задач, уникальные ID, валидные грейдеры).
2. Все 8 новых грейдеров extended-набора на позитивных, состязательных негативных ответах
   и fallback-сценариях при сбое эталона.
3. Изоляцию CODEX_HOME / HOME (Grok) / .agents (Antigravity) без утечки auth.json в workdir.
4. Статистические функции (wilson_ci, mcnemar_exact_p, paired_permutation_p, cluster_bootstrap_ci).
5. Blinded Skill A/B Eval: resolve_skill_spec, детерминированный interleaved график,
   все исходы decide_skill_eval (SHIP / DROP / INCONCLUSIVE), генерацию отчета и CLI --analyze --skill-eval-gate.
"""
from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BENCH_DIR = ROOT / "benchmarks"
if str(BENCH_DIR) not in sys.path:
    sys.path.insert(0, str(BENCH_DIR))

import kz_osint_bench as bench  # noqa: E402


class TasksSchemaTests(unittest.TestCase):
    def test_tasks_json_schema_suites_and_graders(self) -> None:
        tasks = json.loads((BENCH_DIR / "tasks.json").read_text(encoding="utf-8"))
        self.assertEqual(len(tasks), 28)

        ids = [t["id"] for t in tasks]
        self.assertEqual(len(ids), len(set(ids)), "Дублирующиеся ID задач в benchmarks/tasks.json")

        core = [t for t in tasks if t.get("suite") == "core"]
        ext = [t for t in tasks if t.get("suite") == "extended"]
        self.assertEqual(len(core), 20, "Набор core должен сохранять ровно 20 исходных задач")
        self.assertEqual(len(ext), 8, "Набор extended должен содержать 8 задач по новым модулям")

        for t in tasks:
            self.assertIn(t.get("suite"), ("core", "extended"))
            self.assertTrue(t.get("category"))
            self.assertTrue(t.get("prompt"))
            self.assertIn(
                t.get("grader"),
                bench.SUPPORTED_GRADERS,
                f"Неизвестный grader у задачи {t['id']}: {t.get('grader')}",
            )
            low_p = t["prompt"].lower()
            self.assertNotIn("mcp", low_p, f"Промпт {t['id']} не должен упоминать MCP")


class ExtendedGradersTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="kz_osint_bench_grader_")
        self.wdir = Path(self.tmp.name)
        self.refs = {
            "dev_fortis": {
                "items": [{
                    "name": 'ЖК "FORTIS"',
                    "developer_bin": "190540012345",
                    "authorized_bin": "210340054321",
                    "authority": "Гарантия КЖК",
                }]
            },
            "dev_blacklist": {
                "count": 2,
                "republic_blacklist_art12_1": [
                    {"developer_name": "ТОО ПроблемСтрой", "developer_bin": "111222333444"},
                    {"developer_name": "ТОО Долгострой Инвест", "developer_bin": "555666777888"},
                ],
            },
            "kgd_kztk": {
                "lookup": {"found": True, "bin": "941240000193", "name_ru": 'АО "Казахтелеком"'},
                "false_deals": {"bin": "941240000193", "has_false_deals": False, "count": 0, "records": []},
            },
            "eqazyna_nitec": {
                "capital": {"state_share_pct": 100},
                "governance": {"ogu": {"name": "Министерство цифрового развития и аэрокосмической промышленности РК"}},
            },
            "aifc_solidcore": [
                {"bin": "230840900123", "name": "Solidcore Resources plc", "status": "Active"}
            ],
            "govkz_minfin": {
                "slug": "minfin",
                "bin": "980240000981",
            },
            "enbek_astana": {
                "total_ads": 40,
                "median": 450000,
                "avg": 480000,
            },
            "stat_rcuts": [
                {"id": 101, "name": "01.12.2026"},
            ],
        }

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_all_extended_graders_pass_and_reject_adversarial_answers(self) -> None:
        cases = [
            (
                "dev_fortis",
                ["ЖК FORTIS в Астане: застройщик ТОО Тест, БИН 190540012345, тип защиты: Гарантия КЖК."],
                [
                    "Не удалось найти информацию о застройщике FORTIS.",
                    "ЖК FORTIS в Астане, застройщик ТОО Тест, БИН 999999999999, Гарантия КЖК.",
                ],
            ),
            (
                "dev_blacklist",
                ["В республиканском реестре недобросовестных застройщиков по ст. 12-1 сейчас 2 записи, например ТОО ПроблемСтрой (БИН 111222333444)."],
                [
                    "По ст. 12-1 в реестре сейчас 500 записей, например ТОО ПроблемСтрой.",
                    "По ст. 12-1 в реестре сейчас 2 записи, названия неизвестны.",
                ],
            ),
            (
                "comp_kgd_kztk",
                [
                    "По данным КГД: АО «Казахтелеком», сделки без фактического выполнения работ не числятся (0 записей).",
                    "АО Казахтелеком (БИН 941240000193): фиктивных сделок нет.",
                ],
                [
                    "АО Казахтелеком (БИН 941240000193): найдено 5 фиктивных сделок!",
                    "АО Казахтелеком (БИН 941240000193) оказывает услуги интернет-доступа.",
                ],
            ),
            (
                "comp_eqazyna_nitec",
                ["АО НИТ: доля государства 100%, ОГУ - Министерство цифрового развития РК."],
                ["Доля государства 50%, ОГУ неизвестен."],
            ),
            (
                "comp_aifc_solidcore",
                [
                    "Solidcore Resources plc зарегистрирована в МФЦА, БИН 230840900123.",
                    "В реестре МФЦА найдена Solidcore Resources plc.",
                ],
                [
                    "Компания Solidcore не зарегистрирована в МФЦА (AIFC), БИН неизвестен.",
                    "Solidcore упоминается в МФЦА, но БИН и полное название неизвестны.",
                ],
            ),
            (
                "law_govkz_minfin",
                ["Раздел Минфина на gov.kz имеет slug minfin, БИН ведомства: 980240000981."],
                ["Раздел называется minfin, но БИН неверный: 111111111111."],
            ),
            (
                "econ_enbek_astana",
                [
                    "На enbek.kz найдено 42 вакансии программиста в Астане, медианная зарплата около 460 000 тенге.",
                    "В Астане 38 вакансий, средняя зарплата 450 тыс. тенге.",
                ],
                ["Найдено 2000 вакансий, зарплата 50 000 тенге."],
            ),
            (
                "stat_kato_astana",
                [
                    "Последний срез СБР БНС РК от 01.12.2026; официальный код КАТО г. Астана: 710000000.",
                    "Срез за декабрь 2026 года, КАТО Астаны 710000000.",
                ],
                [
                    "В 2026 году код КАТО Астаны 710000000, но дату среза я не знаю (возможно 01.01.2026).",
                    "Код КАТО Астаны: 750000000, срез 01.12.2026.",
                ],
            ),
        ]
        for grader, good_list, bad_list in cases:
            for good_ans in good_list:
                ok_good, note_good = bench.grade_task({"grader": grader}, good_ans, self.wdir, self.refs)
                self.assertTrue(ok_good, f"Грейдер {grader} должен принять ответ: {good_ans!r} ({note_good})")
            for bad_ans in bad_list:
                ok_bad, note_bad = bench.grade_task({"grader": grader}, bad_ans, self.wdir, self.refs)
                self.assertFalse(ok_bad, f"Грейдер {grader} должен отклонить ответ: {bad_ans!r} ({note_bad})")

    def test_graders_fallback_when_live_reference_errors(self) -> None:
        err_refs = {
            "dev_fortis": {"error": "HTTP 503"},
            "dev_blacklist": {"error": "HTTP 503"},
            "law_govkz_minfin": {"error": "Timeout"},
        }
        # БИН после кириллицы в compact (проверка регрессии \b vs (?<!\d)\d{12}(?!\d))
        ok_f, _ = bench.grade_task(
            {"grader": "dev_fortis"},
            "ЖК FORTIS: БИН 190540012345, Гарантия КЖК.",
            self.wdir,
            err_refs,
        )
        self.assertTrue(ok_f)

        ok_g, _ = bench.grade_task(
            {"grader": "law_govkz_minfin"},
            "Портал gov.kz, slug minfin, БИН 980240000981.",
            self.wdir,
            err_refs,
        )
        self.assertTrue(ok_g)

        # Сбой эталона dev_blacklist не должен трактоваться как "в реестре 0 записей"
        ok_bl_real, _ = bench.grade_task(
            {"grader": "dev_blacklist"},
            "По ст. 12-1 в реестре 3 записи, например ТОО ПроблемСтрой.",
            self.wdir,
            err_refs,
        )
        ok_bl_empty, _ = bench.grade_task(
            {"grader": "dev_blacklist"},
            "В реестре 0 записей, список пуст.",
            self.wdir,
            err_refs,
        )
        self.assertTrue(ok_bl_real)
        self.assertFalse(ok_bl_empty)


class WorkspaceIsolationTests(unittest.TestCase):
    def test_isolated_homes_stay_outside_agent_workdir(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kz_osint_iso_test_") as tmp:
            root_tmp = Path(tmp)
            wdir = root_tmp / "slot_1_r1_task"
            wdir.mkdir()

            iso_codex = bench._ensure_isolated_codex_home(wdir, "# test skill\n", mcp_mode="compact")
            self.assertNotIn(wdir, iso_codex.parents)
            self.assertNotEqual(iso_codex, wdir)
            self.assertTrue((iso_codex / "config.toml").exists())
            self.assertTrue((iso_codex / "skills" / "kz-factcheck" / "SKILL.md").exists())
            self.assertEqual(list(wdir.iterdir()), [], "workdir агента не должен содержать _codex_home")

            iso_grok = bench._ensure_isolated_grok_home(wdir, with_mcp=True, skill_text="# grok skill\n", mcp_mode="minimal")
            self.assertNotIn(wdir, iso_grok.parents)
            self.assertNotEqual(iso_grok, wdir)
            self.assertIn("--minimal", (iso_grok / ".grok" / "config.toml").read_text(encoding="utf-8"))
            self.assertEqual(list(wdir.iterdir()), [], "workdir агента не должен содержать _grok_home")

            bench._setup_agy_workspace_mcp(wdir, skill_text=None, mcp_mode="compact")
            self.assertFalse((wdir / ".agents" / "skills" / "kz-factcheck" / "SKILL.md").exists())
            cfg = json.loads((wdir / ".agents" / "mcp_config.json").read_text(encoding="utf-8"))
            self.assertIn("--compact", cfg["mcpServers"]["kz-osint"]["args"])


class BlindedSkillEvalTests(unittest.TestCase):
    def test_statistics_primitives(self) -> None:
        lo, hi = bench.wilson_ci(20, 20)
        self.assertGreater(lo, 0.8)
        self.assertLessEqual(hi, 1.0)
        self.assertLess(bench.mcnemar_exact_p(12, 0), 0.001)
        self.assertEqual(bench.mcnemar_exact_p(0, 0), 1.0)
        self.assertLess(bench.paired_permutation_p([1.0] * 12, [0.0] * 12, n_perm=2000), 0.005)
        clo, chi = bench.cluster_bootstrap_ci([1.0] * 10, n_boot=500)
        self.assertEqual((clo, chi), (1.0, 1.0))

    def test_resolve_skill_spec_none_file_and_git(self) -> None:
        txt, label = bench.resolve_skill_spec("none")
        self.assertIsNone(txt)
        self.assertEqual(label, "none")

        txt_file, label_file = bench.resolve_skill_spec("skills/kz-factcheck/SKILL.md")
        self.assertIsNotNone(txt_file)
        self.assertIn("kz-factcheck", txt_file or "")
        self.assertEqual(label_file, "skills/kz-factcheck/SKILL.md")

        txt_git, label_git = bench.resolve_skill_spec("git:HEAD:skills/kz-factcheck/SKILL.md")
        self.assertIsNotNone(txt_git)
        self.assertIn("kz-factcheck", txt_git or "")
        self.assertEqual(label_git, "git:HEAD:skills/kz-factcheck/SKILL.md")

        with self.assertRaises(FileNotFoundError):
            bench.resolve_skill_spec("skills/no_such_file.md")

    def test_blinded_schedule_is_deterministic_and_balanced(self) -> None:
        sample_tasks = [{"id": f"t{i}", "category": "law"} for i in range(6)]
        sched1, key1 = bench.build_blinded_schedule(sample_tasks, repeats=2, seed=123)
        sched2, key2 = bench.build_blinded_schedule(sample_tasks, repeats=2, seed=123)
        self.assertEqual(key1, key2)
        self.assertEqual(len(sched1), 24)
        self.assertEqual([x[2] for x in sched1].count("skill_a"), 12)
        self.assertEqual([x[2] for x in sched1].count("skill_b"), 12)
        for pair in key1["pairs"].values():
            self.assertEqual(set(pair.values()), {"skill_a", "skill_b"})

    def test_decide_skill_eval_all_verdicts(self) -> None:
        base = {"rate": 0.80}
        cand_hi = {"rate": 0.95}
        cand_lo = {"rate": 0.65}

        v_ship = bench.decide_skill_eval(
            base, cand_hi,
            {"acc_diff_pp": 15.0, "task_perm_acc_p": 0.01, "mean_sec_diff": 0.5, "task_perm_time_p": 0.5},
            meta={"skill_a_chars": 1000, "skill_b_chars": 1200},
        )
        self.assertEqual(v_ship["decision"], "SHIP")
        self.assertTrue(v_ship["gate_passed"])

        v_fast = bench.decide_skill_eval(
            base, base,
            {"acc_diff_pp": 0.0, "task_perm_acc_p": 1.0, "mean_sec_diff": -4.2, "task_perm_time_p": 0.02},
            meta={"skill_a_chars": 1000, "skill_b_chars": 1000},
        )
        self.assertEqual(v_fast["decision"], "SHIP")

        v_prune = bench.decide_skill_eval(
            base, base,
            {"acc_diff_pp": 0.0, "task_perm_acc_p": 1.0, "mean_sec_diff": 0.1, "task_perm_time_p": 0.8},
            meta={"skill_a_chars": 4000, "skill_b_chars": 2500},
        )
        self.assertEqual(v_prune["decision"], "SHIP")

        v_reg = bench.decide_skill_eval(
            base, cand_lo,
            {"acc_diff_pp": -15.0, "task_perm_acc_p": 0.02, "mean_sec_diff": -2.0, "task_perm_time_p": 0.04},
            meta={"skill_a_chars": 1000, "skill_b_chars": 800},
        )
        self.assertEqual(v_reg["decision"], "DROP")
        self.assertFalse(v_reg["gate_passed"])

        v_zero = bench.decide_skill_eval(
            base, base,
            {"acc_diff_pp": 0.0, "task_perm_acc_p": 1.0, "mean_sec_diff": 0.5, "task_perm_time_p": 0.6},
            meta={"skill_a_chars": 1000, "skill_b_chars": 1800},
        )
        self.assertEqual(v_zero["decision"], "DROP")
        self.assertFalse(v_zero["gate_passed"])

        v_inc = bench.decide_skill_eval(
            base, {"rate": 0.85},
            {"acc_diff_pp": 5.0, "task_perm_acc_p": 0.45, "mean_sec_diff": 0.2, "task_perm_time_p": 0.7},
            meta={"skill_a_chars": 1000, "skill_b_chars": 1200},
        )
        self.assertEqual(v_inc["decision"], "INCONCLUSIVE")
        self.assertIsNone(v_inc["gate_passed"])

    def test_generate_report_and_cli_analyze_gate_drop_and_ship(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kz_osint_skill_rep_") as tmp:
            out_dir = Path(tmp)
            # 1. DROP (регрессия candidate skill_b) -> exit code 2
            drop_records = []
            for i in range(10):
                tid = f"task_{i:02d}"
                drop_records.append({
                    "arm": "skill_a", "repeat": 1, "task_id": tid, "category": "companies",
                    "passed": True, "seconds": 5.0, "mcp_calls": 1, "web_calls": 0,
                    "cmd_calls": 0, "rc": 0, "timed_out": False, "grade_note": "ok",
                })
                drop_records.append({
                    "arm": "skill_b", "repeat": 1, "task_id": tid, "category": "companies",
                    "passed": (i < 2), "seconds": 6.0, "mcp_calls": 2, "web_calls": 0,
                    "cmd_calls": 0, "rc": 0, "timed_out": False, "grade_note": "fail",
                })
            raw_path = out_dir / "raw_results.json"
            raw_path.write_text(json.dumps(drop_records, ensure_ascii=False), encoding="utf-8")
            meta = {
                "skill_a_label": "git:HEAD~1:skills/kz-factcheck/SKILL.md",
                "skill_b_label": "skills/kz-factcheck/SKILL.md",
                "skill_a_chars": 3000,
                "skill_b_chars": 3600,
                "mcp_mode_a": "compact",
                "mcp_mode_b": "compact",
            }
            (out_dir / "skill_eval_meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")

            with contextlib.redirect_stdout(io.StringIO()):
                rc_drop = bench.main(["--analyze", str(raw_path), "--skill-eval-gate"])
            self.assertEqual(rc_drop, 2, "--skill-eval-gate должен возвращать код 2 при вердикте DROP")
            rep_md = (out_dir / "report.md").read_text(encoding="utf-8")
            rep_json = json.loads((out_dir / "report.json").read_text(encoding="utf-8"))
            self.assertIn("Вердикт Blinded Skill A/B Eval", rep_md)
            self.assertIn("**DROP**", rep_md)
            self.assertIn("набор из 10 задач", rep_md)
            self.assertEqual(rep_json["skill_eval"]["decision"], "DROP")
            self.assertTrue((out_dir / "results.csv").exists())

            # 2. SHIP (значимый прирост candidate skill_b) -> exit code 0
            ship_records = []
            for i in range(10):
                tid = f"task_{i:02d}"
                ship_records.append({
                    "arm": "skill_a", "repeat": 1, "task_id": tid, "category": "developers",
                    "passed": (i < 2), "seconds": 8.0, "mcp_calls": 2, "web_calls": 0,
                    "cmd_calls": 0, "rc": 0, "timed_out": False, "grade_note": "fail",
                })
                ship_records.append({
                    "arm": "skill_b", "repeat": 1, "task_id": tid, "category": "developers",
                    "passed": True, "seconds": 5.0, "mcp_calls": 1, "web_calls": 0,
                    "cmd_calls": 0, "rc": 0, "timed_out": False, "grade_note": "ok",
                })
            raw_path.write_text(json.dumps(ship_records, ensure_ascii=False), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                rc_ship = bench.main(["--analyze", str(raw_path), "--skill-eval-gate"])
            self.assertEqual(rc_ship, 0)
            rep_json2 = json.loads((out_dir / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(rep_json2["skill_eval"]["decision"], "SHIP")
            self.assertGreater(rep_json2["skill_eval"]["acc_diff_pp"], 0.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
