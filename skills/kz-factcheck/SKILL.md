---
name: kz-factcheck
description: >-
  Проверка фактов и поиск по казахстанским открытым источникам через MCP-сервер
  kz-osint: НПА и приказы (офлайн-индекс zan_find_npa, zan_get_npa_full_text, gov.kz),
  компании, недропользователи и застройщики (KASE, ДФО, e-Qazyna, minerals.e-qazyna.kz, МФЦА/AIX, КГД БИН/банкроты, КЖК homeportal/qportal/ecoportal),
  судебная практика (sud.gov.kz), госзакупки (zakup.gov.kz), земля (ЕГКН), бюджет, статистика (Талдау, новый Талдау, AI TALDAU, БНС, Qamqor),
  экономика, финрегулятор и рынок труда (Нацбанк, АРРФР, ЕНПФ, Krisha, enbek.kz) и WHOIS доменов .kz.
---

# Проверка фактов по открытым источникам Казахстана

Всегда используй подключенные MCP-инструменты `kz-osint` в первую очередь, вместо общего веб-поиска.

Если сервер запущен в компактном режиме (`--compact`, по умолчанию в плагине ChatGPT Desktop / Codex из-за общего лимита 32 инструментов с учетом `node_repl`), все 165 функции сгруппированы в **27 инструмента** (`developers`, `minerals`, `ardfm`, `sud`, `zan`, `adilet`, `legalacts`, `govkz`, `kase`, `dfo`, `data_egov` с `kgd`/`elicense`, `eqazyna`, `aifc_aix`, `zakup`, `egkn` с `aisgzk`, `budget`, `dialog`, `invest`, `taldau` с `new_taldau`, `ai_taldau`, `stat` с `stat_jur`, `qamqor`, `nbk`, `enpf`, `krisha`, `enbek`, `nic` с `ps`/`hoster`/`whoiskz`). Вызывай их через `action` и словарь `params`, например:
- `zan(action="find_npa", params={"query": "прикреплен"})` и `zan(action="get_npa_full_text", params={"zan_id": 148575})`
- `kase(action="find_issuer", params={"query": "Казахтелеком"})`
- `zakup(action="search_contracts", params={"organization": "941240000193", "role": "customer"})`
- `nbk(action="current_base_rate")`
- `egkn(action="search", params={"text": "г. Астана, р-н Есиль, ул. Достық, зд. 11"})`

## Правила

1. Только открытые данные. Не входить в аккаунты, не вводить ЭЦП, ИИН или пароли, не обходить капчу и проверку браузера.
2. Персональные данные частных лиц (ИИН, телефоны, домашние адреса) не собирать и не выводить.
3. Контрольные примеры и цифры из README папок нужны только для проверки модулей. Никогда не выдавай их пользователю как ответ на его вопрос.
4. Если инструмент вернул пустой ответ или ошибку «только через браузер», не выдумывай данные: проверь через инструмент браузера (если он подключен) или дай пользователю прямую ссылку для ручной проверки.
5. Если инструмент требует ключ (`DATA_EGOV_API_KEY` или `KGD_PORTAL_TOKEN`), сообщи пользователю, какую переменную окружения нужно задать.

## Как выбирать инструмент

- **Законы, приказы и другие НПА РК:**
  1. Сначала всегда вызывай офлайн-индекс `zan_find_npa` (без запросов в сеть). Подбирай официальные юридические корни слов (например, «прикреплен», «первичную медико-санитарную», «медицинский осмотр», а не разговорное «поликлиника»).
  2. Полный текст найденного акта забирай через `zan_get_npa_full_text(zan_id=...)` (в `--compact`: `zan(action="get_npa_full_text", params={"zan_id": ...})`). Если нужно сохранить акт в файл, всегда передавай абсолютный путь в параметр `save_to` (текст сохранится на диск сразу и без обрезки, не нужно перепечатывать его через shell). Если известен номер регистрации или V-номер Әділет (например `V2000021642`), его `zan_id` ищет `adilet_find_zan_id`, а запасной поиск и тексты есть в `adilet_search_docs` и `adilet_get_doc` (тоже поддерживает `save_to`).
  3. Для проектов НПА на обсуждении используй `legalacts_search_drafts` и `legalacts_get_draft`.
  4. Для ведомственных приказов, отчетов, новостей, руководства и списка подведомственных организаций министерств и акиматов используй `govkz_list_ministries`, `govkz_search_documents`, `govkz_get_document`, `govkz_search_news`, `govkz_get_structure`.
  5. Не уходи в веб-поиск, пока не проверил `zan_find_npa`, `zan_search_npa`, `adilet_search_docs` и `govkz_search_documents`.
- **Застройщики, новостройки и ЖК РК:** при любых вопросах о добросовестности застройщика, проверке ЖК, покупке на котловане или долевом строительстве сразу вызывай `developers_audit_developer` (в `--compact`: `developers(action="audit_developer", params={"query": "...", "city": "Астана"})`) - он сам прогоняет белый реестр и отставания СМР `homeportal.kz`, 4 черных списка (реестр ст. 12-1, незаконные ЖК, гарантийные случаи КЖК, акиматы `gov.kz`), госэкспертизу ПСД `qportal.kz`, ОВОС `ecoportal.kz`, КГД, землю ЕГКН, РНУ, `enbek` и цену `krisha`, а также выдает честный чек-лист ручных проверок (суды `portal-sot.kz`, аресты `aisoip.adilet.gov.kz`, лицензия СМР, залог земли Ф-2, сверка очереди/блока в ДДУ).
- **Компании, госучастие, МФЦА и финансовая отчетность:** `kgd_lookup_bin` / `kgd_check_false_deals` / `kgd_check_unreliable` (открытая проверка любого юрлица РК по БИН, фиктивным сделкам, банкротству и налоговым долгам без токена!), `kase_*` (листинговые АО), `dfo_get_financials` (5-летние финансы: выручка, себестоимость, прибыль, налоги и штат АО/РГП/ТОО по БИН или названию за <1с), `dfo_get_audit_reports` (прямые ссылки на аудиторские PDF), `dfo_get_report_files` (прямые ссылки на пояснительную записку и вложения отчета без браузера), `dfo_download_file` (скачивание PDF/DOC напрямую без браузера и без папки Downloads), `dfo_company_reports`, `eqazyna_*` (реестр госимущества `esepte.e-qazyna.kz`: все РГП/КГП/АО/ТОО с госучастием, доля государства, ОГУ, подчиненные юрлица, досье + торги `sauda.e-qazyna.kz` землей, арендой, приватизацией и недрами), `aifc_aix_*` (публичный реестр компаний и лицензий AFSA/МФЦА + биржа AIX: эмитенты, бумаги, проспекты, купоны, новости), `data_egov_*` (каталог и `gbd_ul` при наличии `DATA_EGOV_API_KEY`). При вопросах о выручке, штате, ФОТ, расходах на АУП или финансах казахстанских РГП/АО/ТОО никогда не ограничивайся проверкой локальной папки проекта: сразу забирай отчетность и пояснительные записки через `dfo_*` и `eqazyna_*`. Для лицензий `elicense_find_licenses` и поиска по БИН на `stat.gov.kz` (`stat_jur_get_company`) давай ссылку на ручную проверку или альтернативу `kgd_lookup_bin`.
- **Госзакупки:** `zakup_search_lots`, `zakup_search_announcements`, `zakup_get_announcement_files` + `zakup_read_document` (прямое получение и чтение техспецификаций `.docx`/`.pdf` объявлений ЭГЗ без браузера), `zakup_search_organizations`, `zakup_search_contracts` (договоры по БИН/названию заказчика или поставщика, дате, объявлению), `zakup_get_contract` (карточка договора и ссылки на PDF), `zakup_list_unreliable_suppliers`.
- **Земля и кадастр:** `egkn_get_parcel` по 11-значному кадастровому номеру, `egkn_search` по адресу (регион и район определяются автоматически; в названиях улиц ЕГКН учитывает казахские буквы, например Достық), `egkn_parcels_at` по координатам (автоподбор района в Астане, Алматы и Шымкенте), `egkn_find_district` для поиска кодов районов.
- **Бюджет и инвестпроекты:** `budget_search`, `budget_get_program`, `dialog_search`, `invest_list_projects`, `invest_list_press_releases`.
- **Статистика:** для свежих цифр по Казахстану и всем 20 регионам (население, инфляция, безработица, ВРП, доходы) сначала всегда вызывай `stat_region_summary` (в `--compact`: `stat(action="region_summary", params={"param": "POPULATION"})`, отвечает за <1с). Для остальных вопросов на естественном языке и отчетов PDF/DOCX/PPTX/XLSX используй `ai_taldau_ask` / `ai_taldau_create_report`, для таблиц по годам используй `new_taldau_*`, для XLSX `stat_list_tables` + `stat_read_xlsx`, для длинных рядов `taldau_*`, для правовой статистики `qamqor_*`. Если `stat_region_summary` или `ai_taldau_ask` уже дали точные цифры с датой среза, не трать время на повторные проверки через `taldau` и `stat_search_site`.
- **Финрегулятор АРРФР (банки, МФО, ломбарды, страховые, брокеры, коллекторы, финансовые пирамиды и псевдоброкеры):** сразу вызывай `ardfm_check_financial_org` (в `--compact`: `ardfm(action="check_financial_org", params={"query_or_bin": "..."})`) или точечно `ardfm_check_blacklist`, `ardfm_list_licensed`, `ardfm_search_enforcement_news`. Для компаний с лицензией МФЦА/AFSA дополнительно вызывай `aifc_aix_find_aifc_company`.
- **Недропользование РК (лицензии ОПИ/ТПИ, контракты, ЛКУ, месторождения ТПИ и УВС):** `minerals_search_subsoil_users`, `minerals_get_subsoil_user` (по БИН: лицензии, план/факт ЛКУ, нарушения), `minerals_search_licenses`, `minerals_search_contracts`, `minerals_get_license_or_contract`, `minerals_search_mineral_objects` (`kind="tpi"` или `"hc"`).
- **Судебная практика и публикации Верховного Суда РК (`sud.gov.kz`):** `sud_list_practice_reviews`, `sud_list_plenary_resolutions`, `sud_search_site` (для конкретных дел по БИН в Судебном кабинете `portal-sot.kz` требуется ЭЦП).
- **Экономика, жилье и рынок труда:** `nbk_*` (базовая ставка, курсы, кредиты и ипотека), `ardfm_*` (лицензии и черный список финрегулятора), `enpf_*` (изъятия пенсионных накоплений), `krisha_price_per_m2_trend` / `krisha_listing_views` / `krisha_price_analysis`, `enbek_search_vacancies` / `enbek_salary_summary` / `enbek_get_vacancy` (открытые вакансии компаний и рыночные вилки зарплат min/p25/median/p75/max без персональных данных).
- **Домены .kz:** `nic_rdap`, `nic_whois`, `ps_whois`, `whoiskz_whois` (`hoster_whois` закрыт сайтом от автоматического доступа).
