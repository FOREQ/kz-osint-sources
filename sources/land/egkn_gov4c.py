"""Публичная кадастровая карта ЕГКН (map.gov4c.kz/egkn): участок по
кадастровому номеру, по РКА, по адресу и участки в точке.

Что проверено 18.12.2026 из браузера (без входа):
- поиск: GET /egkn/rest/map/search?searchText=<текст>&offset=0&limit=10&lang=ru&layers=
  ищет по кадастровому номеру (21320072619), по РКА (0201300081181903)
  и по адресу ("ул. Достық, зд. 11" дал 1, "Достық" дал 190 совпадений);
  номер с дефисами (21-320-072-619) и неполный номер не находит;
- точка: GET /egkn/rest/map/get?x=<X>&y=<Y>&layers=uk,lands&lang=ru
  X и Y в своей проекции карты EPSG:10946 (поперечный Меркатор, lon_0=69,
  x_0=12500000), поэтому широту и долготу переводим через pyproj;
- ответ: {"lands": [{"id", "geometry": WKT MULTIPOLYGON в EPSG:10946,
  "properties": {kad_nomer, rka, address_ru, address_kz, category_id,
  right_type_id, tsn_ru (целевое назначение), squ, shape_area, cost,
  district_id, buildings, ...}}]};
- WFS GeoServer (/geoserver/egkn/wfs, /geoserver/ows) закрыт, 403.
Повторная проверка 18.12.2026 в браузере: поиск и точка отдают данные только
в сессии страницы (страница при загрузке делает POST /egkn/rest/cabinet/login
и PUT /egkn/rest/map/district). Без cookie сессии те же запросы отвечают 200 и
пустым объектом {}. Поэтому поиск, участок по номеру и участки в точке работают
только через браузер: при пустом ответе функции поднимают BrowserRequired с
адресом карты. Справочник районов (list_districts) работает без сессии.
В ответе есть поля cuser и uuser (кто из сотрудников вносил запись),
модуль их убирает.
Запросы описаны по наблюдению в браузере.
"""
from __future__ import annotations

import requests

BASE = "https://map.gov4c.kz/egkn/rest/map"
HEADERS = {"User-Agent": "Mozilla/5.0 (kz-osint-sources)", "Accept": "application/json"}
MAP_URL = "https://map.gov4c.kz/egkn/"
TIMEOUT = 30

# Проекция карты (из кода сайта)
EGKN_PROJ = ("+proj=tmerc +lat_0=0 +lon_0=69 +k=1 +x_0=12500000 +y_0=0 "
             "+ellps=GRS80 +towgs84=0,0,0,0,0,0,0 +units=m +no_defs")

DROP_FIELDS = {"cuser", "uuser"}

_transformer = None


class BrowserRequired(RuntimeError):
    """Данные отдаются только в сессии страницы карты. Нужен браузер, обходить не надо."""


def _need_browser(what: str) -> BrowserRequired:
    return BrowserRequired(
        f"бэкенд ЕГКН не отдал данные на {what} (пустой ответ). Без сессии страницы карты он всегда "
        f"отвечает пусто, поэтому пустой ответ не значит, что участка нет. Откройте {MAP_URL} "
        "в браузере и найдите участок там (кадастровый номер без дефисов, РКА или адрес). "
        "Если и в браузере участка нет, только тогда отвечайте, что его нет."
    )


def _to_egkn(lat: float, lon: float) -> tuple[float, float]:
    """WGS84 -> EPSG:10946. Нужен pyproj (pip install pyproj).
    Пример: Байтерек 51.1283, 71.4305 -> 12670133.69, 5669169.24."""
    global _transformer
    if _transformer is None:
        from pyproj import Transformer
        _transformer = Transformer.from_crs("EPSG:4326", EGKN_PROJ, always_xy=True)
    x, y = _transformer.transform(lon, lat)
    return x, y


def _clean(feature: dict, geometry: bool) -> dict:
    props = {k: v for k, v in (feature.get("properties") or {}).items()
             if k not in DROP_FIELDS}
    out = {"id": feature.get("id"), "properties": props}
    if geometry:
        out["geometry_wkt_10946"] = feature.get("geometry")
    return out


def search(text: str, limit: int = 10, offset: int = 0, geometry: bool = False) -> dict:
    """Поиск по кадастровому номеру, РКА или адресу.
    GET /egkn/rest/map/search?searchText=<text>&offset=0&limit=10&lang=ru&layers=
    Ответ: {"count", "lands": [...], "part": [...], "req": [...], "free": [...]}"""
    r = requests.get(f"{BASE}/search",
                     params={"searchText": text, "offset": offset, "limit": limit,
                             "lang": "ru", "layers": ""},
                     headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    data = r.json()
    if not data or not any(data.get(k) for k in ("lands", "part", "req", "free")):
        raise _need_browser(f"поиск \"{text}\"")
    for key in ("lands", "part", "req", "free"):
        if isinstance(data.get(key), list):
            data[key] = [_clean(f, geometry) if isinstance(f, dict) else f
                         for f in data[key]]
    return data


def get_parcel(cadastral_number: str, geometry: bool = False) -> dict:
    """Участок по кадастровому номеру (только цифры, без дефисов).
    Пример: get_parcel("21320072619") -> г. Астана, р-н Есиль, ул. Достық, зд. 11."""
    num = "".join(ch for ch in cadastral_number if ch.isdigit())
    lands = search(num, limit=5, geometry=geometry).get("lands") or []
    for f in lands:
        if str(f["properties"].get("kad_nomer")) == num:
            return f
    if not lands:
        raise _need_browser(f"кадастровый номер {num}")
    return lands[0]


def parcels_at(lat: float, lon: float, geometry: bool = False) -> list[dict]:
    """Участки в точке.
    GET /egkn/rest/map/get?x=<X>&y=<Y>&layers=uk,lands&lang=ru (X, Y в EPSG:10946)
    Проверка: точка 12669950.69, 5669069.24 вернула участок 21320072619."""
    x, y = _to_egkn(lat, lon)
    return parcels_at_xy(x, y, geometry)


def parcels_at_xy(x: float, y: float, geometry: bool = False) -> list[dict]:
    """То же по координатам карты EPSG:10946."""
    r = requests.get(f"{BASE}/get",
                     params={"x": round(x, 2), "y": round(y, 2),
                             "layers": "uk,lands", "lang": "ru"},
                     headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    data = r.json()
    lands = (data or {}).get("lands") or []
    if not lands:
        raise _need_browser(f"точку {round(x, 2)}, {round(y, 2)}")
    return [_clean(f, geometry) for f in lands]


def list_districts(lang: str = "ru") -> list[dict]:
    """Регионы и районы. GET /egkn/rest/map/districts?lang=ru
    Ответ: [{code, nameRu, districts: [{id, code, rn_code, kato, nameRu, ...}]}]
    Пример: Астана 21, р-н Есиль id 254, код 21-320."""
    r = requests.get(f"{BASE}/districts", params={"lang": lang},
                     headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    return r.json()


def wms_map_url(bbox_10946: tuple[float, float, float, float], district_id: int,
                width: int = 800, height: int = 800, layer: str = "egkn:u_view") -> str:
    """Ссылка на картинку слоя участков (WMS GetMap). Слои видны только с
    district_id района (viewparams=district_id:<id>). Другие слои: egkn:uk_view,
    egkn:ru_view, egkn:arrest_view, egkn:oz_view и др."""
    from urllib.parse import urlencode
    q = {"SERVICE": "WMS", "VERSION": "1.3.0", "REQUEST": "GetMap", "FORMAT": "image/png",
         "TRANSPARENT": "true", "LAYERS": layer, "CRS": "EPSG:10946",
         "BBOX": ",".join(str(v) for v in bbox_10946), "WIDTH": width, "HEIGHT": height,
         "viewparams": f"district_id:{district_id}"}
    return "https://map.gov4c.kz/geoserver/egkn/wms?" + urlencode(q)


if __name__ == "__main__":
    import json
    print(json.dumps(get_parcel("21320072619"), ensure_ascii=False, indent=2))
    print(json.dumps(parcels_at(51.1283, 71.4305), ensure_ascii=False)[:500])
