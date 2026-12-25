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
Для поиска по адресу модуль пытается сам определить регион и район из текста адреса
(через справочник районов) или перебрать районы города республиканского значения;
для точки (lat, lon) в Астане, Алматы и Шымкенте район подбирается автоматически
с учетом проекции EPSG:10943..10949. Для остальных регионов и РКА можно найти коды
через find_district и передать district_code (и region_code).
User-Agent модуля не подменяли. Справочник районов работает без сессии.
В ответе есть поля cuser и uuser (кто из сотрудников вносил запись),
модуль их убирает.
Запросы описаны по наблюдению в браузере и локальному прогону 18.12.2026;
автоподбор района и проекций EPSG:10943..10949 проверен 22.12.2026.
"""
from __future__ import annotations

import re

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

# Проекция карты (из кода сайта): зоны Гаусса-Крюгера EPSG:10943..10949.
# Для 10946: зона 12, lon_0=69, x_0=12500000; для 10947 (Алматы): зона 13, lon_0=75, x_0=13500000.
EGKN_PROJ = ("+proj=tmerc +lat_0=0 +lon_0=69 +k=1 +x_0=12500000 +y_0=0 "
             "+ellps=GRS80 +towgs84=0,0,0,0,0,0,0 +units=m +no_defs")

DROP_FIELDS = {"cuser", "uuser"}

# Ограничивающие прямоугольники (lat_min, lat_max, lon_min, lon_max) крупных городов
# для автоподбора района в parcels_at без ручного district_code.
CITY_BBOXES: tuple[tuple[str, float, float, float, float], ...] = (
    ("21", 50.90, 51.38, 71.10, 71.80),  # г. Астана (6 районов)
    ("20", 43.05, 43.48, 76.68, 77.20),  # г. Алматы (8 районов)
    ("22", 42.10, 42.55, 69.35, 69.90),  # г. Шымкент (5 районов)
)

# Частые названия регионов и областных центров -> код региона ЕГКН
REGION_ALIASES: dict[str, str] = {
    "акмолинск": "01", "кокшетау": "01",
    "актюбинск": "02", "актобе": "02",
    "алматинск": "03", "конаев": "03", "капшагай": "03",
    "атырауск": "04", "атырау": "04",
    "восточно-казахстанск": "05", "усть-каменогорск": "05", "оскемен": "05",
    "жамбылск": "06", "тараз": "06",
    "западно-казахстанск": "08", "уральск": "08", "орал": "08",
    "карагандинск": "09", "караганда": "09",
    "кызылординск": "10", "кызылорда": "10",
    "костанайск": "12", "костанай": "12",
    "мангистауск": "13", "актау": "13",
    "павлодарск": "14", "павлодар": "14",
    "северо-казахстанск": "15", "петропавловск": "15",
    "туркестанск": "19", "туркестан": "19",
    "алматы": "20",
    "астана": "21", "нур-султан": "21",
    "шымкент": "22",
    "абайск": "23", "область абай": "23", "семей": "23",
    "жетису": "24", "талдыкорган": "24",
    "улытау": "25", "жезказган": "25",
}

_KZ_FOLD = str.maketrans({
    "ә": "а", "ғ": "г", "қ": "к", "ң": "н", "ө": "о",
    "ұ": "у", "ү": "у", "һ": "х", "і": "и", "\u0451": "е",
})

_transformers: dict[int, object] = {}


def _norm(text: str) -> str:
    low = (text or "").lower().translate(_KZ_FOLD)
    low = re.sub(r"\(\d{2}(?:-\d{3})?\)", " ", low)
    low = re.sub(r"[^a-zа-я0-9-]+", " ", low)
    return " ".join(low.split())


def _proj_for_srs(srs: int | str | None) -> tuple[int, str]:
    try:
        code = int(srs) if srs is not None else 10946
    except (TypeError, ValueError):
        code = 10946
    if 10942 <= code <= 10950:
        zone = code - 10934
        lon_0 = zone * 6 - 3
        x_0 = zone * 1_000_000 + 500_000
        proj = (
            f"+proj=tmerc +lat_0=0 +lon_0={lon_0} +k=1 +x_0={x_0} +y_0=0 "
            "+ellps=GRS80 +towgs84=0,0,0,0,0,0,0 +units=m +no_defs"
        )
        return code, proj
    return 10946, EGKN_PROJ


class BrowserRequired(RuntimeError):
    """Нет сессии района: бэкенд не отдал данные. Нужен район или браузер."""


def _need_browser(what: str) -> BrowserRequired:
    return BrowserRequired(
        f"бэкенд ЕГКН не отдал данные на {what} (пустой ответ без района в сессии). "
        "Для кадастрового номера из 11 цифр модуль сам ставит район. Для адреса, РКА "
        "или точки укажите город/район в запросе либо найдите коды через egkn_find_district "
        "и передайте district_code (Есиль: 320) и region_code (Астана: 21). "
        f"Либо откройте {MAP_URL} в браузере, выберите район и найдите участок там. "
        "Если и в браузере участка нет, только тогда отвечайте, что его нет."
    )


def _to_egkn(lat: float, lon: float, srs: int | str = 10946) -> tuple[float, float]:
    """WGS84 -> EPSG:10943..10949. Нужен pyproj (pip install pyproj).
    Пример: Байтерек 51.1283, 71.4305 (srs=10946) -> 12670133.69, 5669169.24."""
    code, proj = _proj_for_srs(srs)
    tr = _transformers.get(code)
    if tr is None:
        from pyproj import Transformer
        tr = Transformer.from_crs("EPSG:4326", proj, always_xy=True)
        _transformers[code] = tr
    x, y = tr.transform(lon, lat)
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
    """11 или 12 цифр: регион (2) + код района (3) + квартал + номер. Иначе None (это не РКА)."""
    num = _digits(text)
    if len(num) not in (11, 12):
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


def _flatten_districts(regions: list[dict]) -> list[dict]:
    items = []
    for region in regions:
        rc = str(region.get("code") or "")
        rname = str(region.get("nameRu") or "")
        rname_kz = str(region.get("nameKz") or "")
        for d in region.get("districts") or []:
            items.append({
                "region_code": rc,
                "district_code": str(d.get("code") or ""),
                "region_name": rname,
                "region_name_kz": rname_kz,
                "district_name": str(d.get("nameRu") or ""),
                "district_name_kz": str(d.get("nameKz") or ""),
                "district_id": d.get("id"),
                "kato": str(d.get("kato") or ""),
                "srs": str(d.get("srs") or "10946"),
            })
    return items


def find_district(query: str, lang: str = "ru", limit: int = 10) -> list[dict]:
    """Поиск региона и района ЕГКН по названию, коду (например '21-320') или КАТО.
    Возвращает [{region_code, district_code, region_name, district_name,
    district_id, kato, srs}]. Работает без сессии карты."""
    q = (query or "").strip()
    if not q:
        return []
    items = _flatten_districts(_c().districts(lang))
    pair = re.fullmatch(r"(\d{2})[-:\s]+(\d{3})", q)
    if pair:
        rc, dc = pair.group(1), pair.group(2)
        return [it for it in items if it["region_code"] == rc and it["district_code"] == dc][:limit]
    if q.isdigit():
        exact = [it for it in items if q in (it["district_code"], it["kato"], it["region_code"])]
        if exact:
            return exact[:limit]

    q_norm = _norm(q)
    tokens = [t for t in q_norm.split() if len(t) >= 2 and t not in ("г", "р", "н", "р-н", "район", "область", "обл", "город", "село", "пос")]
    if not tokens:
        return []

    scored: list[tuple[int, dict]] = []
    for it in items:
        d_ru = _norm(it["district_name"])
        d_kz = _norm(it["district_name_kz"])
        r_ru = _norm(it["region_name"])
        r_kz = _norm(it["region_name_kz"])
        hay = f"{r_ru} {r_kz} {d_ru} {d_kz}"
        score = 0
        matched = 0
        for tok in tokens:
            stem = tok[:-2] if len(tok) > 5 else tok
            if tok == d_ru or tok == d_kz:
                score += 10
                matched += 1
            elif tok in d_ru or tok in d_kz or (len(stem) >= 4 and (stem in d_ru or stem in d_kz)):
                score += 6
                matched += 1
            elif tok in r_ru or tok in r_kz or (len(stem) >= 4 and (stem in r_ru or stem in r_kz)):
                score += 3
                matched += 1
            elif REGION_ALIASES.get(tok) == it["region_code"] or any(
                k in tok and v == it["region_code"] for k, v in REGION_ALIASES.items()
            ):
                score += 3
                matched += 1
        if matched == len(tokens):
            score += 5
        if score > 0 and (matched == len(tokens) or (len(tokens) > 1 and matched >= len(tokens) - 1 and any(t in hay for t in tokens))):
            scored.append((score, it))
    scored.sort(key=lambda pair_item: (-pair_item[0], pair_item[1]["region_code"], pair_item[1]["district_code"]))
    return [it for _, it in scored[:limit]]


def _resolve_region_for_district(client: EgknClient, district_code: str, region_code: str | None) -> str:
    if region_code:
        return str(region_code)
    matches = [it["region_code"] for it in _flatten_districts(client.districts())
               if it["district_code"] == str(district_code)]
    if len(matches) == 1:
        return matches[0]
    raise BrowserRequired(
        f"код района {district_code} не позволяет однозначно выбрать регион "
        "(передайте region_code вместе с district_code, например Астана / Есиль: 21 и 320)."
    )


def _infer_address_candidates(client: EgknClient, text: str) -> list[tuple[str, str]]:
    """Определяет вероятные (region_code, district_code) по тексту адреса."""
    norm = _norm(text)
    if not norm:
        return []
    words = norm.split()
    items = _flatten_districts(client.districts())

    # 1. Ищем регион по тексту
    region_code: str | None = None
    # Сначала более длинные ключи (например 'алматинск' раньше 'алматы')
    for key in sorted(REGION_ALIASES, key=len, reverse=True):
        if re.search(rf"(?:^|\s){re.escape(key)}", norm):
            region_code = REGION_ALIASES[key]
            break

    # 2. Ищем район в найденном регионе (или по всей стране, если район уникален)
    pool = [it for it in items if it["region_code"] == region_code] if region_code else items
    matched_districts: list[tuple[int, str, str]] = []
    for it in pool:
        names = [n for n in (_norm(it["district_name"]), _norm(it["district_name_kz"])) if len(n) >= 4]
        best = 0
        for name in names:
            # Не путать район "Алматы" в Астане с городом "г. Алматы"
            if name == "алматы" and it["region_code"] == "21" and not region_code:
                continue
            if re.search(rf"(?:^|\s){re.escape(name)}(?:$|\s)", norm):
                best = max(best, len(name) + 10)
            elif len(name) >= 5:
                stem = name[:-2] if name.endswith(("ий", "ый", "ой")) else name
                if len(stem) >= 4 and re.search(rf"(?:^|\s){re.escape(stem)}", norm):
                    best = max(best, len(stem) + 4)
        if best > 0:
            # Бонус, если рядом со словом района есть "р-н" / "район"
            if any(w in ("р-н", "район", "р") for w in words):
                best += 2
            matched_districts.append((best, it["region_code"], it["district_code"]))

    if matched_districts:
        matched_districts.sort(key=lambda x: -x[0])
        seen: set[tuple[str, str]] = set()
        out: list[tuple[str, str]] = []
        for _, rc, dc in matched_districts:
            if (rc, dc) not in seen:
                seen.add((rc, dc))
                out.append((rc, dc))
        return out[:5]

    # 3. Регион определен, район в адресе не указан: для городов и малых областей (<= 10 районов)
    # пробуем их районы по очереди.
    if region_code:
        reg_districts = [(it["region_code"], it["district_code"])
                         for it in items if it["region_code"] == region_code]
        if len(reg_districts) <= 10:
            return reg_districts
    return []


def _search_in_current_district(client: EgknClient, query: str, offset: int, limit: int,
                                geometry: bool) -> dict:
    r = client.request(
        "GET", f"{BASE}/search",
        params={"searchText": query, "offset": offset, "limit": limit,
                "lang": "ru", "layers": ""},
    )
    data = r.json()
    if _empty_session(data):
        raise _need_browser(f"поиск \"{query}\"")
    for key in ("lands", "part", "req", "free"):
        if isinstance(data.get(key), list):
            data[key] = [_clean(f, geometry) if isinstance(f, dict) else f
                         for f in data[key]]
    return data


_RU_STREET_TO_KZ: tuple[tuple[str, str], ...] = (
    ("достык", "Достық"),
    ("сыганак", "Сығанақ"),
    ("кабанбай", "Қабанбай"),
    ("кунаев", "Қонаев"),
    ("конаев", "Қонаев"),
    ("мангилик", "Мәңгілік"),
    ("туран", "Тұран"),
    ("сарыарка", "Сарыарқа"),
    ("сарайшык", "Сарайшық"),
    ("нура", "Нұра"),
    ("байконур", "Байқоңыр"),
    ("байконыр", "Байқоңыр"),
    ("есиль", "Есіл"),
    ("улы дала", "Ұлы Дала"),
    ("богенбай", "Бөгенбай"),
    ("сейфуллин", "Сейфуллин"),
    ("абылай", "Абылай"),
)

_ADDRESS_STOPWORDS = {
    "г", "город", "р", "н", "р-н", "район", "обл", "область", "ул", "улица",
    "пр", "проспект", "пр-т", "мкр", "мкр-н", "микрорайон", "д", "дом", "зд",
    "здание", "ст", "ст-е", "строение", "к", "корп", "корпус", "кв", "уч",
    "астана", "нур-султан", "алматы", "шымкент", "караганда", "актобе",
    "атырау", "актау", "костанай", "павлодар", "петропавловск", "кокшетау",
    "талдыкорган", "тараз", "кызылорда", "уральск", "усть-каменогорск",
    "семей", "туркестан", "жезказган", "конаев", "есиль", "сарыарка",
    "байконыр", "байконур", "алмалинский", "бостандыкский", "медеуский",
    "ауезовский", "жетысуский", "турксибский", "алатауский", "наурызбайский",
}


def _extract_street_and_house(text: str) -> tuple[str | None, str | None]:
    """Извлекает ключевое слово улицы (с подстановкой казахских букв) и номер дома
    из произвольного адреса вида 'Астана Достык 11' или 'г. Астана, ул. Достык, д. 11'."""
    low = (text or "").lower()
    house_m = re.search(r"(?:зд\.?|д\.?|дом|ст-е)?\s*(\d+[а-яa-z]?)(?:\s*$|[,\s])", low)
    house = house_m.group(1) if house_m else None

    # 1. Известные улицы с казахскими буквами
    for ru_key, kz_val in _RU_STREET_TO_KZ:
        if ru_key in low:
            return kz_val, house

    # 2. Берем самое длинное не-служебное слово (похожее на название улицы)
    words = re.findall(r"[а-яәғқңөұүһіa-z-]{4,}", low)
    street_words = [w for w in words if _norm(w) not in _ADDRESS_STOPWORDS and not w.isdigit()]
    if not street_words:
        return None, house
    street = max(street_words, key=len)
    # Если слово оканчивается на 'к' или содержит 'к', пробуем вариант с 'қ'
    if "к" in street and "қ" not in street:
        return street.replace("к", "қ"), house
    return street, house


def _filter_by_house(data: dict, house: str) -> dict | None:
    lands = data.get("lands") or []
    pat = re.compile(rf"(?:^|[\s,./-])(?:зд\.?\s*|д\.?\s*|ст-е\s*)?{re.escape(house)}(?:$|[\s,./-])", re.I)
    matched = [
        item for item in lands
        if pat.search(str((item.get("properties") or {}).get("address_ru") or ""))
        or pat.search(str((item.get("properties") or {}).get("address_kz") or ""))
    ]
    if not matched:
        return None
    out = dict(data)
    out["lands"] = matched
    out["count"] = len(matched)
    return out


def search(text: str, limit: int = 10, offset: int = 0, geometry: bool = False,
           district_code: str | None = None, region_code: str | None = None) -> dict:
    """Поиск по кадастровому номеру, РКА или адресу.
    GET /egkn/rest/map/search?searchText=<text>&offset=0&limit=10&lang=ru&layers=
    Для 11-значного кадастрового номера район ставится сам.
    Для адреса модуль пытается определить регион и район из текста (или перебрать
    районы города, например Астаны/Алматы/Шымкента). Поддерживает бытовые адреса
    вроде 'Астана Достык 11' (автоматически подставляет казахские буквы и фильтрует
    по номеру дома, если точный запрос вернул 0).
    Для РКА или при неоднозначности передайте district_code (и region_code, найти через find_district).
    Ответ: {"count", "lands", "part", "req", "free"}."""
    client = _c()
    query = _digits(text) if _cadastral_parts(text) else text
    if district_code:
        parts = _cadastral_parts(text)
        rc = region_code or (parts[0] if parts else None)
        rc = _resolve_region_for_district(client, district_code, rc)
        client.select_district(rc, district_code)
        data = _search_in_current_district(client, query, offset, limit, geometry)
        if (data.get("count") or 0) == 0 and not _cadastral_parts(text):
            street, house = _extract_street_and_house(text)
            if street:
                fb_q = f"{street}, зд. {house}" if house else street
                fb = _search_in_current_district(client, fb_q, 0, max(limit, 20), geometry)
                if (fb.get("count") or 0) > 0:
                    return fb
                if house:
                    fb2 = _search_in_current_district(client, street, 0, 50, geometry)
                    filtered = _filter_by_house(fb2, house)
                    if filtered:
                        return filtered
        return data

    if client.select_from_cadastral(text):
        return _search_in_current_district(client, query, offset, limit, geometry)

    candidates = _infer_address_candidates(client, text)
    if candidates:
        street, house = _extract_street_and_house(text)
        last_data: dict | None = None
        best_broad: dict | None = None
        for rc, dc in candidates:
            client.select_district(rc, dc)
            data = _search_in_current_district(client, query, offset, limit, geometry)
            last_data = data
            if (data.get("count") or 0) > 0 or any(data.get(k) for k in ("lands", "part", "req", "free")):
                # Если в адресе указан конкретный номер дома, но вернулась шумная выборка
                # (например гаражи 1147/1 на запрос "... 11"), не останавливаемся раньше точного совпадения.
                if house and (data.get("count") or 0) > 5 and not _filter_by_house(data, house):
                    if best_broad is None:
                        best_broad = data
                    continue
                return data
        # Запасной поиск для бытовых адресов ("Астана Достык 11" -> улица "Достық" + номер дома "11")
        if street:
            if house:
                # Сначала ищем точное совпадение улица + дом по всем районам-кандидатам
                for rc, dc in candidates:
                    client.select_district(rc, dc)
                    for variant in (f"{street}, зд. {house}", f"{street}, д. {house}"):
                        fb = _search_in_current_district(client, variant, 0, limit, geometry)
                        if (fb.get("count") or 0) > 0:
                            return fb
                # Если точного варианта нет, фильтруем по номеру дома среди результатов улицы
                for rc, dc in candidates:
                    client.select_district(rc, dc)
                    fb_all = _search_in_current_district(client, street, 0, 50, geometry)
                    filtered = _filter_by_house(fb_all, house)
                    if filtered:
                        return filtered
            else:
                for rc, dc in candidates:
                    client.select_district(rc, dc)
                    fb = _search_in_current_district(client, street, offset, limit, geometry)
                    if (fb.get("count") or 0) > 0:
                        return fb
        if best_broad is not None:
            return best_broad
        if last_data is not None:
            return last_data

    client._ensure_login()
    return _search_in_current_district(client, query, offset, limit, geometry)


def get_parcel(cadastral_number: str, geometry: bool = False) -> dict:
    """Участок по кадастровому номеру (цифры, дефисы отбрасываются).
    Пример: get_parcel("21320072619") -> г. Астана, р-н Есиль, ул. Достық, зд. 11."""
    num = _digits(cadastral_number)
    if not _cadastral_parts(num):
        raise ValueError(
            f"кадастровый номер ЕГКН из 11 или 12 цифр, получено: {cadastral_number!r}"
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


def _city_region_for_point(lat: float, lon: float) -> str | None:
    for rc, lat_min, lat_max, lon_min, lon_max in CITY_BBOXES:
        if lat_min <= lat <= lat_max and lon_min <= lon <= lon_max:
            return rc
    return None


def parcels_at(lat: float, lon: float, geometry: bool = False,
               district_code: str | None = None,
               region_code: str | None = None) -> list[dict]:
    """Участки в точке (широта, долгота WGS84).
    GET /egkn/rest/map/get?x=<X>&y=<Y>&layers=uk,lands&lang=ru (X, Y в проекции района EPSG:10943..10949).
    Для Астаны, Алматы и Шымкента район и проекция подбираются автоматически, если
    district_code не передан. Для остальных регионов передайте district_code и region_code
    (можно найти через find_district).
    Проверка: точка 51.1283, 71.4305 в Астане возвращает участок 21320072619."""
    client = _c()
    if district_code:
        rc = _resolve_region_for_district(client, district_code, region_code)
        found = client.select_district(rc, district_code)
        x, y = _to_egkn(lat, lon, found.get("srs") or 10946)
        return parcels_at_xy(x, y, geometry, district_code, rc)

    city_rc = _city_region_for_point(lat, lon)
    if city_rc:
        city_districts = [it for it in _flatten_districts(client.districts())
                          if it["region_code"] == city_rc]
        # Если в сессии уже выбран район этого города, пробуем его первым.
        city_districts.sort(key=lambda it: 0 if it["district_code"] == client._district_code else 1)
        for it in city_districts:
            client.select_district(it["region_code"], it["district_code"])
            x, y = _to_egkn(lat, lon, it["srs"])
            lands = parcels_at_xy(x, y, geometry, it["district_code"], it["region_code"])
            if lands:
                return lands
        return []

    srs = client._srs or 10946
    x, y = _to_egkn(lat, lon, srs)
    return parcels_at_xy(x, y, geometry, district_code, region_code)


def parcels_at_xy(x: float, y: float, geometry: bool = False,
                  district_code: str | None = None,
                  region_code: str | None = None) -> list[dict]:
    """То же по координатам карты EPSG:10943..10949."""
    client = _c()
    if district_code:
        rc = _resolve_region_for_district(client, district_code, region_code)
        client.select_district(rc, district_code)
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
