"""MCP-сервер kz-osint-sources: казахстанские открытые источники как инструменты.

Запуск (stdio):
    python mcp/server.py              запустить сервер (все 165 инструментов)
    python mcp/server.py --compact    компактный режим (27 инструментов по темам, с запасом под лимит 28/32)
    python mcp/server.py --minimal    минимальный режим (2 инструмента kz_catalog + kz_call, ленивая загрузка)
    python mcp/server.py --list       показать инструменты и выйти
    python mcp/server.py --compact --list
    python mcp/server.py --minimal --list
    python mcp/server.py --doctor     диагностика окружения, ключей, индекса НПА и бюджетов

Каждая функция из sources/<папка>/<модуль>.py становится инструментом
с именем <префикс>_<функция>, например kase_find_issuer или zakup_search_lots.

Если сайт поменял запрос или верстку, инструмент возвращает не трейсбек,
а сообщение: какой сайт и функция сломались, где лежат модуль и README
и как починить модуль через браузер. Подробный порядок в AGENTS.md.

Переменные окружения:
    DATA_EGOV_API_KEY       ключ API data.egov.kz (для query_dataset, find_company, get_mapping)
    KGD_PORTAL_TOKEN        токен API КГД (для kgd_find_taxpayer)
    KGD_PORTAL_HOST         адрес портала КГД, если отличается от https://kgd.gov.kz
    KZ_OSINT_TIMEOUT        предел времени одного вызова, секунды (по умолчанию 120)
    KZ_OSINT_MAX_CHARS      предел длины ответа, символы (по умолчанию 28000)
    KZ_OSINT_CACHE_TTL      TTL кэша read-only ответов в секундах (по умолчанию 120, 0 = выкл.)
    KZ_OSINT_RETRIES        число повторов при 502/503/504 и разрыве соединения (по умолчанию 1)
    KZ_OSINT_DEBUG          если 1/true, писать JSON-метрики вызовов в stderr
"""
from __future__ import annotations

import collections
import collections.abc
import difflib
import functools
import importlib
import inspect
import json
import os
import re
import sys
import threading
import time
import types
import typing
import weakref
from pathlib import Path

import anyio
import anyio.to_thread

try:  # SDK 2.x
    from mcp.server.mcpserver import MCPServer as _Server
    from mcp.server.mcpserver.exceptions import ToolError as _ToolError
except ImportError:  # SDK 1.x
    from mcp.server.fastmcp import FastMCP as _Server
    from mcp.server.fastmcp.exceptions import ToolError as _ToolError

try:
    from mcp.types import ToolAnnotations as _ToolAnnotations
except Exception:  # noqa: BLE001
    _ToolAnnotations = None

ROOT = Path(__file__).resolve().parent.parent
SOURCES_DIR = ROOT / "sources"
TIMEOUT = float(os.environ.get("KZ_OSINT_TIMEOUT", "120"))
MAX_CHARS = int(os.environ.get("KZ_OSINT_MAX_CHARS", "28000"))
CACHE_TTL = float(os.environ.get("KZ_OSINT_CACHE_TTL", "120"))
CACHE_MAX_ITEMS = 256
RETRY_COUNT = max(0, int(os.environ.get("KZ_OSINT_RETRIES", "1")))
RETRY_BACKOFF = float(os.environ.get("KZ_OSINT_RETRY_BACKOFF", "0.8"))

# Ленивая инициализация truststore: на Windows/macOS экономит ~340 мс при старте
# (--list, --minimal и оффлайн-вызовы не платят за чтение системного хранилища сертификатов).
_TRUSTSTORE_LOCK = threading.Lock()
_TRUSTSTORE_STATE: bool | None = None


def _ensure_truststore() -> bool:
    global _TRUSTSTORE_STATE
    if _TRUSTSTORE_STATE is not None:
        return _TRUSTSTORE_STATE
    with _TRUSTSTORE_LOCK:
        if _TRUSTSTORE_STATE is not None:
            return _TRUSTSTORE_STATE
        try:
            import truststore  # noqa: PLC0415

            truststore.inject_into_ssl()
            _TRUSTSTORE_STATE = True
        except Exception:  # noqa: BLE001
            _TRUSTSTORE_STATE = False
        return _TRUSTSTORE_STATE

# Параметры, которые не показываем агенту: ключи берутся из окружения,
# сетевой таймаут задает сам сервер, GraphQL-запрос PS.kz зашит в модуль.
HIDDEN_PARAMS = {"api_key", "token", "timeout"}


class Source(typing.NamedTuple):
    folder: str
    module: str
    prefix: str
    site: str
    title: str
    functions: tuple[str, ...]
    note: str = ""
    hidden: tuple[str, ...] = ()


SOURCES: list[Source] = [
    # Компании
    Source("companies", "kase", "kase", "https://kase.kz/ru/listing/issuers", "KASE, эмитенты",
           ("list_issuers", "find_issuer", "get_issuer", "get_shareholders", "get_fin_data",
            "get_profiles", "get_documents", "get_securities", "get_news"),
           "Только компании с листингом на бирже. БИН в ответах нет, связывать по названию."),
    Source("companies", "dfo_opi", "dfo", "https://opi.dfo.kz/ru/opi", "Депозитарий финансовой отчетности",
           ("get_financials", "get_audit_reports", "get_report_files", "download_file",
            "find_company", "get_report_types", "get_reports", "get_report_sections",
            "get_profile_page", "company_reports"),
           "Для выручки, прибыли, активов, налогов и штата за все годы вызывайте get_financials; "
           "для ссылок на аудиторские отчеты - get_audit_reports; для пояснительных записок и "
           "вложений отчета - get_report_files; скачивание PDF/DOC без браузера - download_file."),
    Source("companies", "data_egov", "data_egov", "https://data.egov.kz", "Портал открытых данных",
           ("find_datasets", "get_mapping", "query_dataset", "find_company"),
           "Все функции, кроме find_datasets, требуют ключ API в переменной DATA_EGOV_API_KEY."),
    Source("companies", "kgd", "kgd", "https://kgd.gov.kz/ru/pages/info-services/find-taxpayer",
           "КГД, проверка юрлиц по БИН и реестрам неблагонадежных",
           ("lookup_bin", "check_false_deals", "check_unreliable", "find_taxpayer"),
           "lookup_bin (базовые реквизиты юрлица по БИН), check_false_deals (фиктивные сделки) и "
           "check_unreliable (банкроты, бездействующие, лжепредприятия, налоговые долги по региону ДГД) "
           "работают открыто без токена и капчи; find_taxpayer требует KGD_PORTAL_TOKEN."),
    Source("companies", "elicense", "elicense", "https://elicense.kz/LicensingContent/SimpleSearchLicense",
           "Электронное лицензирование", ("find_licenses",),
           "Только через браузер: форма закрыта капчей. Инструмент возвращает адрес и шаги."),
    Source("companies", "developers_kz", "developers", "https://homeportal.kz",
           "Застройщики и ЖК РК (КЖК, Госэкспертиза, Экопортал, черные списки)",
           ("audit_developer", "search_projects", "get_project", "check_blacklists",
            "search_expertise", "search_ecoportal"),
           "Для полной проверки застройщика или ЖК (как с гарантией КЖК, так и в 'серой зоне' до КЖК) "
           "вызывайте developers_audit_developer: он сам проверяет белый реестр и отставания СМР homeportal.kz, "
           "4 черных списка (реестр ст. 12-1, незаконные ЖК, гарантийные случаи КЖК, акиматы gov.kz), "
           "госэкспертизу ПСД qportal.kz, ОВОС ecoportal.kz, КГД, землю ЕГКН, РНУ, enbek и цену Krisha."),
    Source("companies", "eqazyna", "eqazyna", "https://esepte.e-qazyna.kz", "e-Qazyna, Реестр госимущества и торги",
           ("find_state_org", "get_state_org", "get_org_dossier", "search_auctions", "get_auction"),
           "Реестр госорганизаций и компаний с госучастием (esepte.e-qazyna.kz: РГП, КГП, ГУ, АО и ТОО с госучастием, "
           "доля государства, структура госпакета, ОГУ, подчиненные юрлица, финансы и досье) и электронная торговая "
           "площадка (sauda.e-qazyna.kz: аренда, приватизация, земля, недра, поиск по БИН продавца или балансодержателя)."),
    Source("companies", "aifc_aix", "aifc_aix", "https://publicreg.myafsa.com", "МФЦА (AIFC) и биржа AIX",
           ("find_aifc_company", "get_aifc_company", "list_aix_securities",
            "find_aix_issuer", "get_aix_security", "get_aix_announcements"),
           "Публичный реестр компаний и лицензий AFSA/МФЦА (publicreg.myafsa.com) и биржа AIX "
           "(market-backend.aixkz.com, aixkz.com). Поиск компании МФЦА по названию или БИН: find_aifc_company, "
           "карточка с лицензиями/ролями/акционерами: get_aifc_company; эмитенты, бумаги, проспекты и новости AIX: "
           "find_aix_issuer, list_aix_securities, get_aix_security, get_aix_announcements."),
    Source("companies", "minerals_eqazyna", "minerals", "https://minerals.e-qazyna.kz",
           "Недропользование РК (minerals.e-qazyna.kz)",
           ("search_subsoil_users", "get_subsoil_user", "search_licenses",
            "search_contracts", "get_license_or_contract", "search_mineral_objects"),
           "Открытые реестры недропользователей, лицензий (ОПИ/ТПИ), контрактов, объектов ТПИ и углеводородов "
           "(УВС), исполнение ЛКУ (план/факт) и нарушения без входа и капчи. ИИН и ФИО частных лиц скрываются."),
    # Земля
    Source("land", "egkn_gov4c", "egkn", "https://map.gov4c.kz/egkn", "Публичная кадастровая карта ЕГКН",
           ("search", "get_parcel", "parcels_at", "parcels_at_xy", "find_district", "list_districts", "wms_map_url"),
           "Участок по 11-значному кадастровому номеру модуль берет сам. Для поиска по адресу модуль сам "
           "подбирает регион и район из текста (или перебирает районы Астаны, Алматы и Шымкента), а для точки "
           "в этих городах автоматически выбирает район и проекцию EPSG:10943..10949. Для остальных регионов "
           "и РКА найдите коды через egkn_find_district и передайте district_code и region_code. "
           "В адресах ЕГКН учитывает казахские буквы (например Достық, а не Достык)."),
    Source("land", "aisgzk", "aisgzk", "https://aisgzk.kz/aisgzk/ru/content/maps", "Кадастровая карта АИС ГЗК",
           ("service_layers", "layer_for_district", "get_parcel"),
           "Поиск участка на сайте может отвечать 404, тогда используйте egkn_get_parcel."),
    # Закупки
    Source("procurement", "zakup_gov_kz", "zakup", "https://zakup.gov.kz", "Единая платформа закупок",
           ("search_lots", "get_lot", "search_announcements", "get_announcement",
            "get_announcement_files", "read_document", "search_plan_items",
            "search_organizations", "list_unreliable_suppliers", "list_contracts",
            "search_contracts", "get_contract", "dict_values"),
           "Для договоров организации используйте zakup_search_contracts (по БИН или названию) и "
           "zakup_get_contract (карточка и PDF); для техспецификаций и файлов объявлений ЭГЗ без браузера - "
           "zakup_get_announcement_files и zakup_read_document."),
    # Право
    Source("law", "zan_gov_kz", "zan", "https://zan.gov.kz", "Эталонный контрольный банк НПА",
           ("search_npa", "get_npa", "get_npa_full_text")),
    Source("law", "zan_index", "zanidx", "https://zan.gov.kz", "Локальный индекс действующих НПА zan.gov.kz",
           ("find_npa", "index_info"),
           "Офлайн-поиск по снимку карточек банка на дату из zan_index_info (сейчас 21.12.2026), без запросов к сайту. "
           "Изменения, акты об утрате силы и местные акты в индекс не входят. "
           "Полный текст найденного акта: zan_get_npa_full_text с его id."),
    Source("law", "adilet", "adilet", "https://adilet.zan.kz/rus", "Әділет",
           ("adilet_url", "parse_adilet_number", "search_docs", "get_doc", "find_zan_id"),
           "Поиск и тексты идут через old.adilet.zan.kz (нужны системные сертификаты truststore); "
           "find_zan_id переходит от номера adilet к карточке zan.gov.kz через офлайн-индекс."),
    Source("law", "legalacts", "legalacts", "https://legalacts.egov.kz", "Открытые НПА",
           ("search_drafts", "get_draft")),
    Source("law", "gov_kz", "govkz", "https://www.gov.kz", "Единый портал госорганов gov.kz",
           ("list_ministries", "search_documents", "get_document",
            "search_news", "get_news_item", "get_structure"),
           "Сначала найдите slug госоргана через govkz_list_ministries (например minfin, dsm, maidd, astana). "
           "Для поиска ведомственных приказов и отчетов вызывайте govkz_search_documents и govkz_get_document "
           "(прямые ссылки на PDF/DOCX); для новостей и пресс-релизов - govkz_search_news и govkz_get_news_item; "
           "для БИН, руководства, комитетов и подведомственных организаций - govkz_get_structure."),
    Source("law", "sud_gov_kz", "sud", "https://sud.gov.kz", "Верховный Суд РК (судебная практика и публикации)",
           ("list_practice_reviews", "list_plenary_resolutions", "search_site"),
           "Открытые обзоры судебной практики (DOCX/PDF), постановления пленарного заседания и поиск "
           "публикаций на sud.gov.kz. Поиск конкретных дел по БИН в Судебном кабинете (portal-sot.kz) требует ЭЦП."),
    # Бюджет и обращения
    Source("budget", "budget_egov", "budget", "https://budget.egov.kz", "Открытые бюджеты",
           ("search_budget", "get_budget_program")),
    Source("budget", "dialog_egov", "dialog", "https://dialog.egov.kz", "Открытый диалог",
           ("search_dialog", "get_dialog_page"),
           "ИИН и телефоны в ответах скрываются."),
    Source("budget", "invest_gov", "invest", "https://invest.gov.kz", "Kazakh Invest",
           ("search_site", "list_press_releases", "list_invest_projects", "get_invest_project")),
    # Статистика
    Source("stats", "taldau", "taldau", "https://taldau.stat.gov.kz", "Талдау, открытый API статистики",
           ("search_indicator", "get_periods", "get_segments", "get_attributes", "get_index_periods",
            "get_tree", "find_region_segment", "get_region_values", "region_feed", "industry_feed")),
    Source("stats", "new_taldau", "new_taldau", "https://new-taldau.stat.gov.kz", "Новый Талдау, таблицы и выгрузка XLSX",
           ("search_indicator", "get_indicator", "get_table", "export_xlsx"),
           "Другой бэкенд, чем у taldau. Таблица по регионам за доступные годы, выгрузка XLSX в указанную папку."),
    Source("stats", "ai_taldau", "ai_taldau", "https://ai-taldau.stat.gov.kz", "AI TALDAU, диалоговый помощник БНС",
           ("ask", "create_report", "download_report"),
           "Отвечает на вопросы по статистике РК на естественном языке (ru, kk, en), отдает таблицу, "
           "данные дашборда и формирует отчеты PDF, DOCX, PPTX и XLSX. Ответ идет 15..30 секунд."),
    Source("stats", "stat_gov_kz", "stat", "https://stat.gov.kz", "Бюро национальной статистики, поиск, таблицы и файлы",
           ("region_summary", "search_site", "list_table_names", "list_tables", "download_file", "read_xlsx"),
           "Для свежих сводных цифр по Казахстану и всем 20 регионам (население, инфляция, безработица, ВРП, доходы) "
           "вызывайте region_summary (отвечает за <1с). "
           "Последний выпуск таблицы берите через list_tables (поиск по сайту свежие файлы находит плохо). "
           "Числа из xlsx читает read_xlsx, сверяйте месяц в названии выпуска. "
           "Реальная цена: индекс цены делите на индекс потребительских цен того же региона и той же базы "
           "(жилье name_id=19521, лист 1; ИПЦ name_id=19117, лист 2 по регионам, есть база декабрь 2020). "
           "Для города берите инфляцию города, а не страны."),
    Source("companies", "stat_juridical", "stat_jur", "https://stat.gov.kz/ru/juridical/by/bin/",
           "Бизнес-регистр БНС РК (СБР и КАТО)", ("get_company", "list_rcuts", "get_kato"),
           "Поиск юрлица по БИН (get_company) перенесен БНС в кабинет пользователя с авторизацией; "
           "для открытых данных по БИН используйте eqazyna, dfo, zakup или aifc_aix. "
           "Открытые справочники list_rcuts (даты срезов СБР) и get_kato (КАТО) работают без входа."),
    Source("stats", "qamqor", "qamqor", "https://qamqor.gov.kz/crimestat/ru/indicators", "Правовая статистика",
           ("organ_name", "find_organ", "get_meta", "get_month", "get_value", "compare_years")),
    # Экономика и жилье
    Source("economy", "nationalbank", "nbk", "https://nationalbank.kz", "Национальный Банк",
           ("key_rates", "base_rate_history", "current_base_rate", "exchange_rates",
            "exchange_rate_history", "bank_loans", "mortgage_loans")),
    Source("economy", "enpf", "enpf", "https://www.enpf.kz", "ЕНПФ",
           ("enpf_withdrawals", "housing_withdrawals_by_region", "indicator")),
    Source("economy", "krisha", "krisha", "https://krisha.kz", "Krisha.kz",
           ("price_per_m2_trend", "listing_views", "price_analysis", "search_url",
            "parse_search_html", "search_listings"),
           "Поиск объявлений закрыт проверкой браузера: откройте адрес из krisha_search_url в браузере, "
           "сохраните HTML страницы и передайте его в krisha_parse_search_html."),
    Source("economy", "enbek", "enbek", "https://enbek.kz/ru/search/vacancy", "Электронная биржа труда enbek.kz",
           ("search_vacancies", "salary_summary", "get_vacancy"),
           "Только открытые вакансии работодателей и рыночные вилки зарплат (резюме и личные контакты "
           "не собираются). Фильтр employer принимает название компании или код pou (поиск по 12-значному "
           "БИН на сайте не индексируется). Для сводки зарплат по профессии и региону вызывайте enbek_salary_summary."),
    Source("economy", "ardfm", "ardfm", "https://www.gov.kz/memleket/entities/ardfm",
           "АРРФР, финрегулятор РК (лицензии и черный список)",
           ("check_financial_org", "check_blacklist", "list_licensed", "search_enforcement_news"),
           "Проверка банков, страховых, брокеров, УИП, МФО/ломбардов/КТ, коллекторов и черный список "
           "нелицензированных проектов и финансовых пирамид АРРФР (doc 318075, 282950, 230091 и SSR-реестры gov.kz). "
           "Для сквозной проверки за 1 шаг вызывайте ardfm_check_financial_org."),
    # Домены
    Source("whois", "nic_kz", "nic", "https://nic.kz/ru/whois", "KazNIC, реестр .kz",
           ("whois_kz", "rdap_kz", "whois_port43", "new_domains")),
    Source("whois", "ps_kz", "ps", "https://www.ps.kz/ru/domains/whois", "PS.kz WHOIS", ("whois_ps",),
           hidden=("query",)),
    Source("whois", "hoster_kz", "hoster", "https://hoster.kz/whois/", "Hoster.kz WHOIS", ("whois_hoster",),
           "Только через браузер: сайт запрещает автоматический доступ. Используйте nic, ps или whoiskz."),
    Source("whois", "whois_kz", "whoiskz", "https://whois.kz", "WhoisKZ", ("whois_whoiskz",)),
]

# Короткие имена там, где префикс и имя функции повторяют друг друга.
TOOL_NAMES = {
    ("nic_kz", "whois_kz"): "nic_whois",
    ("nic_kz", "rdap_kz"): "nic_rdap",
    ("ps_kz", "whois_ps"): "ps_whois",
    ("hoster_kz", "whois_hoster"): "hoster_whois",
    ("whois_kz", "whois_whoiskz"): "whoiskz_whois",
    ("enpf", "enpf_withdrawals"): "enpf_withdrawals",
    ("zan_index", "find_npa"): "zan_find_npa",
    ("zan_index", "index_info"): "zan_index_info",
    ("adilet", "adilet_url"): "adilet_url",
    ("adilet", "parse_adilet_number"): "adilet_parse_number",
    ("budget_egov", "search_budget"): "budget_search",
    ("budget_egov", "get_budget_program"): "budget_get_program",
    ("dialog_egov", "search_dialog"): "dialog_search",
    ("dialog_egov", "get_dialog_page"): "dialog_get_page",
    ("invest_gov", "list_invest_projects"): "invest_list_projects",
    ("invest_gov", "get_invest_project"): "invest_get_project",
}


# --------------------------------------------------------------------------- ошибки

class ToolFailure(_ToolError):
    """Понятное сообщение об ошибке вместо трейсбека: клиент получает текст с isError=true."""


BROWSER_CHECK = (
    "Сначала проверь, есть ли у тебя инструмент управления браузером (browser use): MCP-сервер "
    "браузера вроде Playwright MCP или Chrome DevTools MCP, расширение браузера или встроенный "
    "браузер клиента. Если такого инструмента нет, ничего не обходи и не подбирай запросы вслепую: "
    "попроси пользователя подключить браузер и коротко скажи как (пример настройки в README, "
    "раздел \"Подключение браузера\"), а пока верни ему адрес страницы для ручного просмотра."
)

# Инструменты для сайтов "только через браузер": к их ответу добавляется BROWSER_CHECK.
EMPTY_RESULT = (
    "Пустой результат. Это может значить, что ничего не найдено, а может, что сайт не отдал данные. "
    "Прежде чем отвечать пользователю, проверь тот же запрос на сайте в браузере. "
    "Не подставляй вместо ответа контрольные примеры из README: они только для проверки модулей. "
    "Если браузера нет и проверить нельзя, прямо скажи пользователю, что данных нет."
)

BROWSER_ONLY_TOOLS = {"elicense_find_licenses", "krisha_search_url", "hoster_whois", "stat_jur_get_company"}


def _rel(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def _repair_steps(src: Source, func: str) -> str:
    module_path = SOURCES_DIR / src.folder / f"{src.module}.py"
    readme_path = SOURCES_DIR / src.folder / "README.md"
    return (
        "Как починить (подробно в AGENTS.md в корне репозитория):\n"
        f"0. {BROWSER_CHECK}\n"
        f"1. Открой {src.site} в браузере и выполни тот же поиск вручную, что делает функция {func} "
        f"(запрос и параметры описаны в начале модуля и в README).\n"
        "2. Если сайт показал капчу или просит вход, не обходи их: отметь функцию как \"только через браузер\" "
        "и сообщи пользователю.\n"
        "3. В сетевых запросах страницы (вкладка Network) найди запрос, который возвращает нужные данные: "
        "новый адрес, параметры, заголовки или новую разметку.\n"
        "4. Повтори этот запрос со страницы через fetch и убедись, что он работает без cookie и входа.\n"
        f"5. Обнови модуль: {_rel(module_path)} (полный путь {module_path}).\n"
        f"6. Прогони модуль локально (python {_rel(module_path)}) и сверь результат с контрольными "
        f"значениями в {_rel(readme_path)}. Цифры могли законно измениться: сверяй с тем, что видно на сайте.\n"
        "7. Обнови дату в строке \"Что проверено\" в модуле и описание запроса в README, затем перезапусти сервер."
    )


def _header(src: Source, tool: str, func: str) -> str:
    module_path = SOURCES_DIR / src.folder / f"{src.module}.py"
    return (
        f"Инструмент {tool} не сработал.\n"
        f"Сайт: {src.title}, {src.site}\n"
        f"Функция: {src.module}.{func}\n"
        f"Модуль: {_rel(module_path)}\n"
        f"Описание и контрольные значения: {_rel(SOURCES_DIR / src.folder / 'README.md')}\n"
    )


def explain_error(exc: BaseException, src: Source, tool: str, func: str) -> str:
    """Превращает исключение в сообщение для агента."""
    import requests  # noqa: PLC0415

    name = type(exc).__name__
    text = str(exc).strip()[:600] or name
    head = _header(src, tool, func)
    repair = _repair_steps(src, func)

    if name == "BrowserRequired":
        return (head + f"Что случилось: данные доступны только через браузер: {text}\n"
                "Это ожидаемое ограничение, а не поломка. Открой адрес в браузере и найди данные там. "
                "Не подставляй вместо ответа контрольные примеры из README: они только для проверки модулей. "
                + ("Для поиска Krisha: сохрани HTML страницы и передай его в krisha_parse_search_html. "
                   if src.prefix == "krisha" else "")
                + "Капчу и вход не обходи.\n" + BROWSER_CHECK)
    if "DATA_EGOV_API_KEY" in text or "KGD_PORTAL_TOKEN" in text:
        return (head + f"Что случилось: не задан ключ доступа. {text}\n"
                "Это настройка, а не поломка: задай переменную окружения в конфигурации MCP-клиента "
                "и перезапусти сервер (см. раздел \"Ключи\" в README). Без ключа данные смотрят только "
                "вручную на сайте. " + BROWSER_CHECK)
    if isinstance(exc, TimeoutError) or isinstance(exc, requests.exceptions.Timeout):
        return (head + f"Что случилось: сайт не ответил вовремя ({text}).\n"
                "Повтори вызов позже. Некоторые сайты отвечают только из Казахстана или медленно "
                "в рабочее время. Если ошибка повторяется и сайт в браузере открывается, значит "
                "изменился запрос.\n" + repair)
    if isinstance(exc, requests.exceptions.SSLError):
        return (head + f"Что случилось: ошибка сертификата ({text}).\n"
                "Часть госсайтов подписана национальным удостоверяющим центром РК, которого нет "
                "в стандартном списке доверенных. Не отключай проверку сертификата: установи корневой "
                "сертификат НУЦ РК в систему или используй другой источник (для НПА это zan_*).")
    if isinstance(exc, requests.exceptions.ConnectionError):
        return (head + f"Что случилось: нет соединения с сайтом ({text}).\n"
                "Проверь интернет и открывается ли сайт в браузере. Некоторые сайты закрыты для "
                "адресов вне Казахстана. Если сайт открывается, а адрес запроса нет, значит он сменился.\n"
                + repair)
    if isinstance(exc, requests.exceptions.HTTPError):
        code = exc.response.status_code if exc.response is not None else None
        if code in (401, 403, 429):
            return (head + f"Что случилось: сайт отказал в доступе (HTTP {code}). {text}\n"
                    "Возможно, нужен ключ, включилась защита от ботов или слишком много запросов. "
                    "Подожди и повтори. Если в браузере тот же поиск работает без входа, сверь "
                    "запрос с тем, что шлет страница.\n" + repair)
        if code is not None and code >= 500:
            return (head + f"Что случилось: ошибка на стороне сайта (HTTP {code}). Повтори позже. "
                    "Если ошибка держится, а в браузере сайт работает, значит изменился запрос.\n" + repair)
        return (head + f"Что случилось: сайт ответил HTTP {code}, похоже, изменился адрес или параметры "
                f"запроса. {text}\n" + repair)
    if name == "LayoutChanged" or isinstance(
            exc, (requests.exceptions.JSONDecodeError, json.JSONDecodeError,
                  KeyError, IndexError, AttributeError, LookupError)):
        return (head + f"Что случилось: ответ пришел, но в неожиданном формате ({name}: {text}). "
                "Скорее всего, сайт сменил дизайн или формат данных.\n" + repair)
    if isinstance(exc, (ValueError, TypeError)):
        return (head + f"Что случилось: {name}: {text}\n"
                "Сначала проверь аргументы вызова (допустимые значения описаны в инструменте). "
                "Если аргументы верны, значит изменился ответ сайта.\n" + repair)
    return (head + f"Что случилось: {name}: {text}\n" + repair)


# --------------------------------------------------------------------------- обертки, кэш, ретраи, аннотации

# Инструменты, которые могут писать файлы на диск или создавать серверные задачи (не read-only).
WRITE_TOOLS: frozenset[str] = frozenset({
    "dfo_download_file",
    "zakup_read_document",
    "zan_get_npa_full_text",
    "adilet_get_doc",
    "new_taldau_export_xlsx",
    "ai_taldau_create_report",
    "ai_taldau_download_report",
    "stat_download_file",
})

# Чисто локальные инструменты без сетевых запросов (openWorldHint=False).
OFFLINE_TOOLS: frozenset[str] = frozenset({
    "zan_find_npa",
    "zan_index_info",
    "adilet_url",
    "adilet_parse_number",
    "qamqor_organ_name",
    "qamqor_find_organ",
    "egkn_wms_map_url",
    "krisha_search_url",
    "krisha_parse_search_html",
    "elicense_find_licenses",
    "hoster_whois",
    "stat_jur_get_company",
})

_NON_IDEMPOTENT_TOOLS: frozenset[str] = frozenset({
    "dfo_download_file",
    "new_taldau_export_xlsx",
    "ai_taldau_create_report",
    "ai_taldau_download_report",
    "stat_download_file",
})


class _InflightCall:
    __slots__ = ("event", "result")

    def __init__(self) -> None:
        self.event = anyio.Event()
        self.result: str | None = None


_CACHE_LOCK = threading.Lock()
_RESULT_CACHE: collections.OrderedDict[tuple[str, str], tuple[float, str]] = collections.OrderedDict()
_INFLIGHT_BY_LOOP: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def _loop_inflight() -> dict[tuple[str, str], _InflightCall] | None:
    """Возвращает словарь in-flight вызовов, изолированный в пределах текущего event loop."""
    try:
        import asyncio  # noqa: PLC0415

        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    with _CACHE_LOCK:
        bucket = _INFLIGHT_BY_LOOP.get(loop)
        if bucket is None:
            bucket = {}
            _INFLIGHT_BY_LOOP[loop] = bucket
        return bucket


def clear_cache() -> None:
    """Очищает in-memory TTL-кэш ответов инструментов."""
    with _CACHE_LOCK:
        _RESULT_CACHE.clear()


def _is_write_call(tool: str, kwargs: dict[str, typing.Any]) -> bool:
    if tool in _NON_IDEMPOTENT_TOOLS:
        return True
    if kwargs.get("save_to") or kwargs.get("folder"):
        return True
    return False


def _is_cacheable(tool: str, kwargs: dict[str, typing.Any]) -> bool:
    if CACHE_TTL <= 0 or tool in BROWSER_ONLY_TOOLS or _is_write_call(tool, kwargs):
        return False
    return True


def _cache_key(tool: str, kwargs: dict[str, typing.Any]) -> tuple[str, str]:
    return (tool, json.dumps(kwargs, sort_keys=True, ensure_ascii=False, default=str, separators=(",", ":")))


def _cache_get(key: tuple[str, str]) -> str | None:
    now = time.monotonic()
    with _CACHE_LOCK:
        entry = _RESULT_CACHE.get(key)
        if entry is None:
            return None
        ts, val = entry
        if (now - ts) > CACHE_TTL:
            _RESULT_CACHE.pop(key, None)
            return None
        _RESULT_CACHE.move_to_end(key)
        return val


def _cache_put(key: tuple[str, str], val: str) -> None:
    now = time.monotonic()
    with _CACHE_LOCK:
        _RESULT_CACHE[key] = (now, val)
        _RESULT_CACHE.move_to_end(key)
        while len(_RESULT_CACHE) > CACHE_MAX_ITEMS:
            _RESULT_CACHE.popitem(last=False)


def _is_transient_error(exc: BaseException) -> bool:
    try:
        import requests  # noqa: PLC0415
    except Exception:  # noqa: BLE001
        return False
    if isinstance(exc, requests.exceptions.HTTPError):
        code = exc.response.status_code if exc.response is not None else None
        return code in (502, 503, 504)
    if isinstance(exc, requests.exceptions.ConnectionError) and not isinstance(exc, requests.exceptions.SSLError):
        return True
    return False


def _debug_log(tool: str, ms: float, cache_hit: bool = False, retries: int = 0,
               chars: int = 0, error: str = "") -> None:
    if os.environ.get("KZ_OSINT_DEBUG", "").strip().lower() not in ("1", "true", "yes"):
        return
    rec: dict[str, typing.Any] = {
        "tool": tool,
        "ms": round(ms, 1),
        "cache_hit": cache_hit,
        "retries": retries,
        "chars": chars,
    }
    if error:
        rec["error"] = error
    try:
        sys.stderr.write(json.dumps(rec, ensure_ascii=False) + "\n")
        sys.stderr.flush()
    except Exception:  # noqa: BLE001
        pass


def _trim_doc(text: str, limit: int = 140) -> str:
    """Обрезает краткое описание по границе слова без обрыва слова посередине."""
    s = " ".join((text or "").split())
    if len(s) <= limit:
        return s
    cut = s[: max(1, limit - 3)]
    sp = cut.rfind(" ")
    if sp >= limit // 2:
        cut = cut[:sp]
    return cut.rstrip(" ,;:-") + "..."


def _clean_annotation(tp):
    """Iterable[x] -> list[x]: так агенту проще передавать списки."""
    origin = typing.get_origin(tp)
    if origin in (collections.abc.Iterable, typing.Iterable):
        args = typing.get_args(tp)
        return list[args[0]] if args else list
    if origin in (typing.Union, types.UnionType):
        args = tuple(_clean_annotation(a) for a in typing.get_args(tp))
        return typing.Union[args]
    return tp


def _prune_empty_values(obj: typing.Any) -> typing.Any:
    """Убирает из словарей пустые ключи (None и '') перед сериализацией в MCP для экономии токенов.
    Значения False, 0, 0.0, [] и {} сохраняются, чтобы не терять семантику (found=False, red_flags=[])."""
    if isinstance(obj, dict):
        return {
            k: _prune_empty_values(v)
            for k, v in obj.items()
            if v is not None and v != ""
        }
    if isinstance(obj, list):
        return [_prune_empty_values(v) for v in obj]
    if isinstance(obj, tuple):
        return tuple(_prune_empty_values(v) for v in obj)
    return obj


def _compact_json(obj: typing.Any) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str, separators=(",", ":"))


def _truncate_text_fallback(text: str, limit: int) -> str:
    return (
        text[:limit]
        + f"\n\n[Ответ обрезан: показано {limit} из {len(text)} символов. "
        "Сузьте запрос (фильтры, страница, limit) или увеличьте KZ_OSINT_MAX_CHARS.]"
    )


def _truncate_list_json(items: list, limit: int) -> str | None:
    """Структурно усекает список в валидный JSON в пределах limit символов (минимум 1 элемент)."""
    total = len(items)
    if total == 0:
        return None
    lo, hi = 1, total
    best: str | None = None
    while lo <= hi:
        mid = (lo + hi) // 2
        payload = {
            "items": items[:mid],
            "_truncated": True,
            "_shown": mid,
            "_total": total,
            "_hint": "Сузьте запрос (фильтры, страница, limit) или увеличьте KZ_OSINT_MAX_CHARS.",
        }
        cand = _compact_json(payload)
        if len(cand) <= limit:
            best = cand
            lo = mid + 1
        else:
            hi = mid - 1
    return best


def _truncate_dict_json(data: dict, limit: int) -> str | None:
    """Если внутри словаря есть крупный список, усекает его, сохраняя валидный JSON (минимум 1 элемент)."""
    list_keys = [
        (len(_compact_json(v)), k)
        for k, v in data.items()
        if isinstance(v, list) and len(v) > 1
    ]
    if not list_keys:
        return None
    _, target_key = max(list_keys)
    orig_list = data[target_key]
    total = len(orig_list)
    lo, hi = 1, total
    best: str | None = None
    while lo <= hi:
        mid = (lo + hi) // 2
        clone = dict(data)
        clone[target_key] = orig_list[:mid]
        clone["_truncated"] = True
        clone["_truncated_field"] = target_key
        clone["_shown"] = mid
        clone["_total"] = total
        cand = _compact_json(clone)
        if len(cand) <= limit:
            best = cand
            lo = mid + 1
        else:
            hi = mid - 1
    return best


def _to_text(result) -> str:
    if isinstance(result, str):
        text = result
    else:
        pruned = _prune_empty_values(result)
        text = _compact_json(pruned)
        if len(text) > MAX_CHARS:
            if isinstance(pruned, list):
                structured = _truncate_list_json(pruned, MAX_CHARS)
                if structured is not None:
                    return structured
            elif isinstance(pruned, dict):
                structured = _truncate_dict_json(pruned, MAX_CHARS)
                if structured is not None:
                    return structured
            return _truncate_text_fallback(text, MAX_CHARS)
        return text
    if len(text) > MAX_CHARS:
        return _truncate_text_fallback(text, MAX_CHARS)
    return text


async def _run_blocking(fn, kwargs, offline: bool = False):
    if not offline:
        _ensure_truststore()
    call = functools.partial(fn, **kwargs)
    with anyio.fail_after(TIMEOUT):
        try:
            return await anyio.to_thread.run_sync(call, abandon_on_cancel=True)
        except TypeError:  # старые версии anyio
            return await anyio.to_thread.run_sync(call, cancellable=True)


def _make_annotations(title: str, read_only: bool, open_world: bool):
    if _ToolAnnotations is None:
        return None
    try:
        return _ToolAnnotations(
            title=title,
            readOnlyHint=read_only,
            destructiveHint=False,
            idempotentHint=read_only,
            openWorldHint=open_world,
        )
    except Exception:  # noqa: BLE001
        return None


def make_tool(src: Source, func_name: str, fn, include_note: bool = True):
    tool = TOOL_NAMES.get((src.module, func_name), f"{src.prefix}_{func_name}")
    hints = typing.get_type_hints(fn)
    sig = inspect.signature(fn)
    hidden = HIDDEN_PARAMS | set(src.hidden)
    params = []
    var_kw = None
    for p in sig.parameters.values():
        if p.kind is p.VAR_KEYWORD:
            var_kw = p.name
            continue
        if p.kind is p.VAR_POSITIONAL or (p.name in hidden and p.default is not p.empty):
            continue
        ann = _clean_annotation(hints.get(p.name, typing.Any))
        params.append(p.replace(annotation=ann, kind=p.KEYWORD_ONLY if p.kind is p.KEYWORD_ONLY
                                else p.POSITIONAL_OR_KEYWORD))
    if var_kw:
        params.append(inspect.Parameter(var_kw, inspect.Parameter.KEYWORD_ONLY,
                                        default=None, annotation=typing.Optional[dict]))
    new_sig = inspect.Signature(params, return_annotation=str)
    is_offline = tool in OFFLINE_TOOLS

    async def wrapper(**kwargs):
        started = time.perf_counter()
        extra = kwargs.pop(var_kw, None) if var_kw else None
        if extra:
            kwargs.update(extra)

        cacheable = _is_cacheable(tool, kwargs)
        ckey = _cache_key(tool, kwargs) if cacheable else None
        inflight = _loop_inflight() if ckey is not None else None
        entry: _InflightCall | None = None

        if ckey is not None:
            while True:
                cached = _cache_get(ckey)
                if cached is not None:
                    _debug_log(tool, (time.perf_counter() - started) * 1000.0, cache_hit=True, chars=len(cached))
                    return cached
                if inflight is None:
                    break
                existing = inflight.get(ckey)
                if existing is not None:
                    await existing.event.wait()
                    if existing.result is not None:
                        _debug_log(tool, (time.perf_counter() - started) * 1000.0, cache_hit=True, chars=len(existing.result))
                        return existing.result
                    # Leader завершился ошибкой/отменой/пусто: повторяем цикл, чтобы ровно один стал новым leader.
                    continue
                entry = _InflightCall()
                inflight[ckey] = entry
                break

        retries_used = 0
        max_attempts = 1 + (0 if (_is_write_call(tool, kwargs) or is_offline) else RETRY_COUNT)
        try:
            result = None
            for attempt in range(max_attempts):
                try:
                    result = await _run_blocking(fn, kwargs, offline=is_offline)
                    break
                except TimeoutError as exc:
                    _debug_log(tool, (time.perf_counter() - started) * 1000.0, retries=retries_used, error="TimeoutError")
                    raise ToolFailure(explain_error(exc, src, tool, func_name)) from None
                except Exception as exc:  # noqa: BLE001
                    if attempt + 1 < max_attempts and _is_transient_error(exc):
                        retries_used += 1
                        await anyio.sleep(RETRY_BACKOFF * (attempt + 1))
                        continue
                    _debug_log(
                        tool,
                        (time.perf_counter() - started) * 1000.0,
                        retries=retries_used,
                        error=type(exc).__name__,
                    )
                    raise ToolFailure(explain_error(exc, src, tool, func_name)) from None

            text = _to_text(result)
            is_empty = result is None or result == {} or result == [] or result == "" or (
                isinstance(result, dict) and text == "{}"
            )
            if is_empty:
                text += "\n\n" + EMPTY_RESULT
            if tool in BROWSER_ONLY_TOOLS:
                text += "\n\nЭтот сайт работает только через браузер. " + BROWSER_CHECK
            if ckey is not None and not is_empty:
                _cache_put(ckey, text)
                if entry is not None:
                    entry.result = text
            _debug_log(tool, (time.perf_counter() - started) * 1000.0, retries=retries_used, chars=len(text))
            return text
        finally:
            if ckey is not None and inflight is not None and entry is not None:
                if inflight.get(ckey) is entry:
                    inflight.pop(ckey, None)
                entry.event.set()

    wrapper.__name__ = tool
    wrapper.__qualname__ = tool
    wrapper.__signature__ = new_sig
    wrapper.__annotations__ = {p.name: p.annotation for p in params} | {"return": str}

    doc = inspect.getdoc(fn) or ""
    wrapper._kz_summary = _extract_doc_summary(doc)
    parts = [f"Источник: {src.title} ({src.site})."]
    if include_note and src.note:
        parts.append(src.note)
    if doc:
        parts.append(doc)
    if var_kw:
        parts.append(f"Дополнительные параметры передавайте словарем в аргументе {var_kw}.")
    description = "\n\n".join(parts)
    return tool, wrapper, description


def _ensure_source_paths() -> None:
    root_src = str(SOURCES_DIR)
    if root_src not in sys.path:
        sys.path.append(root_src)
    for folder in sorted({s.folder for s in SOURCES}):
        path = str(SOURCES_DIR / folder)
        if path not in sys.path:
            sys.path.append(path)


def _load_source_tools(src: Source, dedup_notes: bool = True) -> list[tuple[str, typing.Callable, str, Source]]:
    _ensure_source_paths()
    module = importlib.import_module(src.module)
    out = []
    for idx, func_name in enumerate(src.functions):
        fn = getattr(module, func_name)
        tool, wrapper, description = make_tool(src, func_name, fn, include_note=(idx == 0 or not dedup_notes))
        out.append((tool, wrapper, description, src))
    return out


def load_tools() -> list[tuple[str, typing.Callable, str, Source]]:
    tools = []
    _ensure_source_paths()
    for src in SOURCES:
        tools.extend(_load_source_tools(src, dedup_notes=True))
    return tools


_COMPACT_PARAM_ALIASES: dict[str, tuple[str, ...]] = {
    "organization": ("query", "q", "bin", "iin_bin", "org", "company"),
    "bin_or_name_or_id": ("bin_or_name", "object_id", "query", "q", "bin", "organization"),
    "bin_or_name": ("query", "q", "bin", "organization"),
    "query_or_bin": ("query", "q", "bin", "bin_number", "bin_or_name", "name", "organization"),
    "owner_bin": ("bin", "bin_number", "iin_bin"),
    "bin_number": ("bin", "iin_bin", "query", "q"),
    "company_id_or_bin": ("bin", "company_id", "query", "q", "id"),
    "sec_code": ("ticker", "symbol", "code", "query"),
    "agency": ("ministry", "org", "slug", "project"),
    "doc_id": ("id", "url"),
    "news_id_or_slug": ("id", "news_id", "slug", "url"),
    "vacancy_id": ("id", "url"),
    "auction_id": ("id", "auction_number", "number"),
    "object_id": ("id", "project_id"),
    "announcement_id": ("announcement_number", "number"),
    "lat": ("latitude",),
    "lon": ("longitude", "lng"),
    "text": ("query", "q", "address"),
    "question": ("query", "q", "text", "prompt"),
    "query": ("q", "text"),
    "param": ("indicator", "metric", "name", "type"),
    "title_contains": ("query", "q"),
}

_INT_STR_RE = re.compile(r"^[+-]?\d+$")
_BOOL_TRUE = {"true", "1", "yes", "y", "да", "on"}
_BOOL_FALSE = {"false", "0", "no", "n", "нет", "off"}


def _unwrap_union_types(ann: typing.Any) -> list[typing.Any]:
    origin = typing.get_origin(ann)
    if origin in (typing.Union, types.UnionType):
        return [a for a in typing.get_args(ann) if a is not type(None)]
    if ann in (inspect.Parameter.empty, typing.Any, None):
        return []
    return [ann]


def _coerce_value(val: typing.Any, ann: typing.Any) -> typing.Any:
    """Мягкое приведение типов для параметров из словаря params в --compact и --minimal.
    Если str допустим в аннотации (например int | str), строки не приводятся, чтобы не терять ведущие нули."""
    if val is None:
        return None
    targets = _unwrap_union_types(ann)
    if not targets:
        return val
    # Если передана JSON-строка списка и list допустим (например list[str] | str), разбираем список.
    if isinstance(val, str):
        s_strip = val.strip()
        if s_strip.startswith("["):
            list_target = next((t for t in targets if typing.get_origin(t) is list or t is list), None)
            if list_target is not None:
                try:
                    parsed = json.loads(s_strip)
                    if isinstance(parsed, list):
                        elem_args = typing.get_args(list_target)
                        elem_t = elem_args[0] if elem_args else typing.Any
                        return [_coerce_value(x, elem_t) for x in parsed]
                except json.JSONDecodeError:
                    pass
    # Если передана строка и str разрешен аннотацией (например bin_number или object_id: int | str) - оставляем как есть
    if isinstance(val, str) and str in targets:
        return val

    for t in targets:
        origin = typing.get_origin(t)
        if t is bool:
            if isinstance(val, bool):
                return val
            if isinstance(val, str):
                low = val.strip().lower()
                if low in _BOOL_TRUE:
                    return True
                if low in _BOOL_FALSE:
                    return False
        elif t is int:
            if isinstance(val, int) and not isinstance(val, bool):
                return val
            if isinstance(val, str) and _INT_STR_RE.match(val.strip()):
                return int(val.strip())
        elif t is float:
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                return float(val)
            if isinstance(val, str):
                s = val.strip().replace(",", ".")
                try:
                    return float(s)
                except ValueError:
                    pass
        elif t is str:
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                return str(val)
        elif origin is list or t is list:
            elem_args = typing.get_args(t)
            elem_t = elem_args[0] if elem_args else typing.Any
            if isinstance(val, list):
                return [_coerce_value(x, elem_t) for x in val]
            if isinstance(val, str):
                s = val.strip()
                if s.startswith("["):
                    try:
                        parsed = json.loads(s)
                        if isinstance(parsed, list):
                            return [_coerce_value(x, elem_t) for x in parsed]
                    except json.JSONDecodeError:
                        pass
                return [_coerce_value(s, elem_t)]
            return [_coerce_value(val, elem_t)]
    return val


def _normalize_compact_params(wrapper: typing.Callable, call_args: dict[str, typing.Any]) -> dict[str, typing.Any]:
    sig = inspect.signature(wrapper)
    sig_params = set(sig.parameters)
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
    out = dict(call_args)
    for target, aliases in _COMPACT_PARAM_ALIASES.items():
        if target in sig_params and target not in out:
            for alias in aliases:
                if alias in out and alias not in sig_params:
                    out[target] = out.pop(alias)
                    break
    if not has_var_kw:
        extra = sorted(k for k in out if k not in sig_params)
        if extra:
            raise TypeError(f"неизвестные параметры: {', '.join(extra)}")
    for name, param in sig.parameters.items():
        if name in out:
            out[name] = _coerce_value(out[name], param.annotation)
    return out


_HTTP_TAIL_RE = re.compile(
    r"(?:\s*(?:Запрос(?:\s+[^:]{0,25})?:|[\-–:])\s*|\s+)(?:GET|POST)\s+(?:https?://\S+|/\S+).*$",
    re.I,
)


def _extract_doc_summary(doc: str) -> str:
    """Извлекает первую осмысленную сводную строку из docstring, очищая хвост HTTP-эндпоинта."""
    if not doc:
        return ""
    first_para = doc.split("\n\n")[0]
    first_line = " ".join(line.strip() for line in first_para.splitlines() if line.strip())
    cleaned = _HTTP_TAIL_RE.sub("", first_line).strip()
    if len(cleaned) < 8 or cleaned.endswith(":"):
        return first_line
    return cleaned


_COMPACT_GROUP_NOTES: dict[str, str] = {
    "data_egov": (
        "data_egov требует DATA_EGOV_API_KEY (кроме find_datasets); "
        "kgd lookup_bin/check_false_deals/check_unreliable работают открыто без токена, find_taxpayer требует KGD_PORTAL_TOKEN; "
        "elicense - только через браузер."
    ),
    "stat": (
        "region_summary (<1с) для цифр по РК и 20 регионам; list_tables+read_xlsx для таблиц; "
        "справочники list_rcuts (срезы СБР) и get_kato (КАТО) работают открыто, get_company требует кабинет БНС."
    ),
    "egkn": (
        "Участок по 11-значному КН берется напрямую; по адресу учитывайте казахские буквы (Достық); "
        "для регионов вне Астаны/Алматы/Шымкента сначала egkn_find_district."
    ),
    "taldau": (
        "taldau_* - старый каталог показателей; new_taldau_* - новый портал статтаблиц и экспорт XLSX."
    ),
    "nic": (
        "nic_* (RDAP/WHOIS .kz/.қаз), ps_whois, whoiskz_whois; hoster_whois - только через браузер."
    ),
}


def _format_sig(wrapper: typing.Callable) -> str:
    sig = inspect.signature(wrapper)
    parts = []
    for p in sig.parameters.values():
        if p.default is inspect.Parameter.empty:
            parts.append(p.name)
        elif p.default is None or p.default == "":
            parts.append(f"{p.name}?")
        else:
            parts.append(f"{p.name}={p.default!r}")
    return "(" + ", ".join(parts) + ")"


_COMPACT_GROUP_MAP: dict[str, str] = {
    "zanidx": "zan",
    "stat_jur": "stat",
    "aisgzk": "egkn",
    "new_taldau": "taldau",
    "kgd": "data_egov",
    "elicense": "data_egov",
    "ps": "nic",
    "hoster": "nic",
    "whoiskz": "nic",
}


def _compact_group(prefix: str) -> str:
    return _COMPACT_GROUP_MAP.get(prefix, prefix)


def _short_action_name(tool_name: str, src_prefix: str, group: str) -> str:
    if src_prefix != group and src_prefix in ("new_taldau", "aisgzk", "ps", "hoster", "whoiskz"):
        return tool_name
    if tool_name.startswith(src_prefix + "_"):
        return tool_name[len(src_prefix) + 1:]
    if tool_name.startswith(group + "_"):
        return tool_name[len(group) + 1:]
    return tool_name


def _tool_name_for(src: Source, func_name: str) -> str:
    return TOOL_NAMES.get((src.module, func_name), f"{src.prefix}_{func_name}")


def load_compact_tools() -> list[tuple[str, typing.Callable, str, Source]]:
    """Группирует все 165 функций в 27 инструментов по темам и источникам.
    Укладывается с запасом в общий лимит 32 MCP-инструментов ChatGPT Desktop / Codex
    (с учетом 4 встроенных инструментов node_repl остается <= 28 слотов)."""
    all_tools = load_tools()
    groups: dict[str, list[tuple[str, str, typing.Callable, str, Source]]] = {}
    for tool_name, wrapper, description, src in all_tools:
        group = _compact_group(src.prefix)
        short_action = _short_action_name(tool_name, src.prefix, group)
        groups.setdefault(group, []).append((short_action, tool_name, wrapper, description, src))

    compact_tools: list[tuple[str, typing.Callable, str, Source]] = []
    for group, entries in groups.items():
        # Сводим дубликаты имен действий, если вдруг совпали
        action_map: dict[str, tuple[str, typing.Callable, str]] = {}
        alias_map: dict[str, str] = {}
        action_order: list[str] = []
        lines: list[str] = []
        notes: list[str] = []
        seen_notes: set[str] = set()
        first_src = entries[0][4]

        for short_action, full_name, wrapper, description, src in entries:
            key = short_action if short_action not in action_map else full_name
            action_order.append(key)
            sig_str = _format_sig(wrapper)
            action_map[key] = (full_name, wrapper, sig_str)
            alias_map[key.lower()] = key
            alias_map[full_name.lower()] = key
            if src.note and src.note not in seen_notes:
                seen_notes.add(src.note)
                notes.append(src.note)
            doc_first = getattr(wrapper, "_kz_summary", "") or _extract_doc_summary(
                description.split("\n\n")[-1] if "\n\n" in description else ""
            )
            lines.append(f"- {key}{sig_str}: {_trim_doc(doc_first, 64)}")

        action_literal = typing.Literal.__getitem__(tuple(action_order))

        def _make_dispatcher(grp: str, amap: dict, aliases: dict, order: list[str], act_type):
            async def dispatcher(action: act_type, params: dict[str, typing.Any] | None = None) -> str:
                raw_action = str(action or "").strip()
                resolved = aliases.get(raw_action.lower())
                if not resolved:
                    close = difflib.get_close_matches(raw_action.lower(), list(aliases.keys()), n=3, cutoff=0.5)
                    hint = f" Возможно, вы имели в виду: {', '.join(close)}." if close else ""
                    allowed = ", ".join(order)
                    raise ToolFailure(
                        f"Неизвестное действие {raw_action!r} для источника {grp}.{hint} "
                        f"Доступные действия: {allowed}."
                    )
                _full_name, fn_wrapper, sig_str = amap[resolved]
                call_args: dict[str, typing.Any] = {}
                if isinstance(params, str) and params.strip():
                    try:
                        parsed = json.loads(params)
                        if isinstance(parsed, dict):
                            call_args = parsed
                        else:
                            raise ToolFailure(
                                f"Аргумент params должен быть JSON-объектом, получено {type(parsed).__name__}. "
                                f"Сигнатура {grp}(action={resolved!r}): {sig_str}"
                            )
                    except json.JSONDecodeError as exc:
                        raise ToolFailure(
                            f"Аргумент params должен быть JSON-объектом: {exc}. "
                            f"Сигнатура {grp}(action={resolved!r}): {sig_str}"
                        ) from None
                elif isinstance(params, dict):
                    call_args = dict(params)
                elif params is not None:
                    raise ToolFailure(
                        f"Аргумент params должен быть словарем, получено {type(params).__name__}. "
                        f"Сигнатура {grp}(action={resolved!r}): {sig_str}"
                    )
                try:
                    normalized = _normalize_compact_params(fn_wrapper, call_args)
                    return await fn_wrapper(**normalized)
                except TypeError as exc:
                    raise ToolFailure(
                        f"Неверные параметры для {grp}(action={resolved!r}): {exc}. "
                        f"Ожидается: {sig_str}"
                    ) from None

            dispatcher.__name__ = grp
            dispatcher.__qualname__ = grp
            p_action = inspect.Parameter("action", inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation=act_type)
            p_params = inspect.Parameter(
                "params",
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                default=None,
                annotation=typing.Optional[dict[str, typing.Any]],
            )
            dispatcher.__signature__ = inspect.Signature([p_action, p_params], return_annotation=str)
            dispatcher.__annotations__ = {
                "action": act_type,
                "params": typing.Optional[dict[str, typing.Any]],
                "return": str,
            }
            return dispatcher

        wrapper_fn = _make_dispatcher(group, action_map, alias_map, action_order, action_literal)
        header = f"{first_src.title} ({first_src.site})."
        desc_parts = [header]
        group_note = _COMPACT_GROUP_NOTES.get(group)
        if group_note:
            desc_parts.append(group_note)
        elif notes:
            desc_parts.append(_trim_doc(" ".join(notes), 160))
        desc_parts.append("Действия:\n" + "\n".join(lines))
        compact_tools.append((group, wrapper_fn, "\n".join(desc_parts), first_src))
    return compact_tools


def load_minimal_tools() -> list[tuple[str, typing.Callable, str, Source]]:
    """Сверхлегкий режим из 2 инструментов (kz_catalog + kz_call) с ленивой загрузкой модулей.
    При старте не импортирует модули sources/* (экономит ~500 мс и RAM), загружая нужный источник по требованию."""
    # Метаданные строятся мгновенно из SOURCES без импорта модулей
    by_full_meta: dict[str, tuple[Source, str]] = {}
    by_alias: dict[str, str] = {}
    by_group_meta: dict[str, list[tuple[str, str, Source, str]]] = {}
    loaded_cache: dict[str, tuple[typing.Callable, str, Source]] = {}
    loaded_sources: set[str] = set()

    for src in SOURCES:
        group = _compact_group(src.prefix)
        for func_name in src.functions:
            full_name = _tool_name_for(src, func_name)
            short_action = _short_action_name(full_name, src.prefix, group)
            by_full_meta[full_name] = (src, func_name)
            by_alias[full_name.lower()] = full_name
            by_alias[f"{group}.{short_action}".lower()] = full_name
            by_alias[f"{group}/{short_action}".lower()] = full_name
            by_alias[f"{group}:{short_action}".lower()] = full_name
            by_alias[f"{group} {short_action}".lower()] = full_name
            by_group_meta.setdefault(group, []).append((short_action, full_name, src, func_name))

    def _ensure_source_loaded(src: Source) -> None:
        if src.prefix in loaded_sources:
            return
        for tool_name, wrapper, description, s in _load_source_tools(src, dedup_notes=True):
            loaded_cache[tool_name] = (wrapper, description, s)
        loaded_sources.add(src.prefix)

    def _get_loaded_tool(full_name: str) -> tuple[typing.Callable, str, Source]:
        if full_name not in loaded_cache:
            src, _fn = by_full_meta[full_name]
            _ensure_source_loaded(src)
        return loaded_cache[full_name]

    async def kz_catalog(source: str = "") -> str:
        key = (source or "").strip().lower()
        if not key:
            lines = ["Доступные источники kz-osint (передайте имя источника в source для списка аргументов):"]
            for grp, entries in by_group_meta.items():
                title = entries[0][2].title
                acts = ", ".join(f"{grp}_{a}" if f"{grp}_{a}" in by_full_meta else fn for a, fn, *_ in entries)
                lines.append(f"- {grp} ({title}): {acts}")
            return "\n".join(lines)
        if key in by_group_meta:
            entries = by_group_meta[key]
            src0 = entries[0][2]
            lines = [f"Источник: {src0.title} ({src0.site})"]
            seen_notes: set[str] = set()
            for _a, _full_name, src, _fn in entries:
                _ensure_source_loaded(src)
                if src.note and src.note not in seen_notes:
                    seen_notes.add(src.note)
                    lines.append(f"Примечание: {src.note}")
            lines.append("Инструменты для kz_call(tool=..., params={...}):")
            for _a, full_name, _src, _fn in entries:
                wrapper, description, _s = _get_loaded_tool(full_name)
                sig_str = _format_sig(wrapper)
                doc_first = getattr(wrapper, "_kz_summary", "") or _extract_doc_summary(
                    description.split("\n\n")[-1] if "\n\n" in description else ""
                )
                lines.append(f"- {full_name}{sig_str}: {_trim_doc(doc_first, 140)}")
            return "\n".join(lines)
        matched_names = [fn for fn in by_full_meta if key in fn.lower()][:25]
        if matched_names:
            lines = ["Найденные инструменты:"]
            for fn in matched_names:
                w, _d, _s = _get_loaded_tool(fn)
                lines.append(f"- {fn}{_format_sig(w)}")
            return "\n".join(lines)
        close_groups = difflib.get_close_matches(key, list(by_group_meta.keys()), n=3, cutoff=0.5)
        hint = f" Возможно: {', '.join(close_groups)}." if close_groups else ""
        return f"Источник {source!r} не найден.{hint} Доступны: {', '.join(by_group_meta.keys())}."

    async def kz_call(tool: str, params: dict[str, typing.Any] | None = None) -> str:
        raw_name = str(tool or "").strip()
        resolved = by_alias.get(raw_name.lower())
        if not resolved:
            substr = [fn for fn in by_full_meta if raw_name.lower() in fn.lower()][:6]
            fuzzy = difflib.get_close_matches(raw_name.lower(), list(by_full_meta.keys()), n=5, cutoff=0.5)
            close = list(dict.fromkeys(substr + fuzzy))[:8]
            hint = f" Похожие: {', '.join(close)}." if close else " Вызовите kz_catalog() для списка."
            raise ToolFailure(f"Неизвестный инструмент {raw_name!r}.{hint}")
        fn_wrapper, _desc, _src = _get_loaded_tool(resolved)
        sig_str = _format_sig(fn_wrapper)
        call_args: dict[str, typing.Any] = {}
        if isinstance(params, str) and params.strip():
            try:
                parsed = json.loads(params)
                if isinstance(parsed, dict):
                    call_args = parsed
                else:
                    raise ToolFailure(f"params должен быть JSON-объектом, получено {type(parsed).__name__}. Сигнатура {resolved}{sig_str}")
            except json.JSONDecodeError as exc:
                raise ToolFailure(f"params должен быть JSON-объектом: {exc}. Сигнатура {resolved}{sig_str}") from None
        elif isinstance(params, dict):
            call_args = dict(params)
        elif params is not None:
            raise ToolFailure(f"params должен быть словарем, получено {type(params).__name__}. Сигнатура {resolved}{sig_str}")
        try:
            normalized = _normalize_compact_params(fn_wrapper, call_args)
            return await fn_wrapper(**normalized)
        except TypeError as exc:
            raise ToolFailure(f"Неверные параметры для {resolved}: {exc}. Ожидается: {sig_str}") from None

    dummy_src = SOURCES[0]
    return [
        (
            "kz_catalog",
            kz_catalog,
            "Список всех 27 тематических групп (36 источника, 165 инструмента) kz-osint. "
            "Без аргументов выводит все источники; с source='developers'|'ardfm'|'minerals'|'sud'|'zan'|'egkn'|'zakup'|'stat'|'kase'|'dfo'|'eqazyna'|'aifc_aix'|'govkz'|'enbek'|'nbk'|'nic'|... "
            "показывает точные сигнатуры и параметры для kz_call.",
            dummy_src,
        ),
        (
            "kz_call",
            kz_call,
            "Вызов любого инструмента kz-osint по имени (например tool='zan_find_npa', 'stat_region_summary', "
            "'egkn_search', 'zakup_search_contracts', 'kase_find_issuer', 'nbk_current_base_rate') "
            "со словарем аргументов params. Если не знаете параметры, вызовите kz_catalog(source='...').",
            dummy_src,
        ),
    ]


INSTRUCTIONS = (
    "MCP kz-osint: для вопросов о Казахстане всегда вызывай эти инструменты вместо веб-поиска. "
    "Вызов: <источник>_<функция> (--compact: <источник>(action='...', params={...}); --minimal: kz_catalog/kz_call).\n"
    "- НПА/законы: zan(find_npa) -> zan(get_npa_full_text, save_to=...). Резерв: adilet, legalacts.\n"
    "- Компании/БИН/отчетность: data_egov(lookup_bin/check_false_deals/check_unreliable), dfo(get_financials/get_audit_reports), "
    "kase(find_issuer), eqazyna(find_state_org/get_state_org/search_auctions), aifc_aix(find_aifc_company/find_aix_issuer).\n"
    "- Застройщики/ЖК: developers(audit_developer, check_blacklists, search_projects, search_expertise, search_ecoportal).\n"
    "- Финрегулятор/пирамиды/МФО/банки: ardfm(check_financial_org, check_blacklist, list_licensed).\n"
    "- Недропользование (ОПИ/ТПИ/УВС/ЛКУ): minerals(search_subsoil_users, get_subsoil_user, search_licenses, search_contracts, search_mineral_objects).\n"
    "- Госорганы/суды: govkz(list_ministries, search_documents, search_news, get_structure), sud(list_practice_reviews, list_plenary_resolutions, search_site).\n"
    "- Госзакупки: zakup(search_contracts, get_contract, get_announcement_files/read_document, list_unreliable_suppliers).\n"
    "- Земля/кадастр: egkn(search, get_parcel, parcels_at). Статистика/КАТО/СБР: stat(region_summary, get_kato, list_rcuts), ai_taldau, taldau(включая new_taldau_*), qamqor.\n"
    "- Экономика/труд/жилье/домены: nbk, enpf, krisha, enbek(search_vacancies, salary_summary), budget, dialog, invest, nic(включая ps_whois/whoiskz_whois).\n"
    "Правила: только открытые данные; капчу/ЭЦП не обходи; ПДн физлиц (ИИН/телефоны/адреса) не собирай; примеры из README не выдавай за факты."
)


def _group_has_write_tools(group: str) -> bool:
    for src in SOURCES:
        if _compact_group(src.prefix) == group:
            for fn_name in src.functions:
                if _tool_name_for(src, fn_name) in WRITE_TOOLS:
                    return True
    return False


def build_server(compact: bool = False, minimal: bool = False):
    server = _Server(name="kz-osint-sources", instructions=INSTRUCTIONS)
    add_params = inspect.signature(server.add_tool).parameters
    if minimal:
        tools = load_minimal_tools()
    elif compact:
        tools = load_compact_tools()
    else:
        tools = load_tools()
    for tool, wrapper, description, src in tools:
        kwargs: dict[str, typing.Any] = {"name": tool, "description": description}
        if "structured_output" in add_params:
            kwargs["structured_output"] = False
        if "annotations" in add_params:
            if minimal:
                if tool == "kz_catalog":
                    ann = _make_annotations("Каталог источников kz-osint", read_only=True, open_world=False)
                else:
                    ann = _make_annotations("Вызов инструмента kz-osint", read_only=False, open_world=True)
            elif compact:
                ann = _make_annotations(src.title, read_only=not _group_has_write_tools(tool), open_world=True)
            else:
                ann = _make_annotations(
                    f"{src.title}: {tool}",
                    read_only=tool not in WRITE_TOOLS,
                    open_world=tool not in OFFLINE_TOOLS,
                )
            if ann is not None:
                kwargs["annotations"] = ann
        server.add_tool(wrapper, **kwargs)
    return server


def run_doctor() -> dict[str, typing.Any]:
    """Самодиагностика MCP-сервера без сетевых запросов."""
    t0 = time.perf_counter()
    minimal_tools = load_minimal_tools()
    t_min = (time.perf_counter() - t0) * 1000.0
    t1 = time.perf_counter()
    full_tools = load_tools()
    compact_tools = load_compact_tools()
    t_full = (time.perf_counter() - t1) * 1000.0
    trust_ok = _ensure_truststore()

    zan_meta_path = SOURCES_DIR / "law" / "data" / "zan_npa_index.meta.json"
    zan_gz_path = SOURCES_DIR / "law" / "data" / "zan_npa_index.csv.gz"
    zan_meta = json.loads(zan_meta_path.read_text(encoding="utf-8")) if zan_meta_path.exists() else None

    try:
        import importlib.metadata as _im  # noqa: PLC0415

        mcp_ver = _im.version("mcp")
    except Exception:  # noqa: BLE001
        mcp_ver = "unknown"

    return {
        "python": sys.version.split()[0],
        "platform": sys.platform,
        "mcp_sdk": mcp_ver,
        "truststore_active": trust_ok,
        "env": {
            "DATA_EGOV_API_KEY_set": bool(os.environ.get("DATA_EGOV_API_KEY", "").strip()),
            "KGD_PORTAL_TOKEN_set": bool(os.environ.get("KGD_PORTAL_TOKEN", "").strip()),
            "KZ_OSINT_TIMEOUT": TIMEOUT,
            "KZ_OSINT_MAX_CHARS": MAX_CHARS,
            "KZ_OSINT_CACHE_TTL": CACHE_TTL,
            "KZ_OSINT_RETRIES": RETRY_COUNT,
        },
        "zan_index": {
            "exists": zan_gz_path.exists(),
            "size_kb": round(zan_gz_path.stat().st_size / 1024, 1) if zan_gz_path.exists() else 0.0,
            "meta": zan_meta,
        },
        "modes": {
            "full": {"tools": len(full_tools), "desc_chars": sum(len(t[2]) for t in full_tools), "load_ms": round(t_full, 1)},
            "compact": {"tools": len(compact_tools), "desc_chars": sum(len(t[2]) for t in compact_tools)},
            "minimal": {"tools": len(minimal_tools), "desc_chars": sum(len(t[2]) for t in minimal_tools), "load_ms": round(t_min, 1)},
        },
        "sources_count": len(SOURCES),
        "read_only_compact_groups": sum(1 for g, *_ in compact_tools if not _group_has_write_tools(g)),
    }


def main(argv: list[str] | None = None) -> None:
    argv = sys.argv[1:] if argv is None else argv
    if "--doctor" in argv:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        print(json.dumps(run_doctor(), ensure_ascii=False, indent=2))
        return
    minimal = "--minimal" in argv or os.environ.get("KZ_OSINT_MINIMAL", "").strip() in ("1", "true", "yes")
    compact = (not minimal) and (
        "--compact" in argv or os.environ.get("KZ_OSINT_COMPACT", "").strip() in ("1", "true", "yes")
    )
    if "--list" in argv:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        if minimal:
            tools = load_minimal_tools()
            mode = " (minimal)"
        elif compact:
            tools = load_compact_tools()
            mode = " (compact)"
        else:
            tools = load_tools()
            mode = ""
        for tool, _w, description, _s in tools:
            first = description.splitlines()[0] if (compact or minimal) else (
                description.split("\n\n")[-1].splitlines()[0] if "\n\n" in description else ""
            )
            print(f"{tool:36} {first}")
        print(f"\nВсего инструментов{mode}: {len(tools)}")
        return
    build_server(compact=compact, minimal=minimal).run("stdio")


if __name__ == "__main__":
    main()
