# Госзакупки (sources/procurement)

## zakup_gov_kz.py: Единая платформа закупок zakup.gov.kz

Что ищет: лоты, объявления, пункты планов, организации (заказчики и поставщики, по названию или БИН), реестр недобросовестных участников, договоры. Вход, ЭЦП и капча для поиска не нужны.

Сайт сам берет данные из открытого JSON API `https://zakup.gov.kz/api/core/api/public/`.

| Функция | Запрос |
|---|---|
| `search_lots(query, systems, limit, offset, ordering, filters)` | `GET /public/lots/?limit=10&offset=0&q=<слова>&system_id__in=1__2__3__6__7` |
| `get_lot(lot_id)` | `GET /public/lots/<id>/` |
| `search_announcements(query, ...)` | `GET /public/announcements/?limit=&offset=&q=` |
| `get_announcement(announcement_id)` | `GET /public/announcements/<id>/` |
| `search_plan_items(query, ...)` | `GET /public/plan-items/?q=` |
| `search_organizations(query, ...)` | `GET /public/organizations/?q=` |
| `list_unreliable_suppliers(limit, offset)` | `GET /public/rnus/list/` |
| `list_contracts(limit, offset, ordering, filters)` | `GET /public/contracts/` |
| `dict_values(name)` | `GET /api/core/api/dicts/<name>/` |

Общие правила API:
- постраничность `limit` и `offset`, ответ `{count, next, previous, facets, results}`;
- сортировка `ordering`, например `-total_price`;
- списки id склеиваются через два подчеркивания: `1__2__3`;
- фильтры из кода сайта: `status_id__in`, `purchase_method_id__in`, `total_price__gte/lte`, `offer_end_date__gte/lte`, `delivery_region_id__in`, `year_id__in`, `enstru_id__in` и др.

Проверка 18.12.2026 (поиск «центр обработки данных»):
- лоты: 30; объявления: 279; пункты планов: 5;
- организации по «Казахтелеком»: 28 (АО «Казахтелеком», БИН 941240000193);
- РНУ: 16 407 записей; договоры: 21 566 297 записей.

Пример ответа (первый лот, сокращено):
```json
{
  "id": 59883320,
  "lot_number": "...",
  "name_ru": "Строительство центра обработки данных по адресу: ... Акмолинская обл., г. Косшы, ул. Республика 3Д",
  "organization_name": "Дирекция «Телеком Комплект» - филиал АО ...",
  "purchase_method_name": "Открытый тендер",
  "status_name": "Закупка состоялась",
  "total_price": 3058742575,
  "announcement_id": 40092844,
  "offer_start_date": "2026-07-24...",
  "offer_end_date": "2026-08-04...",
  "system": {"id": 1, "name": "..."}
}
```

Ограничения:
- API медленный, отдельные ответы идут 10..40 секунд, таймаут в модуле 60 секунд;
- лишний или неизвестный параметр дает 400 `Unrecognized query parameters`;
- у договоров нет поиска по словам (`q` дает 400), фильтры `customer_id__in`, `supplier_id__in`, `organizer_id__in` тоже дали 400; работает только список по страницам. Договоры конкретной организации пока только через сайт;
- модуль написан по запросам, которые видны в браузере; перед первым использованием прогнать `python zakup_gov_kz.py` с обычного компьютера.
