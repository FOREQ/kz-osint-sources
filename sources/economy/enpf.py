"""ЕНПФ (enpf.kz): изъятия пенсионных накоплений на жилье и лечение, ключевые показатели фонда.

Что проверено 18.12.2026 из браузера (Астана). Вход не нужен, капчи нет.
- Страницы enpf.kz/ru/indicators/... рисуют графики из открытого JSON.
- Изъятия на жилье и лечение: GET https://cabinet.enpf.kz/restServiceCabinet/other/<ресурс>
  без параметров и без авторизации. Ресурсы:
    epv-housing-by-subgoals-kxd   жилье, по целям (ипотека, покупка, ремонт ...)
    epv-housing-by-regions-kxd    жилье, по регионам
    epv-housing-by-uo-kxd         жилье, по уполномоченным операторам
    epv-treatment-by-subgoals-kxd лечение, по целям
    epv-treatment-by-regions-kxd  лечение, по регионам
    epv-treatment-by-uo-kxd       лечение, по операторам
  Ответ: {"message": {"date": "01.12.2026", "title": "...", "fondIndicators": [
           {"year": 2026, "date": "01.12.2026", "data": [{"name": "Регионы", "value": "г. Астана"},
            {"name": "Выплаты ЕПВ Количество  заявлений", "value": 90985}, ...]}, ...]}}
  Одна запись на строку (цель, регион или оператор) и год. Годы 2021-2026.
  Значения с начала года на дату: 2026 на 01.12.2026, 2025 на 01.01.2026.
  Пример: г. Астана, жилье, 2026: заявлений 90 985, получателей 41 857,
  сумма 83 100 304 441.27 тенге; возвраты 20 083 / 13 461 / 17 496 476 042.58.
- Ключевые показатели: GET https://www.enpf.kz/ajax_query/get_indicators/<имя>.php?lang=ru&...
  (проверен key_7_ips_active_members.php, ответ {"message": {"date", "titles", "units",
  "regionFilters", "fondIndicators": [{"year", "data": [...]}]}}).

Перед первым использованием прогнать локально: python enpf.py
"""
from __future__ import annotations

import requests

CABINET = "https://cabinet.enpf.kz/restServiceCabinet/other"
SITE = "https://www.enpf.kz"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) kz-osint-sources",
    "Accept": "application/json",
    "Referer": "https://www.enpf.kz/",
}
TIMEOUT = 30

KINDS = {"housing": "housing", "жилье": "housing", "treatment": "treatment", "лечение": "treatment"}
BY = {"subgoals": "subgoals", "цели": "subgoals", "regions": "regions", "регионы": "regions",
      "uo": "uo", "операторы": "uo"}

# Ключевые показатели, найденные на страницах enpf.kz/ru/indicators (18.12.2026).
INDICATORS = {
    "active_members": "key_7_ips_active_members.php",   # активные вкладчики, тыс. человек
    "pension_amount": "key_2_ips_pension_amount.php",   # пенсионные активы
    "assets_to_gdp": "key_2_ips_gdp.php",               # активы к ВВП
    "accounts": "key_3_number_ipa.php",                 # число ИПС
    "contributions": "key_6_pensionnye-vznosy.php",     # пенсионные взносы
    "payments": "key_8_pensionnye-vyplaty.php",         # пенсионные выплаты
    "beneficiaries": "key_9_beneficiaries_number.php",  # получатели выплат
}

# Коды регионов для фильтра region (часть списка, снято со страницы).
REGION_CODES = {
    "все": "ALL_REGIONS",
    "акмолинская": "REGION_03_CODE",
    "актюбинская": "REGION_04_CODE",
    "алматинская": "REGION_05_CODE",
    "атырауская": "REGION_06_CODE",
    "жамбылская": "REGION_08_CODE",
    "вко": "REGION_16_CODE",
}


class LayoutChanged(RuntimeError):
    """Ответ пришел, но его структура не совпадает с описанной. Сайт, скорее всего, поменялся."""


def _get_json(url: str, params: dict | None = None) -> dict:
    r = requests.get(url, params=params, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    data = r.json()
    if not isinstance(data, dict) or "message" not in data:
        raise LayoutChanged(f"{url}: в ответе нет ключа message")
    return data["message"]


def _flatten(item: dict) -> dict:
    """[{"name": "Регионы", "value": "г. Астана"}, ...] -> плоский словарь."""
    row = {"year": item.get("year"), "date": item.get("date")}
    for cell in item.get("data", []):
        name = " ".join(str(cell.get("name", "")).split())
        row[name] = cell.get("value")
    return row


def enpf_withdrawals(kind: str = "housing", by: str = "regions", year: int | None = None,
                     name_contains: str | None = None) -> dict:
    """Изъятия из ЕНПФ (единовременные пенсионные выплаты) на жилье или лечение.

    kind: "housing" (жилье) или "treatment" (лечение)
    by: "subgoals" (по целям), "regions" (по регионам), "uo" (по операторам)
    year: оставить только этот год
    name_contains: фильтр по первому полю (цель, регион, оператор), без учета регистра,
                   например "астана" или "ипотеч"

    Запрос: GET https://cabinet.enpf.kz/restServiceCabinet/other/epv-<kind>-by-<by>-kxd
    Ответ функции: {"title", "date", "rows": [{"year", "date", "Регионы": "г. Астана",
                    "Выплаты ЕПВ Количество заявлений": 90985, ...}]}
    """
    k = KINDS.get(kind.lower())
    b = BY.get(by.lower())
    if not k or not b:
        raise ValueError("kind: housing|treatment, by: subgoals|regions|uo")
    msg = _get_json(f"{CABINET}/epv-{k}-by-{b}-kxd")
    items = msg.get("fondIndicators")
    if not isinstance(items, list):
        raise LayoutChanged("нет списка fondIndicators")
    rows = [_flatten(i) for i in items]
    if year is not None:
        rows = [r for r in rows if r.get("year") == year]
    if name_contains:
        needle = name_contains.lower()
        rows = [r for r in rows
                if any(needle in str(v).lower() for key, v in r.items() if key not in ("year", "date")
                       and isinstance(v, str))]
    return {"title": msg.get("title"), "date": msg.get("date"), "rows": rows}


def housing_withdrawals_by_region(region: str = "астана", year: int | None = None) -> list[dict]:
    """Короткий вызов: изъятия на жилье по одному региону."""
    return enpf_withdrawals("housing", "regions", year=year, name_contains=region)["rows"]


def indicator(name: str, **filters) -> dict:
    """Ключевой показатель ЕНПФ с enpf.kz/ru/indicators.

    name: ключ из INDICATORS или имя php-файла
    filters: параметры страницы, например region="ALL_REGIONS", period="year",
             agreementType=..., gender=... Значения берите со страницы показателя
             (вкладка Network в браузере), разные показатели принимают разные фильтры.

    Запрос: GET https://www.enpf.kz/ajax_query/get_indicators/<файл>?lang=ru&...
    Ответ: {"date", "titles", "units", "regionFilters", "fondIndicators": [{"year", "data": [...]}]}
    """
    php = INDICATORS.get(name, name)
    if not php.endswith(".php"):
        raise ValueError(f"неизвестный показатель: {name}")
    params = {"lang": "ru"}
    params.update({k: v for k, v in filters.items() if v is not None})
    return _get_json(f"{SITE}/ajax_query/get_indicators/{php}", params)


if __name__ == "__main__":
    for row in housing_withdrawals_by_region("астана"):
        print(row)
    print(enpf_withdrawals("housing", "subgoals", year=2026)["rows"][:3])
    print(indicator("active_members").get("units"))
