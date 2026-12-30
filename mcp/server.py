"""MCP-сервер kz-osint-sources: казахстанские открытые источники как инструменты.

Запуск (stdio):
    python mcp/server.py              запустить сервер (все 152 инструмента)
    python mcp/server.py --compact    компактный режим (24 инструмента по темам, с запасом под лимит 28/32)
    python mcp/server.py --minimal    минимальный режим (2 инструмента kz_catalog + kz_call, экономия ~98% токенов)
    python mcp/server.py --list       показать инструменты и выйти
    python mcp/server.py --compact --list
    python mcp/server.py --minimal --list

Каждая функция из sources/<папка>/<модуль>.py становится инструментом
с именем <префикс>_<функция>, например kase_find_issuer или zakup_search_lots.

Если сайт поменял запрос или верстку, инструмент возвращает не трейсбек,
а сообщение: какой сайт и функция сломались, где лежат модуль и README
и как починить модуль через браузер. Подробный порядок в AGENTS.md.

Переменные окружения:
    DATA_EGOV_API_KEY   ключ API data.egov.kz (для query_dataset, find_company, get_mapping)
    KGD_PORTAL_TOKEN    токен API КГД (для kgd_find_taxpayer)
    KGD_PORTAL_HOST     адрес портала КГД, если отличается от https://kgd.gov.kz
    KZ_OSINT_TIMEOUT    предел времени одного вызова, секунды (по умолчанию 120)
    KZ_OSINT_MAX_CHARS  предел длины ответа, символы (по умолчанию 60000)
"""
from __future__ import annotations

import collections.abc
import functools
import importlib
import inspect
import json
import os
import sys
import typing
from pathlib import Path

import anyio
import anyio.to_thread

# На Windows и macOS часть .kz сайтов отдает цепочку сертификатов, которой нет в certifi.
# truststore подключает системное хранилище сертификатов; без пакета просто идем дальше.
try:
    import truststore

    truststore.inject_into_ssl()
except Exception:  # noqa: BLE001
    pass

try:  # SDK 2.x
    from mcp.server.mcpserver import MCPServer as _Server
    from mcp.server.mcpserver.exceptions import ToolError as _ToolError
except ImportError:  # SDK 1.x
    from mcp.server.fastmcp import FastMCP as _Server
    from mcp.server.fastmcp.exceptions import ToolError as _ToolError

ROOT = Path(__file__).resolve().parent.parent
SOURCES_DIR = ROOT / "sources"
TIMEOUT = float(os.environ.get("KZ_OSINT_TIMEOUT", "120"))
MAX_CHARS = int(os.environ.get("KZ_OSINT_MAX_CHARS", "60000"))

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


# --------------------------------------------------------------------------- обертки

def _clean_annotation(tp):
    """Iterable[x] -> list[x]: так агенту проще передавать списки."""
    origin = typing.get_origin(tp)
    if origin in (collections.abc.Iterable, typing.Iterable):
        args = typing.get_args(tp)
        return list[args[0]] if args else list
    if origin in (typing.Union, getattr(__import__("types"), "UnionType", None)):
        args = tuple(_clean_annotation(a) for a in typing.get_args(tp))
        return typing.Union[args]
    return tp


def _to_text(result) -> str:
    if isinstance(result, str):
        text = result
    else:
        text = json.dumps(result, ensure_ascii=False, default=str, separators=(",", ":"))
    if len(text) > MAX_CHARS:
        text = (text[:MAX_CHARS] + f"\n\n[Ответ обрезан: показано {MAX_CHARS} из {len(text)} символов. "
                "Сузьте запрос (фильтры, страница, limit) или увеличьте KZ_OSINT_MAX_CHARS.]")
    return text


async def _run_blocking(fn, kwargs):
    call = functools.partial(fn, **kwargs)
    with anyio.fail_after(TIMEOUT):
        try:
            return await anyio.to_thread.run_sync(call, abandon_on_cancel=True)
        except TypeError:  # старые версии anyio
            return await anyio.to_thread.run_sync(call, cancellable=True)


def make_tool(src: Source, func_name: str, fn):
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

    async def wrapper(**kwargs):
        extra = kwargs.pop(var_kw, None) if var_kw else None
        if extra:
            kwargs.update(extra)
        try:
            result = await _run_blocking(fn, kwargs)
        except TimeoutError as exc:
            raise ToolFailure(explain_error(exc, src, tool, func_name)) from None
        except Exception as exc:  # noqa: BLE001
            raise ToolFailure(explain_error(exc, src, tool, func_name)) from None
        text = _to_text(result)
        if result is None or result == {} or result == [] or result == "":
            text += "\n\n" + EMPTY_RESULT
        if tool in BROWSER_ONLY_TOOLS:
            text += "\n\nЭтот сайт работает только через браузер. " + BROWSER_CHECK
        return text

    wrapper.__name__ = tool
    wrapper.__qualname__ = tool
    wrapper.__signature__ = new_sig
    wrapper.__annotations__ = {p.name: p.annotation for p in params} | {"return": str}

    doc = inspect.getdoc(fn) or ""
    parts = [f"Источник: {src.title} ({src.site})."]
    if src.note:
        parts.append(src.note)
    if doc:
        parts.append(doc)
    if var_kw:
        parts.append(f"Дополнительные параметры передавайте словарем в аргументе {var_kw}.")
    description = "\n\n".join(parts)
    return tool, wrapper, description


def load_tools() -> list[tuple[str, typing.Callable, str, Source]]:
    tools = []
    for folder in sorted({s.folder for s in SOURCES}):
        path = str(SOURCES_DIR / folder)
        if path not in sys.path:
            sys.path.append(path)
    for src in SOURCES:
        module = importlib.import_module(src.module)
        for func_name in src.functions:
            fn = getattr(module, func_name)
            tool, wrapper, description = make_tool(src, func_name, fn)
            tools.append((tool, wrapper, description, src))
    return tools


_COMPACT_PARAM_ALIASES: dict[str, tuple[str, ...]] = {
    "organization": ("query", "q", "bin", "iin_bin", "org", "company"),
    "bin_or_name_or_id": ("bin_or_name", "object_id", "query", "q", "bin", "organization"),
    "bin_or_name": ("query", "q", "bin", "organization"),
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
    return out


def _format_sig(wrapper: typing.Callable) -> str:
    sig = inspect.signature(wrapper)
    parts = []
    for p in sig.parameters.values():
        if p.default is inspect.Parameter.empty:
            parts.append(p.name)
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


def load_compact_tools() -> list[tuple[str, typing.Callable, str, Source]]:
    """Группирует все 152 функции в 24 инструмента по темам и источникам.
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
            doc_first = description.split("\n\n")[-1].splitlines()[0] if "\n\n" in description else ""
            lines.append(f"- {key}{sig_str}: {doc_first[:140]}")

        action_literal = typing.Literal.__getitem__(tuple(action_order))

        def _make_dispatcher(grp: str, amap: dict, aliases: dict, order: list[str], act_type):
            async def dispatcher(action: act_type, params: dict[str, typing.Any] | None = None) -> str:
                raw_action = str(action or "").strip()
                resolved = aliases.get(raw_action.lower())
                if not resolved:
                    allowed = ", ".join(order)
                    raise ToolFailure(
                        f"Неизвестное действие {raw_action!r} для источника {grp}. "
                        f"Доступные действия: {allowed}."
                    )
                _full_name, fn_wrapper, sig_str = amap[resolved]
                call_args: dict[str, typing.Any] = {}
                if isinstance(params, str) and params.strip():
                    try:
                        parsed = json.loads(params)
                        if isinstance(parsed, dict):
                            call_args = parsed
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
        header = f"Источник: {first_src.title} ({first_src.site})."
        desc_parts = [header]
        if notes:
            desc_parts.append(" ".join(notes))
        desc_parts.append("Действия (передайте action и словарь params):\n" + "\n".join(lines))
        compact_tools.append((group, wrapper_fn, "\n\n".join(desc_parts), first_src))
    return compact_tools


def load_minimal_tools() -> list[tuple[str, typing.Callable, str, Source]]:
    """Сверхлегкий режим из 2 инструментов (kz_catalog + kz_call) для экономии контекста (~350 токенов).
    Дает полный доступ ко всем 24 тематическим группам и 152 функциям по требованию."""
    all_tools = load_tools()
    by_full: dict[str, tuple[typing.Callable, str, Source]] = {}
    by_alias: dict[str, str] = {}
    by_group: dict[str, list[tuple[str, str, typing.Callable, str, Source]]] = {}

    for full_name, wrapper, description, src in all_tools:
        group = _compact_group(src.prefix)
        short_action = _short_action_name(full_name, src.prefix, group)
        by_full[full_name] = (wrapper, description, src)
        by_alias[full_name.lower()] = full_name
        by_alias[f"{group}.{short_action}".lower()] = full_name
        by_alias[f"{group}/{short_action}".lower()] = full_name
        by_alias[f"{group}:{short_action}".lower()] = full_name
        by_alias[f"{group} {short_action}".lower()] = full_name
        by_group.setdefault(group, []).append((short_action, full_name, wrapper, description, src))

    async def kz_catalog(source: str = "") -> str:
        key = (source or "").strip().lower()
        if not key:
            lines = ["Доступные источники kz-osint (передайте имя источника в source для списка аргументов):"]
            for grp, entries in by_group.items():
                title = entries[0][4].title
                acts = ", ".join(f"{grp}_{a}" if f"{grp}_{a}" in by_full else fn for a, fn, *_ in entries)
                lines.append(f"- {grp} ({title}): {acts}")
            return "\n".join(lines)
        if key in by_group:
            entries = by_group[key]
            src0 = entries[0][4]
            lines = [f"Источник: {src0.title} ({src0.site})"]
            seen_notes: set[str] = set()
            for _a, full_name, wrapper, description, src in entries:
                if src.note and src.note not in seen_notes:
                    seen_notes.add(src.note)
                    lines.append(f"Примечание: {src.note}")
            lines.append("Инструменты для kz_call(tool=..., params={...}):")
            for _a, full_name, wrapper, description, _src in entries:
                sig_str = _format_sig(wrapper)
                doc_first = description.split("\n\n")[-1].splitlines()[0] if "\n\n" in description else ""
                lines.append(f"- {full_name}{sig_str}: {doc_first[:140]}")
            return "\n".join(lines)
        # Поиск по подстроке в имени источника или инструмента
        matches = [
            f"- {fn}{_format_sig(w)}"
            for fn, (w, _d, _s) in by_full.items()
            if key in fn.lower()
        ]
        if matches:
            return "Найденные инструменты:\n" + "\n".join(matches[:25])
        return f"Источник {source!r} не найден. Доступны: {', '.join(by_group.keys())}."

    async def kz_call(tool: str, params: dict[str, typing.Any] | None = None) -> str:
        raw_name = str(tool or "").strip()
        resolved = by_alias.get(raw_name.lower())
        if not resolved:
            close = [fn for fn in by_full if raw_name.lower() in fn.lower()][:10]
            hint = f" Похожие: {', '.join(close)}." if close else " Вызовите kz_catalog() для списка."
            raise ToolFailure(f"Неизвестный инструмент {raw_name!r}.{hint}")
        fn_wrapper, _desc, _src = by_full[resolved]
        sig_str = _format_sig(fn_wrapper)
        call_args: dict[str, typing.Any] = {}
        if isinstance(params, str) and params.strip():
            try:
                parsed = json.loads(params)
                if isinstance(parsed, dict):
                    call_args = parsed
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
            "Список всех 24 тематических групп (33 источника, 152 инструмента) kz-osint. "
            "Без аргументов выводит все источники; с source='developers'|'zan'|'egkn'|'zakup'|'stat'|'kase'|'dfo'|'eqazyna'|'aifc_aix'|'govkz'|'enbek'|'nbk'|'nic'|... "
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
    "Казахстанские открытые источники (MCP kz-osint): всегда используй эти инструменты для "
    "вопросов о Казахстане в первую очередь, вместо веб-поиска и браузера. "
    "Имена инструментов: <источник>_<функция> (в режиме --compact: <источник>(action='<функция>', params={...}); "
    "в режиме --minimal: kz_catalog(source='...') и kz_call(tool='<имя>', params={...})). "
    "Маршрутизация по темам (даже если пользователь задал вопрос обычными словами):\n"
    "- Законы, приказы, правила, НПА РК: сначала zan(find_npa) по словам/корням, затем сразу "
    "zan(get_npa_full_text, zan_id=..., save_to='<абсолютный путь>') для сохранения в файл. "
    "Если zan_find_npa нашел действующий акт и save_to вернул сохраненный файл с размером, сразу отвечай "
    "пользователю и не трать время на повторные проверки через adilet, index_info и чтение файла через shell. "
    "Резерв: adilet(search_docs/get_doc/find_zan_id).\n"
    "- Компании РК (биржи, акционеры, отчетность, госучастие, МФЦА, КГД): kase(find_issuer), "
    "dfo(get_financials/get_audit_reports/get_report_files/download_file), "
    "eqazyna(find_state_org/get_state_org/get_org_dossier/search_auctions для РГП/КГП/АО с госучастием и торгов), "
    "aifc_aix(find_aifc_company/get_aifc_company/find_aix_issuer/get_aix_security для МФЦА и AIX), "
    "data_egov(lookup_bin/check_false_deals/check_unreliable для проверки БИН, банкротов и налоговых долгов КГД без ключа).\n"
    "- Застройщики, новостройки и ЖК РК (добросовестность, гарантия КЖК, отставания, черные списки, госэкспертиза до КЖК): "
    "developers(audit_developer, search_projects, get_project, check_blacklists, search_expertise, search_ecoportal).\n"
    "- Госорганы, ведомственные приказы и пресс-релизы: govkz(list_ministries, search_documents, get_document, "
    "search_news, get_structure).\n"
    "- Госзакупки, тендеры, контракты, договоры, техспецификации: zakup(search_contracts с organization='<БИН или название>', "
    "role='customer'|'supplier', ordering='-id'), zakup(get_contract), zakup(get_announcement_files/read_document), "
    "zakup(search_lots/search_announcements).\n"
    "- Рынок труда и зарплатные вилки по профессиям/компаниям: enbek(search_vacancies, salary_summary, get_vacancy).\n"
    "- Недвижимость, адрес, участок, кадастровый номер, координаты: egkn(search по адресу, включая бытовые "
    "'Астана Достык 11'), egkn(get_parcel), egkn(parcels_at с lat/lon).\n"
    "- Статистика РК (население, инфляция, безработица, доходы, ВРП по регионам): сначала stat(region_summary) "
    "(отвечает за <1с, все 20 регионов и актуальная дата среза). Для остальных вопросов по статистике: "
    "ai_taldau(ask с question='...') или new_taldau; если цифры уже получены, не перепроверяй лишний раз "
    "через медленные taldau и stat(list_tables).\n"
    "- Базовая ставка Нацбанка, курсы валют, ипотека: nbk(current_base_rate, key_rates, exchange_rates).\n"
    "- Бюджет и инвестпроекты: budget, dialog, invest; домены .kz: nic, ps, whoiskz.\n"
    "Не читай SKILL.md через shell, если инструмент уже понятен из списка выше. "
    "Контрольные примеры из README только для проверки модулей, никогда не выдавай их как ответ. "
    "Капчу и вход не обходи. Данные о частных лицах (ИИН, телефоны, домашние адреса) не собирай."
)


def build_server(compact: bool = False, minimal: bool = False):
    server = _Server(name="kz-osint-sources", instructions=INSTRUCTIONS)
    add_params = inspect.signature(server.add_tool).parameters
    if minimal:
        tools = load_minimal_tools()
    elif compact:
        tools = load_compact_tools()
    else:
        tools = load_tools()
    for tool, wrapper, description, _src in tools:
        kwargs = {"name": tool, "description": description}
        if "structured_output" in add_params:
            kwargs["structured_output"] = False
        server.add_tool(wrapper, **kwargs)
    return server


def main(argv: list[str] | None = None) -> None:
    argv = sys.argv[1:] if argv is None else argv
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
