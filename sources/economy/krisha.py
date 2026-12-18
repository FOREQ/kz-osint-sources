"""Krisha.kz: объявления о продаже и аренде жилья, средняя цена 1 кв. м по городам,
просмотры объявлений, сравнение цены объявления с похожими.

Что проверено 18.12.2026 из браузера (Астана):
- /analytics/ отдает JSON: средняя цена 1 кв. м (продажа квартир) по 19 городам,
  по неделям за последние 26 недель. Параметры в адресе сервер не учитывает.
  Запрос без cookie со страницы прошел (200).
- /ms/views/krisha/live/<id>,<id>/ отдает JSON с числом просмотров объявлений. Без cookie прошел.
- /analytics/aPriceAnalysis?id=<id> отдает HTML-фрагмент: цена 1 кв. м в объявлении,
  в похожих квартирах, в районе. Без cookie прошел.
- Страницы поиска (/prodazha/kvartiry/astana/...) и карточки (/a/show/<id>) закрыты
  проверкой браузера (Kolesa Group, cookie sl-challenge-server). Запрос без cookie
  получает код 468 и страницу "Проверка браузера". Обходить ее не нужно: поиск
  объявлений доступен только через браузер. Для этого есть search_url() (собрать адрес)
  и parse_search_html() (разобрать HTML, который сохранил браузер).

Перед первым использованием прогнать локально: python krisha.py
"""
from __future__ import annotations

import html as _html
import json
import re
from html.parser import HTMLParser
from urllib.parse import urlencode

import requests

BASE = "https://krisha.kz"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/130.0 Safari/537.36",
    "Accept-Language": "ru-RU,ru;q=0.9",
}
TIMEOUT = 30

# Коды городов в /analytics/ (ключи ответа). Сняты с ответа 18.12.2026.
ANALYTICS_CITY_IDS = {
    "актау": 258, "актобе": 125, "алматы": 2, "астана": 105, "атырау": 214,
    "караганда": 239, "кокшетау": 119, "костанай": 250, "кызылорда": 256,
    "павлодар": 262, "петропавловск": 267, "семей": 222, "талдыкорган": 195,
    "тараз": 230, "темиртау": 245, "туркестан": 276, "уральск": 234,
    "усть-каменогорск": 224, "шымкент": 278,
}

# Алиасы городов в адресах поиска (часть адреса /prodazha/kvartiry/<alias>/).
SEARCH_CITY_ALIASES = {
    "астана": "astana", "алматы": "almaty", "шымкент": "shymkent", "караганда": "karaganda",
    "актобе": "aktobe", "атырау": "atyrau", "актау": "aktau", "павлодар": "pavlodar",
    "усть-каменогорск": "ust-kamenogorsk", "семей": "semej", "костанай": "kostanaj",
}


class BrowserRequired(RuntimeError):
    """Сайт ответил проверкой браузера (код 468). Нужен браузер, обходить не надо."""


class LayoutChanged(RuntimeError):
    """Ответ пришел, но его структура не совпадает с описанной. Сайт, скорее всего, поменялся."""


def _get(path: str, params: dict | None = None, ajax: bool = False) -> requests.Response:
    headers = dict(HEADERS)
    if ajax:
        headers["X-Requested-With"] = "XMLHttpRequest"
    r = requests.get(BASE + path, params=params, headers=headers, timeout=TIMEOUT)
    if r.status_code == 468 or "Проверка браузера" in r.text[:5000]:
        raise BrowserRequired(f"{BASE}{path}: проверка браузера, откройте адрес в браузере")
    r.raise_for_status()
    return r


def _to_int(text: str) -> int | None:
    digits = re.sub(r"[^\d]", "", text or "")
    return int(digits) if digits else None


# ---------- Средняя цена 1 кв. м по городам (открытый JSON) ----------

def price_per_m2_trend(city: str | int | None = None) -> dict | list[dict]:
    """Средняя цена 1 кв. м при продаже квартир по неделям, последние 26 недель.

    Запрос: GET https://krisha.kz/analytics/  (без параметров)
    Ответ: {"105": {"name": "Астана", "popular": true, "avg": 618200,
             "data": {"x": ["2026-06-24", ...], "y": [595810, ...]}}, ...}
    city: название ("астана"), код (105) или None (все города).
    Значения в тенге за 1 кв. м по объявлениям сайта, не по сделкам.
    """
    data = _get("/analytics/", ajax=True).json()
    if not isinstance(data, dict) or not data:
        raise LayoutChanged("/analytics/: ожидали словарь городов")

    def one(cid: str, item: dict) -> dict:
        try:
            x, y = item["data"]["x"], item["data"]["y"]
        except (KeyError, TypeError) as e:
            raise LayoutChanged(f"/analytics/: нет data.x/data.y у города {cid}") from e
        return {"city_id": int(cid), "city": item.get("name"), "avg": item.get("avg"),
                "series": [{"week": d, "price_m2": v} for d, v in zip(x, y)]}

    rows = [one(k, v) for k, v in data.items()]
    if city is None:
        return rows
    if isinstance(city, str) and not city.isdigit():
        cid = ANALYTICS_CITY_IDS.get(city.strip().lower())
        if cid is None:
            match = [r for r in rows if (r["city"] or "").lower() == city.strip().lower()]
            if match:
                return match[0]
            raise ValueError(f"Город не найден: {city}. Есть: {', '.join(r['city'] for r in rows)}")
    else:
        cid = int(city)
    for r in rows:
        if r["city_id"] == cid:
            return r
    raise ValueError(f"Код города {cid} не найден в ответе")


# ---------- Просмотры объявлений (открытый JSON) ----------

def listing_views(advert_ids: list[int] | int) -> dict[int, dict]:
    """Число просмотров объявлений.

    Запрос: GET https://krisha.kz/ms/views/krisha/live/1010016385,1017267972/
    Ответ: {"status":"ok","data":{"1010016385":{"nb_phone_views":0,"nb_views":3340}}}
    На карточке это подпись "Объявление посмотрели N раз с <дата>".
    Для архивных объявлений сегмент live, вероятно, другой (не проверяли).
    """
    ids = [advert_ids] if isinstance(advert_ids, int) else list(advert_ids)
    path = "/ms/views/krisha/live/" + ",".join(str(i) for i in ids) + "/"
    js = _get(path, ajax=True).json()
    if js.get("status") != "ok" or "data" not in js:
        raise LayoutChanged(f"{path}: ожидали status=ok и data")
    return {int(k): {"views": v.get("nb_views"), "phone_views": v.get("nb_phone_views")}
            for k, v in js["data"].items()}


# ---------- Сравнение цены объявления с похожими (открытый HTML-фрагмент) ----------

class _TextLines(HTMLParser):
    def __init__(self):
        super().__init__()
        self.lines: list[str] = []

    def handle_data(self, data):
        t = " ".join(data.split())
        if t:
            self.lines.append(t)


def price_analysis(advert_id: int) -> dict:
    """Цена 1 кв. м в объявлении против похожих квартир.

    Запрос: GET https://krisha.kz/analytics/aPriceAnalysis?id=1010016385
            (заголовок X-Requested-With: XMLHttpRequest)
    Ответ: HTML-фрагмент. 18.12.2026 в нем были строки:
      "Цена м2 в похожих квартирах" 810 000; "Цена м2 в этом объявлении" 806 810;
      "Похожие квартиры в Есильском р-не" 767 340; "Похожие квартиры в Астане";
      "На 0.4% дороже, чем в других похожих предложениях в этом районе".
    Возвращает пары подпись -> число и итоговую фразу.
    Разметка (проверено в браузере 18.12.2026): подпись и число в разных элементах,
    подпись "Цена м<sup>2</sup> в похожих квартирах" в div.title или small, число в
    span.green-price, span.blue-price, span.white-blue-price, вывод в span.red-price
    и div.text. Поэтому разбор идет по сплошному тексту фрагмента до блока
    "Средняя цена за кв. м.".
    """
    frag = _get("/analytics/aPriceAnalysis", params={"id": advert_id}, ajax=True).text
    p = _TextLines()
    p.feed(frag)
    text = " ".join(p.lines)
    text = re.sub(r"\bм\s+2\b", "м2", text)
    text = re.sub(r"\s+", " ", text.replace("\u00a0", " "))
    text = re.split(r"Средняя цена", text, maxsplit=1)[0]
    text = re.sub(r"\s+,", ",", text)
    pairs: dict[str, int | None] = {}
    for m in re.finditer(r"((?:Цена м2|Похожие квартиры)[^\d₸]*?)\s*(?:(\d[\d ]*\d|\d)\s*₸|(?=Цена м2|Похожие квартиры|На \d|$))", text):
        label = m.group(1).strip()
        label = re.split(r"\s+На\s+\d", label)[0].strip()
        pairs[label] = _to_int(m.group(2)) if m.group(2) else None
    vm = re.search(r"(На\s+[\d.,]+\s*%\s*(?:дороже|дешевле).*?|[^.]*соответству[^.]*)$", text, re.I)
    verdict = " ".join(vm.group(1).split()) if vm else None
    diff = None
    dm = re.search(r"На\s+([\d.,]+)\s*%\s*(дороже|дешевле)", text)
    if dm:
        diff = float(dm.group(1).replace(",", "."))
        diff = diff if dm.group(2) == "дороже" else -diff
    if not any(v is not None for v in pairs.values()):
        raise LayoutChanged("aPriceAnalysis: не нашли чисел у строк 'Цена ...' и 'Похожие ...'")
    return {"advert_id": advert_id, "values": pairs, "diff_percent": diff, "verdict": verdict}


# ---------- Поиск объявлений (только браузер) ----------

def search_url(city: str = "astana", deal: str = "prodazha", category: str = "kvartiry",
               rooms: int | list[int] | None = None, price_from: int | None = None,
               price_to: int | None = None, area_from: float | None = None,
               area_to: float | None = None, new_buildings: bool | None = None,
               owner_only: bool = False, sort: str | None = None, page: int = 1,
               extra: dict | None = None) -> str:
    """Собрать адрес поиска, как его собирает форма сайта.

    Путь: /<deal>/<category>/<город>/  deal: prodazha (продажа) или arenda (аренда).
    Параметры формы (сняты со страницы 18.12.2026):
      das[live.rooms]=2 (комнат; 5 значит 5 и больше), das[price][from], das[price][to],
      das[live.square][from], das[live.square][to], das[novostroiki]=1,
      das[who]=1 (от хозяина), das[_sys.hasphoto]=1, das[flat.building] (тип дома),
      das[house.year][from|to], das[mortgage]=1, sort_by=price-asc|price-desc, page=N.
    На странице 20 объявлений плюс блок горячих; число страниц есть в window.digitalData.
    """
    alias = SEARCH_CITY_ALIASES.get(city.lower(), city.lower())
    params: list[tuple[str, str]] = []
    if rooms is not None:
        for r in ([rooms] if isinstance(rooms, int) else rooms):
            params.append(("das[live.rooms]" + ("[]" if not isinstance(rooms, int) else ""), str(r)))
    if price_from is not None:
        params.append(("das[price][from]", str(price_from)))
    if price_to is not None:
        params.append(("das[price][to]", str(price_to)))
    if area_from is not None:
        params.append(("das[live.square][from]", str(area_from)))
    if area_to is not None:
        params.append(("das[live.square][to]", str(area_to)))
    if new_buildings:
        params.append(("das[novostroiki]", "1"))
    if owner_only:
        params.append(("das[who]", "1"))
    if sort:
        params.append(("sort_by", sort))
    if page and page > 1:
        params.append(("page", str(page)))
    for k, v in (extra or {}).items():
        params.append((k, str(v)))
    q = urlencode(params, safe="[]._")
    return f"{BASE}/{deal}/{category}/{alias}/" + (f"?{q}" if q else "")


class _CardParser(HTMLParser):
    """Достает карточки div.a-card (data-id) и поля внутри них."""
    FIELDS = {"a-card__title": "title", "a-card__price": "price_text",
              "a-card__subtitle": "address", "a-card__text-preview": "preview",
              "a-view-count": "views_text"}

    def __init__(self):
        super().__init__()
        self.cards: list[dict] = []
        self._card: dict | None = None
        self._depth = 0
        self._field: str | None = None
        self._field_depth = 0
        self._stats = False
        self._stats_depth = 0
        self._stats_item: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = (a.get("class") or "").split()
        if self._card is None:
            if tag == "div" and "a-card" in cls and a.get("data-id"):
                self._card = {"id": int(a["data-id"]), "uuid": a.get("data-uuid"), "stats": []}
                self._depth = 1
            return
        if tag in ("br", "img", "input", "source", "meta", "link"):
            return
        self._depth += 1
        if tag == "a" and "a-card__title" in cls and a.get("href"):
            self._card["url"] = a["href"] if a["href"].startswith("http") else BASE + a["href"].split("?")[0]
        for c, name in self.FIELDS.items():
            if c in cls and self._field is None:
                self._field, self._field_depth = name, self._depth
                self._card[name] = ""
        if "a-card__stats" in cls:
            self._stats, self._stats_depth = True, self._depth
        if self._stats and "a-card__stats-item" in cls:
            self._stats_item = []

    def handle_endtag(self, tag):
        if self._card is None or tag in ("br", "img", "input", "source", "meta", "link"):
            return
        if self._field and self._depth == self._field_depth:
            self._card[self._field] = " ".join(self._card[self._field].split())
            self._field = None
        if self._stats_item is not None and tag == "div":
            t = " ".join(" ".join(self._stats_item).split())
            if t:
                self._card["stats"].append(t)
            self._stats_item = None
        if self._stats and self._depth == self._stats_depth:
            self._stats = False
        self._depth -= 1
        if self._depth == 0:
            self.cards.append(self._card)
            self._card = None

    def handle_data(self, data):
        if self._card is None:
            return
        if self._field:
            self._card[self._field] += " " + data
        if self._stats_item is not None:
            self._stats_item.append(data)


def parse_search_html(page_html: str) -> dict:
    """Разобрать страницу поиска, сохраненную браузером.

    Источники на странице (18.12.2026):
    - window.data = {"search": {"nbTotal": ..., "currentPage": 1, "ids": [...],
      "parameters": {...}}, ...};  JSON в теге script
    - window.digitalData = {..."listing": {"resultCount": 13957, "pagesCount": 698, ...}}
    - карточки div.a-card[data-id] с полями a-card__title ("2-комнатная квартира · 70.56 м² · 2/12 этаж"),
      a-card__price ("57 153 600 ₸" или "500 000 ₸ за месяц"), a-card__subtitle (адрес),
      a-card__stats (город, дата поднятия "18 дек.", просмотры).
    """
    out: dict = {"total": None, "page": None, "pages": None, "ids": [], "cards": []}
    m = re.search(r"window\.data\s*=\s*\{", page_html)
    if m:
        try:
            wd, _ = json.JSONDecoder().raw_decode(page_html, m.end() - 1)
            s = wd.get("search", {})
            out["total"], out["page"], out["ids"] = s.get("nbTotal"), s.get("currentPage"), s.get("ids", [])
        except json.JSONDecodeError:
            pass
    m = re.search(r'"pagesCount"\s*:\s*(\d+)', page_html)
    if m:
        out["pages"] = int(m.group(1))
    if out["total"] is None:
        m = re.search(r'"resultCount"\s*:\s*(\d+)', page_html)
        out["total"] = int(m.group(1)) if m else None
    p = _CardParser()
    p.feed(page_html)
    for c in p.cards:
        title = _html.unescape(c.get("title") or "")
        c["title"] = title
        c["price_text"] = _html.unescape(c.get("price_text") or "")
        c["price"] = _to_int(c["price_text"].replace("от", ""))
        c["per_month"] = "за месяц" in c["price_text"]
        mr = re.search(r"(\d+)-комнатн", title)
        ma = re.search(r"([\d.]+)\s*м²", title)
        mf = re.search(r"(\d+)/(\d+)\s*этаж", title)
        c["rooms"] = int(mr.group(1)) if mr else None
        c["area_m2"] = float(ma.group(1)) if ma else None
        c["floor"], c["floors"] = (int(mf.group(1)), int(mf.group(2))) if mf else (None, None)
        st = c.pop("stats", [])
        c["city"] = st[0] if st else None
        c["date"] = st[1] if len(st) > 1 else None
        c["views"] = _to_int(c.pop("views_text", "") or "")
        c.setdefault("url", f"{BASE}/a/show/{c['id']}")
    out["cards"] = p.cards
    if not p.cards and "a-card" not in page_html:
        raise LayoutChanged("на странице нет div.a-card: либо проверка браузера, либо новый дизайн")
    return out


def search_listings(city: str = "astana", rooms: int | None = None, deal: str = "prodazha",
                    page: int = 1, **filters) -> dict:
    """Поиск объявлений. Сайт закрывает поиск проверкой браузера, поэтому прямой запрос
    обычно заканчивается BrowserRequired. Тогда: открыть search_url(...) в браузере,
    сохранить HTML страницы и передать его в parse_search_html()."""
    url = search_url(city=city, deal=deal, rooms=rooms, page=page, **filters)
    r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    if r.status_code == 468 or "Проверка браузера" in r.text[:5000]:
        raise BrowserRequired(f"Поиск Krisha закрыт проверкой браузера. Откройте в браузере: {url}")
    r.raise_for_status()
    res = parse_search_html(r.text)
    res["url"] = url
    return res


if __name__ == "__main__":
    astana = price_per_m2_trend("астана")
    print("Астана, средняя цена 1 кв. м, последняя неделя:", astana["series"][-1])
    print("Просмотры:", listing_views([1010016385]))
    print("Сравнение цены:", price_analysis(1010016385))
    print("Адрес поиска 2-комнатных в Астане:", search_url("astana", rooms=2))
    try:
        print(search_listings("astana", rooms=2)["total"])
    except BrowserRequired as e:
        print("Ожидаемо:", e)
