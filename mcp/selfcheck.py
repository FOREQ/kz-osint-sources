"""Проверка источников: по одному безобидному запросу на каждый модуль.

Запуск из корня репозитория:
    python mcp/selfcheck.py              все источники
    python mcp/selfcheck.py kase zakup   только указанные (по префиксу инструмента)

Для каждого источника печатает OK или FAIL, время ответа и начало результата.
Цифры сверяйте с контрольными значениями в README папки источника: они записаны
на дату проверки и могут законно измениться.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import server  # noqa: E402

# префикс инструмента -> (функция, аргументы)
CHECKS = {
    "kase": ("find_issuer", {"query": "KZTK"}),
    "dfo": ("find_company", {"bin_or_name": "941240000193"}),
    "data_egov": ("find_datasets", {"text": "юридических лиц"}),
    "kgd": ("lookup_bin", {"bin_number": "941240000193"}),
    "developers": ("search_projects", {"query": "FORTIS", "region": "Астана", "limit": 2}),
    "eqazyna": ("find_state_org", {"bin_or_name": "000740000728"}),
    "aifc_aix": ("find_aifc_company", {"query": "Solidcore", "limit": 5}),
    "minerals": ("search_licenses", {"query": "Каз", "limit": 2}),
    "stat_jur": ("list_rcuts", {"limit": 3}),
    "egkn": ("get_parcel", {"cadastral_number": "21320072619"}),
    "aisgzk": ("service_layers", {}),
    "zakup": ("search_announcements", {"query": "ремонт", "limit": 2}),
    "zan": ("search_npa", {"query": "искусственный интеллект", "limit": 3}),
    "zanidx": ("find_npa", {"query": "правил документирования", "limit": 3}),
    "adilet": ("parse_adilet_number", {"value": "Z2600000320"}),
    "legalacts": ("search_drafts", {"query": "цифровизация"}),
    "govkz": ("list_ministries", {"query": "минфин", "limit": 3}),
    "sud": ("list_practice_reviews", {"query": "налог", "limit": 3}),
    "budget": ("search_budget", {"query": "здравоохранение"}),
    "dialog": ("search_dialog", {"search_type": "conference"}),
    "invest": ("list_press_releases", {}),
    "taldau": ("search_indicator", {"keyword": "инвестиции в основной капитал"}),
    "new_taldau": ("search_indicator", {"query": "Численность населения на начало периода", "size": 3}),
    "ai_taldau": ("ask", {"query": "Численность населения Казахстана на начало 2025 года"}),
    "stat": ("search_site", {"query": "инфляция"}),
    "qamqor": ("get_meta", {}),
    "nbk": ("key_rates", {}),
    "enpf": ("housing_withdrawals_by_region", {"region": "астана"}),
    "krisha": ("price_per_m2_trend", {"city": "астана"}),
    "enbek": ("search_vacancies", {"query": "программист", "region": "Астана", "limit": 3}),
    "ardfm": ("check_blacklist", {"query": "Halykcompany", "limit": 3}),
    "nic": ("rdap_kz", {"domain": "egov.kz"}),
    "ps": ("whois_ps", {"domain": "egov.kz"}),
    "whoiskz": ("whois_whoiskz", {"domain": "egov.kz"}),
}
# Нужен ключ или только браузер: не проверяются автоматически.
SKIPPED = {"elicense": "только через браузер (капча)",
           "hoster": "только через браузер (автоматический доступ запрещен)"}


def main(only: list[str]) -> int:
    import importlib

    server._ensure_truststore()
    server.load_tools()  # подключает папки sources/* к sys.path
    by_prefix = {s.prefix: s for s in server.SOURCES}
    failed = 0
    for prefix, (func, kwargs) in CHECKS.items():
        if only and prefix not in only:
            continue
        src = by_prefix[prefix]
        fn = getattr(importlib.import_module(src.module), func)
        started = time.time()
        try:
            result = fn(**kwargs)
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"FAIL {prefix:10} {func} ({time.time() - started:.1f} с)")
            msg = server.explain_error(exc, src, f"{prefix}_{func}", func)
            print("     " + "\n     ".join(msg.splitlines()[4:6]))
            continue
        empty = result in (None, [], {}, "")
        status = "EMPTY" if empty else "OK"
        if empty:
            failed += 1
        sample = json.dumps(result, ensure_ascii=False, default=str)[:160]
        print(f"{status:4} {prefix:10} {func} ({time.time() - started:.1f} с) {sample}")
        print(f"     контрольные значения: sources/{src.folder}/README.md")
    for prefix, why in SKIPPED.items():
        if not only or prefix in only:
            print(f"SKIP {prefix:10} {why}")
    print(f"\nНе прошло: {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
