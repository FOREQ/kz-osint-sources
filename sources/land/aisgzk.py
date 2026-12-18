"""Карта АИС ГЗК (aisgzk.kz/aisgzk/ru/content/maps): поиск участка по
кадастровому номеру через ArcGIS MapServer за прокси сайта.

Что проверено 18.12.2026 из браузера (без входа):
- карта построена на ArcGIS (версия 10.22), сервисы за прокси
  /aisgzk/Proxy/<сервис>/MapServer:
    aisgzkZem2    участки, 267 слоев, слой на район: U_<регион>_<район>,
                  например 261 = U_21_320 (Астана, Есиль); проекция 32642;
    aisgzkZemPnt2 точки участков, 266 слоев, та же схема имен;
    aisgzkEZKK    адресный регистр: 0 Населенный пункт, 1 Массив,
                  2 Геоним, 3 Недвижимость; проекция 3857;
- описание сервиса открывается только с теми же параметрами, что шлет сайт:
  ?f=json&dpi=96&transparent=true&format=png8 (200); просто ?f=json дает 404;
- поиск сайта: /aisgzk/Proxy/aisgzkZem2/MapServer/find?f=json&searchText=<номер>
  &contains=false&returnGeometry=true&layers=<слой района>&searchFields=KAD_NOMER&sr=3857
  18.12 отвечал 404 и в самом сайте (карта крутилась без результата),
  так же /query, /identify и /export. То есть поиск на сайте сейчас не работает.
Итог: рабочий источник по участкам это ЕГКН (egkn_gov4c.py). Этот модуль
оставлен на случай, если сервис АИС ГЗК поднимут; его функции честно
сообщают об ошибке.
"""
from __future__ import annotations

import requests

PROXY = "https://aisgzk.kz/aisgzk/Proxy"
HEADERS = {"User-Agent": "Mozilla/5.0 (kz-osint-sources)", "Accept": "application/json"}
TIMEOUT = 60
# Параметры, без которых прокси отвечает 404
SITE_PARAMS = {"dpi": 96, "transparent": "true", "format": "png8"}


def service_layers(service: str = "aisgzkZem2") -> list[dict]:
    """Список слоев сервиса (работало 18.12).
    GET /aisgzk/Proxy/<service>/MapServer?f=json&dpi=96&transparent=true&format=png8"""
    r = requests.get(f"{PROXY}/{service}/MapServer",
                     params={"f": "json", **SITE_PARAMS}, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    return [{"id": l["id"], "name": l["name"]} for l in r.json().get("layers", [])]


def layer_for_district(region_code: str, district_code: str,
                       service: str = "aisgzkZem2") -> int | None:
    """Номер слоя района по кодам из кадастрового номера:
    21320072619 -> регион 21, район 320 -> слой U_21_320."""
    name = f"U_{region_code}_{district_code}"
    for l in service_layers(service):
        if l["name"] == name:
            return l["id"]
    return None


def get_parcel(cadastral_number: str) -> dict:
    """Поиск участка так же, как это делает сайт (find по полю KAD_NOMER).
    18.12.2026 этот запрос отвечал 404 и в браузере; при 404 функция
    вызывает ошибку с понятным текстом."""
    num = "".join(ch for ch in cadastral_number if ch.isdigit())
    layer = layer_for_district(num[:2], num[2:5])
    if layer is None:
        raise ValueError(f"Нет слоя для района {num[:2]}-{num[2:5]}")
    r = requests.get(f"{PROXY}/aisgzkZem2/MapServer/find",
                     params={"f": "json", "searchText": num, "contains": "false",
                             "returnGeometry": "true", "layers": layer,
                             "searchFields": "KAD_NOMER", "sr": 3857},
                     headers=HEADERS, timeout=TIMEOUT)
    if r.status_code == 404:
        raise RuntimeError("Поиск АИС ГЗК недоступен (404, так было и на сайте 18.12.2026). "
                           "Используйте egkn_gov4c.get_parcel.")
    r.raise_for_status()
    return r.json()
