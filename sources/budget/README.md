# sources/budget: бюджет, обращения, инвестиции

Три модуля на `requests` и `BeautifulSoup`. Запросы сняты в браузере 18.12.2026
(сеть и разметка страниц). Перед первым использованием
каждый модуль надо один раз прогнать локально (`python <модуль>.py`).

Ни на одном сайте не нужен вход. Ничего, кроме поисковых запросов, не отправлялось.

## budget_egov.py: budget.egov.kz (открытые бюджеты)

| Функция | Что делает |
|---|---|
| `search_budget(query, search_type, budget_status, gov_agency_id, material_type_id, date_from, date_to, page)` | поиск программ и материалов |
| `get_budget_program(gov_agency_id, budget_id)` | паспорт программы и таблицы расходов |

Запрос поиска:
```
GET https://budget.egov.kz/application/search?querytext=искусственный интеллект
    &beginDate=&endDate=&govAgencyId=&materialTypeId=&budgetStatus=ALL&searchType=BUDGET&page=1
```
- `searchType`: ALL, BUDGET, MATERIAL;
- `budgetStatus`: ALL, PROJECT (паспорт), APPROVED, REPORT, ARCHIVED;
- даты в формате ДД.ММ.ГГГГ;
- язык: без cookie сайт отдает казахскую версию, модуль сначала вызывает
  `/application/changelang?lang=ru`.

Пример: по «искусственный интеллект» с BUDGET нашлись 2 программы, одна из них
017 (человеческий капитал в сфере ИИ) с расходами 1 090 408,0 тыс. тенге.

## dialog_egov.py: dialog.egov.kz (Открытый диалог)

| Функция | Что делает |
|---|---|
| `search_dialog(query, search_type, order_by, answered, category, date_from, date_to, page)` | поиск по блогам руководителей, конференциям, опросам |
| `get_dialog_page(url)` | текст вопроса и ответа с маскировкой |

Запрос:
```
GET https://dialog.egov.kz/search?searchText=программное обеспечение&searchType=blogs&orderBy=dateDesc&page=1
```
- `searchType`: blogs, conference, surveys;
- `orderBy`: dateDesc, dateAsc, viewDesc, viewAsc, questCountDesc, voteCountDesc;
- `answered`, `overdue`: yes или no; рубрики в `CATEGORIES`.

Важно про персональные данные. В текстах обращений граждане пишут ИИН,
телефоны и ФИО. Поэтому `search_dialog` возвращает только служебные поля
(блог, рубрика, дата, номер, просмотры, ссылка), а `get_dialog_page`
заменяет 12-значные номера и телефоны на метки. Тексты обращений не
сохранять и не публиковать. Часть заголовков сайт сам показывает строкой
«ENC:...», такие заголовки модуль возвращает как пустые.

Проверено в браузере 18.12.2026:
- без cookie языка сайт отдает казахскую версию, модуль сначала вызывает `GET /application/changelang?lang=ru`;
- поиск по словам сайт учитывает только для записей блогов (`surveys`). Для обращений (`blogs`) и конференций (`conference`) сам сайт на любые слова пишет «Нет данных», поэтому там query оставляют пустым и сужают рубрикой, датами и признаком ответа;
- у обращений `h3` с подсказкой «Отправитель обращения» это ФИО гражданина: модуль его не берет, заголовка у обращений в выдаче нет;
- заголовок конференции в тексте ссылки `a.readmore`, у записи блога первый абзац;
- контрольно: `search_dialog(search_type="conference")` дал 10 конференций на первой странице, `search_type="blogs", category="3"` дал 6 обращений.

## invest_gov.py: invest.gov.kz (Kazakh Invest)

| Функция | Что делает |
|---|---|
| `search_site(query, sort)` | поиск по сайту, sort = r (релевантность) или d (дата) |
| `list_press_releases(page)` | лента пресс-релизов |
| `list_invest_projects(region, sector, page)` | каталог инвестпредложений с фильтрами |
| `get_invest_project(project_id)` | карточка проекта: стоимость, мощность, NPV, IRR, окупаемость |

Запросы:
```
GET https://invest.gov.kz/ru/search/?q=программное обеспечение&how=r
GET https://invest.gov.kz/ru/media-center/press-releases/?PAGEN_1=2
GET https://invest.gov.kz/ru/doing-business-here/invest-projects/?region=7156&sector=&PAGEN_1=1
GET https://invest.gov.kz/ru/doing-business-here/invest-projects/41445/
```
Коды регионов и отраслей в `REGIONS` и `SECTORS`. Поиск по сайту слабый:
число результатов по «программное обеспечение» сверить при первом запуске.

## Что надо проверить при первом запуске

- селекторы, которые в браузере видны не полностью: блок с метаданными у
  результатов budget, обертка текста на страницах dialog и invest
  (если не найдена, берется весь текст страницы);
- подходит ли смена языка через `changelang` для budget (на сайте сработала).
