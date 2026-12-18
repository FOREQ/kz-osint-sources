"""Поиск по сайту stat.gov.kz (Бюро национальной статистики).

Поиск сайта сделан на Bitrix и отдает готовый HTML, без входа и без капчи.
Проверено из браузера 18.12.2026. Перед первым использованием прогнать локально.

Пример:
    >>> search_site("инвестиции в основной капитал Павлодарская", how="d")
    {"total": 58, "page": 1, "items": [{"title": "Об инвестициях в основной капитал в РК (январь-октябрь 2026г.)", ...}]}
"""

from __future__ import annotations

import re
from urllib.parse import urljoin, urlsplit, urlunsplit, parse_qsl, urlencode

import requests
from bs4 import BeautifulSoup

BASE = "https://stat.gov.kz"
SEARCH_URL = BASE + "/ru/search/index.php"

DATE_RANGES = {
    "all", "today", "yesterday", "lastWeek", "lastTwoWeeks", "lastMonth",
    "lastThreeMonths", "lastSixMonths", "lastYear", "lastTwoYears", "lastThreeYears",
}

HEADERS = {"User-Agent": "Mozilla/5.0 (kz-osint-sources)"}


def _strip_sphrase(url: str) -> str:
    """Убирает служебный параметр sphrase_id из ссылки результата."""
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query) if k != "sphrase_id"]
    return urlunsplit(parts._replace(query=urlencode(query)))


def search_site(query: str, how: str = "r", date_range: str = "all", page: int = 1,
                timeout: int = 30) -> dict:
    """Поиск по сайту stat.gov.kz.

    query: текст запроса.
    how: "r" по релевантности, "d" по дате.
    date_range: одно из DATE_RANGES.
    page: номер страницы (около 5 результатов на страницу).

    Возвращает {"total", "page", "items": [{"title", "url", "snippet", "changed", "location"}]}.
    Ссылки бывают на страницы публикаций и на файлы /upload/iblock/...xlsx.
    """
    if how not in ("r", "d"):
        raise ValueError("how: 'r' или 'd'")
    if date_range not in DATE_RANGES:
        raise ValueError(f"date_range: одно из {sorted(DATE_RANGES)}")
    params = {"q": query, "s": "", "how": how, "dateRange": date_range, "PAGEN_1": page}
    r = requests.get(SEARCH_URL, params=params, headers=HEADERS, timeout=timeout)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")

    total = None
    m = re.search(r"Всего результатов поиска:\s*([\d\s]+)", soup.get_text(" "))
    if m:
        total = int(re.sub(r"\s", "", m.group(1)))

    items = []
    for it in soup.select(".search-page .search-item"):
        a = it.select_one("h4 a")
        if not a:
            continue
        meta = it.select_one(".search-item-meta")
        meta_text = meta.get_text(" ", strip=True) if meta else ""
        changed = re.search(r"Изменено:\s*(\d{2}\.\d{2}\.\d{4})", meta_text)
        location = re.search(r"Расположение:\s*(.+)$", meta_text)
        preview = it.select_one(".search-preview")
        items.append({
            "title": a.get_text(" ", strip=True),
            "url": _strip_sphrase(urljoin(BASE, a.get("href", ""))),
            "snippet": preview.get_text(" ", strip=True) if preview else "",
            "changed": changed.group(1) if changed else None,
            "location": location.group(1).strip() if location else None,
        })
    return {"total": total, "page": page, "items": items}


if __name__ == "__main__":
    import json
    print(json.dumps(search_site("инвестиции в основной капитал Павлодарская", how="d"),
                     ensure_ascii=False, indent=2))
