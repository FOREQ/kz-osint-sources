"""Открытые бюджеты budget.egov.kz: бюджетные программы и материалы.

Что проверено 18.12.2026 из браузера:
- API нет, страницы собираются на сервере (HTML);
- поиск: GET /application/search?querytext=<слова>&beginDate=&endDate=
  &govAgencyId=&materialTypeId=&budgetStatus=ALL&searchType=ALL&page=<n>,
  без входа и без cookie, 10 результатов на странице;
- searchType: ALL, BUDGET (бюджетные программы), MATERIAL (материалы);
  budgetStatus: ALL, PROJECT (паспорт), APPROVED (утвержденная программа),
  REPORT (отчет о реализации), ARCHIVED (архив);
- даты beginDate/endDate в формате ДД.ММ.ГГГГ сузили выдачу;
- ссылки результатов: /budgetprogram/budgetprogram?govAgencyId=..&budgetId=..
  и /material/material?id=..&govAgencyId=..;
- без cookie языка сайт отдает казахскую версию; русский включается через
  GET /application/changelang?lang=ru (казахский lang=kk);
- карточка программы: первая таблица "Администратор бюджетных программ",
  "Плановый период", "Бюджетная программа", "Руководитель бюджетной
  программы", "Описание", виды программы; дальше таблицы мероприятий и
  расходов (суммы в тыс. тенге, например "1 090 408,0").
"""
from __future__ import annotations

import re
from urllib.parse import parse_qs, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

BASE = "https://budget.egov.kz"
TIMEOUT = 30
HEADERS = {"User-Agent": "Mozilla/5.0 (kz-osint-sources)"}

_session: requests.Session | None = None


def _s() -> requests.Session:
    global _session
    if _session is None:
        _session = requests.Session()
        _session.headers.update(HEADERS)
        try:
            _session.get(f"{BASE}/application/changelang", params={"lang": "ru"}, timeout=TIMEOUT)
        except requests.RequestException:
            pass
    return _session


def search_budget(query: str, search_type: str = "ALL", budget_status: str = "ALL",
                  gov_agency_id: str = "", material_type_id: str = "",
                  date_from: str = "", date_to: str = "", page: int = 1) -> list[dict]:
    """Поиск по программам и материалам. Даты ДД.ММ.ГГГГ.
    Разбор: каждый результат это a.bpname внутри h2; рядом строка с видом
    ("Бюджетная программа" или "Материал"), датой, статусом и регионом."""
    params = {"querytext": query, "beginDate": date_from, "endDate": date_to,
              "govAgencyId": gov_agency_id, "materialTypeId": material_type_id,
              "budgetStatus": budget_status, "searchType": search_type, "page": page}
    r = _s().get(f"{BASE}/application/search", params=params, timeout=TIMEOUT)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    out = []
    for a in soup.select("a.bpname"):
        href = urljoin(BASE, a.get("href", ""))
        q = {k: v[0] for k, v in parse_qs(urlparse(href).query).items()}
        block = a.find_parent("h2")
        meta = block.find_next_sibling() if block else None
        meta_text = meta.get_text(" | ", strip=True) if meta else ""
        date = re.search(r"\d{2}\.\d{2}\.\d{4}", meta_text)
        out.append({
            "kind": "program" if "budgetprogram" in href else "material",
            "title": a.get_text(" ", strip=True),
            "date": date.group(0) if date else None,
            "meta": meta_text,
            "gov_agency_id": q.get("govAgencyId"),
            "budget_id": q.get("budgetId"),
            "material_id": q.get("id"),
            "url": href,
        })
    return out


def _table_rows(table) -> list[list[str]]:
    rows = []
    for tr in table.select("tr"):
        cells = [re.sub(r"\s+", " ", c.get_text(" ", strip=True)) for c in tr.find_all(["td", "th"])]
        if any(cells):
            rows.append(cells)
    return rows


def get_budget_program(gov_agency_id: str, budget_id: str) -> dict:
    """Паспорт или отчет программы:
    GET /budgetprogram/budgetprogram?govAgencyId=<..>&budgetId=<..>
    passport: пары "поле: значение" из первой таблицы; tables: остальные
    таблицы строками (мероприятия, показатели, расходы)."""
    r = _s().get(f"{BASE}/budgetprogram/budgetprogram",
                 params={"govAgencyId": gov_agency_id, "budgetId": budget_id}, timeout=TIMEOUT)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    tables = soup.select("table")
    passport = {}
    if tables:
        for row in _table_rows(tables[0]):
            if len(row) >= 2:
                passport[row[0].replace(" Комментировать", "")] = row[1]
    return {
        "passport": passport,
        "tables": [_table_rows(t) for t in tables[1:]],
        "url": r.url,
    }


TOOLS = [search_budget, get_budget_program]

if __name__ == "__main__":
    for it in search_budget("искусственный интеллект", search_type="BUDGET"):
        print(it["date"], it["kind"], it["title"][:90], it["url"])
