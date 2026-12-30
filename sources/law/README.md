# sources/law: нормативные акты

Проверено 18.12.2026 из браузера (поиск с тестовыми
запросами «программное обеспечение» и «искусственный интеллект», без входа;
по первому запросу с телом из примера ниже в браузере нашлось 49 законов на 3 страницах).
Перед первым использованием прогнать каждый модуль локально.
Адреса, поля и формат ответов записаны по тому, что прислал сайт в браузере.

Зависимости: `pip install requests beautifulsoup4`

## zan_gov_kz.py: Эталонный контрольный банк НПА (zan.gov.kz)

Тот же банк, что показывает adilet, но с JSON API. Работает без входа.

| Функция | Запрос | Что вернет |
|---|---|---|
| `search_npa(query, date_from, date_to, full_text, act_types, status)` | POST `/api/documents/search` | список актов: zan_id, название, реквизиты, статус, дата принятия, ссылка |
| `get_npa(zan_id, language, page)` | GET `/api/documents/<id>/rus?withHtml=false&page=1` | карточка, номер adilet (ngr), статус, редакция, текст страницы |
| `get_npa_full_text(zan_id)` | то же по всем страницам | весь текст акта |

Как устроен доступ: сначала GET `/client/` с HTML-заголовком `Accept` без `X-Requested-With` (ставит cookie сессии и `csrf_token`), затем GET `/api/user/token.js` с `Referer: https://zan.gov.kz/client/` (выдает токен в `document.saved`), далее API-запросы с заголовком `X-CSRF-Token`. Без cookie и токена сервер отвечает 403. Модуль делает это сам, используя обычный User-Agent `Mozilla/5.0 (kz-osint-sources)` без подмены на браузерный.

Проверено локально 21.12.2026 на Windows (с `truststore`): `search_npa("искусственный интеллект", limit=3)` и `get_npa_full_text(148575)` работают без входа и без браузера.

Пример тела запроса поиска:
```json
{"search": "программное обеспечение", "fullText": true, "actTypes": ["ЗАК"],
 "startStateAgencyApprovalDate": "2026-01-01", "endStateAgencyApprovalDate": "2026-12-31",
 "status": ["new"], "page": 1, "limit": 20, "language": "rus"}
```
Пример ответа (сокращен):
```json
{"page": 1, "pageCount": 3, "documentsFound": 49, "list": [
 {"id": "<zan_id>", "status": "new", "stateAgencyApprovalDate": "2026-06-19",
  "summary": {"rus": "<название акта>"},
  "requisites": {"rus": "<реквизиты акта>"},
  "actTypes": ["ЗАК", "ИЗМ", "ДОП"]}]}
```
Статусы: `new` действует, `yts` утратил силу, `exe` исполнен (по наблюдению).
Не вошло: скачивание PDF (`/api/documents/<id>/rus/download/pdf`) из fetch
дало 403; поиск по номеру adilet через `registryNumber` ничего не находит.

## zan_index.py: локальный индекс действующих НПА

**Снимок от 21.12.2026.** Это снимок карточек Эталонного контрольного банка
НПА (zan.gov.kz) на эту дату, а не живые данные. Акты, принятые или
утратившие силу после 21.12.2026, в нем не отражены. Обновить индекс:
`python zan_index.py build` (с машины, откуда открывается zan.gov.kz).

Файл: `data/zan_npa_index.csv.gz`, дата снимка и счетчики в
`data/zan_npa_index.meta.json`. Поля: `id` (номер на zan.gov.kz), `types`
(коды видов актов), `intl` (1 для международных), `date` (дата принятия),
`requisites`, `title`, `url`.

Из 129 757 действующих карточек банка в индекс вошли 13 625.

Что убрано:
- утратившие силу и исполненные акты (в индексе только статус «действует»);
- изменения и дополнения: виды ИЗМ и ДОП и все акты с названием
  «О внесении изменений/дополнений ...»;
- акты «О признании утратившим(и) силу ...»;
- местные акты: решения и постановления акиматов, маслихатов, акимов
  районов, городов, поселков и сельских округов (фильтр по реквизитам на
  русском и казахском);
- карточки без реквизитов и один дубль (приказ председателя КНБ от
  6 апреля 2015 года № 19 лежал в банке под номерами 10988 и 90057).

Что осталось: Конституция, кодексы, законы, указы, постановления
Правительства и Нацбанка, приказы министров и ведомств, правила, положения,
инструкции, стандарты, методики, перечни. Международные соглашения,
конвенции, договоры и протоколы оставлены с пометкой `intl = 1` (около 2 100).

| Функция | Что делает |
|---|---|
| `find_npa(query, act_types, include_intl, date_from, date_to, limit)` | офлайн-поиск по названию и реквизитам, без запросов к сайту |
| `index_info()` | дата снимка и размер индекса |
| `build_index()` | собирает индекс заново (около 260 запросов, несколько минут) |

Схема работы: `find_npa` находит акт и его `id`, затем
`zan_gov_kz.get_npa_full_text(id)` скачивает полный текст. Так к сайту
идет один запрос на акт, а не перебор поиска.

Основные коды видов: КОНС Конституция, КЗАК и КОД кодексы, ЗАК закон, УКАЗ
указ, ПОСТ постановление, ПРИК приказ, ПРАВ правила, ПОЛ положение, ИНСТ
инструкция, РЕГЛ регламент, СТНД стандарт, ТРЕБ требования, МЕТ методика,
НОРМ нормы, ПРЧ перечень, СОГЛ соглашение, КОНВ конвенция, ДОГ договор,
ПРОТ протокол. Расшифровка выведена по самим актам, сайт ее не публикует.

## adilet.py: adilet.zan.kz и old.adilet.zan.kz

Проверено 22.12.2026 локально с системными сертификатами (`truststore`): новый SPA `adilet.zan.kz` просит авторизацию на `/api/documents/search` (401), но официальный интерфейс `old.adilet.zan.kz` открывается с проверкой сертификата без входа и без капчи и отдает поиск и полные тексты НПА в HTML.

| Функция | Что делает |
|---|---|
| `adilet_url(number)` | ссылка `https://adilet.zan.kz/rus/docs/<номер>` |
| `parse_adilet_number(value)` | вид акта, год и номер из `Z2600000320` или ссылки |
| `search_docs(query, lang="rus", limit=10)` | поиск `GET https://old.adilet.zan.kz/rus/search/docs?fulltext=...` |
| `get_doc(adilet_number, lang="rus")` | полный текст `GET https://old.adilet.zan.kz/rus/docs/<номер>` из `<article>` |
| `find_zan_id(number, title_words="")` | находит карточку на `zan.gov.kz` через офлайн-индекс `zan_index` (по номеру и словам) и сверяет `ngr` |

Контрольная проверка (22.12.2026): `search_docs("правил прикрепления физических лиц")` первым отдает `V2000021642`; `get_doc("V2000021642")` отдает текст длиной 39 091 символ; `find_zan_id("V2000021642")` находит `zan_id = 148575`.

Ограничение: если в системе нет корневого сертификата НУЦ РК, используйте `zan_find_npa` и `zan_get_npa_full_text`.

## legalacts.py: Открытые НПА (legalacts.egov.kz)

API нет, разбор HTML. Без входа и без cookie.

| Функция | Запрос | Что вернет |
|---|---|---|
| `search_drafts(query, page, search_type, type_id, only_status)` | GET `/list?searchValue=...&searchType=PART&page=N` | 5 проектов на странице: id, название, статус, тип, дата создания, срок обсуждения, ссылки на карточку и docx |
| `get_draft(id)` | GET `/npa/view?id=<id>` | статус, тип, даты обсуждения, госорган-разработчик, текст карточки |

Текст проекта: GET `/application/downloadnpa?id=<id>` (docx).
Оговорки: фильтр статуса через адрес не сработал, модуль фильтрует сам;
выдача по словам неточная, проверяйте заголовок; язык по умолчанию казахский,
модуль переключает на русский через `/application/changelang?lang=ru`
(код языка взят с budget.egov.kz, на этом сайте не проверялся).

## gov_kz.py: Единый портал госорганов (gov.kz)

Открытые REST v1/v2 и GraphQL эндпоинты без входа и без капчи. Проверено 25.12.2026.

| Функция | Запрос | Что вернет |
|---|---|---|
| `list_ministries(query, category, include_all, limit, lang)` | POST `/graphql` (`menu_go`) и GET `/api/v1/public/projects` | список министерств (21), акиматов (20), агентств (17) и 4574 подведомственных проектов с их slug |
| `search_documents(query, agency, limit, page, lang)` | GET `/api/v2/search?content_type=documents` и `/api/v1/public/content-manager/documents` | ведомственные приказы, отчеты и бюджетные документы |
| `get_document(doc_id, lang, max_chars)` | GET `/api/v1/public/content-manager/documents/<id>` | метаданные документа, текст и прямые ссылки на вложения PDF/DOCX (`/api/v1/public/assets/...`) |
| `search_news(query, agency, kind, limit, page, lang)` | GET `/api/v2/search` и POST `/graphql` | новости и пресс-релизы госорганов |
| `get_news_item(news_id_or_slug, kind, lang, max_chars)` | POST `/graphql` (`news` / `press_releases`) | очищенный текст новости или пресс-релиза |
| `get_structure(agency, include_departments, lang)` | GET `/api/v1/public/content-manager/projectdetails` + POST `/graphql` (`curators`) | БИН госоргана, руководство (ФИО и должность без личных телефонов), комитеты и подведомственные организации |

Контрольные значения (25.12.2026):
- `list_ministries("минцифры")` -> `maidd`; `list_ministries("минфин")` -> `minfin`; `list_ministries("минздрав")` -> `dsm`.
- `get_document(1063488)`: Гражданский бюджет МФ РК на 2027-2029 годы, 1 PDF (`HEAD 200`).
- `get_structure("maidd")`: БИН `161140016747`, 7 руководителей, 5 комитетов, 18 подведомственных организаций.


## Верховный Суд РК (`sud_gov_kz.py`)

Открытые материалы портала `https://sud.gov.kz` (без входа, ЭЦП и капчи). Проверено 31.12.2026.

| Функция | Запрос | Что возвращает |
|---|---|---|
| `list_practice_reviews(query, limit)` | GET `/rus/content/obzory-sudebnoy-praktiki` | обзоры и обобщения судебной практики (DOCX/PDF) |
| `list_plenary_resolutions(year, query, limit)` | GET `/rus/content/postanovleniya-plenarnogo-zasedaniya` + страница года | постановления пленарного заседания Верховного Суда (PDF/DOCX) |
| `search_site(query, limit)` | GET `/rus/search/node/<query>` или `/rus/news` | поиск публикаций, итогов правосудия и новостей Верховного Суда |

Ограничения:
- Внешний дашборд `http://stat.sud.kz/extensions/DoingBusiness/DoingBusiness.html` на 31.12.2026 не отвечает по таймауту.
- Поиск конкретных дел по БИН/стороне в Судебном кабинете (`https://portal-sot.kz`) требует ЭЦП.

Контрольные значения на 31.12.2026:
- `list_practice_reviews(query="налог")`: 82 обзора на странице, включает `Анализ судебной практики по налоговым вопросам, ч.1` (`docx`).
- `list_plenary_resolutions(year="2026")`: 7 постановлений за 2026 год (`postanovlenie_no3_ard_rus.pdf`, `postanovlenie_no4_nks_rus.pdf` и др.).
