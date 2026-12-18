"""Kazakh Invest invest.gov.kz: поиск по сайту, пресс-релизы, инвестпредложения.

Что проверено 18.12.2026 из браузера:
- сайт на 1С-Битрикс, API нет, разбор HTML; все страницы открываются без входа;
- поиск: GET /ru/search/?q=<слова>&how=r (по релевантности) или how=d (по дате);
  результат: a (заголовок и ссылка), p (фрагмент), small "Изменен ДД.ММ.ГГГГ",
  small "Путь: ..."; страницы через PAGEN_1 (на тестовом запросе страниц не было);
- пресс-релизы: GET /ru/media-center/press-releases/?PAGEN_1=<n>,
  карточки a.news-item (дата в начале текста), 8 на странице;
- инвестпредложения: GET /ru/doing-business-here/invest-projects/?region=<код>
  &sector=<код>&PAGEN_1=<n>, карточки article.invest-projects-list a.news-item,
  20 на странице, проект /ru/doing-business-here/invest-projects/<id>/;
  фильтр region=7156 (г. Астана) сработал;
- на странице проекта: стоимость, мощность, NPV, IRR, срок окупаемости,
  размещение (СЭЗ, тарифы), сырьевая база.
"""
from __future__ import annotations

import re
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

BASE = "https://invest.gov.kz"
TIMEOUT = 30
HEADERS = {"User-Agent": "Mozilla/5.0 (kz-osint-sources)"}

REGIONS = {"7156": "г.Астана", "7158": "г.Алматы", "7159": "г.Шымкент", "19201": "Абайская область",
           "7160": "Акмолинская область", "7161": "Актюбинская область", "7162": "Алматинская область",
           "7163": "Атырауская область", "7164": "Восточно-Казахстанская область",
           "7165": "Жамбылская область", "19199": "Жетысуская область"}
SECTORS = {"7623": "Агропромышленный комплекс", "7624": "Горно-металлургический комплекс",
           "7634": "Туризм", "7636": "Энергетика", "8331": "Машиностроение и металлургия",
           "8416": "Химия и нефтехимия", "8420": "Строительные материалы",
           "8421": "Транспорт и логистика", "8426": "Здравоохранение и фармацевтика",
           "22234": "Легкая промышленность", "22235": "Обрабатывающая промышленность"}


def _get(path: str, params: dict | None = None) -> BeautifulSoup:
    r = requests.get(urljoin(BASE, path), params=params, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    return BeautifulSoup(r.text, "html.parser")


def search_site(query: str, sort: str = "r", page: int = 1, lang: str = "ru") -> list[dict]:
    """Поиск по всему сайту. sort: r (релевантность) или d (дата)."""
    soup = _get(f"/{lang}/search/", {"q": query, "how": sort, "PAGEN_1": page})
    box = soup.select_one("div.search-page")
    out = []
    if not box:
        return out
    for a in box.find_all("a", recursive=False):
        href = a.get("href", "")
        if not href or "how=" in href:
            continue
        p = a.find_next_sibling("p")
        smalls = []
        sib = a.find_next_sibling()
        while sib is not None and sib.name != "hr":
            if sib.name == "small":
                smalls.append(sib.get_text(" ", strip=True))
            sib = sib.find_next_sibling()
        changed = next((s.replace("Изменен", "").strip() for s in smalls if s.startswith("Изменен")), None)
        path = next((s.replace("Путь:", "").strip() for s in smalls if s.startswith("Путь")), None)
        out.append({"title": a.get_text(" ", strip=True),
                    "snippet": p.get_text(" ", strip=True) if p else "",
                    "changed": changed, "section": path, "url": urljoin(BASE, href)})
    return out


def list_press_releases(page: int = 1, lang: str = "ru") -> list[dict]:
    """Лента пресс-релизов, новые сверху."""
    soup = _get(f"/{lang}/media-center/press-releases/", {"PAGEN_1": page})
    out = []
    for a in soup.select("article a.news-item") or soup.select("a.news-item"):
        text = a.get_text(" ", strip=True)
        m = re.match(r"(\d{2}\.\d{2}\.\d{4})\s*(.*)", text)
        out.append({"date": m.group(1) if m else None,
                    "title": m.group(2) if m else text,
                    "url": urljoin(BASE, a.get("href", ""))})
    return out


def list_invest_projects(region: str = "", sector: str = "", page: int = 1, lang: str = "ru") -> list[dict]:
    """Каталог инвестпредложений с фильтром по региону и отрасли (коды в REGIONS, SECTORS)."""
    params = {"PAGEN_1": page}
    if region:
        params["region"] = region
    if sector:
        params["sector"] = sector
    soup = _get(f"/{lang}/doing-business-here/invest-projects/", params)
    out = []
    for art in soup.select("article.invest-projects-list"):
        a = art.select_one("a.news-item")
        title = art.select_one(".news-item__title")
        href = urljoin(BASE, a.get("href", "")) if a else None
        m = re.search(r"/invest-projects/(\d+)/", href or "")
        out.append({"id": m.group(1) if m else None,
                    "title": (title or art).get_text(" ", strip=True)[:300],
                    "url": href})
    return out


def get_invest_project(project_id: str | int, lang: str = "ru") -> dict:
    """Страница инвестпредложения: текст и ключевые цифры."""
    soup = _get(f"/{lang}/doing-business-here/invest-projects/{project_id}/")
    for t in soup(["script", "style", "header", "footer", "nav"]):
        t.decompose()
    main = soup.select_one("div.content") or soup.body
    text = re.sub(r"\n\s*\n+", "\n", main.get_text("\n", strip=True))

    def pick(label: str) -> str | None:
        m = re.search(label + r"\s*:\s*([^\n]+)", text)
        return m.group(1).strip() if m else None

    return {"id": str(project_id), "cost": pick("Стоимость проекта"), "capacity": pick("Мощность"),
            "npv": pick("NPV"), "irr": pick("IRR"), "payback": pick("Срок окупаемости"),
            "text": text[:15000],
            "url": f"{BASE}/{lang}/doing-business-here/invest-projects/{project_id}/"}


TOOLS = [search_site, list_press_releases, list_invest_projects, get_invest_project]

if __name__ == "__main__":
    for it in search_site("программное обеспечение"):
        print(it["changed"], it["title"], it["url"])
