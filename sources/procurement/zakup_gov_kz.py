"""Единая платформа закупок zakup.gov.kz: поиск лотов, объявлений, пунктов
планов, организаций, реестра недобросовестных поставщиков и договоров.

Что проверено 18.12.2026 из браузера (без входа, без ЭЦП, без капчи):
- сайт сам ходит в открытый JSON API /api/core/api/public/...;
- поиск по словам: параметр q (лоты, объявления, планы, организации);
- постраничность: limit и offset, ответ {count, next, previous, facets, results};
- сортировка: ordering, например ordering=-total_price;
- API строгий: лишний параметр дает 400 "Unrecognized query parameters: ...".
  У договоров (contracts) не принимается q, зато работают фильтры
  customer_organization_id__in, supplier_organization_id__in, announcement_number,
  contract_number, enstru_code, sign_date__gte/lte и карточка /public/contracts/<id>/
  со ссылками file и print_file (PDF);
- API медленный: отдельные ответы идут 10..40 секунд, таймаут ставить большой.
Запросы описаны по наблюдению в браузере.
"""
from __future__ import annotations

from typing import Iterable

import requests

BASE = "https://zakup.gov.kz/api/core/api"
PUBLIC = BASE + "/public"
HEADERS = {"User-Agent": "Mozilla/5.0 (kz-osint-sources)", "Accept": "application/json"}
TIMEOUT = 60

# Площадки (system_id). Так их передает сам сайт: system_id__in=1__2__3__6__7
# 1 Госзакупки, 2 Самрук-Казына, 3 Митворк (SKK), 6 ФСМС, 7 СК-Фармация.
# Точные id и названия: dict_values("systems").
ALL_SYSTEMS = (1, 2, 3, 6, 7)

# Поля лота, которые возвращаем по умолчанию (остальные доступны через raw=True)
LOT_FIELDS = (
    "id", "lot_number", "name_ru", "description_ru", "organization_name",
    "announcement_id", "announcement_number", "announcement_name_ru",
    "purchase_method_name", "status_name", "total_price", "quantity",
    "offer_start_date", "offer_end_date", "announcement_publish_date",
    "results_publication_date", "delivery_addresses", "enstrus", "system",
)

CONTRACT_FIELDS = (
    "id", "contract_number", "contract_type_name", "status_name",
    "sign_date", "created", "contract_price_with_vat",
    "customer_organization_id", "customer_organization_name",
    "supplier_organization_id", "supplier_organization_name",
    "purchase_method_name", "announcement_number", "announcement_name",
    "enstru_code", "system_id",
)

ANNOUNCEMENT_FIELDS = (
    "id", "announcement_number", "name_ru", "organization_name",
    "total_price", "status_name", "purchase_method_name",
    "publish_date", "offer_start_date", "offer_end_date", "system",
)

ORG_FIELDS = (
    "id", "iin_bin", "name", "full_name", "kato",
    "is_customer", "is_organizer", "is_supplier", "register_year",
)


def _join(ids: Iterable[int | str]) -> str:
    """Списки id сайт склеивает через два подчеркивания: 1__2__3."""
    return "__".join(str(i) for i in ids)


def _get(path: str, params: dict | None = None) -> dict | list:
    r = requests.get(path, params=params or {}, headers=HEADERS, timeout=TIMEOUT)
    if r.status_code == 400:
        raise ValueError(f"zakup.gov.kz отклонил параметры: {r.text[:300]}")
    r.raise_for_status()
    return r.json()


def _page(endpoint: str, query: str | None, limit: int, offset: int,
          ordering: str | None, filters: dict | None) -> dict:
    params: dict = {"limit": limit, "offset": offset}
    if query:
        params["q"] = query
    if ordering:
        params["ordering"] = ordering
    for k, v in (filters or {}).items():
        if isinstance(v, (list, tuple, set)):
            v = _join(v)
        params[k] = v
    return _get(f"{PUBLIC}/{endpoint}/", params)


def _slim(item: dict, fields: Iterable[str]) -> dict:
    return {
        k: item.get(k)
        for k in fields
        if k in item and item.get(k) not in (None, "", [])
    }


def _slim_page(data: dict, fields: Iterable[str] | None) -> dict:
    out: dict = {"count": data.get("count")}
    results = data.get("results", [])
    if fields is not None:
        out["results"] = [_slim(x, fields) for x in results]
    else:
        out["results"] = [
            {k: v for k, v in x.items() if v not in (None, "", [])}
            if isinstance(x, dict) else x
            for x in results
        ]
    return out


def search_lots(query: str, systems: Iterable[int] = ALL_SYSTEMS, limit: int = 10,
                offset: int = 0, ordering: str | None = None,
                filters: dict | None = None, raw: bool = False) -> dict:
    """Поиск лотов.
    GET /api/core/api/public/lots/?limit=10&offset=0&q=<слова>&system_id__in=1__2__3__6__7
    filters: любые фильтры сайта, например
      {"status_id__in": [..], "purchase_method_id__in": [..],
       "total_price__gte": 1000000, "offer_end_date__gte": "2026-12-01",
       "delivery_region_id__in": [..], "year_id__in": [..]}
    Контрольный запрос: q="программное обеспечение", число лотов сверить при первом запуске."""
    f = dict(filters or {})
    if systems:
        f["system_id__in"] = list(systems)
    data = _page("lots", query, limit, offset, ordering, f)
    return data if raw else _slim_page(data, LOT_FIELDS)


def get_lot(lot_id: int) -> dict:
    """Карточка лота. GET /api/core/api/public/lots/<id>/ (id из search_lots)."""
    return _get(f"{PUBLIC}/lots/{lot_id}/")


def search_announcements(query: str | None = None, limit: int = 10, offset: int = 0,
                         ordering: str | None = None, filters: dict | None = None,
                         raw: bool = False) -> dict:
    """Поиск объявлений. GET /api/core/api/public/announcements/?limit=&offset=&q=
    Без q отдает все объявления (на 18.12 около 14,4 млн).
    Контрольный запрос: q="программное обеспечение", число объявлений сверить при первом запуске."""
    data = _page("announcements", query, limit, offset, ordering, filters)
    return data if raw else _slim_page(data, ANNOUNCEMENT_FIELDS)


def get_announcement(announcement_id: int) -> dict:
    """Карточка объявления. GET /api/core/api/public/announcements/<id>/
    (id это announcement_id из лота или id из search_announcements)."""
    return _get(f"{PUBLIC}/announcements/{announcement_id}/")


def search_plan_items(query: str, limit: int = 10, offset: int = 0,
                      ordering: str | None = None, filters: dict | None = None,
                      raw: bool = False) -> dict:
    """Пункты годовых планов закупок. GET /api/core/api/public/plan-items/?q="""
    data = _page("plan-items", query, limit, offset, ordering, filters)
    return data if raw else _slim_page(data, None)


def search_organizations(query: str, limit: int = 10, offset: int = 0,
                         raw: bool = False) -> dict:
    """Организации (заказчики, организаторы, поставщики) по названию или БИН.
    GET /api/core/api/public/organizations/?q=
    Поля: id, iin_bin, name, full_name, kato, is_customer, is_organizer, is_supplier,
    register_year (полный сырой ответ через raw=True).
    Проверка: q="Казахтелеком" дал count=28."""
    data = _page("organizations", query, limit, offset, None, None)
    return data if raw else _slim_page(data, ORG_FIELDS)


def list_unreliable_suppliers(limit: int = 10, offset: int = 0,
                              raw: bool = False) -> dict:
    """Реестр недобросовестных участников (РНУ).
    GET /api/core/api/public/rnus/list/?limit=&offset= (на 18.12 count=16407).
    Поиск q здесь не проверялся."""
    data = _get(f"{PUBLIC}/rnus/list/", {"limit": limit, "offset": offset})
    return data if raw else _slim_page(data, None)


def list_contracts(limit: int = 10, offset: int = 0, ordering: str | None = None,
                   filters: dict | None = None, raw: bool = False) -> dict:
    """Договоры. GET /api/core/api/public/contracts/?limit=&offset=
    Поиска по словам q нет (дает 400), но работают фильтры
    customer_organization_id__in, supplier_organization_id__in, announcement_number,
    contract_number, enstru_code, sign_date__gte/lte, contract_status_id__in,
    contract_price_with_vat__gte/lte, year_id__in. Для поиска по БИН/названию
    организации удобнее search_contracts()."""
    data = _page("contracts", None, limit, offset, ordering, filters)
    return data if raw else _slim_page(data, CONTRACT_FIELDS)


def get_contract(contract_id: int) -> dict:
    """Карточка договора. GET /api/core/api/public/contracts/<id>/
    Содержит заказчика, поставщика, суммы, даты, статус, связанное объявление
    и ссылки на файлы договора (file.file_url, print_file.file_url, report_file)."""
    return _get(f"{PUBLIC}/contracts/{contract_id}/")


def _resolve_org(organization: str) -> dict:
    digits = "".join(ch for ch in organization if ch.isdigit())
    res = search_organizations(organization, limit=20)
    items = res.get("results") or []
    if not items:
        raise ValueError(f"Организация {organization!r} не найдена в zakup.gov.kz")
    if len(digits) == 12:
        for it in items:
            if str(it.get("iin_bin") or "") == digits:
                return it
    # При поиске по названию (без БИН) ставим головную организацию выше филиалов/представительств.
    def _rank(it: dict) -> tuple[int, int]:
        name = str(it.get("name") or "").lower()
        is_branch = 1 if ("филиал" in name or "представительств" in name or "департамент" in name) else 0
        return (is_branch, len(name))

    return min(items, key=_rank)


def search_contracts(
    organization: str | None = None,
    role: str = "customer",
    customer_id: int | None = None,
    supplier_id: int | None = None,
    announcement_number: str | None = None,
    contract_number: str | None = None,
    enstru_code: str | None = None,
    sign_date_from: str | None = None,
    sign_date_to: str | None = None,
    status_id: int | None = None,
    limit: int = 10,
    offset: int = 0,
    ordering: str | None = "-id",
    filters: dict | None = None,
    raw: bool = False,
) -> dict:
    """Поиск договоров по организации (БИН или название), объявлению, дате или ЕНСТРУ.
    organization: БИН (12 цифр) или название организации (резолвится через search_organizations).
    role: "customer" (заказчик), "supplier" (поставщик) или "both" (обе роли сразу).
    sign_date_from / sign_date_to: даты подписания в формате ГГГГ-ММ-ДД (работает для EGZ;
    в системе SKK / Самрук-Казына поле sign_date часто null, не перебирайте даты в цикле).
    ordering: по умолчанию "-id" (самые свежие договоры первыми).
    raw: по умолчанию False (компактные карточки без служебных ID; True вернет сырой JSON).
    Контрольный запрос (22.12.2026): organization="941240000193" (Казахтелеком, id 36632):
    как заказчик ~2 278 договоров (SKK, без sign_date/PDF), как поставщик ~221 336 (EGZ, с датами и PDF)."""
    f = dict(filters or {})
    if announcement_number:
        f["announcement_number"] = announcement_number
    if contract_number:
        f["contract_number"] = contract_number
    if enstru_code:
        f["enstru_code"] = enstru_code
    if sign_date_from:
        f["sign_date__gte"] = sign_date_from
    if sign_date_to:
        f["sign_date__lte"] = sign_date_to
    if status_id is not None:
        f["status_id__in"] = [status_id]

    resolved = None
    if organization and customer_id is None and supplier_id is None:
        resolved = _resolve_org(organization)
        org_id = resolved["id"]
        if role == "both":
            as_cust = _page("contracts", None, limit, offset, ordering, {**f, "customer_organization_id__in": [org_id]})
            as_supp = _page("contracts", None, limit, offset, ordering, {**f, "supplier_organization_id__in": [org_id]})
            if not raw:
                as_cust = _slim_page(as_cust, CONTRACT_FIELDS)
                as_supp = _slim_page(as_supp, CONTRACT_FIELDS)
            return {
                "organization": {"id": org_id, "iin_bin": resolved.get("iin_bin"), "name": resolved.get("name")},
                "as_customer": as_cust,
                "as_supplier": as_supp,
            }
        if role == "supplier":
            supplier_id = org_id
        else:
            customer_id = org_id

    if customer_id is not None:
        f["customer_organization_id__in"] = [customer_id]
    if supplier_id is not None:
        f["supplier_organization_id__in"] = [supplier_id]

    data = _page("contracts", None, limit, offset, ordering, f)
    if not raw:
        data = _slim_page(data, CONTRACT_FIELDS)
    if resolved is not None:
        data["organization"] = {"id": resolved["id"], "iin_bin": resolved.get("iin_bin"), "name": resolved.get("name")}
    results = data.get("results") or []
    if (sign_date_from or sign_date_to) and data.get("count") == 0:
        data["note"] = (
            "Фильтр по дате подписания вернул 0 записей. Не перебирайте даты в цикле: "
            "у организаций системы SKK (Самрук-Казына) поле sign_date в публичном API не заполнено (null). "
            "Вызовите search_contracts без sign_date_from/sign_date_to с ordering='-id' либо проверьте другую роль (supplier/customer)."
        )
    elif results and all(item.get("sign_date") is None for item in results):
        data["note"] = (
            "У возвращенных договоров поле sign_date не заполнено (обычно это система SKK / Самрук-Казына: "
            "даты подписания и PDF-файлы в публичном API zakup.gov.kz отсутствуют). "
            "Не фильтруйте по sign_date_from/to (вернет 0). Для договоров с PDF проверьте role='supplier' или госзакупки EGZ."
        )
    return data


def dict_values(name: str) -> list | dict:
    """Справочники сайта. GET /api/core/api/dicts/<name>/
    Имена: katos, purchase-types, purchase-methods, lot-statuses,
    announcement-statuses, contract-statuses, systems, years, enstrus,
    purchase-subjects, countries, months, fkrb и др. Отвечают медленно."""
    return _get(f"{BASE}/dicts/{name}/")


if __name__ == "__main__":
    import json
    res = search_lots("программное обеспечение", limit=3)
    print(res.get("count"))
    print(json.dumps(res.get("results", [])[:1], ensure_ascii=False, indent=2))
