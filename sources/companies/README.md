# Компании: сведения о юрлицах

Папка `sources/companies` сервера kz-osint-sources. Разбор сделан 18 декабря 2026 года в браузере: на каждом сайте выполнен поиск по АО «Казахтелеком» (БИН 941240000193), запросы страницы смотрели в сетевой панели и повторяли со страницы. Данные о людях не искали, в аккаунты не входили.

Важно: модули написаны по запросам, увиденным в браузере. Перед первым использованием их нужно один раз прогнать локально.

## Итог

| Сайт | Модуль | Как работает | Без браузера? |
|---|---|---|---|
| KASE, эмитенты | `kase.py` | Открытый JSON API, без ключа | Да, проверено со страницы |
| Депозитарий финотчетности | `dfo_opi.py` | GET-поиск (HTML) и JSON по отчетам, без ключа | Да, проверено со страницы |
| data.egov.kz | `data_egov.py` | Поиск наборов открыт; данные только через API с ключом | Да, но нужен бесплатный ключ портала |
| КГД, поиск налогоплательщика | `kgd.py` | Форма на сайте с reCAPTCHA; есть официальный API по токену КГД | Только с токеном КГД, иначе браузер |
| elicense.kz | `elicense.py` | Форма с капчей BotDetect, API не нашли | Нет, только браузер |

## KASE (`kase.py`)

Сайт kase.kz грузит данные из своего API, все запросы GET, ответ JSON, вход не нужен.

| Функция | Запрос |
|---|---|
| `list_issuers()` | `GET https://kase.kz/api/companies/issuers` (весь список, 364 записи на 18.12.2026) |
| `find_issuer(query)` | тот же список, фильтр по коду и названию на нашей стороне (так же делает сайт) |
| `get_issuer(code)` | `GET /api/companies/issuers/KZTK` |
| `get_shareholders(code, page=1)` | `GET /api/companies/issuers/KZTK/shareholders?page=` (одна страница = одна дата реестра, 1 последняя) |
| `get_fin_data(code)` | `GET /api/companies/fin-data/KZTK` |
| `get_profiles(code)` | `GET /api/companies/issuers/KZTK/profiles` |
| `get_documents(code)` | `GET /api/companies/documents?language=ru&org_code=KZTK` |
| `get_securities(code)` | `GET /api/instruments/securities?org_code=KZTK` |
| `get_news(code)` | `GET /api/news/company/KZTK` |

Доли акционера в `get_shareholders`: у каждого акционера три поля, в процентах, до 2 знаков.

- `share_of_common_outstanding_pct`: от простых акций в обращении (размещенные минус выкупленные). Это число сайт показывает во вкладке «Акционеры».
- `share_of_common_placed_pct`: от размещенных простых акций, считается модулем из числа акций.
- `share_of_all_placed_pct`: от всех размещенных акций, простых и привилегированных.

Если нет числа акций, поле равно `null`. Контрольные значения, только для проверки модуля, KZTK на 01.10.2026: Самрук-Казына 9 771 920 простых акций; размещено простых 10 922 876, в обращении 10 706 024, всего размещено 12 136 529. Доли: 91,27 от простых в обращении, 89,46 от размещенных простых, 80,52 от всех размещенных.

Пример ответа `find_issuer("Казахтелеком")`:

```json
[{"code": "KZTK", "name": "Акционерное общество \"Казахтелеком\"", "is_financial": false,
  "list_category": "official", "capitalization_kzt": 498217079367.08,
  "url": "https://kase.kz/ru/listing/issuers/KZTK"}]
```

Пример записи `get_fin_data("KZTK")` (тыс. тенге): `{"change_date": "2026-10-01", "units": "thnd", "currency": "KZT", "net_profit": 17422242, "gross_income": 93528791, "own_capital": 741381607, "aggregate_assets": 1482752447, ...}`. У KZTK 887 документов раскрытия и 10 ценных бумаг.

Ограничения: в ответах KASE нет БИН, связывать с другими источниками приходится по названию. Только компании с листингом на бирже.

## Депозитарий финотчетности (`dfo_opi.py`)

Организации публичного интереса и АО. Вход не нужен.

1. Поиск: `GET https://opi.dfo.kz/ru/opi/list?oq=&flBin=<БИН>&flNameRu=<название>&flBlock=Active_Свободно`. Ответ HTML, каждая организация в ссылке `/ru/opi/list/<id>/view` с БИН, названием и адресом. Функция `find_company(bin_or_name)`.
2. Виды отчетов: `GET /ru/report-json/<id>/get-plugins` → `[{PluginId, PluginName, ReportsCount}]`. Функция `get_report_types(id)`.
3. Отчеты вида: `GET /ru/report-json/<id>/get-reports?pluginId=<PluginId>` → `[{ReportId, LoadDate}]`. Функция `get_reports`.
4. Разделы отчета: `GET /ru/report-json/<id>/get-nodes?pluginId=..&reportId=..` → `[{NodeId, NodeName}]`. Функция `get_report_sections`.
5. Профиль (выручка, прибыль, активы, штат, события) как текст: `get_profile_page(id)`.
6. Все сразу: `company_reports(bin_or_name)`.

Пример `find_company("941240000193")`:

```json
[{"object_id": "278746111668000000", "bin": "941240000193",
  "name": "Акционерное общество \"Казахтелеком\"",
  "address": "Казахстан,Астана г.а.,Есиль р.а.,г. Астана, р-н Есиль, ул. Сауран, зд. 12 (код РКА: 0201400023263289)",
  "status": ["Активный", "Свободно"], "url": "https://opi.dfo.kz/ru/opi/list/278746111668000000/view"}]
```

Виды отчетов у Казахтелекома: форма 665 (10 отчетов), форма 189 ежеквартальная (22), вознаграждение исполнительного органа (6), аффилированные лица (22), корпоративные события (30 до 2023 года и 96 с 2023 года). Разделы отчета 665: информация об отчете, профиль, финансовая отчетность, пояснительная записка, решение об утверждении, аудиторский отчет, прикрепленные файлы.

Ограничения: содержимое раздела (сами цифры отчета) отдельным запросом не разбирали. Поиск HTML-разметкой, при смене верстки регулярное выражение в модуле придется поправить. Раздел аффилированных лиц содержит данные о людях, модуль его не читает.

## data.egov.kz (`data_egov.py`)

- `find_datasets(text)`: поиск по каталогу наборов, `GET https://data.egov.kz/datasets/search?text=<слова>&lang=ru`, ответ HTML. Работает без ключа. По запросу «юридические лица» первыми идут градообразующие юрлица, реестр по энергосбережению, `gbd_ul` (регистрационные данные юрлиц, филиалов и представительств), госюрлица и другие.
- `find_company(bin_or_name)`: поиск в наборе `gbd_ul` через API v4: `GET /api/v4/gbd_ul/v1?apiKey=<ключ>&source={"size":10,"query":{...}}` (синтаксис Elasticsearch, как в документации портала).
- `get_mapping`, `query_dataset`: поля набора и произвольный запрос.

Ограничения: API без ключа отвечает `403 {"error": "API key is required"}`. Ключ бесплатный, выдается после регистрации на портале; его надо положить в переменную `DATA_EGOV_API_KEY`. Просмотр данных на самом сайте закрыт reCAPTCHA. Имена полей `gbd_ul` проверить не удалось (без ключа не отдаются), поэтому `find_company` сначала читает mapping и сам выбирает поле с БИН.

## КГД (`kgd.py`)

Форма поиска налогоплательщика на сайте (`kgd.gov.kz/ru/pages/info-services/find-taxpayer`) закрыта reCAPTCHA. У КГД есть официальный API того же сервиса (страница «API сервисы»):

```
GET [portal-host]/services/isnaportalsync/public/taxpayer-data
    ?taxpayerCode=<БИН>&taxpayerType=UL&name=<название>
X-Portal-Token: <токен>
```

Ответ по описанию КГД: `{"taxpayerPortalSearchResponses": [{"code", "taxpayerType", "registrationType": {"code", "ru", "kk", "en"}, "beginDate", "endDate", "endReasonCode", "additionalInfo", "taxOrg", "messageResult", "errorMessage"}]}`.

Ограничения: токен выдают по заявке (кнопка «Создать обращение» на странице API). Хост в описании не указан, в модуле стоит `https://kgd.gov.kz`, меняется переменной `KGD_PORTAL_HOST`. Запрос не проверен: токена нет. Модуль ищет только юрлица по БИН; поиск ИП и частной практики идет по ИИН, его не делали. На той же странице КГД перечислены еще 15 API (неблагонадежные налогоплательщики, плательщики НДС, ликвидация, банкротство и другие), все по тому же токену.

## elicense.kz (`elicense.py`)

Быстрый поиск разрешений и уведомлений (`/LicensingContent/SimpleSearchLicense`) отправляется GET-запросом, но с обязательным полем капчи BotDetect. Открытого API не нашли. Источник доступен только через браузер; `find_licenses(bin)` возвращает ссылку и шаги для ручного поиска.

## Переменные окружения

| Переменная | Для чего |
|---|---|
| `DATA_EGOV_API_KEY` | ключ API data.egov.kz |
| `KGD_PORTAL_TOKEN` | токен X-Portal-Token КГД |
| `KGD_PORTAL_HOST` | хост API КГД, если отличается от kgd.gov.kz |

Зависимость одна: `requests` (и `beautifulsoup4` для разбора HTML-карточек `eqazyna.py` и `aifc_aix.py`).

## eqazyna.py: e-Qazyna, Реестр госимущества и торги (esepte.e-qazyna.kz, sauda.e-qazyna.kz)

Открытые JSON API и HTML-блоки без входа, ЭЦП и капчи. Проверено 25.12.2026.

| Функция | Запрос | Что вернет |
|---|---|---|
| `find_state_org(bin_or_name, ...)` | GET `esepte.e-qazyna.kz/ru/object/list` | список РГП/КГП/ГУ/АО/ТОО с госучастием: `object_id`, `bin`, `name`, `address`, `rka`, `status` |
| `get_state_org(bin_or_name_or_id)` | GET `/ru/object/card/<id>/sc-profile`, `/group`, `/deps` | ОГУ, доля госучастия, уставный капитал, финансы по годам, подчиненные и учрежденные юрлица, счетчики досье |
| `get_org_dossier(bin_or_name_or_id, tab)` | GET `/ru/object/card/<id>/dossier-folder?Tab=<tab>` | файлы досье (`AuditReports`, `FoundingDocuments`, `DecisionsOfControls`, `DocumentsOnFhd`, `OtherDocumentation`) |
| `search_auctions(query, status, object_type, source, ...)` | GET `sauda.e-qazyna.kz/ru/list/sql-search` | открытые торги (аренда, приватизация, земля, недра, доли), фильтры по БИН продавца и балансодержателя |
| `get_auction(auction_id)` | GET `sauda.e-qazyna.kz/ru/list/<id>` | полная карточка торгов (цены, заявки, продавец, файлы; телефоны и ИИН физлиц маскируются) |

Контрольные значения (25.12.2026):
- `find_state_org("990340006003")`: ЦПЦП (`object_id="310050017174000000"`, `registry_code="КРГ-001835"`, доля государства `100.0%`).
- `get_state_org("000740000728")`: АО "НИТ" (`object_id="310049881270000000"`, `AuditReports=26`, дочерняя `QazTech Ltd.`).
- `search_auctions(seller_bin="000740000728")`: 91 торг.

## aifc_aix.py: МФЦА (publicreg.myafsa.com) и биржа AIX (aixkz.com)

Открытые HTML/JSON эндпоинты без входа и без капчи. Проверено 25.12.2026.

| Функция | Запрос | Что вернет |
|---|---|---|
| `find_aifc_company(query, limit, status)` | GET `publicreg.myafsa.com/roc/` (+ fallback POST `/`) | список компаний МФЦА по названию или БИН |
| `get_aifc_company(company_id_or_bin, include_licences)` | GET `/details/<id>/` и `/licence_details/<no>/` | карточка компании МФЦА: статус, ОКЭД, лицензии AFSA, публичные роли, акционеры |
| `list_aix_securities(query, instrument, only_active, limit)` | GET `market-backend.aixkz.com/api/table/mw-main-records` | список ценных бумаг на AIX (363 активных на 25.12.2026) |
| `find_aix_issuer(query, limit)` | группировка по `mw-main-records` | эмитенты AIX со всеми выпусками акций, ГДР и облигаций |
| `get_aix_security(sec_code)` | GET `/api/profile/<sec>`, `/api/symbol/trading-summary/<sec>`, `/api/coupon-details/<sec>` | параметры выпуска, проспекты эмиссии, купоны и ссылка на портал раскрытий |
| `get_aix_announcements(query, lang, limit)` | GET `aixkz.com/<lang>/pages/news` или `/search?s=` | новости и сообщения AIX |

Контрольные значения (25.12.2026):
- `get_aifc_company("230840900131")`: `Solidcore Resources plc` (прежнее имя `POLYMETAL INTERNATIONAL PLC`, ОКЭД `64200`).
- `get_aifc_company("211140900046")`: `Bybit Limited`, активная лицензия `AFSA-A-LA-2024-0027`.
- `find_aix_issuer("Kazatomprom")`: 3 выпуска (`KAP`, `KAP.Y`, `KAP.1227`), проспект PDF на S3.

## stat_juridical.py: Бизнес-регистр БНС РК (stat.gov.kz)

Проверено 25.12.2026: БНС официально перенес поиск юрлиц по БИН в кабинет пользователя с авторизацией (старый `/api/juridical/counter/api/` отвечает 404/403).

| Функция | Запрос | Что вернет |
|---|---|---|
| `get_company(bin_number, lang)` | только через браузер (авторизация) | ссылку на кабинет, шаги проверки и альтернативные открытые инструменты (`eqazyna`, `dfo`, `zakup`, `aifc_aix`) |
| `list_rcuts(lang, limit)` | GET `stat.gov.kz/api/rcut/<lang>` | ежемесячные срезы СБР (108 срезов, свежий `893` на 01.12.2026) |
| `get_kato(parent_id, lang)` | GET `stat.gov.kz/api/klazz/213/<parent_id>/<lang>` | справочник КАТО (21 регион при `parent_id=741880`) |

## developers_kz.py: Застройщики и ЖК РК (homeportal.kz, khc.kz, qportal.kz, ecoportal.kz, gov.kz)

Открытые JSON/HTML API без входа и без капчи. Проверено 25.12.2026.

| Функция | Запрос | Что вернет |
|---|---|---|
| `search_projects(query, region, authority, limit)` | POST `api.homeportal.kz/api/v1/getobjects` | законные ЖК (КЖК/БВУ/МИО), БИН застройщика и уполномоченной компании (SPV), адрес |
| `get_project(object_id, include_reports)` | GET `/objects-detail/{id}` и `/public/objects/{id}/reports` | блоки/очереди (`apartmentData`), кадастровый номер ЗУ, технадзор, ход СМР и отставание в днях |
| `check_blacklists(query, bin_number, region)` | `developer-blacklist` (ст. 12-1), `illegal-objects`, `khc.kz` (`status=3`), акиматы `gov.kz` | совпадения сразу по 4 официальным стоп-листам |
| `search_expertise(query, customer, bin_number, limit)` | POST `gateway.qportal.kz/api/main/ProjectRegistry/search` и `/projectInfo` | проекты комплексной госэкспертизы (2026+, вкл. частные ЖК), № заключений и ТЭП |
| `search_ecoportal(query, region, kind, limit)` | GET `ecoportal.kz/Rubric/PublicService/Index` | заявления ЗОНД/скрининга/ОВОС по региону |
| `audit_developer(query, bin_number, address, city, price_per_m2, domain, include_kgd_registries)` | сквозной аудит по 15 открытым слоям (homeportal + надзор, 4 стоп-листа с Астаной, ГАСК gov.kz, qportal, ecoportal, офлайн-профиль БИН, КГД + 5 реестров неблагонадежных, финотчетность ДФО, ЕГКН, РНУ и госконтракты zakup, KASE, МФЦА, e-Qazyna, enbek, Krisha, WHOIS) | вердикт светофора, `risk_score` (0..100), `checks_summary` (покрытие), флаги и чек-лист ручных проверок |

Контрольные значения (25.12.2026):
- `get_project(1445)`: ЖК "FORTIS" (пятно 34), `ТОО "BAZIS-A Corp."` / `ТОО "Ак Дидар"`, кадастр `21-335-135-6353`, отставание `-59` дней, 34 ДДУ из 171 кв.
- `check_blacklists(query="ИНТЕРЬЕР СТРОЙ АКТАУ")`: запись в реестре ст. 12-1 (бан до `2029-12-23`); `check_blacklists(query="Питтсбург", region="Алматы")`: совпадение в списке акимата Алматы.
- `search_expertise(customer="Nomad Stroy Company")`: `GBIM-P-2026-026030`, заключение `04-1153/26` ("Одобрен комплексной экспертизой").

## kgd.py (дополнение от 25.12.2026): открытые проверки КГД без токена

| Функция | Запрос | Что вернет |
|---|---|---|
| `lookup_bin(bin_number)` | GET `kgd.gov.kz/services/isnaportal/open-api/knp-taxpayer` | название юрлица (ru/kk/en), РНН, тип `UL` без токена |
| `check_false_deals(bin_number)` | GET `/open-api/false-deal` | сделки без фактического выполнения работ |
| `check_unreliable(bin_number, region, categories)` | GET `/open-api/taxpayer-data/export[/excel]` | проверка в XLSX-реестрах КГД по региону ДГД (`BANKRUPT`, `INACTIVE`, `PSEUDO_ENTERPRISE`, `AGENT_TAX_OVERDUE`, `ABSENT_ADDRESS`) без личных ИИН физлиц |


## Недропользование РК (`minerals_eqazyna.py`)

Единая платформа недропользования `https://minerals.e-qazyna.kz` (гостевой доступ без входа, ЭЦП и капчи). Проверено 31.12.2026.

| Функция | Запрос | Что возвращает |
|---|---|---|
| `search_subsoil_users(query, bin_number, page, limit)` | GET `/ru/guest/reestr/applicant/list?oq=&...` | реестр недропользователей (ИИН/ФИО физлиц скрываются) |
| `get_subsoil_user(bin_number)` | GET `/ru/guest/reestr/applicant/list/<БИН>` | карточка юрлица: лицензии/контракты, исполнение ЛКУ (план/факт), уведомления и нарушения (без ФИО бенефициаров-физлиц) |
| `search_licenses(query, owner_bin, number, page, limit)` | GET `/ru/guest/reestr/license/list?oq=&...` | лицензии на добычу и разведку (ОПИ/ТПИ) |
| `search_contracts(query, owner_bin, number, page, limit)` | GET `/ru/guest/reestr/contract/list?oq=&...` | контракты на недропользование (ТПИ/УВС) |
| `get_license_or_contract(object_id)` | GET `/ru/guest/reestr/contract/list/<id>/View` | карточка лицензии/контракта (статус, недропользователь, рабочий орган, сроки) |
| `search_mineral_objects(query, kind, page, limit)` | GET `/ru/guest/reestr/objects-tpi/list` или `objects-hc/list` | участки и месторождения ТПИ (`tpi`) и углеводородов (`hc`) |

Контрольные значения на 31.12.2026:
- `search_subsoil_users(query="ПетроКазахстан")`: БИН `940540000210` (`АО "ПетроКазахстан Кумколь Ресорсиз"`).
- `get_subsoil_user("060740007346")`: `ТОО "Мадина-2030"`, Акмолинская область, 2 действующие лицензии ОПИ, таблицы ЛКУ, уведомлений и нарушений.
- `search_contracts(query="Каз")`: включает `6319-ТПИ` (`ТОО "KAZ Minerals Aktogay"`).
- `get_license_or_contract("346585734551000000")`: `Лицензия на добычу ОПИ: №33 от 09.11.2026`, `ТОО "Дерикар"` (`941140001128`), статус `Активный`.

Обновление `developers_kz.py` (31.12.2026): мониторинг ГАСК/акиматов на `gov.kz` расширен на все 20 регионов и городов РК (`astana-kkgs`, `almaty-ugask`, `shymkent-kurylys-bakylau`, `karaganda-gask`, `mangystau-gzk`, `atyrau-saulet-bakylau`, `aktobe-gask`, `kostanai-memleket-saulet`, `pavlodar-bakylau`, `vko-gask`, `bko-saulet`, `almobl-memleket-saulet`, `aqmola-gask`, `zhambyl-memleket-saulet`, `kyzylorda-memleket-saulet`, `sko-gask`, `baqylau-turkestan`, `zhetysu-gask`, `ulytau-gask`, `abay-inspection`), добавлены региональные списки нарушителей Караганды (`526580`) и Актобе (`814987`).
