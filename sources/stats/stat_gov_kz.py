"""Поиск по сайту stat.gov.kz (Бюро национальной статистики).

Поиск сайта сделан на Bitrix и отдает готовый HTML, без входа и без капчи.
Проверено из браузера 18.12.2026. Перед первым использованием прогнать локально.

Пример:
    >>> search_site("инвестиции в основной капитал Павлодарская", how="d")
    {"total": 58, "page": 1, "items": [{"title": "Об инвестициях в основной капитал в РК (январь-октябрь 2026г.)", ...}]}
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urlunsplit, parse_qsl, urlencode

import requests
from bs4 import BeautifulSoup

_SRC_ROOT = str(Path(__file__).resolve().parent.parent)
if _SRC_ROOT not in sys.path:
    sys.path.append(_SRC_ROOT)
import _http  # noqa: E402

BASE = "https://stat.gov.kz"
SEARCH_URL = BASE + "/ru/search/index.php"

DATE_RANGES = {
    "all", "today", "yesterday", "lastWeek", "lastTwoWeeks", "lastMonth",
    "lastThreeMonths", "lastSixMonths", "lastYear", "lastTwoYears", "lastThreeYears",
}

HEADERS = {"User-Agent": "Mozilla/5.0 (kz-osint-sources)"}


class LayoutChanged(RuntimeError):
    """Ответ пришел, но его структура не совпадает с описанной. Сайт, скорее всего, поменялся."""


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
    r = _http.get(SEARCH_URL, params=params, headers=HEADERS, timeout=timeout, requests_mod=requests)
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


# Разделы с таблицами: https://stat.gov.kz/ru/industries/<section>/<kind>/
# Проверено из браузера 19.12.2026 на economy/prices/spreadsheets: строки таблицы
# .collestions-table .divTableRow, ячейки .divTableCell (название, дата, размер и формат),
# ссылка на файл вида /api/iblock/element/<id>/file/ru/. Фильтры формы (GET): year, type,
# period, name (id названия из выпадающего списка). Поиск по сайту (search_site) свежие
# таблицы находит плохо, поэтому последний выпуск берите отсюда.
TABLE_KINDS = {"spreadsheets", "publications", "dynamic-tables"}
_LATIN = str.maketrans({"c": "с", "e": "е", "o": "о", "a": "а", "p": "р", "x": "х"})


def _norm(text: str) -> str:
    """Нижний регистр и латинские буквы-двойники в кириллицу (на сайте бывает «cентябрь»)."""
    return " ".join(text.lower().translate(_LATIN).split())


def _section_url(section: str, kind: str) -> str:
    if kind not in TABLE_KINDS:
        raise ValueError(f"kind: одно из {sorted(TABLE_KINDS)}")
    section = section.strip("/")
    if not re.fullmatch(r"[a-z0-9_-]+(/[a-z0-9_-]+)*", section):
        raise ValueError("section: путь раздела, например economy/prices")
    return f"{BASE}/ru/industries/{section}/{kind}/"


def list_table_names(section: str = "economy/prices", kind: str = "spreadsheets",
                     timeout: int = 30) -> list[dict]:
    """Названия таблиц раздела и их id для фильтра name в list_tables.

    Запрос: GET https://stat.gov.kz/ru/industries/<section>/<kind>/ (выпадающий список «Наименование»).
    Пример для economy/prices: 19521 «Индексы цен и цены на рынке жилья в Республике Казахстан».
    """
    r = _http.get(_section_url(section, kind), headers=HEADERS, timeout=timeout, requests_mod=requests)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    sel = soup.select_one("select[name=name]")
    if sel is None:
        raise LayoutChanged(f"{_section_url(section, kind)}: нет списка названий (select name=name)")
    return [{"name_id": o.get("value"), "title": o.get_text(" ", strip=True)}
            for o in sel.select("option") if o.get("value")]


def list_tables(section: str = "economy/prices", kind: str = "spreadsheets", name_id: str | int | None = None,
                year: int | None = None, title_contains: str | None = None, timeout: int = 30) -> dict:
    """Выпуски таблиц раздела stat.gov.kz, новые сверху, со ссылками на файлы.

    section: путь раздела после /ru/industries/, например "economy/prices" (цены, в том числе жилье).
    kind: "spreadsheets" (электронные таблицы), "publications" или "dynamic-tables".
    name_id: id названия из list_table_names (жилье: 19521), year: год выпуска.
    title_contains: фильтр по названию, например "ноябрь 2026" (латинские двойники букв учтены).

    Запрос: GET https://stat.gov.kz/ru/industries/<section>/<kind>/?year=&type=&period=&name=
    Возвращает {"url", "count", "items": [{"title", "date", "size", "url"}]}. Файл скачивается
    через download_file, числа из xlsx читает read_xlsx.
    Проверка 19.12.2026: name_id=19521, year=2026 дает 11 выпусков, первый «Индексы цен и цены на
    рынке жилья в Республике Казахстан (ноябрь 2026г.)» от 09.12.2026,
    файл /api/iblock/element/358660/file/ru/.
    """
    url = _section_url(section, kind)
    params = {"year": year or "", "type": "", "period": "", "name": name_id or ""}
    r = _http.get(url, params=params, headers=HEADERS, timeout=timeout, requests_mod=requests)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    table = soup.select_one(".collestions-table")
    if table is None:
        raise LayoutChanged(f"{url}: нет таблицы выпусков (.collestions-table)")
    items = []
    for row in table.select(".divTableRow"):
        cells = row.select(".divTableCell")
        link = row.select_one("a[href]")
        if not cells or link is None:
            continue
        date = re.search(r"\d{2}\.\d{2}\.\d{4}", cells[1].get_text(" ", strip=True)) if len(cells) > 1 else None
        items.append({
            "title": re.sub(r"\s*Электронная таблица$", "", " ".join(cells[0].get_text(" ", strip=True).split())),
            "date": date.group(0) if date else None,
            "size": " ".join(cells[2].get_text(" ", strip=True).split()) if len(cells) > 2 else None,
            "url": urljoin(BASE, link.get("href", "")),
        })
    if title_contains:
        needle = _norm(title_contains)
        items = [i for i in items if needle in _norm(i["title"])]
    return {"url": url, "count": len(items), "items": items}


def _check_file_url(url: str) -> str:
    full = urljoin(BASE + "/", url)
    host = urlsplit(full).netloc
    if host != "stat.gov.kz":
        raise ValueError("Ожидается ссылка на файл с stat.gov.kz")
    return full


def download_file(url: str, folder: str, filename: str | None = None, timeout: int = 60) -> dict:
    """Скачать файл с stat.gov.kz (ссылка из list_tables или search_site) в папку folder.

    Возвращает {"path", "bytes", "content_type"}.
    """
    import os
    full = _check_file_url(url)
    r = _http.get(full, headers=HEADERS, timeout=timeout, requests_mod=requests)
    r.raise_for_status()
    ctype = r.headers.get("Content-Type", "")
    ext = {"spreadsheetml": ".xlsx", "ms-excel": ".xls", "pdf": ".pdf", "wordprocessingml": ".docx"}
    if not filename:
        m = re.search(r"/element/(\d+)/file/(\w+)", full)
        base = f"stat_{m.group(1)}_{m.group(2)}" if m else os.path.basename(urlsplit(full).path) or "stat_file"
        suffix = next((v for k, v in ext.items() if k in ctype), "")
        filename = base if base.lower().endswith(tuple(ext.values())) else base + suffix
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, os.path.basename(filename))
    with open(path, "wb") as fh:
        fh.write(r.content)
    return {"path": os.path.abspath(path), "bytes": len(r.content), "content_type": ctype}


def read_xlsx(url_or_path: str, sheet: str | None = None, max_rows: int = 120,
              contains: str | None = None, timeout: int = 60) -> dict:
    """Прочитать xlsx БНС как таблицу значений: по ссылке stat.gov.kz или из локального файла.

    sheet: имя листа (по умолчанию все листы), max_rows: предел строк на лист,
    contains: оставить строки, где есть этот текст (например "Астана"). Строки без чисел (шапка
              таблицы и сегменты: «Продажа нового жилья», «Перепродажа квартир») остаются, чтобы было
              видно, к какому разделу относится строка.
    Возвращает {"source", "sheets": [{"name", "rows": [[...], ...], "truncated"}]}.
    Пустые строки и столбцы убраны, числа как в файле (без округления).
    """
    import io
    import os
    from openpyxl import load_workbook
    if os.path.exists(url_or_path):
        data = open(url_or_path, "rb").read()
    else:
        r = _http.get(_check_file_url(url_or_path), headers=HEADERS, timeout=timeout, requests_mod=requests)
        r.raise_for_status()
        data = r.content
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001
        raise LayoutChanged(f"{url_or_path}: файл не читается как xlsx ({exc})") from None
    needle = _norm(contains) if contains else None
    sheets = []
    for ws in wb.worksheets:
        if sheet and ws.title != sheet:
            continue
        rows, truncated = [], False
        for raw in ws.iter_rows(values_only=True):
            vals = list(raw)
            while vals and vals[-1] in (None, ""):
                vals.pop()
            if not any(v not in (None, "") for v in vals):
                continue
            filled = [v for v in vals if v not in (None, "")]
            is_header = all(isinstance(v, str) for v in filled)
            if needle and not is_header and not any(needle in _norm(str(v)) for v in filled):
                continue
            if len(rows) >= max_rows:
                truncated = True
                break
            rows.append([" ".join(v.split()) if isinstance(v, str) else v for v in vals])
        sheets.append({"name": ws.title, "rows": rows, "truncated": truncated})
    if not sheets or not any(s["rows"] for s in sheets):
        raise LayoutChanged(f"{url_or_path}: в файле нет данных" + (f" со строкой «{contains}»" if contains else ""))
    return {"source": url_or_path, "sheets": sheets}


REGION_PARAMS = {
    "POPULATION": "POPULATION",
    "INFLATION": "INFLATION",
    "UNEMPLOYMENT_RATE": "UNEMPLOYMENT_RATE",
    "UNEMPLOYMENT": "UNEMPLOYMENT_RATE",
    "VRP": "VRP",
    "GDP": "VRP",
    "INCOME": "INCOME",
    "население": "POPULATION",
    "инфляция": "INFLATION",
    "безработица": "UNEMPLOYMENT_RATE",
    "ввп": "VRP",
    "врп": "VRP",
    "доходы": "INCOME",
}


def _parse_stat_num(raw: str) -> float | int | None:
    cleaned = re.sub(r"[\s\u00a0]+", "", (raw or "").strip()).replace(",", ".")
    if not cleaned:
        return None
    try:
        val = float(cleaned)
        return int(val) if val.is_integer() and "." not in cleaned else val
    except ValueError:
        return None


def region_summary(param: str = "POPULATION", timeout: int = 30) -> dict:
    """Свежие сводные показатели по Казахстану и всем 20 регионам (stat.gov.kz/ru/region/).
    param: POPULATION (население, по умолчанию), INFLATION (инфляция),
    UNEMPLOYMENT_RATE (безработица), VRP (ИФО ВВП/ВРП), INCOME (среднедушевые доходы).
    Также понимает русские названия ('население', 'инфляция', 'безработица', 'ввп', 'доходы').
    Работает за <1с одним запросом, без входа и капчи. Регионы отсортированы по убыванию."""
    key = (param or "POPULATION").strip()
    resolved = REGION_PARAMS.get(key) or REGION_PARAMS.get(key.upper()) or REGION_PARAMS.get(key.lower())
    if not resolved:
        raise ValueError(f"param: одно из POPULATION, INFLATION, UNEMPLOYMENT_RATE, VRP, INCOME (получено {param!r})")
    url = f"{BASE}/ru/region/"
    r = _http.get(url, params={"param": resolved}, headers=HEADERS, timeout=timeout, requests_mod=requests)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")

    country_cards = []
    selected_card = None
    for a in soup.select("a.region-item"):
        href = a.get("href") or ""
        m = re.search(r"param=([A-Z_]+)", href)
        pcode = m.group(1) if m else ""
        num_el = a.select_one(".region-item-number")
        title_el = a.select_one(".region-item-title")
        raw_val = num_el.get_text(" ", strip=True) if num_el else ""
        title = title_el.get_text(" ", strip=True) if title_el else ""
        card = {"param": pcode, "title": title, "raw": raw_val, "value": _parse_stat_num(raw_val)}
        country_cards.append(card)
        if pcode == resolved:
            selected_card = card

    regions = []
    seen = set()
    for el in soup.select("a.city-info, div.region-info"):
        t_el = el.select_one(".city-title, .region-title")
        n_el = el.select_one(".city-number, .region-number")
        name = t_el.get_text(" ", strip=True) if t_el else ""
        raw_val = n_el.get_text(" ", strip=True) if n_el else ""
        if not name or not raw_val or name in seen:
            continue
        seen.add(name)
        regions.append({"region": name, "value": _parse_stat_num(raw_val), "raw": raw_val})

    if not regions:
        raise LayoutChanged(f"{url}?param={resolved}: не найдены карточки регионов")

    regions.sort(key=lambda item: (item["value"] is None, -(item["value"] or 0)))
    return {
        "param": resolved,
        "url": f"{url}?param={resolved}",
        "indicator": selected_card["title"] if selected_card else resolved,
        "country_value": selected_card["value"] if selected_card else None,
        "country_raw": selected_card["raw"] if selected_card else None,
        "regions_count": len(regions),
        "regions": regions,
        "all_country_indicators": country_cards,
    }


if __name__ == "__main__":
    import json
    print(json.dumps(region_summary("POPULATION"), ensure_ascii=False, indent=2)[:800])
