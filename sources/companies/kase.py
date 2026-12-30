"""KASE (Казахстанская фондовая биржа): эмитенты, отчетность, документы.

Открытый JSON API сайта kase.kz, без входа и без ключа.
Проверено 18.12.2026 из браузера (fetch со страницы kase.kz) на эмитенте KZTK
(АО "Казахтелеком").
"""
from __future__ import annotations

import sys
from pathlib import Path

import requests

_SRC_ROOT = str(Path(__file__).resolve().parent.parent)
if _SRC_ROOT not in sys.path:
    sys.path.append(_SRC_ROOT)
import _http  # noqa: E402

BASE = "https://kase.kz"
HEADERS = {
    "Accept": "application/json",
    "User-Agent": "Mozilla/5.0 (kz-osint-sources)",
    "Referer": "https://kase.kz/ru/listing/issuers",
}
TIMEOUT = 30


def _get(path: str, params: dict | None = None):
    r = _http.get(BASE + path, params=params, headers=HEADERS, timeout=TIMEOUT, requests_mod=requests)
    r.raise_for_status()
    return r.json()


def list_issuers(limit: int = 50, raw: bool = False) -> list[dict]:
    """Листинговые компании KASE (всего около 360).
    По умолчанию возвращает компактный список (limit=50); передайте limit=0 или raw=True для полного списка.
    Для поиска конкретной компании используйте find_issuer(query)."""
    items = _get("/api/companies/issuers")
    if raw:
        return items[:limit] if limit and limit > 0 else items
    slim = [
        {
            "code": it.get("code"),
            "name": it.get("full_name_ru") or it.get("short_name_ru"),
            "is_financial": it.get("is_financial"),
            "list_category": it.get("list_category"),
            "capitalization_kzt": it.get("capitalization"),
        }
        for it in items
    ]
    return slim[:limit] if limit and limit > 0 else slim


def find_issuer(query: str) -> list[dict]:
    """Поиск по коду (KZTK) или части названия. Фильтр на нашей стороне,
    как и на сайте: API отдает весь список одним ответом."""
    q = query.strip().lower()
    out = []
    for it in _get("/api/companies/issuers"):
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


def get_fin_data(code: str, limit: int = 12, raw: bool = False) -> list[dict]:
    """Финансовые показатели по периодам (change_date, units, currency, net_profit,
    gross_income, own_capital, volume_sale, aggregate_assets, total_liabilities и др.).
    По умолчанию возвращает последние limit=12 периодов (свежие сверху); для всей истории
    передайте limit=0 или raw=True."""
    items = _get(f"/api/companies/fin-data/{code}")
    if raw or not isinstance(items, list):
        return items
    ordered = sorted(items, key=lambda x: str(x.get("change_date") or ""), reverse=True)
    return ordered[:limit] if limit and limit > 0 else ordered


def get_profiles(code: str) -> dict:
    """Профайл эмитента по годам (ключи ответа: годы)."""
    return _get(f"/api/companies/issuers/{code}/profiles")


def get_documents(code: str, language: str = "ru", limit: int = 20,
                  year: int | None = None, query: str | None = None) -> list[dict]:
    """Раскрытие информации: отчетность, корпоративные события, проспекты,
    протоколы. Поля: name, link (путь к файлу на kase.kz), date0, year,
    category_name. По умолчанию возвращает последние limit=20 документов (можно
    фильтровать по year и подстроке query в названии/категории; limit=0 вернет все).
    Запрос: GET /api/companies/documents?language=ru&org_code=KZTK"""
    docs = _get("/api/companies/documents", {"language": language, "org_code": code})
    out = []
    q_low = (query or "").strip().lower()
    for d in docs:
        if year is not None and str(d.get("year") or "") != str(year):
            continue
        if q_low:
            hay = f"{d.get('name') or ''} {d.get('category_name') or ''}".lower()
            if q_low not in hay:
                continue
        item = dict(d)
        if str(item.get("link") or "").startswith("/"):
            item["link"] = BASE + item["link"]
        out.append(item)
    out.sort(key=lambda x: str(x.get("date0") or x.get("year") or ""), reverse=True)
    return out[:limit] if limit and limit > 0 else out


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
