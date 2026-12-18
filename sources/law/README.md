# sources/law: нормативные акты

Проверено 18.12.2026 из браузера (поиск с тестовыми
запросами «центр обработки данных» и «искусственный интеллект», без входа).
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

Как устроен доступ: сначала GET `/api/user/token.js` (ставит cookie сессии и
пишет токен в `document.saved`), затем запросы с заголовком `X-CSRF-Token`.
Без cookie и токена сервер отвечает 403. Модуль делает это сам.

Пример тела запроса поиска:
```json
{"search": "центр обработки данных", "fullText": true, "actTypes": ["ЗАК"],
 "startStateAgencyApprovalDate": "2026-01-01", "endStateAgencyApprovalDate": "2026-12-31",
 "status": ["new"], "page": 1, "limit": 20, "language": "rus"}
```
Пример ответа (сокращен):
```json
{"page": 1, "pageCount": 2, "documentsFound": 4, "list": [
 {"id": "226744", "status": "new", "stateAgencyApprovalDate": "2026-06-19",
  "summary": {"rus": "О внесении изменений и дополнений в некоторые законодательные акты Республики Казахстан по вопросам развития рынка телекоммуникаций и центров обработки данных"},
  "requisites": {"rus": "Закон Республики Казахстан от 19 июня 2026 года № 320-VIII ЗРК"},
  "actTypes": ["ЗАК", "ИЗМ", "ДОП"]}]}
```
Статусы: `new` действует, `yts` утратил силу, `exe` исполнен (по наблюдению).
Не вошло: скачивание PDF (`/api/documents/<id>/rus/download/pdf`) из fetch
дало 403; поиск по номеру adilet через `registryNumber` ничего не находит.

## adilet.py: adilet.zan.kz

adilet.zan.kz в браузере не открылся: ошибка сертификата
(сайт подписан национальным удостоверяющим центром РК). Предупреждение не
обходили, поэтому поиск adilet не разбирали. Модуль строит ссылки adilet и
находит тот же акт на zan.gov.kz:

| Функция | Что делает |
|---|---|
| `adilet_url(number)` | ссылка `https://adilet.zan.kz/rus/docs/<номер>` |
| `parse_adilet_number(value)` | вид акта, год и номер из `Z2600000320` или ссылки |
| `find_zan_id(number, title_words)` | ищет по словам названия на zan.gov.kz и сверяет поле ngr |

Чтобы разобрать сам adilet, нужен браузер с установленным корневым
сертификатом НУЦ РК.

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
