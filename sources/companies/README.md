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
| `get_shareholders(code)` | `GET /api/companies/issuers/KZTK/shareholders` |
| `get_fin_data(code)` | `GET /api/companies/fin-data/KZTK` |
| `get_profiles(code)` | `GET /api/companies/issuers/KZTK/profiles` |
| `get_documents(code)` | `GET /api/companies/documents?language=ru&org_code=KZTK` |
| `get_securities(code)` | `GET /api/instruments/securities?org_code=KZTK` |
| `get_news(code)` | `GET /api/news/company/KZTK` |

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

Зависимость одна: `requests`.
