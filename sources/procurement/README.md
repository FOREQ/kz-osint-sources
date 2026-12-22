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
| `search_contracts(organization, role, ...)` | поиск организации, затем `GET /public/contracts/?customer_organization_id__in=...` или `supplier_organization_id__in=...`, `announcement_number`, `enstru_code`, `sign_date__gte/lte` |
| `get_contract(contract_id)` | `GET /public/contracts/<id>/` (полная карточка и ссылки `file`, `print_file` на PDF) |
| `dict_values(name)` | `GET /api/core/api/dicts/<name>/` |

Общие правила API:
- постраничность `limit` и `offset`, ответ `{count, next, previous, facets, results}`;
- сортировка `ordering`, например `-total_price`;
- списки id склеиваются через два подчеркивания: `1__2__3`;
- фильтры из кода сайта: `status_id__in`, `purchase_method_id__in`, `total_price__gte/lte`, `offer_end_date__gte/lte`, `delivery_region_id__in`, `year_id__in`, `enstru_id__in` и др.

Контрольный поиск «программное обеспечение»: число лотов, объявлений и пунктов планов сверить при первом запуске
(в README пока нет цифр по этому запросу);
- организации по «Казахтелеком»: 28 (АО «Казахтелеком», БИН 941240000193);
- РНУ: 16 407 записей; договоры: 21 566 297 записей.

Структура ответа (первый лот, значения заменены метками):
```json
{
  "id": 0,
  "lot_number": "...",
  "name_ru": "<наименование лота>",
  "organization_name": "<заказчик>",
  "purchase_method_name": "<способ закупки>",
  "status_name": "<статус>",
  "total_price": 0,
  "announcement_id": 0,
  "offer_start_date": "...",
  "offer_end_date": "...",
  "system": {"id": 1, "name": "..."}
}
```

Ограничения:
- API медленный, отдельные ответы идут 10..40 секунд, таймаут в модуле 60 секунд;
- лишний или неизвестный параметр дает 400 `Unrecognized query parameters`;
- у договоров нет полнотекстового поиска по словам (`q` дает 400), но работают фильтры `customer_organization_id__in`, `supplier_organization_id__in`, `announcement_number`, `contract_number`, `enstru_code`, `sign_date__gte/lte` и карточка `/public/contracts/<id>/` со ссылками `file.file_url` / `print_file.file_url` (проверено 22.12.2026: по Казахтелекому БИН 941240000193, id 36632 нашлись 2 278 договоров как заказчика и 221 336 как поставщика);
- модуль написан по запросам, которые видны в браузере; перед первым использованием прогнать `python zakup_gov_kz.py` с обычного компьютера.
