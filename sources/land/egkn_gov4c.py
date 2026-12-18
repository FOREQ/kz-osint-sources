"""Публичная кадастровая карта ЕГКН (map.gov4c.kz/egkn): участок по
кадастровому номеру, по РКА, по адресу и участки в точке.

Что проверено 18.12.2026 из браузера и повторно из Python:
- поиск: GET /egkn/rest/map/search?searchText=<текст>&offset=0&limit=10&lang=ru&layers=
  ищет по кадастровому номеру (21320072619), по РКА (0201300081181903)
  и по адресу ("ул. Достық, зд. 11" дал 1, "Достық" дал 190 совпадений);
  номер с дефисами (21-320-072-619) модуль сводит к цифрам;
- точка: GET /egkn/rest/map/get?x=<X>&y=<Y>&layers=uk,lands&lang=ru
  X и Y в своей проекции карты EPSG:10946 (поперечный Меркатор, lon_0=69,
  x_0=12500000), поэтому широту и долготу переводим через pyproj;
- ответ: {"lands": [{"id", "geometry": WKT MULTIPOLYGON в EPSG:10946,
  "properties": {kad_nomer, rka, address_ru, address_kz, category_id,
  right_type_id, tsn_ru (целевое назначение), squ, shape_area, cost,
  district_id, buildings, ...}}]};
- WFS GeoServer (/geoserver/egkn/wfs, /geoserver/ows) закрыт, 403.
Сессия, без которой поиск отвечает 403 или пустым {}:
- GET https://map.gov4c.kz/egkn/ (без этой страницы nginx дает 403 на PUT/search);
- POST /egkn/rest/cabinet/login с телом {} (анонимный гость, result=1),
  cookie JSESSIONID и MAP_SESSION_ID;
- PUT /egkn/rest/map/district?code=<код района>&srs=<srs>
  (Есиль: code=320, srs=10946). Поиск привязан к выбранному району:
  без PUT тело {}, с чужим районом count=0.
Кадастровый номер из 11 цифр сам несет регион и район (21320072619 -> 21 и 320).
Для поиска по адресу или РКА и для точки нужен district_code (и при неоднозначности
region_code). User-Agent модуля не подменяли. Справочник районов работает без сессии.
В ответе есть поля cuser и uuser (кто из сотрудников вносил запись),
модуль их убирает.
Запросы описаны по наблюдению в браузере и локальному прогону 18.12.2026.
"""
from __future__ import annotations

import requests

REST = "https://map.gov4c.kz/egkn/rest"
BASE = REST + "/map"
MAP_URL = "https://map.gov4c.kz/egkn/"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (kz-osint-sources)",
    "Accept": "application/json",
    "Origin": "https://map.gov4c.kz",
    "Referer": MAP_URL,
}
TIMEOUT = 30

# Проекция карты (из кода сайта)
EGKN_PROJ = ("+proj=tmerc +lat_0=0 +lon_0=69 +k=1 +x_0=12500000 +y_0=0 "
             "+ellps=GRS80 +towgs84=0,0,0,0,0,0,0 +units=m +no_defs")

DROP_FIELDS = {"cuser", "uuser"}

_transformer = None


class BrowserRequired(RuntimeError):
    """Нет сессии района: бэкенд не отдал данные. Нужен район или браузер."""


def _need_browser(what: str) -> BrowserRequired:
    return BrowserRequired(
        f"бэкенд ЕГКН не отдал данные на {what} (пустой ответ без района в сессии). "
        "Для кадастрового номера из 11 цифр модуль сам ставит район. Для адреса, РКА "
        f"или точки передайте district_code (Есиль: 320) и region_code (Астана: 21). "
        f"Либо откройте {MAP_URL} в браузере, выберите район и найдите участок там. "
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


def _digits(text: str) -> str:
    return "".join(ch for ch in text if ch.isdigit())


def _cadastral_parts(text: str) -> tuple[str, str] | None:
    """11 цифр: регион (2) + код района (3) + номер. Иначе None (это не РКА)."""
    num = _digits(text)
    if len(num) != 11:
        return None
    return num[:2], num[2:5]


class EgknClient:
    """Сессия карты: страница /egkn/, анонимный login, выбранный район."""

    def __init__(self) -> None:
        self.s = requests.Session()
        self.s.headers.update(HEADERS)
        self._logged_in = False
        self._region_code: str | None = None
        self._district_code: str | None = None
        self._srs: str | None = None
        self._districts: list[dict] | None = None

    def _login(self) -> None:
        # Без GET страницы nginx отвечает 403 на PUT /map/district и search.
        self.s.get(MAP_URL, timeout=TIMEOUT)
        r = self.s.post(f"{REST}/cabinet/login", json={}, timeout=TIMEOUT)
        r.raise_for_status()
        self._logged_in = True
        self._region_code = None
        self._district_code = None
        self._srs = None

    def _ensure_login(self) -> None:
        if not self._logged_in:
            self._login()

    def districts(self, lang: str = "ru") -> list[dict]:
        if self._districts is None:
            r = self.s.get(f"{BASE}/districts", params={"lang": lang}, timeout=TIMEOUT)
            r.raise_for_status()
            self._districts = r.json()
        return self._districts

    def lookup_district(self, region_code: str, district_code: str) -> dict | None:
        for region in self.districts():
            if str(region.get("code")) != str(region_code):
                continue
            for d in region.get("districts") or []:
                if str(d.get("code")) == str(district_code):
                    return d
        return None

    def select_district(self, region_code: str, district_code: str) -> dict:
        self._ensure_login()
        found = self.lookup_district(region_code, district_code)
        if not found:
            raise BrowserRequired(
                f"в справочнике ЕГКН нет района region_code={region_code} "
                f"district_code={district_code}. Сверьте egkn_list_districts."
            )
        srs = str(found.get("srs") or 10946)
        if self._district_code == str(district_code) and self._region_code == str(region_code):
            return found
        r = self._put_district(str(district_code), srs)
        if r.status_code == 403:
            self._login()
            r = self._put_district(str(district_code), srs)
        r.raise_for_status()
        self._region_code = str(region_code)
        self._district_code = str(district_code)
        self._srs = srs
        return found

    def _put_district(self, district_code: str, srs: str) -> requests.Response:
        return self.s.put(
            f"{BASE}/district",
            params={"code": district_code, "srs": srs},
            timeout=TIMEOUT,
        )

    def select_from_cadastral(self, text: str) -> bool:
        parts = _cadastral_parts(text)
        if not parts:
            return False
        self.select_district(parts[0], parts[1])
        return True

    def request(self, method: str, url: str, **kw) -> requests.Response:
        self._ensure_login()
        r = self.s.request(method, url, timeout=TIMEOUT, **kw)
        if r.status_code == 403:
            saved = (self._region_code, self._district_code, self._srs)
            self._login()
            if saved[1] and saved[2]:
                put = self._put_district(saved[1], saved[2])
                put.raise_for_status()
                self._region_code, self._district_code, self._srs = saved
            r = self.s.request(method, url, timeout=TIMEOUT, **kw)
        r.raise_for_status()
        return r


_client: EgknClient | None = None


def _c() -> EgknClient:
    global _client
    if _client is None:
        _client = EgknClient()
    return _client


def _empty_session(data) -> bool:
    """Пустой {} без ключей lands/req/... : район в сессии не выбран."""
    return not data or (isinstance(data, dict) and not any(
        k in data for k in ("lands", "part", "req", "free", "count")
    ))


def search(text: str, limit: int = 10, offset: int = 0, geometry: bool = False,
           district_code: str | None = None, region_code: str | None = None) -> dict:
    """Поиск по кадастровому номеру, РКА или адресу.
    GET /egkn/rest/map/search?searchText=<text>&offset=0&limit=10&lang=ru&layers=
    Для 11-значного кадастрового номера район ставится сам.
    Для адреса и РКА передайте district_code (и region_code, если код района
    повторяется). Ответ: {"count", "lands", "part", "req", "free"}."""
    client = _c()
    if district_code:
        if not region_code:
            parts = _cadastral_parts(text)
            region_code = parts[0] if parts else None
        if not region_code:
            raise BrowserRequired(
                "для поиска по адресу или РКА нужен region_code вместе с district_code "
                "(Астана / Есиль: 21 и 320). Либо передайте кадастровый номер из 11 цифр."
            )
        client.select_district(region_code, district_code)
    elif not client.select_from_cadastral(text):
        client._ensure_login()
    query = _digits(text) if _cadastral_parts(text) else text
    r = client.request(
        "GET", f"{BASE}/search",
        params={"searchText": query, "offset": offset, "limit": limit,
                "lang": "ru", "layers": ""},
    )
    data = r.json()
    if _empty_session(data):
        raise _need_browser(f"поиск \"{text}\"")
    for key in ("lands", "part", "req", "free"):
        if isinstance(data.get(key), list):
            data[key] = [_clean(f, geometry) if isinstance(f, dict) else f
                         for f in data[key]]
    return data


def get_parcel(cadastral_number: str, geometry: bool = False) -> dict:
    """Участок по кадастровому номеру (цифры, дефисы отбрасываются).
    Пример: get_parcel("21320072619") -> г. Астана, р-н Есиль, ул. Достық, зд. 11."""
    num = _digits(cadastral_number)
    if not _cadastral_parts(num):
        raise ValueError(
            f"кадастровый номер ЕГКН из 11 цифр, получено: {cadastral_number!r}"
        )
    lands = search(num, limit=5, geometry=geometry).get("lands") or []
    for f in lands:
        if str((f.get("properties") or {}).get("kad_nomer")) == num:
            return f
    if not lands:
        raise RuntimeError(
            f"ЕГКН: участок {num} в выбранном районе не найден. Это ответ бэкенда "
            f"после сессии карты, не пустой {{}}. Проверьте номер на {MAP_URL}."
        )
    return lands[0]


def parcels_at(lat: float, lon: float, geometry: bool = False,
               district_code: str | None = None,
               region_code: str | None = None) -> list[dict]:
    """Участки в точке.
    GET /egkn/rest/map/get?x=<X>&y=<Y>&layers=uk,lands&lang=ru (X, Y в EPSG:10946)
    Нужен район в сессии: district_code/region_code или предыдущий get_parcel.
    Проверка: точка 12669950.69, 5669069.24 вернула участок 21320072619."""
    x, y = _to_egkn(lat, lon)
    return parcels_at_xy(x, y, geometry, district_code, region_code)


def parcels_at_xy(x: float, y: float, geometry: bool = False,
                  district_code: str | None = None,
                  region_code: str | None = None) -> list[dict]:
    """То же по координатам карты EPSG:10946."""
    client = _c()
    if district_code:
        if not region_code:
            raise BrowserRequired(
                "для точки передайте region_code вместе с district_code "
                "(Астана / Есиль: 21 и 320)."
            )
        client.select_district(region_code, district_code)
    else:
        client._ensure_login()
    r = client.request(
        "GET", f"{BASE}/get",
        params={"x": round(x, 2), "y": round(y, 2),
                "layers": "uk,lands", "lang": "ru"},
    )
    data = r.json()
    if _empty_session(data):
        raise _need_browser(f"точку {round(x, 2)}, {round(y, 2)}")
    lands = (data or {}).get("lands") or []
    return [_clean(f, geometry) for f in lands]


def list_districts(lang: str = "ru") -> list[dict]:
    """Регионы и районы. GET /egkn/rest/map/districts?lang=ru
    Ответ: [{code, nameRu, districts: [{id, code, rn_code, kato, nameRu, ...}]}]
    Пример: Астана 21, р-н Есиль id 254, код 21-320 (поле code района: 320)."""
    return _c().districts(lang)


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
