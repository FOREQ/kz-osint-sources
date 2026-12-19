"""KASE (Казахстанская фондовая биржа): эмитенты, отчетность, документы.

Открытый JSON API сайта kase.kz, без входа и без ключа.
Проверено 18.12.2026 из браузера (fetch со страницы kase.kz) на эмитенте KZTK
(АО "Казахтелеком").
"""
from __future__ import annotations

import requests

BASE = "https://kase.kz"
HEADERS = {
    "Accept": "application/json",
    "User-Agent": "Mozilla/5.0 (kz-osint-sources)",
    "Referer": "https://kase.kz/ru/listing/issuers",
}
TIMEOUT = 30


def _get(path: str, params: dict | None = None):
    r = requests.get(BASE + path, params=params, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    return r.json()


def list_issuers() -> list[dict]:
    """Все листинговые компании (около 360). Поля: code, full_name_ru,
    short_name_ru, website_ru, is_financial, sec_count, capitalization,
    capitalization_usd, list_category, lei и др. БИН в ответе нет."""
    return _get("/api/companies/issuers")


def find_issuer(query: str) -> list[dict]:
    """Поиск по коду (KZTK) или части названия. Фильтр на нашей стороне,
    как и на сайте: API отдает весь список одним ответом."""
    q = query.strip().lower()
    out = []
    for it in list_issuers():
        names = " ".join(
            str(it.get(k) or "")
            for k in ("code", "full_name_ru", "short_name_ru", "full_name_en",
                      "short_name_en", "full_name_kz", "short_name_kz")
        ).lower()
        if q in names:
            out.append({
                "code": it.get("code"),
                "name": it.get("full_name_ru"),
                "is_financial": it.get("is_financial"),
                "list_category": it.get("list_category"),
                "capitalization_kzt": it.get("capitalization"),
                "url": f"{BASE}/ru/listing/issuers/{it.get('code')}",
            })
    return out


def get_issuer(code: str) -> dict:
    """Карточка эмитента: адрес, сайт, e-mail, телефон, основной вид
    деятельности, руководитель, LEI."""
    return _get(f"/api/companies/issuers/{code}")


def _pct(part, whole) -> float | None:
    if part is None or not whole:
        return None
    return round(part / whole * 100, 2)


def get_shareholders(code: str, page: int = 1) -> dict:
    """Акционеры и число размещенных, выкупленных и находящихся в обращении акций.
    GET /api/companies/issuers/<code>/shareholders?page=<page>

    Одна страница = одна дата реестра. page=1 последняя дата, page=2 на квартал раньше и так
    далее, total_pages = число дат (у KZTK 88, с 01.07.2006). Дата страницы в поле date.

    У каждого акционера три доли, в процентах, округлены до 2 знаков:
      share_of_common_outstanding_pct: от простых акций в обращении (размещенные минус
          выкупленные). Это число сайт показывает во вкладке "Акционеры" (part_of_common).
      share_of_common_placed_pct: от размещенных простых акций, считается здесь:
          common_num / common_paidup_num.
      share_of_all_placed_pct: от всех размещенных акций, простых и привилегированных
          (part_of_total на сайте).
    Если нет числа акций или знаменателя, поле равно null, без догадок.
    Проверка KZTK на 01.10.2026: Самрук-Казына 9 771 920 простых, доли 91.27, 89.46, 80.52."""
    data = _get(f"/api/companies/issuers/{code}/shareholders", {"page": page} if page and page != 1 else None)
    common_placed = data.get("common_paidup_num")
    common_out = data.get("common_outstanding_num")
    pref_placed = data.get("pref_paidup_num")
    all_placed = (common_placed or 0) + (pref_placed or 0) if common_placed is not None else None
    holders = []
    for h in data.get("holders") or []:
        common = h.get("common_num")
        site_out = h.get("part_of_common")
        site_total = h.get("part_of_total")
        holders.append({
            "name": h.get("name_ru"),
            "name_en": h.get("name_en"),
            "common_num": common,
            "pref_num": h.get("pref_num"),
            "total_num": h.get("total"),
            "share_of_common_outstanding_pct": (round(site_out, 2) if site_out is not None
                                                else _pct(common, common_out)),
            "share_of_common_placed_pct": _pct(common, common_placed),
            "share_of_all_placed_pct": (round(site_total, 2) if site_total is not None
                                        else _pct(h.get("total"), all_placed)),
        })
    return {
        "date": data.get("date0"),
        "page": data.get("page"),
        "total_pages": data.get("total_pages"),
        "shares": {
            "common_placed": common_placed,
            "common_bought_back": data.get("common_buy_back_num"),
            "common_outstanding": common_out,
            "pref_placed": pref_placed,
            "pref_bought_back": data.get("pref_buy_back_num"),
            "pref_outstanding": data.get("pref_outstanding_num"),
            "all_placed": all_placed,
        },
        "holders": holders,
    }


def get_fin_data(code: str) -> list[dict]:
    """Финансовые показатели по периодам (около 100 записей у крупных АО):
    change_date, units (thnd), currency, net_profit, gross_income,
    own_capital, volume_sale, aggregate_assets, total_liabilities и др."""
    return _get(f"/api/companies/fin-data/{code}")


def get_profiles(code: str) -> dict:
    """Профайл эмитента по годам (ключи ответа: годы)."""
    return _get(f"/api/companies/issuers/{code}/profiles")


def get_documents(code: str, language: str = "ru") -> list[dict]:
    """Раскрытие информации: отчетность, корпоративные события, проспекты,
    протоколы. Поля: name, link (путь к файлу на kase.kz), date0, year,
    category_name. Запрос: GET /api/companies/documents?language=ru&org_code=KZTK"""
    docs = _get("/api/companies/documents", {"language": language, "org_code": code})
    for d in docs:
        if d.get("link", "").startswith("/"):
            d["link"] = BASE + d["link"]
    return docs


def get_securities(code: str) -> list[dict]:
    """Ценные бумаги эмитента с последней ценой и объемом торгов.
    Запрос: GET /api/instruments/securities?org_code=KZTK"""
    return _get("/api/instruments/securities", {"org_code": code})


def get_news(code: str) -> dict:
    """Новости по компании (ключи: page, results, count, per_page)."""
    return _get(f"/api/news/company/{code}")


if __name__ == "__main__":
    import json
    print(json.dumps(find_issuer("Казахтелеком"), ensure_ascii=False, indent=1))
