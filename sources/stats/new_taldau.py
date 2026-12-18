"""Новый Талдау (new-taldau.stat.gov.kz): поиск показателя, таблица и выгрузка в XLSX.

Это другой бэкенд, чем у taldau.py: фронт /iastaldaufront-2-1/ и свой JSON API
/iastaldaufront-2-1/api/. Без входа, без ключа, без капчи, cookie не нужны.
Проверено в браузере 18.12.2026 (запросы повторены через fetch без cookie).
Перед первым использованием прогнать локально: python new_taldau.py

Запросы, которые шлет сайт:
    GET  /api/search?q=<текст>&lang=ru&size=10              поиск показателя
    GET  /api/indicator-page/<csiId>/init?period=7            показатель, срезы, состояние по умолчанию
    POST /api/indicator-page/<csiId>/table-data               строки таблицы
         тело: {"periodTypeId", "cubeSetIds", "sideDimId", "filters": [{"dimId", "itemId"}],
                "reportingIds", "measureId", "parentItemId", "mode": "tree" | "flat"}
Кнопка "Экспорт" на сайте собирает XLSX, JSON и CSV в самом браузере из уже
загруженных строк, отдельного запроса выгрузки нет. Поэтому export_xlsx строит
файл сам из тех же строк.

Контрольные значения (только для проверки модуля, не ответ пользователю):
    "Численность населения на начало периода": csiId 703831, код 611101.
    Год, 2025: РК 20 283 399, г. Астана 1 528 703, г. Алматы 2 292 055,
    Туркестанская 2 154 041, Алматинская 1 560 124.
"""

from __future__ import annotations

import os

import requests

BASE = "https://new-taldau.stat.gov.kz/iastaldaufront-2-1/api"
SITE = "https://new-taldau.stat.gov.kz/iastaldaufront-2-1/ru/home"
HEADERS = {"User-Agent": "Mozilla/5.0 (kz-osint-sources)", "Accept": "application/json"}
TIMEOUT = 60

PERIODS = {"год": 7, "месяц": 4}


class LayoutChanged(RuntimeError):
    """Ответ сайта не похож на ожидаемый: сменился запрос или формат."""


def _name(v, lang: str) -> str | None:
    if isinstance(v, dict):
        return v.get(lang) or v.get("ru")
    return v


def search_indicator(query: str, lang: str = "ru", size: int = 10) -> list[dict]:
    """Поиск показателя по названию.
    GET /api/search?q=<query>&lang=ru&size=10
    Пример: "Численность населения на начало периода" -> csi_id 703831, код 611101."""
    r = requests.get(f"{BASE}/search", params={"q": query, "lang": lang, "size": size},
                     headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    data = r.json()
    if "indicators" not in data:
        raise LayoutChanged("в ответе поиска нет поля indicators")
    out = []
    for it in data.get("indicators") or []:
        out.append({
            "csi_id": it.get("csiId"),
            "code": it.get("code"),
            "name": _name(it.get("name"), lang),
            "path": [_name(p.get("name"), lang) for p in it.get("path") or []],
            "periodicities": [_name(p.get("name"), lang) for p in it.get("periodicities") or []],
            "last_period": _name((it.get("lastPeriod") or {}).get("name"), lang),
            "url": f"https://new-taldau.stat.gov.kz/iastaldaufront-2-1/{lang}/indicator/{it.get('csiId')}",
        })
    return out


def _init(indicator_id: int, period: int = 7) -> dict:
    r = requests.get(f"{BASE}/indicator-page/{indicator_id}/init", params={"period": period},
                     headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    data = r.json()
    if "state" not in data or "table" not in data:
        raise LayoutChanged("в ответе init нет state или table")
    return data


def get_indicator(indicator_id: int, period: int = 7, lang: str = "ru") -> dict:
    """Описание показателя: периоды, срезы (наборы справочников) и годы по умолчанию.
    GET /api/indicator-page/<id>/init?period=7 (7 = Год, 4 = Месяц).
    Ключ среза (section) передается в get_table и export_xlsx."""
    data = _init(indicator_id, period)
    ind = data.get("indicator") or {}
    return {
        "indicator": _name(ind.get("name"), lang),
        "code": ind.get("code"),
        "periods": [{"id": p.get("periodTypeId"), "name": _name(p.get("name"), lang),
                     "last": _name(p.get("lastReportingName"), lang), "default": p.get("isDefault")}
                    for p in (data.get("periodicities") or {}).get("periodicities") or []],
        "sections": [{"section": s.get("sectionKey"), "name": _name(s.get("name"), lang),
                      "default": s.get("isDefault")}
                     for s in (data.get("sections") or {}).get("sections") or []],
        "default_section": data["state"].get("sectionKey"),
        "years": [_name(c.get("name"), lang) for c in (data.get("table") or {}).get("columns") or []],
    }


def get_table(indicator_id: int, period: int = 7, section: str | None = None,
              parent_item_id: int | None = None, flat: bool = True, lang: str = "ru") -> dict:
    """Таблица показателя по регионам (боковик по умолчанию) за доступные годы.
    flat=True: все строки сразу (РК и регионы), как при выгрузке.
    flat=False и parent_item_id: только дочерние строки узла (например, районы области).
    section: ключ среза из get_indicator()["sections"]["sections"][i]["sectionKey"],
    по умолчанию срез, который сайт открывает сам.
    Возвращает {indicator, code, unit, period, columns, rows: [{item_id, code, level, name, values}]}."""
    init = _init(indicator_id, period)
    state = init["state"]
    if section and section != state.get("sectionKey"):
        secs = (init.get("sections") or {}).get("sections") or []
        sec = next((s for s in secs if s.get("sectionKey") == section), None)
        if sec is None:
            raise ValueError(f"нет среза {section}; есть: {[s.get('sectionKey') for s in secs]}")
        defaults = sec.get("defaults") or {}
        state = dict(state, sectionKey=section, cubeSetIds=sec.get("cubeSetIds"),
                     sideDimId=defaults.get("sideDimId", state.get("sideDimId")),
                     filters=defaults.get("filters", state.get("filters")))
    body = {
        "periodTypeId": state["periodTypeId"],
        "cubeSetIds": state["cubeSetIds"],
        "sideDimId": state["sideDimId"],
        "filters": [{"dimId": f["dimId"], "itemId": f["itemId"]} for f in state.get("filters") or []],
        "reportingIds": state["reportingIds"],
        "measureId": state["measureId"],
        "parentItemId": parent_item_id,
        "mode": "flat" if flat and parent_item_id is None else "tree",
    }
    r = requests.post(f"{BASE}/indicator-page/{indicator_id}/table-data", json=body,
                      headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    data = r.json()
    rows = data.get("rows")
    if not rows:
        raise LayoutChanged(
            "таблица пришла пустой: сайт не отдал строки. Откройте показатель на сайте в браузере "
            f"(https://new-taldau.stat.gov.kz/iastaldaufront-2-1/{lang}/indicator/{indicator_id}) и сверьте")
    columns = [{"reporting_id": c.get("reportingId"), "name": _name(c.get("name"), lang)}
               for c in data.get("columns") or []]
    out_rows = []
    for row in rows:
        cells = row.get("cells") or {}
        values = {}
        for c in columns:
            cell = cells.get(str(c["reporting_id"])) or {}
            values[c["name"]] = None if cell.get("isSecret") else cell.get("value")
        out_rows.append({
            "item_id": row.get("itemId"),
            "code": row.get("code"),
            "level": row.get("level"),
            "name": _name(row.get("name"), lang),
            "values": values,
        })
    ind = init.get("indicator") or {}
    return {
        "indicator": _name(ind.get("name"), lang),
        "code": ind.get("code"),
        "unit": _name(data.get("unit"), lang),
        "period": period,
        "section": state.get("sectionKey"),
        "columns": [c["name"] for c in columns],
        "rows": out_rows,
    }


def export_xlsx(indicator_id: int, folder: str, period: int = 7, section: str | None = None,
                lang: str = "ru") -> dict:
    """Выгрузка таблицы показателя в XLSX в папку folder (как кнопка "Экспорт" на сайте).
    Лист "Данные": Код, Наименование, годы. Возвращает путь к файлу и число строк."""
    from openpyxl import Workbook  # noqa: PLC0415

    table = get_table(indicator_id, period=period, section=section, lang=lang)
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"new_taldau_{indicator_id}_{table['code'] or ''}.xlsx")
    wb = Workbook()
    ws = wb.active
    ws.title = "Данные"
    ws.append([table["indicator"]])
    ws.append([f"Код: {table['code']}", f"Единица измерения: {table['unit']}"])
    ws.append([])
    ws.append(["Код", "Наименование", *table["columns"]])
    for row in table["rows"]:
        indent = "  " * max((row["level"] or 1) - 1, 0)
        ws.append([row["code"], indent + (row["name"] or ""), *[row["values"][c] for c in table["columns"]]])
    ws.column_dimensions["B"].width = 45
    wb.save(path)
    return {"path": os.path.abspath(path), "rows": len(table["rows"]), "columns": table["columns"]}


if __name__ == "__main__":
    found = search_indicator("Численность населения на начало периода")
    print(found[:1])
    t = get_table(703831)
    print(t["columns"])
    for r in t["rows"]:
        if r["name"] in ("РЕСПУБЛИКА КАЗАХСТАН", "Г.АСТАНА", "Г.АЛМАТЫ"):
            print(r["name"], r["values"])
