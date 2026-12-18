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


def get_shareholders(code: str) -> dict:
    """Акционеры и число размещенных и выкупленных акций.
    Ключи: date0, page, total_pages, holders, common_*_num, pref_*_num."""
    return _get(f"/api/companies/issuers/{code}/shareholders")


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
