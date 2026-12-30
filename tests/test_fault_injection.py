"""Офлайн-тесты на инъекцию сбоев (fault injection) и регрессии ключевых модулей.

Запуск:
    python -m unittest tests/test_fault_injection.py -v

Без сетевых запросов проверяет:
1. mcp/server.py: explain_error на все классы сбоев, обрезку MAX_CHARS, EMPTY_RESULT,
   алиасы параметров в --compact и --minimal, обработку битого JSON в params.
2. developers_kz.py: очистку кавычек и префиксов, защиту khc.kz при поиске только по БИН,
   fallback при пустом серверном поиске, устойчивость check_blacklists к HTTP 500/таймауту,
   выбор последнего отчета СМР и обработку битого ответа qportal/homeportal.
3. kgd.py: валидацию БИН, LayoutChanged при смене формата, дисковый кэш и ретрай на Timeout.
4. egkn_gov4c.py: поддержку 11- и 12-значных кадастровых номеров и отклонение неверных.
5. zakup_gov_kz.py: передачу q в РНУ и разбор полей result / results.
6. dialog_egov.py: реакцию LayoutChanged на казахскую версию (lang="kk") и страницу-заглушку.
"""
from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import anyio
import openpyxl
import requests

ROOT = Path(__file__).resolve().parent.parent
MCP_DIR = ROOT / "mcp"
if str(MCP_DIR) not in sys.path:
    sys.path.insert(0, str(MCP_DIR))

import server  # noqa: E402

server.load_tools()

import developers_kz  # type: ignore  # noqa: E402
import dialog_egov  # type: ignore  # noqa: E402
import egkn_gov4c  # type: ignore  # noqa: E402
import kgd  # type: ignore  # noqa: E402
import zakup_gov_kz  # type: ignore  # noqa: E402


def _mock_response(status: int = 200, json_data=None, text: str = "", content: bytes = b"") -> mock.Mock:
    resp = mock.Mock()
    resp.status_code = status
    resp.text = text
    resp.content = content
    if json_data is not None:
        resp.json.return_value = json_data
    if status >= 400:
        err = requests.exceptions.HTTPError(f"HTTP {status}", response=resp)
        resp.raise_for_status.side_effect = err
    else:
        resp.raise_for_status.return_value = None
    return resp


class ServerFaultInjectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.src = next(s for s in server.SOURCES if s.prefix == "kase")

    def test_explain_error_all_failure_classes(self) -> None:
        class BrowserRequired(RuntimeError):
            pass

        class LayoutChanged(RuntimeError):
            pass

        cases = [
            (BrowserRequired("нужна капча"), "только через браузер"),
            (RuntimeError("не задан DATA_EGOV_API_KEY"), "не задан ключ доступа"),
            (requests.exceptions.Timeout("read timed out"), "не ответил вовремя"),
            (requests.exceptions.SSLError("cert verify failed"), "ошибка сертификата"),
            (requests.exceptions.ConnectionError("dns failed"), "нет соединения"),
            (requests.exceptions.HTTPError("403", response=_mock_response(403)), "отказал в доступе (HTTP 403)"),
            (requests.exceptions.HTTPError("502", response=_mock_response(502)), "ошибка на стороне сайта (HTTP 502)"),
            (requests.exceptions.HTTPError("404", response=_mock_response(404)), "HTTP 404"),
            (LayoutChanged("нет поля items"), "в неожиданном формате"),
            (json.JSONDecodeError("bad json", "<html>", 0), "в неожиданном формате"),
            (ValueError("плохой БИН"), "проверь аргументы"),
        ]
        for exc, expected_phrase in cases:
            msg = server.explain_error(exc, self.src, "kase_find_issuer", "find_issuer")
            self.assertIn("Инструмент kase_find_issuer не сработал.", msg)
            self.assertIn("sources/companies/kase.py", msg)
            self.assertIn("sources/companies/README.md", msg)
            self.assertIn(expected_phrase, msg, f"Неожиданный текст для {type(exc).__name__}: {msg}")

    def test_to_text_truncates_over_max_chars(self) -> None:
        with mock.patch.object(server, "MAX_CHARS", 50):
            out = server._to_text("A" * 120)
        self.assertIn("Ответ обрезан: показано 50 из 120 символов", out)

    def test_make_tool_adds_empty_result_warning_and_wraps_exception(self) -> None:
        def empty_fn(query: str) -> list:
            """Тестовая функция."""
            return []

        def broken_fn(query: str) -> dict:
            """Тестовая функция с ошибкой."""
            raise requests.exceptions.Timeout("slow")

        _, empty_wrapper, _ = server.make_tool(self.src, "empty_fn", empty_fn)
        res = anyio.run(lambda: empty_wrapper(query="test"))
        self.assertIn("Пустой результат.", res)

        _, broken_wrapper, _ = server.make_tool(self.src, "broken_fn", broken_fn)
        with self.assertRaises(server.ToolFailure) as ctx:
            anyio.run(lambda: broken_wrapper(query="test"))
        self.assertIn("не ответил вовремя", str(ctx.exception))

    def test_compact_and_minimal_param_normalization_and_faults(self) -> None:
        compact_by_name = {name: fn for name, fn, *_ in server.load_compact_tools()}
        zan_fn = compact_by_name["zan"]

        # Неизвестное действие
        with self.assertRaises(server.ToolFailure) as ctx1:
            anyio.run(lambda: zan_fn(action="no_such_action"))
        self.assertIn("Неизвестное действие", str(ctx1.exception))

        # Битый JSON в params
        with self.assertRaises(server.ToolFailure) as ctx2:
            anyio.run(lambda: zan_fn(action="find_npa", params="{broken"))
        self.assertIn("JSON-объектом", str(ctx2.exception))

        # Неизвестный параметр
        with self.assertRaises(server.ToolFailure) as ctx3:
            anyio.run(lambda: zan_fn(action="find_npa", params={"unknown_param": 1}))
        self.assertIn("неизвестные параметры", str(ctx3.exception))

        # Алиас параметра (q -> query) в --minimal kz_call
        minimal_by_name = {name: fn for name, fn, *_ in server.load_minimal_tools()}
        kz_call = minimal_by_name["kz_call"]
        out = anyio.run(lambda: kz_call(tool="zan_find_npa", params={"q": "прикреплен", "limit": 3}))
        self.assertIn("148575", out)


class DevelopersKzFaultAndRegressionTests(unittest.TestCase):
    def test_clean_query_and_text_matches_quotes_and_prefixes(self) -> None:
        self.assertEqual(developers_kz._clean_search_query('ЖК "FORTIS"'), "FORTIS")
        self.assertEqual(developers_kz._clean_search_query("ТОО «BI Group»"), "BI Group")
        self.assertTrue(developers_kz._text_matches('ЖК "FORTIS"', 'ЖК "FORTIS" (пятно 34)'))
        self.assertFalse(developers_kz._text_matches("FORTIS", 'ЖК "Другой дом"'))

    def test_check_blacklists_bin_only_does_not_attribute_khc_cases(self) -> None:
        # Регрессия: при поиске строго по БИН без названия ЖК khc.kz не должен
        # возвращать чужие гарантийные случаи города.
        def fake_get(url: str, *args, **kwargs):
            if "khc.kz" in url:
                raise AssertionError("khc.kz не должен вызываться при поиске только по БИН")
            if "developer-blacklist" in url:
                return _mock_response(200, json_data={"data": []})
            return _mock_response(200, json_data={"data": []})

        def fake_post(url: str, *args, **kwargs):
            return _mock_response(200, json_data={"data": []})

        with mock.patch.object(developers_kz.requests, "get", side_effect=fake_get), \
             mock.patch.object(developers_kz.requests, "post", side_effect=fake_post):
            res = developers_kz.check_blacklists(bin_number="941240000193", region="Астана")

        self.assertEqual(res["total_hits"], 0)
        self.assertEqual(res["khc_warranty_cases"], [])
        self.assertIn("khc_note", res)
        self.assertIn("khc.kz не хранит БИН", res["khc_note"])

    def test_check_blacklists_survives_partial_outage(self) -> None:
        def fake_get(url: str, *args, **kwargs):
            if "developer-blacklist" in url:
                raise requests.exceptions.Timeout("blacklist timeout")
            if "khc.kz" in url:
                return _mock_response(500, text="Internal Server Error")
            return _mock_response(200, json_data={"data": []})

        def fake_post(url: str, *args, **kwargs):
            return _mock_response(200, json_data={"data": [
                {"id": 1, "name": "ЖК Тест Проблемный", "developerName": "ТОО Тест", "bin": "123456789012"}
            ]})

        with mock.patch.object(developers_kz.requests, "get", side_effect=fake_get), \
             mock.patch.object(developers_kz.requests, "post", side_effect=fake_post), \
             mock.patch.object(developers_kz, "_fetch_akimat_blacklist_lines", return_value=("2026-01-01", [])):
            res = developers_kz.check_blacklists(query="ЖК Тест", region="Астана")

        self.assertEqual(len(res["homeportal_illegal_objects"]), 1)
        self.assertIn("errors", res)
        self.assertIn("blacklist", res["errors"])

    def test_search_projects_falls_back_when_server_search_empty(self) -> None:
        responses = [
            _mock_response(200, json_data={"data": []}),
            _mock_response(200, json_data={"data": [
                {
                    "id": 77,
                    "name": 'ЖК "FORTIS" (пятно 34)',
                    "authority": "Гарантия КЖК",
                    "developerName": "ТОО Тест Девелопер",
                    "bin": "123456789012",
                    "authorizedName": "ТОО СПВ",
                    "authorizedBin": "210987654321",
                    "region": {"ru": "г. Астана"},
                    "address": "ул. Достык, 11",
                }
            ]}),
        ]
        with mock.patch.object(developers_kz.requests, "post", side_effect=responses):
            res = developers_kz.search_projects(query="123456789012", region="Астана")
        self.assertEqual(res["total"], 1)
        self.assertEqual(res["items"][0]["id"], 77)
        self.assertEqual(res["items"][0]["developer_bin"], "123456789012")

    def test_get_project_validation_and_layout_changed(self) -> None:
        with self.assertRaises(ValueError):
            developers_kz.get_project("not-a-number")

        with mock.patch.object(developers_kz.requests, "get", return_value=_mock_response(200, json_data=["bad"])):
            with self.assertRaises(developers_kz.LayoutChanged):
                developers_kz.get_project(101, include_reports=False)

    def test_pick_latest_report_selects_newest_date(self) -> None:
        raw = [
            {"report_year": 2026, "report_month": 9, "report_day": 1, "construction_delay_days": 5},
            {"report_year": 2026, "report_month": 11, "report_day": 15, "construction_delay_days": 18},
            {"report_year": 2026, "report_month": 10, "report_day": 20, "construction_delay_days": 10},
        ]
        latest = developers_kz._pick_latest_report(raw)
        assert latest is not None
        self.assertEqual(latest["report_date"], "2026-11-15")
        self.assertEqual(latest["construction_delay_days"], 18)

    def test_search_expertise_requires_at_least_one_filter_and_handles_bad_shape(self) -> None:
        with self.assertRaises(ValueError):
            developers_kz.search_expertise()

        with mock.patch.object(developers_kz.requests, "post", return_value=_mock_response(200, json_data=["unexpected"])):
            with self.assertRaises(developers_kz.LayoutChanged):
                developers_kz.search_expertise(query="FORTIS")

    def test_analyze_bin_profile_decodes_age_branch_and_rejects_individual(self) -> None:
        mature = developers_kz._analyze_bin_profile("941240000193", role="developer")
        assert mature is not None
        self.assertTrue(mature["is_legal_entity"])
        self.assertEqual(mature["registration_ym"], "1994-12")
        self.assertFalse(mature["is_young_spv"])
        self.assertFalse(mature["is_branch"])
        self.assertGreaterEqual(mature["age_months"], 300)

        branch = developers_kz._analyze_bin_profile("200541000123", role="authorized_spv")
        assert branch is not None
        self.assertTrue(branch["is_legal_entity"])
        self.assertTrue(branch["is_branch"])
        self.assertEqual(branch["branch_type"], "Филиал")

        # 5-я цифра 3 -> ИИН физлица, не юрлицо
        indiv = developers_kz._analyze_bin_profile("950101300001", role="target")
        assert indiv is not None
        self.assertFalse(indiv["is_legal_entity"])

    def test_gask_news_filters_out_non_risk_news_and_catches_risk(self) -> None:
        import gov_kz  # type: ignore  # noqa: PLC0415

        # Реальный контракт gov_kz.search_news возвращает list[dict]
        fake_news = [
            {"id": "1", "created_date": "2026-12-01", "title": "Новый мурал украсил фасад ЖК FORTIS в Астане"},
            {"id": "2", "created_date": "2026-12-05", "title": "Черновая отделка и отзывы жителей о ЖК FORTIS"},
            {"id": "3", "created_date": "2026-12-10", "title": "ГАСК: приостановлено строительство ЖК FORTIS из-за нарушений"},
        ]
        with mock.patch.object(gov_kz, "search_news", return_value=fake_news):
            res = developers_kz._check_govkz_gask_mentions("170840009907", "ЖК FORTIS", "Астана")
        assert res is not None
        self.assertEqual(res["hits"], 1)
        self.assertEqual(res["items"][0]["id"], "3")
        self.assertEqual(res["queries"], ["FORTIS"])

    def test_corporate_footprint_guards_against_false_matches_and_logs_errors(self) -> None:
        import aifc_aix  # type: ignore  # noqa: PLC0415
        import eqazyna  # type: ignore  # noqa: PLC0415
        import kase  # type: ignore  # noqa: PLC0415
        import zakup_gov_kz  # type: ignore  # noqa: PLC0415

        # zakup возвращает чужой БИН -> не должно засчитываться; aifc возвращает Dissolved -> active=False
        with mock.patch.object(zakup_gov_kz, "search_contracts", return_value={"count": 50, "organization": {"iin_bin": "999999999999"}}), \
             mock.patch.object(eqazyna, "find_state_org", side_effect=RuntimeError("eqazyna down")), \
             mock.patch.object(aifc_aix, "find_aifc_company", return_value=[{"bin": "200140000111", "name": "Test Ltd", "status": "Dissolved"}]), \
             mock.patch.object(kase, "find_issuer", return_value=[{"code": "AIRA", "name": "Air Astana"}]):
            res = developers_kz._check_corporate_footprint(["200140000111"], developer_name="Астана")
        assert res is not None
        self.assertEqual(res["gov_contracts_supplier"], [])
        self.assertEqual(res["kase_issuers"], [])
        self.assertEqual(len(res["aifc_registry"]), 1)
        self.assertFalse(res["aifc_registry"][0]["active"])
        self.assertIn("errors", res)
        self.assertIn("eqazyna:200140000111", res["errors"])

    def test_checks_summary_detects_nested_errors_and_supervision_rnu_is_not_red(self) -> None:
        self.assertEqual(developers_kz._classify_probe_status({"taxpayer_error": "t", "false_deals_error": "f"}), "error")
        self.assertEqual(developers_kz._classify_probe_status({"taxpayer_error": "t", "false_deals_count": 0}), "partial")
        self.assertEqual(
            developers_kz._classify_probe_status({"companies": [{"bin": "1", "error": "boom"}]}),
            "error",
        )
        # Если организация технадзора в РНУ, а застройщик чист -> желтый флаг, не RED_CRITICAL
        fake_hp = {
            "total": 1, "returned": 1,
            "items": [{
                "id": 701, "name": "ЖК Норма", "authority": "Гарантия КЖК",
                "developer_name": "ТОО ДоброСтрой", "developer_bin": "180140000111",
                "authorized_name": "ТОО СПВ Норма", "authorized_bin": "220140000222",
                "region": "г. Алматы",
            }],
        }
        fake_det = {
            "id": 701, "basic": {"name": "ЖК Норма"},
            "companies": {
                "developer": {"name": "ТОО ДоброСтрой", "bin": "180140000111"},
                "authorized_spv": {"name": "ТОО СПВ Норма", "bin": "220140000222"},
                "tech_supervision": {"name": "ТОО Чужой Надзор", "bin": "190540000333"},
            },
            "blocks": [], "location": {}, "progress": None,
        }

        def fake_rnu(bins: list[str]):
            if "190540000333" in bins:
                return {"checked_bins": bins, "in_rnu": True, "matches": [{"bin": "190540000333"}]}
            return {"checked_bins": bins, "in_rnu": False, "matches": []}

        with mock.patch.object(developers_kz, "search_projects", return_value=fake_hp), \
             mock.patch.object(developers_kz, "get_project", return_value=fake_det), \
             mock.patch.object(developers_kz, "check_blacklists", return_value={"total_hits": 0, "errors": {"khc": "503"}}), \
             mock.patch.object(developers_kz, "search_ecoportal", return_value={"matched": 0, "items": []}), \
             mock.patch.object(developers_kz, "search_expertise", return_value={"returned": 0, "items": []}), \
             mock.patch.object(developers_kz, "_kgd_quick_check", return_value={"bin": "180140000111", "taxpayer_found": True, "name": "ТОО ДоброСтрой", "false_deals_count": 0}), \
             mock.patch.object(developers_kz, "_check_kgd_unreliable", return_value={"companies": [{"bin": "180140000111", "error": "timeout"}]}), \
             mock.patch.object(developers_kz, "_check_dfo_financials", return_value={"checked_bins": ["180140000111"], "found_count": 0, "companies": []}), \
             mock.patch.object(developers_kz, "_check_land_egkn", return_value=None), \
             mock.patch.object(developers_kz, "_check_rnu_zakup", side_effect=fake_rnu), \
             mock.patch.object(developers_kz, "_check_enbek_hiring", return_value={"total_ads": 0}), \
             mock.patch.object(developers_kz, "_check_govkz_gask_mentions", return_value={"hits": 0, "items": []}), \
             mock.patch.object(developers_kz, "_check_corporate_footprint", return_value={"gov_contracts_supplier": [], "state_participation_eqazyna": [], "aifc_registry": [], "kase_issuers": []}):
            res = developers_kz.audit_developer(query="ЖК Норма", city="Астана")

        self.assertEqual(res["verdict"], "YELLOW_LEGAL_WITH_WARNINGS")
        self.assertEqual(res["red_flags"], [])
        self.assertTrue(any("Организация надзора" in f for f in res["yellow_flags"]))
        self.assertIn("kgd_unreliable", res["checks_summary"]["error"])
        self.assertIn("blacklists", res["checks_summary"]["partial"])
        self.assertLess(res["checks_summary"]["coverage_pct"], 100.0)

    def test_audit_developer_expanded_signals_and_risk_score(self) -> None:
        fake_hp_search = {
            "total": 1,
            "returned": 1,
            "items": [{
                "id": 501,
                "name": 'ЖК "Тест Дом"',
                "authority": "Гарантия КЖК",
                "developer_name": "ТОО Тест Девелопер",
                "developer_bin": "200140000111",
                "authorized_name": "ТОО Тест СПВ",
                "authorized_bin": "240140000222",
                "latitude": 51.12,
                "longitude": 71.43,
            }],
        }
        fake_project = {
            "id": 501,
            "basic": {"name": 'ЖК "Тест Дом"'},
            "companies": {
                "developer": {"name": "ТОО Тест Девелопер", "bin": "200140000111"},
                "authorized_spv": {"name": "ТОО Тест СПВ", "bin": "240140000222"},
                # Совпадение БИН технадзора и застройщика должно поднять yellow_flag
                "tech_supervision": {"name": "ТОО Тест Девелопер", "bin": "200140000111"},
            },
            "blocks": [{"spot_number": "1"}],
            "location": {"cadastral_number": "21320072619", "latitude": 51.12, "longitude": 71.43},
            "progress": {"report_date": "2026-12-01", "construction_delay_days": 0, "actual_cmr_percent": 50, "planned_cmr_percent": 50},
        }
        fake_bl = {
            "total_hits": 0,
            "republic_blacklist_art12_1": [],
            "homeportal_illegal_objects": [],
            "khc_warranty_cases": [],
            "akimat_blacklists_govkz": [],
        }
        fake_kgd_unrel = {
            "checked_bins": ["240140000222", "200140000111"],
            "region": "Астана",
            "any_unreliable": True,
            "companies": [{
                "bin": "200140000111",
                "tax_org_name": "ДГД по г. Астана",
                "checked_categories": ["BANKRUPT", "AGENT_TAX_OVERDUE"],
                "is_unreliable": True,
                "hits": 2,
                "matches": [
                    {"category": "BANKRUPT", "bin": "200140000111"},
                    {"category": "AGENT_TAX_OVERDUE", "bin": "200140000111"},
                ],
            }],
        }
        fake_dfo = {
            "checked_bins": ["200140000111"],
            "found_count": 1,
            "companies": [{
                "bin": "200140000111",
                "latest_year": 2025,
                "revenue_kzt_k": 100000,
                "net_profit_kzt_k": -5000,
                "equity_kzt_k": -1000,
                "employees": 12,
            }],
        }
        fake_gask = {"agencies": ["astana"], "query": "Тест Дом", "hits": 1, "items": [{"agency": "astana", "title": "Штраф по ЖК Тест Дом"}]}
        fake_corp = {"gov_contracts_supplier": [{"bin": "200140000111", "supplier_contracts_count": 3}], "state_participation_eqazyna": [], "aifc_registry": [], "kase_issuers": []}

        with mock.patch.object(developers_kz, "search_projects", return_value=fake_hp_search), \
             mock.patch.object(developers_kz, "get_project", return_value=fake_project), \
             mock.patch.object(developers_kz, "check_blacklists", return_value=fake_bl), \
             mock.patch.object(developers_kz, "search_ecoportal", return_value={"matched": 0, "items": []}), \
             mock.patch.object(developers_kz, "search_expertise", return_value={"returned": 0, "items": []}), \
             mock.patch.object(developers_kz, "_kgd_quick_check", return_value={"bin": "200140000111", "taxpayer_found": True, "name": "ТОО Тест", "false_deals_count": 0}), \
             mock.patch.object(developers_kz, "_check_kgd_unreliable", return_value=fake_kgd_unrel), \
             mock.patch.object(developers_kz, "_check_dfo_financials", return_value=fake_dfo), \
             mock.patch.object(developers_kz, "_check_land_egkn", return_value={"mode": "cadastral", "parcel": {"purpose": "многоквартирный жилой дом"}}), \
             mock.patch.object(developers_kz, "_check_rnu_zakup", return_value={"checked_bins": ["200140000111"], "in_rnu": False, "matches": []}), \
             mock.patch.object(developers_kz, "_check_enbek_hiring", return_value={"total_ads": 0}), \
             mock.patch.object(developers_kz, "_check_govkz_gask_mentions", return_value=fake_gask), \
             mock.patch.object(developers_kz, "_check_corporate_footprint", return_value=fake_corp):
            res = developers_kz.audit_developer(query="ЖК Тест Дом", city="Астана")

        self.assertEqual(res["verdict"], "RED_CRITICAL")
        self.assertGreaterEqual(res["risk_score"], 70)
        self.assertTrue(any("BANKRUPT" in f for f in res["red_flags"]))
        self.assertTrue(any("AGENT_TAX_OVERDUE" in f for f in res["yellow_flags"]))
        self.assertTrue(any("Совпадение БИН" in f for f in res["yellow_flags"]))
        self.assertTrue(any("отрицательный собственный капитал" in f for f in res["yellow_flags"]))
        self.assertTrue(any("gov.kz" in f for f in res["yellow_flags"]))
        self.assertTrue(any("госконтрактов" in f for f in res["green_signals"]))
        self.assertIn("checks_summary", res)
        self.assertGreaterEqual(res["checks_summary"]["coverage_pct"], 90.0)
        self.assertIn("bin_profiles", res["details"])
        self.assertIn("kgd_unreliable", res["details"])
        self.assertIn("dfo_financials", res["details"])


class KgdFaultAndCacheTests(unittest.TestCase):
    def test_clean_bin_validation(self) -> None:
        self.assertEqual(kgd._clean_bin("9412-4000-0193"), "941240000193")
        for bad in ("12345", "12345678901", "1234567890123", ""):
            with self.assertRaises(ValueError):
                kgd._clean_bin(bad)

    def test_lookup_bin_and_false_deals_layout_changed(self) -> None:
        with mock.patch.object(kgd.requests, "get", return_value=_mock_response(200, json_data={"not": "a list"})):
            with self.assertRaises(kgd.LayoutChanged):
                kgd.lookup_bin("941240000193")
            with self.assertRaises(kgd.LayoutChanged):
                kgd.check_false_deals("941240000193")

    def test_registry_index_disk_cache_and_timeout_retry(self) -> None:
        # Собираем минимальный валидный XLSX-реестр КГД в памяти
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["БИН/ИИН", "Наименование", "Статус"])
        ws.append(["941240000193", "ТОО Тест Банкрот", "Банкрот"])
        buf = io.BytesIO()
        wb.save(buf)
        xlsx_bytes = buf.getvalue()

        with tempfile.TemporaryDirectory(prefix="kz_osint_kgd_test_") as tmp:
            cache_dir = Path(tmp)
            side_effects = [
                requests.exceptions.Timeout("first attempt timeout"),
                _mock_response(200, content=xlsx_bytes),
            ]
            with mock.patch.object(kgd, "_DISK_CACHE_DIR", cache_dir), \
                 mock.patch.dict(kgd._CACHE, {}, clear=True), \
                 mock.patch.object(kgd.time, "sleep", return_value=None), \
                 mock.patch.object(kgd.requests, "get", side_effect=side_effects) as m_get:
                idx1 = kgd._load_registry_index("BANKRUPT", "6201")
                self.assertIn("941240000193", idx1)
                self.assertEqual(m_get.call_count, 2)

            # Очищаем RAM-кэш: второй вызов должен прочитать с диска без сетевых запросов
            with mock.patch.object(kgd, "_DISK_CACHE_DIR", cache_dir), \
                 mock.patch.dict(kgd._CACHE, {}, clear=True), \
                 mock.patch.object(kgd.requests, "get", side_effect=AssertionError("не должно быть сети")):
                idx2 = kgd._load_registry_index("BANKRUPT", "6201")
                self.assertIn("941240000193", idx2)


class EgknZakupDialogRegressionTests(unittest.TestCase):
    def test_egkn_accepts_11_and_12_digit_cadastral_numbers(self) -> None:
        self.assertEqual(egkn_gov4c._cadastral_parts("21-320-072-619"), ("21", "320"))
        self.assertEqual(egkn_gov4c._cadastral_parts("21-320-072-6190"), ("21", "320"))
        self.assertIsNone(egkn_gov4c._cadastral_parts("1234567890"))
        self.assertIsNone(egkn_gov4c._cadastral_parts("1234567890123"))

        with self.assertRaises(ValueError):
            egkn_gov4c.get_parcel("12345")

    def test_zakup_rnu_passes_query_and_unwraps_result_and_results(self) -> None:
        for key in ("result", "results"):
            payload = {
                "count": 1,
                key: [{"supplier_biin": "941240000193", "name_ru": "ТОО Тест", "empty_field": ""}],
            }
            with mock.patch.object(zakup_gov_kz, "_get", return_value=payload) as m_get:
                res = zakup_gov_kz.list_unreliable_suppliers(query=" 941240000193 ", limit=5)
            m_get.assert_called_once()
            _, params = m_get.call_args[0]
            self.assertEqual(params["q"], "941240000193")
            self.assertEqual(res["count"], 1)
            self.assertEqual(len(res["results"]), 1)
            self.assertNotIn("empty_field", res["results"][0])

    def test_dialog_layout_changed_on_wrong_lang_or_captcha_page(self) -> None:
        kk_resp = _mock_response(200, text='<html lang="kk"><body></body></html>')
        captcha_resp = _mock_response(200, text='<html lang="ru"><body><div>Проверка браузера</div></body></html>')

        fake_sess = mock.Mock()
        fake_sess.get.return_value = kk_resp
        with mock.patch.object(dialog_egov, "_s", return_value=fake_sess):
            with self.assertRaises(dialog_egov.LayoutChanged):
                dialog_egov.search_dialog()

        fake_sess.get.return_value = captcha_resp
        with mock.patch.object(dialog_egov, "_s", return_value=fake_sess):
            with self.assertRaises(dialog_egov.LayoutChanged):
                dialog_egov.search_dialog()


class NewSourcesSectionBFaultAndPrivacyTests(unittest.TestCase):
    def test_ardfm_blacklist_parsing_privacy_and_verdicts(self) -> None:
        import ardfm  # noqa: PLC0415

        # 1. ИИН физлица должен отклоняться, а 12-значный БИН на 7/8 не должен портиться _mask_private
        with self.assertRaises(ValueError):
            ardfm.check_financial_org("900101300123")
        with self.assertRaises(ValueError):
            ardfm.list_licensed("banks", query="900101300123")
        self.assertEqual(ardfm._mask_private("890540001234"), "890540001234")
        self.assertEqual(ardfm._mask_private("7500000000"), "7500000000")
        self.assertEqual(ardfm._mask_private("contact@example.kz"), "[email]")
        self.assertEqual(ardfm._mask_private("+7 701 555 44 33"), "[телефон]")

        # 2. Не-PDF ответ вызывает LayoutChanged
        with self.assertRaises(ardfm.LayoutChanged):
            ardfm._extract_pdf_blocks(b"<html>502 Bad Gateway</html>")

        # 3. Парсинг обоих разделов черного списка (брокеры + пирамиды) и маскирование телефонов
        blocks = [
            "№", "Компаниялар атауы / Наименование компании", "Веб-сайт",
            "1", "FakeBroker Ltd +7 701 555 44 33", "https://fakebroker.example.com/",
            "Список лиц, имеющих признаки деятельности по привлечению денег от граждан с обещанием гарантированного дохода",
            "1", "Платформа «ТестПирамида»", "сайттың болуы туралы ақпарат жоқ / нет информации о наличии сайта",
        ]
        parsed = ardfm._parse_blacklist_blocks(blocks)
        self.assertEqual(len(parsed), 2)
        self.assertNotIn("555 44 33", parsed[0]["name"])
        self.assertIn("[телефон]", parsed[0]["name"])
        self.assertEqual(parsed[0]["website"], "https://fakebroker.example.com/")
        self.assertIn("пирамид", parsed[1]["section"].lower())
        self.assertIsNone(parsed[1]["website"])

        # 4. SSR-реестр скрывает телефоны/email и падает с LayoutChanged на пустой верстке
        ardfm._CACHE.clear()
        ssr_html = """
        <div class="financial-page__list">
          <div class="collapse">
            <div class="collapse__header">1. АО "Тест Банк"</div>
            <div class="collapse__body">
              <div>БИН</div><div>:</div><div>971240001315</div>
              <div>Телефон</div><div>:</div><div>+7 727 123 45 67</div>
              <div>E-mail</div><div>:</div><div>secret@example.kz</div>
              <div>Адрес</div><div>:</div><div>г. Алматы, ул. Тестовая, 1</div>
              <div>Интернет-ресурс</div><div>:</div><div>www.testbank.kz</div>
            </div>
          </div>
        </div>
        """
        with mock.patch.object(ardfm.requests, "get", return_value=_mock_response(200, text=ssr_html)):
            res = ardfm.list_licensed("banks", query="Тест")
        self.assertEqual(res["matched_count"], 1)
        row = res["items"][0]
        self.assertEqual(row["bin"], "971240001315")
        self.assertEqual(row["website"], "www.testbank.kz")
        self.assertNotIn("123 45 67", str(row))
        self.assertNotIn("secret@example.kz", str(row))

        ardfm._CACHE.clear()
        with mock.patch.object(ardfm.requests, "get", return_value=_mock_response(200, text="<html><body>empty</body></html>")):
            with self.assertRaises(ardfm.LayoutChanged):
                ardfm.list_licensed("banks")

        # 5. Сводный вердикт BLACKLISTED при частичной ошибке и CHECK_FAILED при полном отказе
        with (
            mock.patch.object(ardfm, "check_blacklist", return_value={"updated_date": "2026-07-22", "items": [parsed[0]]}),
            mock.patch.object(ardfm, "list_licensed", side_effect=RuntimeError("timeout")),
            mock.patch.object(ardfm, "search_enforcement_news", return_value=[]),
        ):
            chk = ardfm.check_financial_org("FakeBroker")
        self.assertEqual(chk["verdict"], "BLACKLISTED")
        self.assertIn("registry_banks", chk["errors"])

        with (
            mock.patch.object(ardfm, "check_blacklist", side_effect=RuntimeError("down")),
            mock.patch.object(ardfm, "list_licensed", side_effect=RuntimeError("down")),
            mock.patch.object(ardfm, "search_enforcement_news", side_effect=RuntimeError("down")),
        ):
            chk_err = ardfm.check_financial_org("SomeOrg")
        self.assertEqual(chk_err["verdict"], "CHECK_FAILED")

    def test_sud_gov_kz_reviews_search_masking_and_layout_changed(self) -> None:
        import sud_gov_kz  # noqa: PLC0415

        html_reviews = """
        <html><body>
          <header><a href="/sites/default/files/menu_doc.pdf">Меню</a></header>
          <main>
            <a href="/sites/default/files/tax_review.docx">Анализ судебной практики по налоговым вопросам</a>
            <a href="/sites/default/files/bankruptcy.pdf">Обобщение по банкротству</a>
          </main>
        </body></html>
        """
        with mock.patch.object(sud_gov_kz.requests, "get", return_value=_mock_response(200, text=html_reviews)):
            res = sud_gov_kz.list_practice_reviews(query="налог")
        self.assertEqual(res["total"], 2)
        self.assertEqual(res["matched"], 1)
        self.assertEqual(res["items"][0]["ext"], "docx")
        self.assertTrue(res["items"][0]["url"].startswith("https://sud.gov.kz/"))

        with mock.patch.object(sud_gov_kz.requests, "get", return_value=_mock_response(200, text="<html><body>no docs</body></html>")):
            with self.assertRaises(sud_gov_kz.LayoutChanged):
                sud_gov_kz.list_practice_reviews()

        html_search = """
        <html><body><ol class="search-results">
          <li>
            <h3><a href="/rus/news/itogi-2026">Итоги правосудия ИИН 850101300123</a></h3>
            <p class="search-snippet">Контакт +7 701 999 88 77 и сводка за 2026 год</p>
          </li>
        </ol></body></html>
        """
        with mock.patch.object(sud_gov_kz.requests, "get", return_value=_mock_response(200, text=html_search)):
            sr = sud_gov_kz.search_site("итоги")
        self.assertEqual(sr["count"], 1)
        self.assertNotIn("850101300123", sr["items"][0]["title"])
        self.assertNotIn("999 88 77", sr["items"][0]["snippet"])

        # Пустой поиск Drupal не должен подхватывать боковое меню/посторонние новости
        html_empty_search = """
        <html><body>
          <aside><a href="/rus/news/unrelated-news">Посторонняя новость из сайдбара</a></aside>
          <main><p>По вашему запросу ничего не найдено.</p></main>
        </body></html>
        """
        with mock.patch.object(sud_gov_kz.requests, "get", return_value=_mock_response(200, text=html_empty_search)):
            sr_empty = sud_gov_kz.search_site("несуществующийзапрос123")
        self.assertEqual(sr_empty["count"], 0)
        self.assertEqual(sr_empty["items"], [])

    def test_minerals_eqazyna_privacy_card_parsing_and_validation(self) -> None:
        import minerals_eqazyna  # noqa: PLC0415

        # 1. ИИН физлица отклоняется в get_subsoil_user
        with self.assertRaises(ValueError):
            minerals_eqazyna.get_subsoil_user("560303300736")
        with self.assertRaises(ValueError):
            minerals_eqazyna.search_mineral_objects(kind="unknown")

        # 2. В списке недропользователей ИИН/ФИО физлица маскируются, а БИН юрлица остается
        list_html = """
        <html><body><table>
          <thead><tr><th>Действия</th><th>БИН/ИИН</th><th>Наименование</th><th>Период</th><th>Статус</th><th>Тип</th></tr></thead>
          <tbody>
            <tr><td><a href="/ru/guest/reestr/applicant/list/560303300736">Просмотр</a></td><td>560303300736</td><td>Иванов Иван</td><td>2024-2030</td><td>Активный</td><td>Физическое лицо</td></tr>
            <tr><td><a href="/ru/guest/reestr/applicant/list/190160001234">Просмотр</a></td><td>190160001234</td><td>ИП Петров Петр</td><td>2024-2030</td><td>Активный</td><td>ИП</td></tr>
            <tr><td><a href="/ru/guest/reestr/applicant/list/060740007346">Просмотр</a></td><td>060740007346</td><td>ТОО "Мадина-2030"</td><td>2023-2033</td><td>Активный</td><td>Юридическое лицо</td></tr>
          </tbody>
        </table></body></html>
        """
        with mock.patch.object(minerals_eqazyna.requests, "get", return_value=_mock_response(200, text=list_html)):
            res = minerals_eqazyna.search_subsoil_users(query="Тест")
        self.assertEqual(res["count"], 3)
        self.assertEqual(res["items"][0]["bin"], "[ИИН скрыт]")
        self.assertNotIn("Иванов", res["items"][0]["name"])
        self.assertIsNone(res["items"][0]["url"])
        self.assertEqual(res["items"][1]["bin"], "[ИИН скрыт]")
        self.assertNotIn("Петров", res["items"][1]["name"])
        self.assertEqual(res["items"][2]["bin"], "060740007346")
        self.assertEqual(res["items"][2]["name"], 'ТОО "Мадина-2030"')
        self.assertEqual(minerals_eqazyna._mask_private("890540001234"), "890540001234")

        # 3. Карточка недропользователя не перезаписывает имя меткой "ИИН/БИН:" и не утекает ФИО бенефициара
        card_html = """
        <html><body>
          <div>ТОО "Мадина-2030"</div>
          <div>060740007346</div>
          <div>Акмолинская область</div>
          <div>2</div><div>действующих лицензий и контрактов</div>
          <div>0</div><div>заявок на рассмотрении</div>
          <div>ИИН/БИН:</div><div>060740007346</div>
          <a href="/ru/guest/reestr/contract/list/292665190838000000/View">Лицензия ОПИ: 47</a>
          <table>
            <thead><tr><th>Номер</th><th>Статья</th><th>Ед.</th><th>План сист</th><th>Источник</th><th>План</th><th>Факт</th><th>%</th><th>Разница</th><th>Статус</th></tr></thead>
            <tbody><tr><td>1</td><td>Расходы на добычу</td><td>тыс. тг</td><td>100</td><td>план</td><td>100</td><td>50</td><td>50</td><td>-50</td><td>OK</td></tr></tbody>
          </table>
        </body></html>
        """
        with mock.patch.object(minerals_eqazyna.requests, "get", return_value=_mock_response(200, text=card_html)):
            card = minerals_eqazyna.get_subsoil_user("060740007346")
        self.assertEqual(card["name"], 'ТОО "Мадина-2030"')
        self.assertEqual(card["region"], "Акмолинская область")
        self.assertEqual(card["active_licenses_count"], 2)
        self.assertEqual(len(card["contracts_and_licenses"]), 1)
        self.assertEqual(card["lku_obligations_total"], 1)

    def test_developers_20_regions_gask_and_blacklists(self) -> None:
        for city, expected_gask in (
            ("астана", "astana-kkgs"),
            ("алматы", "almaty-ugask"),
            ("шымкент", "shymkent-kurylys-bakylau"),
            ("караганда", "karaganda-gask"),
            ("актау", "mangystau-gzk"),
            ("атырау", "atyrau-saulet-bakylau"),
            ("актобе", "aktobe-gask"),
            ("костанай", "kostanai-memleket-saulet"),
            ("павлодар", "pavlodar-bakylau"),
            ("семей", "abay-inspection"),
            ("талдыкорган", "zhetysu-gask"),
            ("жезказган", "ulytau-gask"),
        ):
            self.assertIn(city, developers_kz._GASK_AGENCIES)
            self.assertIn(expected_gask, developers_kz._GASK_AGENCIES[city])
        self.assertIn("караганда", developers_kz._AKIMAT_BLACKLIST_NEWS)
        self.assertIn("актобе", developers_kz._AKIMAT_BLACKLIST_NEWS)
        # Проверка отсутствия коллизии "ско" внутри "Алматинской/Акмолинской/Абайской области" и казахских букв
        self.assertEqual(developers_kz._resolve_gask_agencies("Алматинской области"), ("almobl-memleket-saulet", "almobl"))
        self.assertEqual(developers_kz._resolve_gask_agencies("Акмолинской области"), ("aqmola-gask", "aqmola"))
        self.assertEqual(developers_kz._resolve_gask_agencies("Абайской области"), ("abay-inspection", "abay"))
        self.assertEqual(developers_kz._resolve_gask_agencies("СКО"), ("sko-gask", "sko"))
        self.assertEqual(developers_kz._resolve_gask_agencies("область Жетісу"), ("zhetysu-gask", "zhetysu-oblysy"))
        self.assertEqual(developers_kz._resolve_gask_agencies("область Ұлытау"), ("ulytau-gask", "ulytau"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
