# Статистика: stat.gov.kz, Талдау, новый Талдау, AI TALDAU, qamqor.gov.kz

Все пять источников работают без входа, без ЭЦП и без капчи. Браузер для них не нужен.

Запросы найдены и проверены из браузера 18.12.2026 (fetch со страницы сайта).
Перед первым использованием запустить каждый файл напрямую (`python taldau.py` и т.д.)
и сверить с проверочными значениями ниже.

Зависимости: `requests`, `beautifulsoup4`, для выгрузки XLSX `openpyxl`.

## stat_gov_kz.py: поиск по сайту stat.gov.kz

| Функция | Запрос |
|---|---|
| `search_site(query, how="r", date_range="all", page=1)` | `GET https://stat.gov.kz/ru/search/index.php?q=...&s=&how=r\|d&dateRange=...&PAGEN_1=N` |

- `how`: `r` по релевантности, `d` по дате.
- `dateRange`: all, today, yesterday, lastWeek, lastTwoWeeks, lastMonth, lastThreeMonths, lastSixMonths, lastYear, lastTwoYears, lastThreeYears.
- Ответ HTML (Bitrix). Всего результатов в тексте "Всего результатов поиска: N", элементы `.search-page .search-item`: `h4 a`, `.search-preview`, `.search-item-meta` ("Изменено: дд.мм.гггг Расположение: ...").
- Около 5 результатов на страницу. Ссылки ведут на публикации и на файлы `/upload/iblock/...xlsx`.
- Проверка: "инвестиции в основной капитал Павлодарская", how=d: 58 результатов, первый "Об инвестициях в основной капитал в РК (январь-октябрь 2026г.)", изменено 17.11.2026.


### Таблицы раздела и файлы (с 19.12.2026)

Поиск по сайту свежие выпуски находит плохо: на запрос «цены на рынке жилья» по дате он отдает таблицы за январь 2026 и декабрь 2025. Последний выпуск берется из раздела с таблицами.

| Функция | Запрос |
|---|---|
| `list_table_names(section="economy/prices", kind="spreadsheets")` | `GET https://stat.gov.kz/ru/industries/<section>/<kind>/`, список «Наименование» (id для фильтра) |
| `list_tables(section, kind, name_id, year, title_contains)` | `GET .../<kind>/?year=&type=&period=&name=`, строки `.collestions-table .divTableRow`: название, дата, размер, ссылка `/api/iblock/element/<id>/file/ru/` |
| `download_file(url, folder)` | `GET` файла, только ссылки stat.gov.kz |
| `read_xlsx(url_or_path, sheet=None, contains=None)` | читает xlsx в строки значений; с `contains` оставляет нужные строки и строки без чисел (шапка, сегменты) |

- В названиях выпусков бывают латинские буквы вместо русских («cентябрь»), фильтр `title_contains` это учитывает.
- Жилье: `name_id=19521` «Индексы цен и цены на рынке жилья в Республике Казахстан». В файле листы «1» (индексы) и «2» (средние цены за м²).
- Контрольные значения, только для проверки модуля, не ответ пользователю. Выпуск за ноябрь 2026 от 09.12.2026, файл `/api/iblock/element/358660/file/ru/`. Лист «1», Республика Казахстан, к октябрю 2026, к декабрю 2025, к ноябрю 2025: новое жилье 100,0 / 107,3 / 107,8; перепродажа 99,4 / 102,4 / 103,6; аренда 99,2 / 108,8 / 111,1. Астана, новое жилье: 99,7 / 106,4 / 106,4. Лист «2», тенге за м²: РК 629 338 / 635 381 / 5 408, Астана 744 511 / 735 658 / 6 281.

## taldau.py: открытый API Талдау

Официальное описание: https://taldau.stat.gov.kz/ru/Api/Dev. JSON, без ключа. Языки: `/ru/`, `/kk/`, `/en/`.

| Функция | Запрос |
|---|---|
| `search_indicator(keyword)` | `GET /ru/Api/Search?keyword=...` |
| `get_periods(index_id)` | `GET /ru/Api/GetPeriodList?indexId=...` |
| `get_segments(index_id, period_id)` | `GET /ru/Api/GetSegmentList?indexId=...&periodId=...` |
| `get_attributes(index_id, period_id)` | `GET /ru/Api/GetIndexAttributes?periodId=...&measureID=1&measureKFC=1&indexId=...` |
| `get_index_periods(index_id, period_id, segment)` | `GET /ru/Api/GetIndexPeriods?p_measure_id=1&p_index_id=...&p_period_id=...&p_terms=...&p_term_id=...&p_dicIds=...` |
| `get_tree(index_id, period_id, segment, parent_id)` | `GET /ru/Api/GetIndexTreeData?<те же параметры>&idx=...&p_parent_id=...` |
| `get_region_values(index_id, region_id)` | обертка: срез по регионам, даты, дерево |
| `region_feed(region_id)` | `GET /ru/Api/IndexFeed?pageType=Region&periodID=7&termID=...` (RSS) |
| `industry_feed(industry_id)` | `GET /ru/Api/IndexFeed?pageType=Branch&periodID=7&termID=...` (RSS) |

- Периоды: 7 Год, 4 Месяц, 8 Месяц с накоплением.
- `dicId` и `termIds` из GetSegmentList приходят как "68 + 1212 + 459" и "741880,741885,807855"; модуль сам приводит к "68,1212,459".
- Дерево: `p_parent_id=` пусто дает РК (741880), `741880` дает области, id области дает города и районы. Значения в ключах `y122025`.
- Коды регионов в словаре `REGIONS` (например, Павлодарская 263009).
- Проверка, показатель 701827 "Инвестиции в основной капитал" (код 161101), год, тенге:
  Павлодарская область 2023 = 797 474 875 000, 2024 = 839 747 433 000, 2025 = 1 339 114 517 000.
- Ответ GetIndexAttributes содержит паспорт показателя, в том числе контакты ответственного сотрудника. Эти поля не выводить.

## qamqor.py: правовая статистика (qamqor.gov.kz/crimestat)

Страница показателей берет данные из статичных файлов.

| Функция | Запрос |
|---|---|
| `get_meta()` | `GET https://qamqor.gov.kz/crimestat/data/data.json` |
| `get_month(category, month)` | `GET https://qamqor.gov.kz/crimestat/data/<category>/m<1..12>.csv` |
| `get_value(category, row, organ, year, month)` | выборка из CSV |
| `compare_years(category, row, organ, month)` | ряд по годам за один и тот же период |
| `find_organ(text)` | поиск кода региона или района по названию |

- Категории: criminal (уголовная), administrative (административная), accident (ДТП), civil (гражданская), ersop (проверки бизнеса).
- CSV: `d_month,d_year,d_row,d_organ,d_sum`, значения нарастающим итогом с начала года, все годы с 2015 в одном файле.
- `d_organ`: 19 РК, 4 цифры регион, 6 цифр город или район. Справочник 460 районов в `qamqor_areas.json` (снят со страницы, словарь интерфейса ru.areas).
- Расшифровка `d_row` по категориям в словаре `ROWS`.
- На 18.12.2026 последние месяцы: criminal и accident ноябрь 2026, administrative, civil, ersop сентябрь 2026.
- Проверка, criminal, m11, строка 1 "Всего": РК 2026 = 102 373 (совпадает с графиком "102 тыс."), РК 2025 = 116 032, Павлодарская (1955) 2026 = 4 118.

## new_taldau.py: новый Талдау (new-taldau.stat.gov.kz)

Другой бэкенд, чем у `taldau.py`: фронт `/iastaldaufront-2-1/` и свой JSON API. Без входа и без cookie (запросы повторены через fetch без cookie 18.12.2026).

| Функция | Запрос |
|---|---|
| `search_indicator(query)` | `GET /iastaldaufront-2-1/api/search?q=...&lang=ru&size=10` |
| `get_indicator(indicator_id, period=7)` | `GET /iastaldaufront-2-1/api/indicator-page/<id>/init?period=7` (7 Год, 4 Месяц) |
| `get_table(indicator_id, period=7, section=None, parent_item_id=None, flat=True)` | init, затем `POST /iastaldaufront-2-1/api/indicator-page/<id>/table-data` с телом `{"periodTypeId", "cubeSetIds", "sideDimId", "filters", "reportingIds", "measureId", "parentItemId", "mode": "flat"}` |
| `export_xlsx(indicator_id, folder)` | строки из `get_table`, файл собирается на нашей стороне |

- Кнопка «Экспорт» на сайте собирает XLSX, JSON и CSV в самом браузере из уже загруженных строк, отдельного запроса выгрузки нет. `export_xlsx` делает то же: лист «Данные» с кодом, наименованием и годами.
- В срезе по умолчанию для численности населения доступны 2023, 2024 и 2025 годы (переключатель «Периоды 3 / 3»). Более ранние ряды смотреть в `taldau.py`.
- Пустая таблица считается ошибкой (`LayoutChanged`) с адресом показателя для проверки в браузере.
- Контрольные значения, только для проверки модуля, не ответ пользователю: показатель «Численность населения на начало периода», csiId 703831, код 611101, Год, 2025: РК 20 283 399, г. Астана 1 528 703, г. Алматы 2 292 055, Туркестанская 2 154 041, Алматинская 1 560 124. 2024: РК 20 033 842, 2023: РК 19 766 807.

## ai_taldau.py: AI TALDAU (ai-taldau.stat.gov.kz)

Диалоговый помощник БНС (BETA). Отдельный бэкенд, работает без входа, без cookie и без капчи (проверено локально 18.12.2026).

| Функция | Запрос |
|---|---|
| `ask(query, language="ru", session_id=None, user_id=None, clarification_answer=None)` | `POST /api/chat` с `Accept: text/event-stream` и телом `{"query", "session_id", "user_id", "language", "clarification_answer"}` |
| `create_report(session_id="", message_id="", user_id="", language="ru", wait=True, status_url=None)` | `POST /api/reports` -> опрос `GET <status_url>` до `status="done"` (при повторном опросе можно передать `status_url`) |
| `download_report(download_url, folder, filename=None)` | `GET <download_url>` (`/api/files/...`) с сохранением файла в папку `folder` |

- Ответ `/api/chat` приходит потоком SSE (`Content-Type: text/plain; charset=utf-8`), строки `data: <JSON>`. Основные типы событий: `metadata`, `progress`, `text`, `table`, `dashboard_data`, `catalog`, `clarification`, `chart`, `export`, `dashboard`, `complete`, `error`, `end`.
- Ответ занимает 15..30 секунд, таймаут в модуле 120 секунд. `user_id` генерируется на стороне клиента (`web-<24 hex>`).
- `create_report` формирует 4 файла (`pdf`, `docx`, `pptx`, `xlsx`) и краткую текстовую сводку `summary`.
- Контрольные значения, только для проверки модуля, не ответ пользователю: вопрос «Численность населения Казахстана на начало 2025 года» (`language="ru"`): 20 283 399 человек, `entity_id` 703831, таблица с 1 строкой (РК, 2025, 20283399.0); `create_report` отдает 4 файла (`pdf`, `docx`, `pptx`, `xlsx`).

## Что только через браузер

Ничего. Капчи, входа и ЭЦП на этих запросах нет.
