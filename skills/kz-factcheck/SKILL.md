---
name: kz-factcheck
description: >-
  Проверка фактов и поиск по казахстанским открытым источникам через MCP-сервер
  kz-osint: НПА и приказы (zan_find_npa, zan_get_npa_full_text, gov.kz),
  компании, недропользователи и застройщики (KASE, ДФО, e-Qazyna, minerals.e-qazyna.kz, МФЦА/AIX, КГД, КЖК),
  суды (sud.gov.kz), госзакупки (zakup.gov.kz), земля (ЕГКН), бюджет, статистика (Талдау, AI TALDAU, БНС/КАТО, Qamqor),
  экономика, финрегулятор и рынок труда (Нацбанк, АРРФР, ЕНПФ, Krisha, enbek.kz), WHOIS .kz.
---

# Проверка фактов по открытым источникам Казахстана

Всегда вызывай подключенные MCP-инструменты `kz-osint` в первую очередь, вместо веб-поиска.

В `--compact` (по умолчанию) все 165 функции сгруппированы в **27 инструмента** (`developers`, `minerals`, `ardfm`, `sud`, `zan`, `adilet`, `legalacts`, `govkz`, `kase`, `dfo`, `data_egov` с `kgd`/`elicense`, `eqazyna`, `aifc_aix`, `zakup`, `egkn` с `aisgzk`, `budget`, `dialog`, `invest`, `taldau` с `new_taldau`, `ai_taldau`, `stat` с `stat_jur`, `qamqor`, `nbk`, `enpf`, `krisha`, `enbek`, `nic` с `ps`/`hoster`/`whoiskz`). В `--minimal` используй `kz_catalog(source=...)` и `kz_call(tool=..., params={...})`.

## Правила

1. Только открытые данные: без входа, ЭЦП, обхода капчи и без сбора ПДн физлиц (ИИН, телефоны, домашние адреса).
2. Контрольные примеры из README нужны только для тестов - никогда не выдавай их за ответ пользователю.
3. При пустом ответе или статусе «только через браузер» не выдумывай данные: проверь через браузер (если подключен) или верни пользователю прямую ссылку.
4. Если инструмент требует ключ (`DATA_EGOV_API_KEY` / `KGD_PORTAL_TOKEN`), сообщи имя переменной.

## Маршрутизация

- **Законы и НПА РК:** сначала офлайн-индекс `zan_find_npa` (официальные корни слов, например «прикреплен», «медицинский осмотр»), затем `zan_get_npa_full_text(zan_id=..., save_to='<абсолютный путь>')` для сохранения без обрезки. По V/Z/P-номеру Әділет: `adilet_find_zan_id`, `adilet_search_docs`, `adilet_get_doc`. Проекты: `legalacts_*`. Ведомственные приказы, БИН, структура и новости министерств/акиматов: `govkz_list_ministries`, `govkz_search_documents`, `govkz_get_document`, `govkz_search_news`, `govkz_get_structure`.
- **Застройщики и ЖК РК:** сразу `developers_audit_developer(query=..., city=...)` - за 1 вызов прогоняет КЖК `homeportal.kz`, черные списки (ст. 12-1, незаконные ЖК, гарантийные случаи, акиматы и ГАСК 20 регионов `gov.kz`), `qportal.kz`, `ecoportal.kz`, КГД, ДФО, ЕГКН, РНУ, `enbek`, `krisha` и выдает чек-лист ручных проверок (`portal-sot.kz`, `aisoip`, Ф-2).
- **Финрегулятор АРРФР (банки, МФО, ломбарды, страховые, брокеры, коллекторы, финпирамиды):** сразу `ardfm_check_financial_org(query_or_bin=...)` или точечно `ardfm_check_blacklist`, `ardfm_list_licensed`, `ardfm_search_enforcement_news`.
- **Компании, МФЦА/AIX, госучастие, финансы, КГД:** `kgd_lookup_bin` / `kgd_check_false_deals` / `kgd_check_unreliable` (в `--compact` внутри `data_egov`), `dfo_get_financials` / `dfo_get_audit_reports` / `dfo_get_report_files` / `dfo_download_file`, `kase_*`, `eqazyna_find_state_org` / `eqazyna_get_state_org` / `eqazyna_get_org_dossier` / `eqazyna_search_auctions`, **`aifc_aix_find_aifc_company` / `aifc_aix_get_aifc_company` / `aifc_aix_find_aix_issuer` (для любых компаний/лицензий МФЦА и бумаг AIX - всегда сначала через MCP, не через веб!)**, `data_egov_*`.
- **Недропользование РК (`minerals.e-qazyna.kz`):** `minerals_search_subsoil_users`, `minerals_get_subsoil_user` (БИН -> лицензии, план/факт ЛКУ, нарушения), `minerals_search_licenses`, `minerals_search_contracts`, `minerals_get_license_or_contract`, `minerals_search_mineral_objects` (`kind="tpi"` или `"hc"`).
- **Судебная практика (`sud.gov.kz`):** `sud_list_practice_reviews`, `sud_list_plenary_resolutions`, `sud_search_site` (дела по БИН в `portal-sot.kz` требуют ЭЦП).
- **Госзакупки (`zakup.gov.kz`):** `zakup_search_contracts` (по БИН/названию), `zakup_get_contract`, `zakup_get_announcement_files` + `zakup_read_document` (чтение `.docx`/`.pdf` без браузера), `zakup_search_lots`, `zakup_search_announcements`, `zakup_list_unreliable_suppliers`.
- **Земля и кадастр:** `egkn_get_parcel`, `egkn_search` (учитывает казахские буквы, например Достық), `egkn_parcels_at`, `egkn_find_district`.
- **Статистика, КАТО и СБР БНС:** для свежих цифр по стране и 20 регионам сначала `stat_region_summary` (`<1с`). **Для справочника КАТО и дат срезов СБР вызывай `stat_jur_get_kato` и `stat_jur_list_rcuts` (в `--compact`: `stat(action="get_kato", ...)` и `stat(action="list_rcuts")`).** Для свободных вопросов и отчетов: `ai_taldau_ask` / `ai_taldau_create_report`; таблицы: `new_taldau_*`, `stat_list_tables` + `stat_read_xlsx`, `taldau_*`; правовая статистика: `qamqor_*`.
- **Экономика, рынок труда, бюджет, домены:** `nbk_*`, `enpf_*`, `krisha_*`, `enbek_search_vacancies` / `enbek_salary_summary`, `budget_*`, `dialog_*`, `invest_*`, `nic_rdap` / `nic_whois` / `ps_whois` / `whoiskz_whois`.
