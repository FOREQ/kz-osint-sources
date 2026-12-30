"""Правовая статистика qamqor.gov.kz/crimestat (Комитет по правовой статистике ГП РК).

Страница показателей (https://qamqor.gov.kz/crimestat/ru/indicators) берет данные
из открытых статичных файлов, без входа и без капчи:
    data/data.json                 последний доступный месяц по каждой категории
    data/<категория>/m<1..12>.csv  значения с начала года по этот месяц, все годы с 2015

Формат CSV: d_month,d_year,d_row,d_organ,d_sum
    d_row   показатель (см. ROWS)
    d_organ 19 = РК, 4 цифры = регион (REGIONS), 6 цифр = город или район (qamqor_areas.json)

Проверено из браузера 18.12.2026. Перед первым использованием прогнать локально.
Проверочные значения (criminal, m11, d_row=1 "Всего"):
    РК 2026 = 102373, РК 2025 = 116032, Павлодарская (1955) 2026 = 4118.
"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

import requests

BASE = "https://qamqor.gov.kz/crimestat/"
HEADERS = {"User-Agent": "Mozilla/5.0 (kz-osint-sources)"}

CATEGORIES = ("criminal", "administrative", "accident", "civil", "ersop")

REGIONS = {
    19: "Республика Казахстан",
    1910: "Абайская", 1911: "Акмолинская", 1915: "Актюбинская", 1919: "Алматинская",
    1923: "Атырауская", 1927: "Западно-Казахстанская", 1931: "Жамбылская", 1933: "Жетысуская",
    1935: "Карагандинская", 1939: "Костанайская", 1943: "Кызылординская",
    1947: "Мангистауская", 1951: "Туркестанская", 1955: "Павлодарская",
    1959: "Северо-Казахстанская", 1962: "Улытауская", 1963: "Восточно-Казахстанская",
    1970: "Транспортные", 1971: "г. Астана", 1972: "Военные", 1975: "г. Алматы",
    1979: "г. Шымкент",
}

ROWS = {
    "criminal": {
        1: "Всего", 2: "В электронном формате", 3: "Уголовные проступки",
        4: "Преступления всех типов", 5: "Небольшой тяжести", 6: "Средней тяжести",
        7: "Тяжкие", 8: "Особо тяжкие", 9: "Убийство (ст. 99)", 10: "Кража (ст. 188)",
        11: "Мошенничество (ст. 190)", 12: "Грабеж (ст. 191)", 13: "Разбой (ст. 192)",
        14: "Хулиганство (ст. 293)", 15: "Вымогательство (ст. 194)",
        16: "Изнасилование (ст. 120)", 17: "Наркотики (ст. 296-303)",
        18: "Количество лиц, совершивших преступления",
    },
    "administrative": {
        1: "Всего", 2: "Лица, привлеченные к административной ответственности",
        3: "Прекращено административных дел", 4: "Наложено взысканий",
        5: "Сумма наложенного штрафа (тенге)", 6: "Сумма взысканного штрафа (тенге)",
    },
    "accident": {7: "Всего ДТП", 8: "Пострадавших", 9: "Раненых", 10: "Погибших"},
    "civil": {
        1: "Поступило заявлений", 2: "Возбуждено дел", 3: "Всего рассмотрено с решением",
        4: "Удовлетворено", 5: "Отказано",
    },
    "ersop": {
        1: "Всего проверок", 2: "Всего проверок СПЧ", 3: "Всего отказов",
        4: "Всего отказов СПЧ", 5: "Микро", 6: "Малый", 7: "Средний", 8: "Крупный",
        9: "Внеплановые",
    },
}


def _load_areas() -> dict[int, str]:
    p = Path(__file__).with_name("qamqor_areas.json")
    if not p.exists():
        return {}
    return {int(k): v for k, v in json.loads(p.read_text(encoding="utf-8")).items()}


AREAS = _load_areas()  # 460 городов и районов: код -> название


def organ_name(code: int) -> str | None:
    """Название региона или района по коду органа qamqor (19 = РК, 4 цифры = регион, 6 цифр = район)."""
    return REGIONS.get(code) or AREAS.get(code)


def find_organ(text: str) -> list[tuple[int, str]]:
    """Поиск кода региона или района по части названия: find_organ("Караганда")."""
    t = text.lower()
    allmap = {**REGIONS, **AREAS}
    return [(k, v) for k, v in allmap.items() if t in v.lower()]


def get_meta(timeout: int = 30) -> dict:
    """Годы и последний доступный месяц по каждой категории."""
    r = requests.get(BASE + "data/data.json", headers=HEADERS, timeout=timeout)
    r.raise_for_status()
    return r.json()


def get_month(category: str, month: int, timeout: int = 60) -> list[dict]:
    """Все строки CSV за месяц (значения нарастающим итогом с начала года)."""
    if category not in CATEGORIES:
        raise ValueError(f"category: одно из {CATEGORIES}")
    if not 1 <= month <= 12:
        raise ValueError("month: 1..12")
    r = requests.get(f"{BASE}data/{category}/m{month}.csv", headers=HEADERS, timeout=timeout)
    r.raise_for_status()
    rows = []
    for rec in csv.DictReader(io.StringIO(r.content.decode("utf-8-sig"))):
        try:
            rows.append({
                "month": int(rec["d_month"]), "year": int(rec["d_year"]),
                "row": int(rec["d_row"]), "organ": int(rec["d_organ"]),
                "value": float(rec["d_sum"]) if "." in rec["d_sum"] else int(rec["d_sum"]),
            })
        except (KeyError, ValueError):
            continue
    return rows


def get_value(category: str, row: int, organ: int = 19, year: int | None = None,
              month: int | None = None) -> dict:
    """Одно значение. По умолчанию последний доступный месяц и год.

    Пример: get_value("criminal", 1, 1955) -> Павлодарская, всего преступлений.
    """
    if year is None or month is None:
        meta = get_meta()[category]
        year = year or int(meta["year"])
        month = month or int(meta["month"])
    for rec in get_month(category, month):
        if rec["row"] == row and rec["organ"] == organ and rec["year"] == year:
            return {**rec, "row_name": ROWS[category].get(row), "organ_name": organ_name(organ)}
    return {}


def compare_years(category: str, row: int, organ: int = 19, month: int | None = None) -> dict:
    """Ряд по годам за один и тот же период (январь..month): {год: значение}."""
    if month is None:
        month = int(get_meta()[category]["month"])
    return {rec["year"]: rec["value"] for rec in get_month(category, month)
            if rec["row"] == row and rec["organ"] == organ}


if __name__ == "__main__":
    print(get_meta())
    print(get_value("criminal", 1, 1955, 2026, 11))
    print(compare_years("criminal", 1, 19, 11))
