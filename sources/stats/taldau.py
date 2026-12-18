"""Открытый JSON API Талдау (taldau.stat.gov.kz).

Описание API на сайте: https://taldau.stat.gov.kz/ru/Api/Dev
Без входа, без ключа, без капчи. Префикс языка: /ru/, /kk/, /en/.
Проверено из браузера 18.12.2026. Перед первым использованием прогнать локально.

Типичный путь:
    1. search_indicator("инвестиции в основной капитал") -> id показателя (701827).
    2. get_periods(701827) -> периоды (7 = Год, 4 = Месяц, 8 = Месяц с накоплением).
    3. get_segments(701827, 7) -> срезы (наборы справочников, например Регионы + ВЭД + Источник).
    4. get_tree(...) -> значения по узлам дерева (РК, области, города).
    Готовая обертка: get_region_values(701827, region_id=REGIONS["Павлодарская"]).

Проверенные значения (показатель 701827, Год, тенге):
    Павлодарская область: 2023 = 797474875000, 2024 = 839747433000, 2025 = 1339114517000.
"""

from __future__ import annotations

import requests

BASE = "https://taldau.stat.gov.kz"
HEADERS = {"User-Agent": "Mozilla/5.0 (kz-osint-sources)"}

# Узлы регионов в дереве Талдау (родитель: 741880 РЕСПУБЛИКА КАЗАХСТАН)
REGIONS = {
    "Акмолинская": 247783, "Актюбинская": 248875, "Алматинская": 250502,
    "Атырауская": 252311, "Западно-Казахстанская": 253160, "Жамбылская": 255577,
    "Карагандинская": 256619, "Костанайская": 258742, "Кызылординская": 260099,
    "Мангистауская": 260907, "Южно-Казахстанская": 261475, "Павлодарская": 263009,
    "Северо-Казахстанская": 264023, "Восточно-Казахстанская": 264990,
    "г. Астана": 268012, "г. Алматы": 268020, "г. Шымкент": 20242100,
    "Туркестанская": 20243032, "Жетісу": 77208139, "Ұлытау": 77208140, "Абай": 77208141,
}
KZ_ROOT = 741880

# Отрасли для лент IndexFeed pageType=Branch
INDUSTRIES = {
    "Национальные счета": 700894, "Предприятия": 701156,
    "Инвестиции и строительство": 701824, "Правонарушения": 704764,
}


def _get(path: str, params: dict | None = None, lang: str = "ru", timeout: int = 60):
    r = requests.get(f"{BASE}/{lang}/Api/{path}", params=params or {}, headers=HEADERS, timeout=timeout)
    r.raise_for_status()
    ctype = r.headers.get("content-type", "")
    return r.json() if "json" in ctype or r.text[:1] in "[{" else r.text


def _ids(s) -> str:
    """'68 + 1212 + 459' -> '68,1212,459'; '741880, 741885' -> '741880,741885'."""
    return ",".join(p.strip() for p in str(s).replace("+", ",").split(",") if p.strip())


def search_indicator(keyword: str, lang: str = "ru") -> list[dict]:
    """Поиск показателя по названию или коду. Возвращает [{id, Name, Code, info}]."""
    data = _get("Search", {"keyword": keyword}, lang)
    return data.get("results", []) if isinstance(data, dict) else data


def get_periods(index_id: int, lang: str = "ru") -> list[dict]:
    """Доступные периодичности показателя: [{id, name}], например 7 = Год."""
    return _get("GetPeriodList", {"indexId": index_id}, lang)


def get_segments(index_id: int, period_id: int, lang: str = "ru") -> list[dict]:
    """Срезы показателя: dicId (набор справочников), names, termIds (корневые узлы)."""
    return _get("GetSegmentList", {"indexId": index_id, "periodId": period_id}, lang)


def get_attributes(index_id: int, period_id: int, measure_id: int = 1, measure_kfc: int = 1,
                   lang: str = "ru") -> dict:
    """Паспорт показателя: название, код, единица измерения, методика."""
    return _get("GetIndexAttributes", {"periodId": period_id, "measureID": measure_id,
                                       "measureKFC": measure_kfc, "indexId": index_id}, lang)


def _segment_params(index_id: int, period_id: int, segment: dict, measure_id: int = 1) -> dict:
    terms = _ids(segment["termIds"])
    return {
        "p_measure_id": measure_id,
        "p_index_id": index_id,
        "p_period_id": period_id,
        "p_terms": terms,
        "p_term_id": terms.split(",")[0],
        "p_dicIds": _ids(segment["dicId"]),
    }


def get_index_periods(index_id: int, period_id: int, segment: dict, lang: str = "ru") -> dict:
    """Даты, за которые есть данные: dateList ("122025"), periodNameList ("2025 год")."""
    return _get("GetIndexPeriods", _segment_params(index_id, period_id, segment), lang)


def get_tree(index_id: int, period_id: int, segment: dict, parent_id: int | str = "",
             lang: str = "ru") -> list[dict]:
    """Значения по узлам дерева.

    parent_id="" дает корень (РК), parent_id=741880 дает области,
    parent_id=<id области> дает города и районы.
    Значения лежат в ключах вида "y122025" (декабрь 2025, для годовых данных = 2025 год).
    """
    params = _segment_params(index_id, period_id, segment)
    params.update({"idx": segment.get("idx", 0), "p_parent_id": parent_id})
    return _get("GetIndexTreeData", params, lang)


def find_region_segment(index_id: int, period_id: int, lang: str = "ru") -> dict | None:
    """Ищет срез, где первым справочником идут регионы (dicId начинается с 68)."""
    for seg in get_segments(index_id, period_id, lang):
        if _ids(seg.get("dicId", "")).split(",")[0] == "68":
            return seg
    return None


def get_region_values(index_id: int, region_id: int | None = None, period_id: int = 7,
                      lang: str = "ru") -> list[dict]:
    """Значения по регионам (region_id=None) или по городам и районам региона.

    Возвращает [{id, name, values: {"2025 год": число, ...}}].
    """
    seg = find_region_segment(index_id, period_id, lang)
    if not seg:
        raise LookupError("У показателя нет среза по регионам")
    periods = get_index_periods(index_id, period_id, seg, lang)
    dates = periods.get("dateList") or []
    names = periods.get("periodNameList") or dates
    nodes = get_tree(index_id, period_id, seg, region_id if region_id else KZ_ROOT, lang)
    out = []
    for n in nodes:
        vals = {}
        for d, label in zip(dates, names):
            v = n.get(f"y{d}")
            if v not in (None, ""):
                vals[label] = v
        out.append({"id": n.get("id"), "name": n.get("text"), "values": vals})
    return out


def region_feed(region_id: int, period_id: int = 7, lang: str = "ru") -> str:
    """RSS (XML) с основными показателями региона. Большой ответ (около 900 КБ)."""
    return _get("IndexFeed", {"pageType": "Region", "periodID": period_id, "termID": region_id}, lang)


def industry_feed(industry_id: int, period_id: int = 7, lang: str = "ru") -> str:
    """RSS (XML) с показателями отрасли (см. INDUSTRIES)."""
    return _get("IndexFeed", {"pageType": "Branch", "periodID": period_id, "termID": industry_id}, lang)


if __name__ == "__main__":
    import json
    print(json.dumps(search_indicator("инвестиции в основной капитал")[:3], ensure_ascii=False, indent=2))
    print(json.dumps(get_region_values(701827, REGIONS["Павлодарская"]), ensure_ascii=False, indent=2))
