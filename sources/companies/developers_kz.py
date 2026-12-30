"""Комплексная проверка застройщиков и ЖК Казахстана по открытым реестрам.

Что проверено 25.12.2026 (без входа, без ЭЦП и без обхода капч):
- Жилищный портал / Казреестр АО КЖК (https://api.homeportal.kz/api/v1/):
  - POST /getobjects - реестр законных ЖК (гарантия КЖК, БВУ, разрешение МИО),
  - GET /objects-detail/{id} - карточка ЖК по очередям/пятнам, БИН застройщика и УК, кадастр ЗУ,
  - GET /public/objects/{id}/reports - ход СМР, отставание в днях, число зарегистрированных ДДУ,
  - POST /illegal-objects - список проблемных/незаконных ЖК без разрешений,
  - GET /developer-blacklist - Республиканский реестр недобросовестных застройщиков (ст. 12-1, бан на 3 года).
- АО КЖК (https://khc.kz/api/houses?city=...&status=3) - объекты со статусом "Гарантийный случай".
- Единый строительный портал (https://gateway.qportal.kz/api/main/ProjectRegistry/) -
  30 700+ проектов комплексной госэкспертизы (включая частные ЖК), № заключений и ТЭП.
- Экопортал (https://ecoportal.kz/Rubric/PublicService/Index) - реестр ЗОНД/скрининга/ОВОС по регионам.
- Официальные черные списки ЖК акиматов Астаны, Алматы и Шымкента через gov.kz.
- Сквозной аудит audit_developer объединяет перечисленные реестры с ЕГКН (целевое назначение земли),
  открытыми эндпоинтами КГД (БИН и фиктивные сделки), РНУ госзакупок, вакансиями enbek.kz,
  медианой цен Krisha и возрастом домена WHOIS.

Персональные данные частных лиц (ИИН, личные телефоны, домашние адреса) не собираются.
"""
from __future__ import annotations

import concurrent.futures
import datetime as dt
import html as html_lib
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any

import requests
from bs4 import BeautifulSoup

BASE = "https://api.homeportal.kz/api/v1"
HOMEPORTAL_WEB = "https://homeportal.kz"
KHC_API = "https://khc.kz/api"
QPORTAL_API = "https://gateway.qportal.kz/api/main/ProjectRegistry"
ECOPORTAL_BASE = "https://ecoportal.kz"
KGD_OPEN_API = "https://kgd.gov.kz/services/isnaportal/open-api"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (kz-osint-sources)",
    "Accept": "application/json, text/html;q=0.9,*/*;q=0.8",
    "Accept-Language": "ru-RU,ru;q=0.9",
}
TIMEOUT = 30

_SOURCES_ROOT = Path(__file__).resolve().parent.parent
if str(_SOURCES_ROOT) not in sys.path:
    sys.path.append(str(_SOURCES_ROOT))
import _http  # noqa: E402

_HOMEPORTAL_REGIONS: dict[str, int] = {
    "астана": 1,
    "нур-султан": 1,
    "astana": 1,
    "алматы": 2,
    "almaty": 2,
    "шымкент": 17,
    "shymkent": 17,
}

_KHC_CITIES: dict[str, tuple[int, str]] = {
    "астана": (47, "г. Астана"),
    "нур-султан": (47, "г. Астана"),
    "astana": (47, "г. Астана"),
    "алматы": (46, "г. Алматы"),
    "almaty": (46, "г. Алматы"),
    "шымкент": (45, "г. Шымкент"),
    "shymkent": (45, "г. Шымкент"),
}

_ECOPORTAL_OBLASTS: dict[str, tuple[int, str]] = {
    "астана": (57354, "г. Астана"),
    "нур-султан": (57354, "г. Астана"),
    "astana": (57354, "г. Астана"),
    "алматы": (57358, "г. Алматы"),
    "almaty": (57358, "г. Алматы"),
    "шымкент": (57550, "г. Шымкент"),
    "shymkent": (57550, "г. Шымкент"),
    "акмолинская": (57353, "Акмолинская область"),
    "кокшетау": (57353, "Акмолинская область"),
    "актюбинская": (57355, "Актюбинская область"),
    "актобе": (57355, "Актюбинская область"),
    "aktobe": (57355, "Актюбинская область"),
    "алматинская": (57356, "Алматинская область"),
    "конаев": (57356, "Алматинская область"),
    "атырауская": (57357, "Атырауская область"),
    "атырау": (57357, "Атырауская область"),
    "atyrau": (57357, "Атырауская область"),
    "карагандинская": (57360, "Карагандинская область"),
    "караганда": (57360, "Карагандинская область"),
    "karaganda": (57360, "Карагандинская область"),
    "костанайская": (57361, "Костанайская область"),
    "костанай": (57361, "Костанайская область"),
    "kostanay": (57361, "Костанайская область"),
    "мангистауская": (57363, "Мангистауская область"),
    "актау": (57363, "Мангистауская область"),
    "aktau": (57363, "Мангистауская область"),
    "mangystau": (57363, "Мангистауская область"),
    "павлодарская": (57364, "Павлодарская область"),
    "павлодар": (57364, "Павлодарская область"),
    "pavlodar": (57364, "Павлодарская область"),
    "туркестанская": (57366, "Туркестанская область"),
    "туркестан": (57366, "Туркестанская область"),
}

_ECOPORTAL_KINDS: dict[str, str] = {
    "": "",
    "all": "",
    "все": "",
    "охват": "1",
    "сфера": "1",
    "1": "1",
    "скрининг": "4",
    "зонд": "4",
    "4": "4",
    "овос": "7",
    "отчет": "7",
    "7": "7",
}

_AKIMAT_BLACKLIST_NEWS: dict[str, tuple[str, str]] = {
    "астана": ("610160", "2023-08-29"),
    "алматы": ("1033811", "2025-07-14"),
    "шымкент": ("884013", "2024-11-15"),
    "караганда": ("526580", "2023-03-27"),
    "актобе": ("814987", "2024-07-24"),
}

_AKIMAT_CITY_ALIASES: dict[str, str] = {
    "астана": "астана",
    "нур-султан": "астана",
    "astana": "астана",
    "алматы": "алматы",
    "almaty": "алматы",
    "шымкент": "шымкент",
    "shymkent": "шымкент",
    "караганда": "караганда",
    "карагандинская": "караганда",
    "karaganda": "караганда",
    "актобе": "актобе",
    "актюбинская": "актобе",
    "aktobe": "актобе",
}

_GASK_AGENCIES: dict[str, tuple[str, ...]] = {
    "астана": ("astana-kkgs", "astana"),
    "нур-султан": ("astana-kkgs", "astana"),
    "astana": ("astana-kkgs", "astana"),
    "алматы": ("almaty-ugask", "almaty"),
    "almaty": ("almaty-ugask", "almaty"),
    "шымкент": ("shymkent-kurylys-bakylau", "shymkent"),
    "shymkent": ("shymkent-kurylys-bakylau", "shymkent"),
    "караганда": ("karaganda-gask", "karaganda"),
    "карагандинск": ("karaganda-gask", "karaganda"),
    "karaganda": ("karaganda-gask", "karaganda"),
    "актау": ("mangystau-gzk", "mangystau"),
    "мангистау": ("mangystau-gzk", "mangystau"),
    "aktau": ("mangystau-gzk", "mangystau"),
    "mangystau": ("mangystau-gzk", "mangystau"),
    "атырау": ("atyrau-saulet-bakylau", "atyrau"),
    "atyrau": ("atyrau-saulet-bakylau", "atyrau"),
    "актобе": ("aktobe-gask", "aktobe"),
    "актюбинск": ("aktobe-gask", "aktobe"),
    "aktobe": ("aktobe-gask", "aktobe"),
    "костанай": ("kostanai-memleket-saulet", "kostanay"),
    "kostanay": ("kostanai-memleket-saulet", "kostanay"),
    "павлодар": ("pavlodar-bakylau", "pavlodar"),
    "pavlodar": ("pavlodar-bakylau", "pavlodar"),
    "усть-каменогорск": ("vko-gask", "akimvko"),
    "вко": ("vko-gask", "akimvko"),
    "восточно-казахстанск": ("vko-gask", "akimvko"),
    "уральск": ("bko-saulet", "bko"),
    "зко": ("bko-saulet", "bko"),
    "западно-казахстанск": ("bko-saulet", "bko"),
    "конаев": ("almobl-memleket-saulet", "almobl"),
    "алматинск": ("almobl-memleket-saulet", "almobl"),
    "кокшетау": ("aqmola-gask", "aqmola"),
    "акмолинск": ("aqmola-gask", "aqmola"),
    "тараз": ("zhambyl-memleket-saulet", "zhambyl"),
    "жамбылск": ("zhambyl-memleket-saulet", "zhambyl"),
    "кызылорда": ("kyzylorda-memleket-saulet", "kyzylorda"),
    "кызылординск": ("kyzylorda-memleket-saulet", "kyzylorda"),
    "петропавловск": ("sko-gask", "sko"),
    "ско": ("sko-gask", "sko"),
    "северо-казахстанск": ("sko-gask", "sko"),
    "туркестан": ("baqylau-turkestan", "ontustik"),
    "талдыкорган": ("zhetysu-gask", "zhetysu-oblysy"),
    "жетысу": ("zhetysu-gask", "zhetysu-oblysy"),
    "жетісу": ("zhetysu-gask", "zhetysu-oblysy"),
    "жезказган": ("ulytau-gask", "ulytau"),
    "улытау": ("ulytau-gask", "ulytau"),
    "ұлытау": ("ulytau-gask", "ulytau"),
    "семей": ("abay-inspection", "abay"),
    "абайск": ("abay-inspection", "abay"),
    "абай": ("abay-inspection", "abay"),
    "қарағанды": ("karaganda-gask", "karaganda"),
    "ақтөбе": ("aktobe-gask", "aktobe"),
    "қостанай": ("kostanai-memleket-saulet", "kostanay"),
    "қызылорда": ("kyzylorda-memleket-saulet", "kyzylorda"),
    "өскемен": ("vko-gask", "akimvko"),
    "қонаев": ("almobl-memleket-saulet", "almobl"),
}

_GASK_RISK_KEYWORDS: tuple[str, ...] = (
    "снос", "демонтаж", "незаконн", "самовольн", "приостановлен", "приостановк",
    "обманут", "не имеют права", "не имеющих права",
    "черный спис", "черного спис", "черном спис", "черных спис",
    "штраф", "мошенничеств", "долгостро", "проблемн", "нарушен",
    "отзыв лиценз", "отозван", "не рекоменду", "нерекоменду",
)

_KGD_CRITICAL_CATEGORIES: frozenset[str] = frozenset({
    "BANKRUPT", "PSEUDO_ENTERPRISE", "INACTIVE", "ABSENT_ADDRESS",
    "REGISTRATION_INVALID", "REREGISTRATION_INVALID",
})

_AIFC_INACTIVE_STATUSES: tuple[str, ...] = (
    "dissolved", "struck", "liquidat", "suspend", "revok", "cancel", "terminated", "inactive", "ликвид",
)

_CACHE: dict[str, tuple[float, Any]] = {}
_CACHE_LOCK = threading.Lock()
_CACHE_TTL = 1800.0


class LayoutChanged(RuntimeError):
    """Структура ответа сайта изменилась."""


def _cache_get(key: str) -> Any:
    with _CACHE_LOCK:
        entry = _CACHE.get(key)
        if entry and (time.time() - entry[0]) < _CACHE_TTL:
            return entry[1]
    return None


def _cache_set(key: str, value: Any) -> Any:
    with _CACHE_LOCK:
        _CACHE[key] = (time.time(), value)
    return value


def _clean_bin(value: str | int | None) -> str:
    digits = re.sub(r"\D+", "", str(value or ""))
    return digits if len(digits) == 12 else ""


def _norm(value: Any) -> str:
    return " ".join(str(value or "").lower().replace("\u0451", "е").split())


_PREFIX_RE = re.compile(
    r'^(?:жк|мжк|кд|мжд|тоо|ао|рк|жск|рк|ооо|тк|тц)\b[\s"\'«»\-.,:]*',
    re.I,
)


def _clean_search_query(value: str) -> str:
    """Убирает кавычки и типовые префиксы ('ЖК', 'МЖК', 'ТОО', 'АО'), чтобы
    'ЖК FORTIS' находил 'ЖК \"FORTIS\" (пятно 34)' на серверном поиске и при фильтрации."""
    s = re.sub(r'["\'«»„“”`]+', " ", str(value or ""))
    s = " ".join(s.split()).strip()
    while True:
        nxt = _PREFIX_RE.sub("", s).strip()
        if nxt == s or not nxt:
            break
        s = nxt
    return s


def _norm_alnum(value: Any) -> str:
    s = _norm(value)
    s = re.sub(r'[^a-zа-яәіңғүұқөһ0-9]+', " ", s)
    return " ".join(s.split())


def _text_matches(query: str, *haystacks: Any) -> bool:
    q_clean = _clean_search_query(query)
    q_tokens = _norm_alnum(q_clean).split()
    if not q_tokens:
        return True
    hay = _norm_alnum(" ".join(str(x or "") for x in haystacks))
    return all(tok in hay for tok in q_tokens)


def _ru_text(val: Any) -> str:
    if isinstance(val, dict):
        for k in ("ru", "name_ru", "name", "kk", "en"):
            if val.get(k):
                return str(val[k]).strip()
        return ""
    return str(val or "").strip()


def _resolve_homeportal_region(region: str | int | None) -> int | None:
    if region is None or str(region).strip() == "":
        return None
    raw = str(region).strip()
    if raw.isdigit():
        return int(raw)
    low = _norm(raw)
    for k, rid in _HOMEPORTAL_REGIONS.items():
        if k in low:
            return rid
    regions = _cache_get("hp_regions")
    if regions is None:
        r = _http.get(f"{BASE}/regions", headers=HEADERS, timeout=TIMEOUT, requests_mod=requests)
        r.raise_for_status()
        data = r.json()
        regions = data.get("data", data) if isinstance(data, dict) else data
        _cache_set("hp_regions", regions if isinstance(regions, list) else [])
    for item in regions or []:
        if not isinstance(item, dict):
            continue
        name = _norm(_ru_text(item.get("name") or item.get("title") or item))
        if low in name:
            rid = item.get("id")
            if rid is not None:
                return int(rid)
    return None


def _unwrap_list(data: Any) -> list[dict]:
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        for key in ("data", "items", "objects", "results", "list"):
            val = data.get(key)
            if isinstance(val, list):
                return [x for x in val if isinstance(x, dict)]
            if isinstance(val, dict):
                for subkey in ("objects", "data", "items", "results", "list"):
                    sub = val.get(subkey)
                    if isinstance(sub, list):
                        return [x for x in sub if isinstance(x, dict)]
    return []


def search_projects(query: str = "", region: str = "", authority: str = "", limit: int = 15) -> dict:
    """Поиск законных ЖК на Жилищном портале АО КЖК (homeportal.kz / Казреестр).
    query: название ЖК, застройщика или 12-значный БИН (застройщика или уполномоченной компании).
    region: регион/город (например 'Астана', 'Алматы', 'Шымкент' или пусто для всей РК).
    authority: фильтр по типу защиты ('кжк', 'бву', 'мио').
    Возвращает список ЖК с БИН застройщика и SPV, типом разрешения и адресом."""
    q = str(query or "").strip()
    q_bin = _clean_bin(q)
    q_search = _clean_search_query(q) if (q and not q_bin) else ""
    rid = _resolve_homeportal_region(region)
    payload: dict[str, Any] = {}
    if rid is not None:
        payload["region_id"] = rid
    if q_search:
        payload["search"] = q_search

    r = _http.post(f"{BASE}/getobjects", json=payload, headers=HEADERS, timeout=TIMEOUT, requests_mod=requests)
    r.raise_for_status()
    rows = _unwrap_list(r.json())

    # Если серверный search не нашел (например при поиске по БИН или названию компании),
    # перебираем полный список региона/РК и фильтруем локально.
    if not rows and q:
        fallback_payload = {"region_id": rid} if rid is not None else {}
        r2 = _http.post(f"{BASE}/getobjects", json=fallback_payload, headers=HEADERS, timeout=TIMEOUT, requests_mod=requests)
        r2.raise_for_status()
        rows = _unwrap_list(r2.json())

    auth_q = _norm(authority)
    matched: list[dict] = []
    for item in rows:
        dev_bin = _clean_bin(item.get("bin"))
        auth_bin = _clean_bin(item.get("authorizedBin"))
        auth_name = str(item.get("authority") or "").strip()
        if auth_q and auth_q not in _norm(auth_name):
            continue
        if q_bin:
            if q_bin not in (dev_bin, auth_bin):
                continue
        elif q_search:
            if not _text_matches(
                q_search,
                item.get("name"),
                item.get("developerName"),
                item.get("authorizedName"),
                item.get("address"),
            ):
                continue
        oid = item.get("id")
        slug = item.get("slug") or oid
        matched.append({
            "id": oid,
            "name": str(item.get("name") or "").strip(),
            "authority": auth_name,
            "developer_name": str(item.get("developerName") or "").strip(),
            "developer_bin": dev_bin,
            "authorized_name": str(item.get("authorizedName") or "").strip(),
            "authorized_bin": auth_bin,
            "region": _ru_text(item.get("region")),
            "address": str(item.get("address") or "").strip(),
            "latitude": item.get("latitude"),
            "longitude": item.get("longitude"),
            "url": f"{HOMEPORTAL_WEB}/ru/objects/{slug}" if slug else HOMEPORTAL_WEB,
        })

    cap = max(1, min(int(limit or 15), 50))
    return {
        "query": q,
        "region": region or "вся РК",
        "total": len(matched),
        "returned": min(len(matched), cap),
        "items": matched[:cap],
    }


def _pick_latest_report(raw: Any) -> dict | None:
    if isinstance(raw, dict) and isinstance(raw.get("data"), dict):
        raw = raw["data"]
    items = _unwrap_list(raw)
    if not items and isinstance(raw, dict):
        if any(k in raw for k in ("construction_delay_days", "actual_cmr_completion_percent", "project_completion_percent")):
            items = [raw]
    if not items:
        return None
    def _sort_key(rec: dict) -> tuple[int, int, int]:
        try:
            return (int(rec.get("report_year") or 0), int(rec.get("report_month") or 0), int(rec.get("report_day") or 0))
        except Exception:
            return (0, 0, 0)
    latest = sorted(items, key=_sort_key)[-1]
    y, m, d = latest.get("report_year"), latest.get("report_month"), latest.get("report_day")
    rep_date = f"{int(y):04d}-{int(m):02d}-{int(d):02d}" if (y and m and d) else str(latest.get("report_date") or "")
    return {
        "report_date": rep_date,
        "project_completion_percent": latest.get("project_completion_percent"),
        "planned_cmr_percent": latest.get("planned_cmr_completion_percent"),
        "actual_cmr_percent": latest.get("actual_cmr_completion_percent"),
        "cmr_deviation_percent": latest.get("cmr_completion_deviation_percent"),
        "construction_delay_days": latest.get("construction_delay_days"),
        "funds_utilization_percent": latest.get("funds_utilization_percent"),
        "signed_equity_contracts_count": latest.get("signed_equity_contracts_count"),
        "total_flats_count": latest.get("total_flats_count"),
    }


def get_project(object_id: int | str, include_reports: bool = True) -> dict:
    """Полная карточка законного ЖК на homeportal.kz: очереди/пятна (blocks), БИН застройщика и SPV,
    кадастровый номер ЗУ, банк (БВУ), технадзор, а также ход СМР и отставание в днях."""
    oid = str(object_id or "").strip()
    if not oid.isdigit():
        raise ValueError("object_id должен быть числовым ID объекта с homeportal.kz (из search_projects)")
    r = _http.get(f"{BASE}/objects-detail/{oid}", headers=HEADERS, timeout=TIMEOUT, requests_mod=requests)
    r.raise_for_status()
    raw = r.json()
    if not isinstance(raw, dict):
        raise LayoutChanged("Неожиданный формат карточки homeportal.kz")
    data = raw.get("data", raw) if isinstance(raw.get("data"), dict) else raw

    basic = data.get("basicData") or {}
    comp = data.get("companyData") or {}
    obj = data.get("objectData") or {}
    loc = data.get("locationData") or {}
    apts = data.get("apartmentData") or []

    def _clean_company(entry: Any) -> dict | None:
        if not isinstance(entry, dict):
            return None
        name = str(entry.get("name") or "").strip()
        bin_val = _clean_bin(entry.get("bin"))
        if not name and not bin_val:
            return None
        out = {"name": name, "bin": bin_val}
        if entry.get("develpoer_website") or entry.get("website"):
            out["website"] = str(entry.get("develpoer_website") or entry.get("website")).strip()
        return out

    blocks: list[dict] = []
    if isinstance(apts, list):
        for blk in apts[:30]:
            if not isinstance(blk, dict):
                continue
            blocks.append({
                "spot_number": blk.get("spot_number") or blk.get("name"),
                "no_of_apartments": blk.get("no_of_apartments"),
                "no_of_apartments_sold": blk.get("no_of_apartments_sold"),
                "interior_finishing": _ru_text(blk.get("interior_finishing")),
            })

    progress = None
    if include_reports:
        try:
            rr = _http.get(f"{BASE}/public/objects/{oid}/reports", headers=HEADERS, timeout=TIMEOUT, requests_mod=requests)
            if rr.status_code == 200:
                progress = _pick_latest_report(rr.json())
        except Exception:
            progress = None

    return {
        "id": int(oid),
        "basic": {
            "name": str(basic.get("name") or "").strip(),
            "authority": _ru_text(basic.get("authority")),
            "warranty_number": basic.get("warranty_number"),
            "issue_date": basic.get("issue_date"),
            "start_date": basic.get("start_date"),
            "commissioning_date": basic.get("commissioning_date"),
            "bank_stb": basic.get("name_of_stb"),
            "region": _ru_text(basic.get("region")),
            "city": _ru_text(basic.get("city")),
            "address": basic.get("address"),
            "act_number": basic.get("act_number"),
            "act_date": basic.get("act_date"),
            "link_to_report": basic.get("link_to_report"),
        },
        "companies": {
            "developer": _clean_company(comp.get("developerData") or basic.get("developerData")),
            "authorized_spv": _clean_company(comp.get("authorizedData")),
            "author_supervision": _clean_company(comp.get("supervisingData")),
            "tech_supervision": _clean_company(comp.get("technicalSupervisingData")),
        },
        "object": {
            "no_of_houses": obj.get("no_of_houses"),
            "no_of_floors": obj.get("no_of_floors"),
            "comfort_class": _ru_text(obj.get("comfort_class")),
            "parking_places": obj.get("amount_of_parking_places"),
        },
        "blocks": blocks,
        "location": {
            "cadastral_number": str(loc.get("cadastral_number") or "").strip(),
            "latitude": loc.get("latitude"),
            "longitude": loc.get("longitude"),
        },
        "progress": progress,
    }


def _fetch_akimat_blacklist_lines(city_key: str) -> tuple[str, list[str]]:
    cache_key = f"akimat_bl_{city_key}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached
    news_id, pub_date = _AKIMAT_BLACKLIST_NEWS[city_key]
    law_dir = str(_SOURCES_ROOT / "law")
    if law_dir not in sys.path:
        sys.path.append(law_dir)
    import gov_kz  # type: ignore  # noqa: PLC0415

    item = gov_kz.get_news_item(news_id, kind="news", max_chars=25000)
    text = str(item.get("text") or "")
    lines: list[str] = []
    for raw_line in text.splitlines():
        line = " ".join(raw_line.split())
        if re.match(r"^\d+[\.\)]\s+", line) or any(
            tok in line for tok in ("ЖК ", "МЖК ", "КД ", "МЖД ", "ТК ", "ТОО ", "ЖСК ")
        ):
            lines.append(line)
    res = (pub_date, lines)
    return _cache_set(cache_key, res)


def check_blacklists(query: str = "", bin_number: str = "", region: str = "") -> dict:
    """Проверка застройщика или ЖК сразу по 4 открытым стоп-листам РК:
    1) Республиканский реестр недобросовестных застройщиков ст. 12-1 (бан на 3 года, homeportal.kz),
    2) Список незаконных / проблемных ЖК без разрешений (homeportal.kz),
    3) Объекты со статусом 'Гарантийный случай' (khc.kz),
    4) Официальные черные списки проблемных ЖК акиматов Астаны, Алматы и Шымкента (gov.kz)."""
    q = str(query or "").strip()
    q_low = _norm(q)
    target_bin = _clean_bin(bin_number) or _clean_bin(q)
    reg_low = _norm(region)

    def _matches(text_parts: list[Any], item_bin: str = "") -> bool:
        if target_bin:
            if item_bin and target_bin == _clean_bin(item_bin):
                return True
            if not q_low or q_low == target_bin:
                return False
        if not q_low:
            return True
        return _text_matches(q, *text_parts)

    def _check_art12_1() -> tuple[list[dict], str]:
        bl_matches: list[dict] = []
        try:
            r = _http.get(
                f"{BASE}/developer-blacklist",
                params={"is_paginate": 1, "page": 1, "per_page": 100},
                headers=HEADERS,
                timeout=TIMEOUT,
                requests_mod=requests,
            )
            r.raise_for_status()
            rows = _unwrap_list(r.json())
            for row in rows:
                r_bin = _clean_bin(row.get("bin"))
                r_reg = _ru_text(row.get("region"))
                if reg_low and reg_low not in _norm(r_reg) and reg_low not in _norm(row.get("address")):
                    if not target_bin and not q_low:
                        continue
                if _matches([row.get("name"), row.get("address"), r_reg], r_bin):
                    rec = {
                        "id": row.get("id"),
                        "name": row.get("name"),
                        "bin": r_bin,
                        "region": r_reg,
                        "address": row.get("address"),
                        "registry_date": row.get("registry_date"),
                        "registry_until": row.get("registry_until"),
                    }
                    if len(bl_matches) < 5 and row.get("id"):
                        try:
                            ro = _http.get(
                                f"{BASE}/developer-blacklist/{row['id']}/objects",
                                headers=HEADERS,
                                timeout=TIMEOUT,
                                requests_mod=requests,
                            )
                            if ro.status_code == 200:
                                objs = _unwrap_list(ro.json())
                                rec["objects"] = [
                                    {
                                        "name": o.get("name_ru") or o.get("name") or o.get("name_kk"),
                                        "address": o.get("address_ru") or o.get("address"),
                                    }
                                    for o in objs[:10]
                                ]
                        except Exception:
                            pass
                    bl_matches.append(rec)
            return bl_matches, ""
        except Exception as exc:
            return bl_matches, str(exc)[:200]

    def _check_illegal() -> tuple[list[dict], str]:
        illegal_matches: list[dict] = []
        try:
            for page in (1, 2, 3):
                r = _http.post(f"{BASE}/illegal-objects", params={"page": page}, headers=HEADERS, timeout=TIMEOUT, requests_mod=requests)
                r.raise_for_status()
                rows = _unwrap_list(r.json())
                if not rows:
                    break
                for row in rows:
                    r_bin = _clean_bin(row.get("bin") or row.get("developer_bin"))
                    r_reg = _ru_text(row.get("region"))
                    if reg_low and not target_bin and not q_low and reg_low not in _norm(r_reg):
                        continue
                    if _matches([
                        row.get("building_name"),
                        row.get("residential_complex"),
                        row.get("name"),
                        row.get("developer_name"),
                        row.get("address"),
                    ], r_bin):
                        illegal_matches.append({
                            "id": row.get("id"),
                            "building_name": row.get("building_name") or row.get("residential_complex") or row.get("name"),
                            "developer_name": row.get("developer_name") or row.get("name"),
                            "developer_bin": r_bin,
                            "region": r_reg,
                            "address": row.get("address"),
                            "apz_number": row.get("apz_number"),
                            "expertise_number": row.get("expertise_number"),
                            "notification_number": row.get("notification_number"),
                        })
                if len(rows) < 15:
                    break
            return illegal_matches, ""
        except Exception as exc:
            return illegal_matches, str(exc)[:200]

    def _check_khc() -> tuple[list[dict], str, str]:
        warranty_cases: list[dict] = []
        q_name_only = _clean_search_query(q) if (q and _clean_bin(q) != q.strip()) else ""
        if target_bin and not q_name_only:
            return [], "", "khc.kz не хранит БИН; для проверки гарантийных случаев передайте название ЖК в query."
        try:
            target_cities: list[tuple[int, str]] = []
            if reg_low:
                for k, pair in _KHC_CITIES.items():
                    if k in reg_low and pair not in target_cities:
                        target_cities.append(pair)
            if not target_cities:
                target_cities = [(47, "г. Астана"), (46, "г. Алматы"), (45, "г. Шымкент")]
            for cid, cname in target_cities:
                r = _http.get(
                    f"{KHC_API}/houses",
                    params={"city": cid, "lang": "ru", "status": 3},
                    headers=HEADERS,
                    timeout=TIMEOUT,
                    requests_mod=requests,
                )
                if r.status_code != 200:
                    continue
                rows = _unwrap_list(r.json())
                for row in rows:
                    name = str(row.get("NAME") or row.get("name") or "").strip()
                    if q_name_only and not _text_matches(q_name_only, name):
                        continue
                    warranty_cases.append({"id": row.get("ID"), "name": name, "city": cname, "status": "Гарантийный случай"})
            return warranty_cases, "", ""
        except Exception as exc:
            return warranty_cases, str(exc)[:200], ""

    def _check_akimats() -> tuple[list[dict], str]:
        akimat_matches: list[dict] = []
        akimat_errors: list[str] = []
        if q_low and q_low != target_bin:
            mapped_city = next((ck for alias, ck in _AKIMAT_CITY_ALIASES.items() if alias in reg_low), None) if reg_low else None
            check_cities = [mapped_city] if mapped_city else list(_AKIMAT_BLACKLIST_NEWS)
            for ckey in check_cities:
                try:
                    pub_date, lines = _fetch_akimat_blacklist_lines(ckey)
                    for ln in lines:
                        if _text_matches(q, ln):
                            akimat_matches.append({"city": ckey, "list_date": pub_date, "entry": ln})
                except Exception as exc:
                    akimat_errors.append(f"{ckey}: {str(exc)[:100]}")
        return akimat_matches, "; ".join(akimat_errors)[:200]

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        f_bl = pool.submit(_check_art12_1)
        f_ill = pool.submit(_check_illegal)
        f_khc = pool.submit(_check_khc)
        f_ak = pool.submit(_check_akimats)
        bl_matches, bl_error = f_bl.result()
        illegal_matches, illegal_error = f_ill.result()
        warranty_cases, khc_error, khc_note = f_khc.result()
        akimat_matches, akimat_error = f_ak.result()

    total_hits = len(bl_matches) + len(illegal_matches) + len(warranty_cases) + len(akimat_matches)
    out: dict[str, Any] = {
        "query": q,
        "bin": target_bin,
        "region": region or "вся РК",
        "total_hits": total_hits,
        "republic_blacklist_art12_1": bl_matches[:20],
        "homeportal_illegal_objects": illegal_matches[:20],
        "khc_warranty_cases": warranty_cases[:20],
        "akimat_blacklists_govkz": akimat_matches[:20],
    }
    if khc_note:
        out["khc_note"] = khc_note
    errors = {k: v for k, v in {
        "blacklist": bl_error, "illegal": illegal_error, "khc": khc_error, "akimat": akimat_error,
    }.items() if v}
    if errors:
        out["errors"] = errors
    return out


def search_expertise(query: str = "", customer: str = "", bin_number: str = "",
                     limit: int = 10, include_details: bool = True) -> dict:
    """Поиск проектов и заключений комплексной госэкспертизы ПСД на qportal.kz (ЕПСЭД 2.0, 2026+).
    Ключевой ранний сигнал ДО получения гарантии КЖК: показывает, прошел ли ЖК госэкспертизу
    и кто заказчик (включая частные коммерческие проекты с негосударственными инвестициями)."""
    q = _clean_search_query(query) if query else ""
    cust = _clean_search_query(customer) if customer else ""
    target_bin = _clean_bin(bin_number)
    if not q and not cust and not target_bin:
        raise ValueError("Укажите query (название ЖК/адрес), customer (заказчик) или bin_number")

    cap = max(1, min(int(limit or 10), 25))
    take = max(cap * 4, 40) if target_bin else max(cap, 15)
    body: dict[str, Any] = {"take": take, "skip": 0}
    if q:
        body["projectName"] = q
    if cust:
        body["customerName"] = cust

    r = _http.post(f"{QPORTAL_API}/search", json=body, headers=HEADERS, timeout=TIMEOUT, requests_mod=requests)
    r.raise_for_status()
    raw = r.json()
    if not isinstance(raw, dict):
        raise LayoutChanged("Неожиданный формат ответа qportal.kz")
    items_raw = raw.get("items") or raw.get("data") or []
    total_server = raw.get("total", len(items_raw))

    filtered: list[dict] = []
    for item in items_raw:
        if not isinstance(item, dict):
            continue
        c_bin = _clean_bin(item.get("customerBin"))
        if target_bin and c_bin != target_bin:
            continue
        filtered.append(item)

    results: list[dict] = []
    for idx, item in enumerate(filtered[:cap]):
        rec: dict[str, Any] = {
            "project_id": item.get("projectId"),
            "project_code": item.get("projectCode"),
            "project_name": _ru_text(item.get("projectName")) or str(item.get("constructionObjectName") or "").strip(),
            "location": _ru_text(item.get("location")) or _ru_text(item.get("addressName")),
            "customer_name": _ru_text(item.get("customerName")),
            "customer_bin": _clean_bin(item.get("customerBin")),
            "designer_name": _ru_text(item.get("designerName")),
            "financing_source": _ru_text(item.get("financingSourceName")),
            "stage": _ru_text(item.get("projectStageName")),
            "expertise_count": item.get("qtyComplexExpertiseApplication"),
        }
        if include_details and idx < 3 and item.get("projectId"):
            try:
                ri = _http.post(
                    f"{QPORTAL_API}/projectInfo",
                    json={
                        "projectId": item["projectId"],
                        "projectStageStepId": item.get("projectStageStepId") or "design",
                    },
                    headers=HEADERS,
                    timeout=TIMEOUT,
                    requests_mod=requests,
                )
                if ri.status_code == 200:
                    info = ri.json()
                    apps = info.get("complexExpertiseApplications") or []
                    rec["conclusions"] = [
                        {
                            "expertise_number": a.get("expertiseNumber"),
                            "conclusion_number": a.get("conclusionNumber"),
                            "conclusion_date": a.get("conclusionDate"),
                            "status": _ru_text(a.get("statusName")),
                            "expert_org": _ru_text(a.get("contractPlace")),
                        }
                        for a in apps[:5]
                        if isinstance(a, dict)
                    ]
                    teps = info.get("technicalGroupParameters") or []
                    rec["teps"] = [
                        {
                            "name": _ru_text(t.get("name") or t.get("parameterName")),
                            "value": t.get("recommendedValue") or t.get("declaredValue") or t.get("value"),
                            "unit": _ru_text(t.get("unitName") or t.get("unit")),
                        }
                        for t in teps[:6]
                        if isinstance(t, dict) and (t.get("recommendedValue") or t.get("declaredValue") or t.get("value"))
                    ]
            except Exception:
                pass
        results.append(rec)

    return {
        "query": q,
        "customer": cust,
        "bin": target_bin,
        "total_server": total_server,
        "returned": len(results),
        "items": results,
    }


def search_ecoportal(query: str = "", region: str = "Астана", kind: str = "", limit: int = 10) -> dict:
    """Поиск заявлений о намечаемой деятельности (ЗОНД), скрининга и ОВОС на ecoportal.kz.
    Всегда фильтрует по региону (oblastId), чтобы не загружать 43 МБ общереспубликанского списка.
    Помогает проверить, проходила ли стройка экологические процедуры ДО начала котлована."""
    reg_low = _norm(region or "Астана")
    oblast_id, oblast_name = 57354, "г. Астана"
    for k, pair in _ECOPORTAL_OBLASTS.items():
        if k in reg_low:
            oblast_id, oblast_name = pair
            break

    kind_code = _ECOPORTAL_KINDS.get(_norm(kind), "")
    params: dict[str, Any] = {"oblastId": oblast_id}
    if kind_code:
        params["kindId"] = kind_code

    cache_key = f"eco_{oblast_id}_{kind_code}"
    parsed = _cache_get(cache_key)
    if parsed is None:
        r = _http.get(
            f"{ECOPORTAL_BASE}/Rubric/PublicService/Index",
            params=params,
            headers=HEADERS,
            timeout=45,
            requests_mod=requests,
        )
        r.raise_for_status()
        soup = BeautifulSoup(html_lib.unescape(r.text), "html.parser")
        parsed = []
        for a in soup.select("a[href*='PublicServiceDetails']"):
            href = a.get("href") or ""
            m_id = re.search(r"id=(\d+)", href)
            if not m_id:
                continue
            item_id = m_id.group(1)
            container = a.find_parent("tr") or a.find_parent("div", class_=re.compile("card|item|row|panel", re.I)) or a.parent
            text = " ".join(container.get_text(" ", strip=True).split()) if container else a.get_text(" ", strip=True)
            title = " ".join(a.get_text(" ", strip=True).split())
            if _norm(title) in ("подробнее", "детали", ""):
                m_ent = re.search(r"(?:Осталось кол-во дней:\s*\d+|Срок истек)\s+(.+?)(?:\s+Вид:|\s+Подробнее|$)", text)
                title = m_ent.group(1).strip(" ,") if m_ent else text[:160]
            m_date = re.search(r"\b(\d{2}[./]\d{2}[./]\d{4})\b", text)
            m_reg = re.search(r"\b(\d{11,})\b", text)
            parsed.append({
                "id": item_id,
                "reg_number": m_reg.group(1) if m_reg else "",
                "name": title[:180],
                "summary": text[:280],
                "date": m_date.group(1) if m_date else "",
                "url": f"{ECOPORTAL_BASE}/Rubric/PublicService/PublicServiceDetails?id={item_id}",
            })
        _cache_set(cache_key, parsed)

    if query:
        matched = [x for x in parsed if _text_matches(query, x["summary"], x["name"])]
    else:
        matched = list(parsed)

    cap = max(1, min(int(limit or 10), 30))
    return {
        "query": query,
        "region": oblast_name,
        "oblast_id": oblast_id,
        "total_in_region": len(parsed),
        "matched": len(matched),
        "items": matched[:cap],
    }


def _kgd_quick_check(bin_val: str) -> dict:
    out: dict[str, Any] = {"bin": bin_val}
    try:
        r = _http.get(f"{KGD_OPEN_API}/knp-taxpayer", params={"taxpayerCode": bin_val}, headers=HEADERS, timeout=15, requests_mod=requests)
        if r.status_code == 200 and isinstance(r.json(), list) and r.json():
            rec = r.json()[0]
            tp = str(rec.get("type") or "").upper()
            if tp and tp not in ("UL", "UL_NR", "JURIDICAL"):
                out["taxpayer_found"] = False
                out["note"] = "Номер относится не к юридическому лицу; сведения о частных лицах не выводятся."
                return out
            out["taxpayer_found"] = True
            out["type"] = tp or "UL"
            out["name"] = _ru_text(rec.get("name"))
        else:
            out["taxpayer_found"] = False
    except Exception as exc:
        out["taxpayer_error"] = str(exc)[:140]
    try:
        rf = _http.get(f"{KGD_OPEN_API}/false-deal", params={"iinBin": bin_val}, headers=HEADERS, timeout=15, requests_mod=requests)
        if rf.status_code == 200 and isinstance(rf.json(), list):
            deals = rf.json()
            out["false_deals_count"] = len(deals)
            if deals:
                out["false_deals_sample"] = [
                    {"act_number": d.get("actNumber"), "date": d.get("preparationDate")}
                    for d in deals[:3] if isinstance(d, dict)
                ]
    except Exception as exc:
        out["false_deals_error"] = str(exc)[:140]
    return out


def _looks_like_street_address(address: str, query: str) -> bool:
    addr = str(address or "").strip()
    if not addr:
        return False
    if _norm_alnum(addr) == _norm_alnum(query):
        return False
    if re.search(r"(?i)\b(ул|улица|пр|проспект|мкр|микрорайон|пересечение|уч|участок|кв|дом|зд|шоссе|тракт)\b|\d", addr):
        return True
    return False


def _check_land_egkn(cadastrals: list[str], address: str,
                     coords: list[tuple[Any, Any]] | None = None, query: str = "") -> dict | None:
    cads = [c for c in cadastrals if c]
    pts = [(la, lo) for la, lo in (coords or []) if la and lo]
    if not cads and not address and not pts:
        return None
    land_dir = str(_SOURCES_ROOT / "land")
    if land_dir not in sys.path:
        sys.path.append(land_dir)
    import egkn_gov4c  # type: ignore  # noqa: PLC0415

    for cad in cads[:3]:
        digits = re.sub(r"\D+", "", cad)
        if len(digits) in (11, 12):
            try:
                parcel = egkn_gov4c.get_parcel(digits)
                if parcel:
                    return {"mode": "cadastral", "cadastral": digits, "parcel": parcel}
            except Exception:
                pass
    for la, lo in pts[:3]:
        try:
            f_lat, f_lon = float(la), float(lo)
            parcels = egkn_gov4c.parcels_at(f_lat, f_lon)
            if parcels:
                return {"mode": "coords", "lat": f_lat, "lon": f_lon, "cadastrals": cads, "parcels": parcels[:3]}
        except Exception:
            pass
    if _looks_like_street_address(address, query):
        found = egkn_gov4c.search(address, limit=3)
        return {"mode": "address", "query": address, "found": found}
    return None


def _check_rnu_zakup(bins: list[str]) -> dict | None:
    clean_bins = list(dict.fromkeys(_clean_bin(b) for b in bins if _clean_bin(b)))
    if not clean_bins:
        return None
    proc_dir = str(_SOURCES_ROOT / "procurement")
    if proc_dir not in sys.path:
        sys.path.append(proc_dir)
    import zakup_gov_kz  # type: ignore  # noqa: PLC0415

    exact: list[dict] = []
    for b in clean_bins[:3]:
        res = zakup_gov_kz.list_unreliable_suppliers(query=b, limit=5)
        items = res.get("results") or res.get("result") or []
        for x in items:
            if not isinstance(x, dict):
                continue
            sup = x.get("supplier_organization") if isinstance(x.get("supplier_organization"), dict) else {}
            found_bin = _clean_bin(sup.get("iin_bin") or x.get("supplier_biin") or x.get("iin_bin") or x.get("bin"))
            if found_bin == b:
                exact.append({
                    "bin": found_bin,
                    "name": sup.get("name_ru") or sup.get("name"),
                    "system": (x.get("system") or {}).get("name") if isinstance(x.get("system"), dict) else x.get("system"),
                    "start_date": x.get("start_date"),
                    "end_date": x.get("end_date"),
                })
    return {"checked_bins": clean_bins, "in_rnu": bool(exact), "matches": exact[:5]}


def _check_enbek_hiring(employer_name: str) -> dict | None:
    if not employer_name:
        return None
    eco_dir = str(_SOURCES_ROOT / "economy")
    if eco_dir not in sys.path:
        sys.path.append(eco_dir)
    import enbek  # type: ignore  # noqa: PLC0415

    clean_emp = re.sub(r'(?i)\b(тоо|ао|рк|жк|мжк|ltd|limited|corp\.?)\b|["«»]', " ", employer_name)
    clean_emp = " ".join(clean_emp.split()).strip()
    if len(clean_emp) < 3:
        return None
    res = enbek.search_vacancies(employer=clean_emp, limit=15)
    vacs = res.get("vacancies") or []
    builder_kw = ("инженер", "прораб", "строител", "монолит", "смет", "архитектор", "крановщ", "бетон", "пто", "геодез", "монтаж", "сварщ")
    sales_kw = ("продаж", "менеджер по продаж", "риелтор", "маркетолог", "smm", "колл-центр", "call")
    builders = sum(1 for v in vacs if any(k in _norm(v.get("title")) for k in builder_kw))
    sales = sum(1 for v in vacs if any(k in _norm(v.get("title")) for k in sales_kw))
    return {
        "employer_query": clean_emp,
        "total_ads": res.get("total_ads", 0),
        "sampled": len(vacs),
        "construction_roles": builders,
        "sales_roles": sales,
    }


def _check_krisha_price(city: str, price_per_m2: int) -> dict | None:
    eco_dir = str(_SOURCES_ROOT / "economy")
    if eco_dir not in sys.path:
        sys.path.append(eco_dir)
    import krisha  # type: ignore  # noqa: PLC0415

    trend = krisha.price_per_m2_trend(city=city)
    median = None
    if isinstance(trend, dict):
        median = trend.get("avg") or trend.get("last_price") or trend.get("current_price")
        if median is None:
            pts = trend.get("series") or trend.get("points") or trend.get("data") or []
            if isinstance(pts, list) and pts:
                last = pts[-1]
                if isinstance(last, dict):
                    median = last.get("price_m2") or last.get("price") or last.get("value") or last.get("y")
    if not median or not isinstance(median, (int, float)) or median <= 0:
        return {"city": city, "offered_price_m2": price_per_m2, "market_median_m2": None}
    diff_pct = round((price_per_m2 - float(median)) / float(median) * 100.0, 1)
    return {
        "city": city,
        "offered_price_m2": price_per_m2,
        "market_median_m2": round(float(median)),
        "diff_vs_median_pct": diff_pct,
    }


def _check_domain_age(domain: str) -> dict | None:
    dom = str(domain or "").strip().lower()
    dom = re.sub(r"^https?://", "", dom).split("/")[0]
    if not dom or "." not in dom:
        return None
    w_dir = str(_SOURCES_ROOT / "whois")
    if w_dir not in sys.path:
        sys.path.append(w_dir)
    import nic_kz  # type: ignore  # noqa: PLC0415

    if dom.endswith(".kz"):
        rdap = nic_kz.rdap_kz(dom)
        events = {e.get("eventAction"): e.get("eventDate") for e in (rdap.get("events") or []) if isinstance(e, dict)}
        return {"domain": dom, "registered": events.get("registration"), "last_changed": events.get("last changed")}
    return {"domain": dom, "note": "RDAP проверен только для доменов .kz"}


def _analyze_bin_profile(bin_val: str, role: str = "") -> dict | None:
    """Офлайн-разбор 12-значного БИН юрлица РК: год/месяц регистрации (YYMM), возраст, тип и филиальность."""
    b = _clean_bin(bin_val)
    if not b:
        return None
    yy = int(b[0:2])
    mm = int(b[2:4])
    kind_digit = b[4]
    branch_digit = b[5]
    if kind_digit not in ("4", "5", "6"):
        return {
            "bin": b,
            "role": role,
            "is_legal_entity": False,
            "note": "Формат номера не соответствует БИН юридического лица РК (5-я цифра не 4/5/6).",
        }
    if not (1 <= mm <= 12):
        return {
            "bin": b,
            "role": role,
            "is_legal_entity": False,
            "note": f"Некорректный месяц регистрации в БИН: {mm:02d}.",
        }
    today = dt.date.today()
    cur_yy = today.year % 100
    full_year = (2000 + yy) if yy <= cur_yy else (1900 + yy)
    age_months = max(0, (today.year - full_year) * 12 + (today.month - mm))
    entity_types = {"4": "Юрлицо-резидент РК", "5": "Юрлицо-нерезидент", "6": "ИП(С)"}
    branch_types = {"0": "Головная организация", "1": "Филиал", "2": "Представительство", "3": "Иное"}
    return {
        "bin": b,
        "role": role,
        "is_legal_entity": True,
        "registration_ym": f"{full_year:04d}-{mm:02d}",
        "age_months": age_months,
        "entity_type": entity_types.get(kind_digit, "Неизвестно"),
        "branch_type": branch_types.get(branch_digit, "Иное"),
        "is_young_spv": age_months < 12,
        "is_branch": branch_digit in ("1", "2"),
    }


def _check_kgd_unreliable(bins: list[str], region: str) -> dict | None:
    clean_bins = list(dict.fromkeys(_clean_bin(b) for b in bins if _clean_bin(b)))
    if not clean_bins:
        return None
    comp_dir = str(_SOURCES_ROOT / "companies")
    if comp_dir not in sys.path:
        sys.path.append(comp_dir)
    import kgd  # type: ignore  # noqa: PLC0415

    results: list[dict] = []
    for b in clean_bins[:2]:
        try:
            results.append(kgd.check_unreliable(b, region=region or "Астана"))
        except Exception as exc:
            results.append({"bin": b, "error": str(exc)[:180]})
    return {
        "checked_bins": clean_bins[:2],
        "region": region or "Астана",
        "any_unreliable": any(bool(r.get("is_unreliable")) for r in results if isinstance(r, dict)),
        "companies": results,
    }


def _safe_year_int(val: Any) -> int | None:
    try:
        yr = int(str(val).strip())
        return yr if 1990 <= yr <= 2100 else None
    except (TypeError, ValueError):
        return None


def _check_dfo_financials(bins: list[str]) -> dict | None:
    clean_bins = list(dict.fromkeys(_clean_bin(b) for b in bins if _clean_bin(b)))
    if not clean_bins:
        return None
    comp_dir = str(_SOURCES_ROOT / "companies")
    if comp_dir not in sys.path:
        sys.path.append(comp_dir)
    import dfo_opi  # type: ignore  # noqa: PLC0415

    found: list[dict] = []
    errors: dict[str, str] = {}
    for b in clean_bins[:2]:
        try:
            raw = dfo_opi.get_financials(b)
        except Exception as exc:
            msg = str(exc)[:160]
            if "не найдена" not in msg.lower() and "404" not in msg:
                errors[b] = msg
            continue
        if not isinstance(raw, dict):
            continue
        fin_rows = raw.get("fin") if isinstance(raw.get("fin"), list) else []
        valid_years = [
            (yr_i, x) for x in fin_rows
            if isinstance(x, dict) and (yr_i := _safe_year_int(x.get("year"))) is not None
        ]
        valid_years.sort(key=lambda pair: pair[0])
        latest = valid_years[-1][1] if valid_years else None
        latest_yr = valid_years[-1][0] if valid_years else None
        found.append({
            "bin": b,
            "name": raw.get("name") or raw.get("orgName"),
            "oked": raw.get("oked") or raw.get("okedName"),
            "years_count": len(valid_years),
            "latest_year": latest_yr,
            "revenue_kzt_k": latest.get("revenue") if latest else None,
            "net_profit_kzt_k": latest.get("net") if latest else None,
            "assets_kzt_k": latest.get("assets") if latest else None,
            "debt_kzt_k": latest.get("debt") if latest else None,
            "equity_kzt_k": latest.get("equity") if latest else None,
            "taxes_kzt_k": latest.get("taxes") if latest else None,
            "employees": latest.get("employees") if latest else None,
            "url": raw.get("url"),
        })
    out: dict[str, Any] = {"checked_bins": clean_bins[:2], "found_count": len(found), "companies": found}
    if errors:
        out["errors"] = errors
    return out


def _resolve_gask_agencies(city: str) -> tuple[str, ...]:
    """Подбирает slug УГАСК и акимата на gov.kz по городу/области без ложных совпадений по 'ско'."""
    reg_low = _norm(city)
    if not reg_low:
        return ("astana-kkgs", "astana", "almaty-ugask")
    # Сначала проверяем более длинные ключи; для коротких аббревиатур (вко/зко/ско) требуем границы слова.
    for k, slugs in sorted(_GASK_AGENCIES.items(), key=lambda kv: -len(kv[0])):
        if len(k) <= 4:
            if re.search(rf"(?<![а-яәіңғүұқөһa-z0-9]){re.escape(k)}(?![а-яәіңғүұқөһa-z0-9])", reg_low):
                return slugs
        elif k in reg_low:
            return slugs
    return ("astana-kkgs", "astana", "almaty-ugask")


def _check_govkz_gask_mentions(query: str, developer_name: str, city: str) -> dict | None:
    raw_candidates = [query, developer_name]
    terms: list[str] = []
    for raw in raw_candidates:
        s = str(raw or "").strip()
        if not s or _clean_bin(s) == s:
            continue
        cleaned = _clean_search_query(s)
        if len(cleaned) >= 4 and cleaned not in terms:
            terms.append(cleaned)
    if not terms:
        return None
    law_dir = str(_SOURCES_ROOT / "law")
    if law_dir not in sys.path:
        sys.path.append(law_dir)
    import gov_kz  # type: ignore  # noqa: PLC0415

    agencies = _resolve_gask_agencies(city)

    matches: list[dict] = []
    seen_ids: set[str] = set()
    errors: list[str] = []
    for slug in agencies[:2]:
        for term in terms[:2]:
            try:
                res = gov_kz.search_news(agency=slug, query=term, limit=6)
                items = res.get("items") if isinstance(res, dict) else (res if isinstance(res, list) else [])
            except Exception as exc:
                errors.append(f"{slug}({term}): {str(exc)[:100]}")
                continue
            for it in items or []:
                if not isinstance(it, dict):
                    continue
                nid = str(it.get("id") or "")
                title = str(it.get("title") or "").strip()
                snippet = str(it.get("short_description") or it.get("description") or "").strip()
                combined = f"{title} {snippet}"
                if not _text_matches(term, combined):
                    continue
                comb_low = _norm(combined)
                risk_hits = [kw for kw in _GASK_RISK_KEYWORDS if kw in comb_low]
                if not risk_hits:
                    continue
                if nid and nid in seen_ids:
                    continue
                if nid:
                    seen_ids.add(nid)
                matches.append({
                    "agency": slug,
                    "id": nid,
                    "date": it.get("created_date") or it.get("date"),
                    "title": title[:180],
                    "risk_keywords": risk_hits[:4],
                    "url": it.get("url") or (f"https://www.gov.kz/memleket/entities/{slug}/press/news/details/{nid}?lang=ru" if nid else None),
                })
    out: dict[str, Any] = {"agencies": list(agencies[:2]), "queries": terms[:2], "hits": len(matches), "items": matches[:8]}
    if errors:
        out["errors"] = errors
    return out


def _is_aifc_active(status: Any) -> bool:
    s = _norm(status)
    if not s:
        return True
    return not any(bad in s for bad in _AIFC_INACTIVE_STATUSES)


def _check_corporate_footprint(bins: list[str], developer_name: str = "") -> dict | None:
    """Корпоративный след застройщика: строгое совпадение по БИН (zakup/eqazyna/AIFC)
    и поиск по подтвержденному юридическому названию застройщика (KASE/AIFC)."""
    clean_bins = list(dict.fromkeys(_clean_bin(b) for b in bins if _clean_bin(b)))
    dev_clean = ""
    if developer_name and _clean_bin(developer_name) != str(developer_name).strip():
        cand = _clean_search_query(developer_name)
        # Для текстового поиска на KASE/МФЦА требуем минимум 2 токена или длинное уникальное имя (>= 6 симв.),
        # чтобы однословные названия вроде "Астана" не матчили "Эйр Астана".
        toks = _norm_alnum(cand).split()
        if len(toks) >= 2 or (len(toks) == 1 and len(toks[0]) >= 6 and toks[0] not in ("астана", "алматы", "шымкент", "казахстан", "строитель", "инвест")):
            dev_clean = cand
    if not clean_bins and not dev_clean:
        return None
    for folder in ("companies", "procurement"):
        p = str(_SOURCES_ROOT / folder)
        if p not in sys.path:
            sys.path.append(p)
    import aifc_aix  # type: ignore  # noqa: PLC0415
    import eqazyna  # type: ignore  # noqa: PLC0415
    import kase  # type: ignore  # noqa: PLC0415
    import zakup_gov_kz  # type: ignore  # noqa: PLC0415

    gov_contracts: list[dict] = []
    state_orgs: list[dict] = []
    aifc_matches: list[dict] = []
    kase_matches: list[dict] = []
    errors: dict[str, str] = {}

    for b in clean_bins[:2]:
        try:
            c_res = zakup_gov_kz.search_contracts(organization=b, role="supplier", limit=1)
            if isinstance(c_res, dict):
                resolved_org = c_res.get("organization") if isinstance(c_res.get("organization"), dict) else {}
                resolved_bin = _clean_bin(resolved_org.get("iin_bin") or resolved_org.get("bin"))
                cnt = int(c_res.get("count") or 0)
                if cnt > 0 and resolved_bin == b:
                    gov_contracts.append({"bin": b, "supplier_contracts_count": cnt})
        except Exception as exc:
            msg = str(exc)[:140]
            if "не найдена" not in msg.lower():
                errors[f"zakup_contracts:{b}"] = msg
        try:
            s_res = eqazyna.find_state_org(b, limit=2)
            for item in (s_res or []):
                if isinstance(item, dict) and _clean_bin(item.get("bin")) == b:
                    state_orgs.append({"bin": b, "name": item.get("name"), "status": item.get("status"), "url": item.get("url")})
        except Exception as exc:
            errors[f"eqazyna:{b}"] = str(exc)[:140]
        try:
            a_res = aifc_aix.find_aifc_company(b, limit=3)
            for item in (a_res or []):
                if isinstance(item, dict) and _clean_bin(item.get("bin")) == b:
                    aifc_matches.append({
                        "bin": b,
                        "name": item.get("name"),
                        "status": item.get("status"),
                        "active": _is_aifc_active(item.get("status")),
                        "url": item.get("url"),
                    })
        except Exception as exc:
            errors[f"aifc:{b}"] = str(exc)[:140]

    if dev_clean:
        try:
            k_res = kase.find_issuer(dev_clean)
            for item in (k_res or [])[:3]:
                if isinstance(item, dict) and _text_matches(dev_clean, item.get("name"), item.get("short_name"), item.get("code")):
                    kase_matches.append({"code": item.get("code"), "name": item.get("name") or item.get("short_name")})
        except Exception as exc:
            errors["kase"] = str(exc)[:140]
        if not aifc_matches and not clean_bins:
            try:
                a_res = aifc_aix.find_aifc_company(dev_clean, limit=3)
                for item in (a_res or []):
                    if isinstance(item, dict) and _text_matches(dev_clean, item.get("name")):
                        aifc_matches.append({
                            "bin": item.get("bin"),
                            "name": item.get("name"),
                            "status": item.get("status"),
                            "active": _is_aifc_active(item.get("status")),
                            "url": item.get("url"),
                        })
            except Exception as exc:
                errors["aifc_name"] = str(exc)[:140]

    out: dict[str, Any] = {
        "gov_contracts_supplier": gov_contracts,
        "state_participation_eqazyna": state_orgs,
        "aifc_registry": aifc_matches[:5],
        "kase_issuers": kase_matches[:5],
    }
    if errors:
        out["errors"] = errors
    return out


def _compute_risk_score(
    in_white: bool,
    red_flags: list[str],
    yellow_flags: list[str],
    green_signals: list[str],
    has_approved_expertise: bool,
    has_eco: bool,
) -> tuple[int, dict[str, Any]]:
    base = 25 if in_white else (50 if (has_approved_expertise or has_eco) else 65)
    red_pts = min(60, len(red_flags) * 28)
    yellow_pts = min(25, len(yellow_flags) * 8)
    green_pts = -min(25, len(green_signals) * 4)
    raw = base + red_pts + yellow_pts + green_pts
    red_floor_applied = bool(red_flags and raw < 70)
    if red_floor_applied:
        raw = 70
    score = max(0, min(100, raw))
    return score, {
        "base": base,
        "red_flags_penalty": red_pts,
        "yellow_flags_penalty": yellow_pts,
        "green_signals_bonus": green_pts,
        "red_floor_applied": red_floor_applied,
    }


def _classify_probe_status(val: Any) -> str:
    """Честно классифицирует результат проверки для checks_summary: skipped | error | partial | ok."""
    if val is None:
        return "skipped"
    if isinstance(val, dict):
        if val.get("error"):
            return "error"
        # Проверка для _kgd_quick_check
        if "taxpayer_error" in val or "false_deals_error" in val:
            if "taxpayer_error" in val and "false_deals_error" in val:
                return "error"
            return "partial"
        # Проверка для списков companies (например kgd / kgd_unreliable)
        comps = val.get("companies")
        if isinstance(comps, list) and comps:
            statuses = [_classify_probe_status(c) for c in comps]
            if all(s == "error" for s in statuses):
                return "error"
            if any(s in ("error", "partial") for s in statuses):
                return "partial"
        errs = val.get("errors")
        if errs:
            # Проверяем, есть ли хоть какие-то успешные данные рядом с errors
            has_ok_data = bool(
                val.get("checked_categories")
                or val.get("found_count")
                or val.get("hits")
                or val.get("gov_contracts_supplier")
                or val.get("state_participation_eqazyna")
                or val.get("aifc_registry")
                or val.get("kase_issuers")
                or val.get("republic_blacklist_art12_1")
                or val.get("homeportal_illegal_objects")
                or val.get("khc_warranty_cases")
                or val.get("akimat_blacklists_govkz")
            )
            if isinstance(errs, dict) and "checked_categories" in val and not val.get("checked_categories"):
                return "error"
            if isinstance(errs, dict) and "blacklist" in errs and "illegal" in errs and not has_ok_data:
                return "error"
            return "partial" if has_ok_data or ("total_hits" in val) else "error"
    return "ok"


def audit_developer(query: str = "", bin_number: str = "", address: str = "",
                    city: str = "Астана", price_per_m2: int | None = None,
                    domain: str = "", include_kgd_registries: bool = True) -> dict:
    """Сквозной OSINT-аудит застройщика и ЖК за 1 вызов (светофор рисков + риск-скор 0..100).
    query: название ЖК или застройщика (префиксы 'ЖК'/'ТОО' и кавычки очищаются автоматически).
    bin_number: 12-значный БИН (опционально, если известен).
    address: реальный уличный адрес с улицей/домом, если известен (не дублируйте сюда название ЖК).
    city: город/регион (по умолчанию 'Астана').
    price_per_m2: предлагаемая цена за 1 м2 в тенге (опционально, для сверки с медианой Krisha).
    domain: сайт ЖК/застройщика (опционально, для проверки возраста домена .kz).
    include_kgd_registries: проверять ли 5 открытых реестров неблагонадежных КГД (банкроты, бездействующие,
    лжепредприятия, налоговые долги, отсутствие по адресу; кэшируются на диске на 24 часа).
    Объединяет: белый реестр и темпы СМР homeportal.kz (плюс проверку участников стройки и совпадения
    технадзора), 4 черных списка (ст. 12-1, незаконные ЖК, гарантийные случаи КЖК, акиматы Астаны/Алматы/Шымкента),
    мониторинг новостей ГАСК на gov.kz, госэкспертизу ПСД qportal.kz, ОВОС ecoportal.kz, офлайн-профиль БИН
    (возраст компании и филиальность), КГД (БИН, фиктивные сделки, 5 реестров неблагонадежных), финотчетность ДФО,
    землю ЕГКН, РНУ и госконтракты zakup.gov.kz, KASE, МФЦА, e-Qazyna, вакансии enbek.kz, Krisha и WHOIS .kz."""
    q = str(query or "").strip()
    target_bin = _clean_bin(bin_number) or _clean_bin(q)
    if not q and not target_bin and not address:
        raise ValueError("Укажите название ЖК/застройщика (query), БИН (bin_number) или адрес (address)")

    red_flags: list[str] = []
    yellow_flags: list[str] = []
    green_signals: list[str] = []

    def _safe(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:
            return {"error": str(exc)[:200]}

    def _run_hp_search():
        res = search_projects(query=q or target_bin, region=city, limit=5)
        if res["total"] == 0 and city:
            res = search_projects(query=q or target_bin, region="", limit=5)
        return res

    # Фаза 1: параллельно запрашиваем независимые источники
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        f_bl = pool.submit(_safe, check_blacklists, query=q, bin_number=target_bin, region=city)
        f_hp = pool.submit(_safe, _run_hp_search)
        f_eco = pool.submit(_safe, search_ecoportal, query=q, region=city, limit=5)
        f_price = pool.submit(_safe, _check_krisha_price, city, int(price_per_m2)) if (price_per_m2 and price_per_m2 > 0) else None
        f_dom = pool.submit(_safe, _check_domain_age, domain) if domain else None

        blacklists = f_bl.result()
        hp_search = f_hp.result()
        eco_res = f_eco.result()
        price_res = f_price.result() if f_price else None
        domain_res = f_dom.result() if f_dom else None

    if isinstance(blacklists, dict) and not blacklists.get("error"):
        if blacklists.get("republic_blacklist_art12_1"):
            red_flags.append(
                f"Найдено совпадение в Республиканском реестре недобросовестных застройщиков ст. 12-1 "
                f"(запрет на привлечение средств дольщиков на 3 года): {len(blacklists['republic_blacklist_art12_1'])}."
            )
        if blacklists.get("homeportal_illegal_objects"):
            red_flags.append(
                f"Найдено совпадение в списке незаконных/проблемных ЖК на homeportal.kz: "
                f"{len(blacklists['homeportal_illegal_objects'])}."
            )
        if blacklists.get("khc_warranty_cases"):
            red_flags.append(
                f"Зафиксирован 'Гарантийный случай' в КЖК (срыв строительства): {len(blacklists['khc_warranty_cases'])}."
            )
        if blacklists.get("akimat_blacklists_govkz"):
            red_flags.append(
                f"Упомянут в официальном черном списке ЖК акимата на gov.kz: {len(blacklists['akimat_blacklists_govkz'])}."
            )
        if blacklists.get("total_hits", 0) == 0:
            green_signals.append("Не найден в 4 открытых стоп-листах (реестр ст. 12-1, незаконные ЖК, гарантийные случаи КЖК, списки акиматов).")

    hp_details: list[dict] = []
    cadastrals_from_hp: list[str] = []
    coords_from_hp: list[tuple[Any, Any]] = []
    company_bins: list[str] = []
    supervision_bins: list[str] = []
    participant_roles: dict[str, str] = {}
    developer_name_found = ""
    effective_city = city
    hp_items = (hp_search.get("items") or []) if isinstance(hp_search, dict) else []
    first_item = hp_items[0] if hp_items else None
    if hp_items:
        developer_name_found = first_item.get("developer_name") or first_item.get("authorized_name") or ""
        if first_item.get("region"):
            effective_city = str(first_item["region"])
        # Приоритет БИН: сначала застройщик и SPV главного объекта, затем остальные очереди
        for it in hp_items[:5]:
            for role_key, b_cand in (("developer", it.get("developer_bin")), ("authorized_spv", it.get("authorized_bin"))):
                b_clean = _clean_bin(b_cand)
                if b_clean:
                    if b_clean not in company_bins:
                        company_bins.append(b_clean)
                    participant_roles.setdefault(b_clean, role_key)
            if it.get("latitude") and it.get("longitude"):
                coords_from_hp.append((it.get("latitude"), it.get("longitude")))
        if target_bin and target_bin not in company_bins:
            company_bins.insert(0, target_bin)
            participant_roles.setdefault(target_bin, "target")
        elif not target_bin and company_bins:
            target_bin = company_bins[0]
        green_signals.append(
            f"Найден в белом реестре homeportal.kz: {first_item['name']} ({first_item['authority']}, "
            f"всего объектов/очередей по запросу: {hp_search['total']})."
        )
        # Параллельно забираем полные карточки и ход СМР для ВСЕХ найденных пятен/очередей (до 5)
        ids_to_fetch = [it["id"] for it in hp_items[:5] if it.get("id")]
        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as dpool:
            hp_details = [
                d for d in dpool.map(lambda oid: _safe(get_project, oid, include_reports=True), ids_to_fetch)
                if isinstance(d, dict) and not d.get("error")
            ]
        total_blocks = 0
        supervision_conflict_found = False
        for det in hp_details:
            b_name = (det.get("basic") or {}).get("name") or f"id={det.get('id')}"
            comps = det.get("companies") or {}
            dev_b = _clean_bin((comps.get("developer") or {}).get("bin"))
            spv_b = _clean_bin((comps.get("authorized_spv") or {}).get("bin"))
            for sup_role in ("author_supervision", "tech_supervision"):
                sup_b = _clean_bin((comps.get(sup_role) or {}).get("bin"))
                if sup_b:
                    if sup_b not in supervision_bins and sup_b not in company_bins:
                        supervision_bins.append(sup_b)
                    participant_roles.setdefault(sup_b, sup_role)
                    if sup_b in (dev_b, spv_b) and not supervision_conflict_found:
                        supervision_conflict_found = True
                        yellow_flags.append(
                            f"Совпадение БИН ({sup_b}) между застройщиком/SPV и надзором ({sup_role}) по {b_name}: "
                            "проверьте независимость технического/авторского надзора."
                        )
            loc = det.get("location") or {}
            cad = loc.get("cadastral_number") or ""
            if cad and cad not in cadastrals_from_hp:
                cadastrals_from_hp.append(cad)
            if loc.get("latitude") and loc.get("longitude"):
                pt = (loc.get("latitude"), loc.get("longitude"))
                if pt not in coords_from_hp:
                    coords_from_hp.append(pt)
            total_blocks += len(det.get("blocks") or [])
            prog = det.get("progress")
            if prog and prog.get("construction_delay_days") is not None:
                try:
                    delay = int(str(prog["construction_delay_days"]).strip())
                except ValueError:
                    delay = 0
                abs_delay = abs(delay) if delay < 0 else (delay if delay > 0 else 0)
                if delay < -150:
                    red_flags.append(
                        f"Критическое отставание СМР по {b_name} (отчет КЖК {prog['report_date']}): {delay} дней "
                        f"(факт {prog.get('actual_cmr_percent')}% при плане {prog.get('planned_cmr_percent')}%, "
                        "сверх лимита 5 месяцев по поправкам 2026 года)."
                    )
                elif delay < -30:
                    yellow_flags.append(
                        f"Отставание СМР по {b_name} (отчет КЖК {prog['report_date']}): {delay} дней "
                        f"(факт {prog.get('actual_cmr_percent')}% при плане {prog.get('planned_cmr_percent')}%)."
                    )
                elif abs_delay <= 30:
                    green_signals.append(f"Сроки СМР по {b_name} в норме (отклонение {delay} дней).")
        if total_blocks or len(hp_details) > 1:
            yellow_flags.append(
                f"Найдено очередей/карточек ЖК: {len(hp_details)} (блоков/пятен: {total_blocks}): "
                "обязательно сверьте, что ваша очередь и блок совпадают с разрешением и гарантией."
            )
    else:
        if target_bin:
            company_bins.append(target_bin)
            participant_roles[target_bin] = "target"
        if isinstance(hp_search, dict) and not hp_search.get("error"):
            yellow_flags.append(
                "Объект/застройщик не найден в белом реестре homeportal.kz (нет видимой гарантии КЖК, участия БВУ или разрешения МИО)."
            )

    # Офлайн-профиль всех найденных БИН и отсев не-юрлиц (ПДн физлиц не запрашиваем во внешних API)
    all_profile_bins = list(dict.fromkeys(company_bins[:3] + supervision_bins[:2]))
    bin_profiles = [
        p for p in (_analyze_bin_profile(b, role=participant_roles.get(b, "")) for b in all_profile_bins)
        if p is not None
    ]
    legal_bin_set = {bp["bin"] for bp in bin_profiles if bp.get("is_legal_entity")}
    legal_company_bins = [b for b in company_bins if b in legal_bin_set]
    legal_supervision_bins = [b for b in supervision_bins if b in legal_bin_set]

    for bp in bin_profiles:
        if not bp.get("is_legal_entity"):
            continue
        role_label = bp.get("role") or "юрлицо"
        if bp.get("is_branch") and bp["bin"] in legal_company_bins:
            yellow_flags.append(
                f"БИН {bp['bin']} ({role_label}) относится к категории '{bp['branch_type']}': "
                "проверьте полномочия и головную организацию."
            )
        if bp.get("is_young_spv") and not first_item and bp["bin"] in legal_company_bins:
            yellow_flags.append(
                f"Молодое юрлицо БИН {bp['bin']} (регистрация {bp['registration_ym']}, возраст {bp['age_months']} мес.) "
                "при отсутствии видимой гарантии КЖК."
            )
        elif (bp.get("age_months") or 0) >= 60 and bp.get("role") in ("developer", "target", "authorized_spv"):
            green_signals.append(
                f"БИН {bp['bin']} ({role_label}) зарегистрирован {bp['registration_ym']} (возраст > 5 лет)."
            )

    def _run_qportal():
        q_text = _clean_search_query(q) if (q and _clean_bin(q) != q.strip()) else ""
        res = None
        if q_text:
            res = search_expertise(query=q_text, limit=5, include_details=True)
        if (not res or res.get("returned", 0) == 0) and developer_name_found:
            res = search_expertise(customer=developer_name_found, limit=5, include_details=True)
        if (not res or res.get("returned", 0) == 0) and legal_company_bins:
            res = search_expertise(bin_number=legal_company_bins[0], limit=5, include_details=True)
        return res or {"returned": 0, "items": []}

    # Фаза 2: параллельно запускаем проверки только для БИН застройщика/SPV (надзор отдельно)
    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
        f_qp = pool.submit(_safe, _run_qportal)
        f_kgd = [pool.submit(_safe, _kgd_quick_check, b) for b in legal_company_bins[:2]]
        f_kgd_unrel = pool.submit(_safe, _check_kgd_unreliable, legal_company_bins[:2], effective_city) if (include_kgd_registries and legal_company_bins) else None
        f_dfo = pool.submit(_safe, _check_dfo_financials, legal_company_bins[:2]) if legal_company_bins else None
        f_land = pool.submit(_safe, _check_land_egkn, cadastrals_from_hp, address, coords_from_hp, q)
        f_rnu = pool.submit(_safe, _check_rnu_zakup, legal_company_bins[:2]) if legal_company_bins else None
        f_sup_rnu = pool.submit(_safe, _check_rnu_zakup, legal_supervision_bins[:2]) if legal_supervision_bins else None
        f_enbek = pool.submit(_safe, _check_enbek_hiring, developer_name_found or (q if not target_bin else ""))
        f_gask = pool.submit(_safe, _check_govkz_gask_mentions, q, developer_name_found, effective_city)
        f_corp = pool.submit(_safe, _check_corporate_footprint, legal_company_bins[:2], developer_name_found)

        qportal_res = f_qp.result()
        kgd_checks = [f.result() for f in f_kgd]
        kgd_res = kgd_checks[0] if len(kgd_checks) == 1 else ({"companies": kgd_checks} if kgd_checks else None)
        kgd_unrel_res = f_kgd_unrel.result() if f_kgd_unrel else None
        dfo_res = f_dfo.result() if f_dfo else None
        land_res = f_land.result()
        rnu_res = f_rnu.result() if f_rnu else None
        sup_rnu_res = f_sup_rnu.result() if f_sup_rnu else None
        enbek_res = f_enbek.result()
        gask_res = f_gask.result()
        corp_res = f_corp.result()

    has_approved_expertise = False
    if isinstance(qportal_res, dict) and not qportal_res.get("error"):
        for it in qportal_res.get("items") or []:
            for c in it.get("conclusions") or []:
                if "одобрен" in _norm(c.get("status")):
                    has_approved_expertise = True
        if has_approved_expertise:
            green_signals.append(f"Найдено положительное заключение комплексной госэкспертизы на qportal.kz ({qportal_res['returned']} проектов).")
        elif qportal_res.get("returned", 0) > 0:
            yellow_flags.append(f"На qportal.kz найдены проекты ({qportal_res['returned']}), но без подтвержденного статуса 'Одобрен'.")

    if isinstance(eco_res, dict) and not eco_res.get("error") and eco_res.get("matched", 0) > 0:
        green_signals.append(f"Найден цифровой след на ecoportal.kz (ЗОНД/ОВОС): {eco_res['matched']} записей.")

    for kres in kgd_checks:
        if not isinstance(kres, dict) or kres.get("error"):
            continue
        kb = kres.get("bin")
        if kres.get("taxpayer_found"):
            green_signals.append(f"БИН {kb} подтвержден в КГД: {kres.get('name')}.")
        elif kres.get("taxpayer_found") is False:
            red_flags.append(f"БИН {kb} не найден в открытом справочнике КГД.")
        if kres.get("false_deals_count", 0) > 0:
            red_flags.append(f"КГД ({kb}): найдены сделки без фактического выполнения работ ({kres['false_deals_count']}).")

    if isinstance(kgd_unrel_res, dict) and not kgd_unrel_res.get("error"):
        for comp_u in kgd_unrel_res.get("companies") or []:
            if not isinstance(comp_u, dict) or comp_u.get("error"):
                continue
            ub = comp_u.get("bin")
            matches_u = comp_u.get("matches") or []
            if matches_u:
                crit = [m for m in matches_u if m.get("category") in _KGD_CRITICAL_CATEGORIES]
                overdue = [m for m in matches_u if m.get("category") not in _KGD_CRITICAL_CATEGORIES]
                if crit:
                    cats = ", ".join(sorted({str(m.get("category")) for m in crit}))
                    red_flags.append(f"КГД ({ub}): числится в критических реестрах неблагонадежных ({cats}).")
                if overdue:
                    cats = ", ".join(sorted({str(m.get("category")) for m in overdue}))
                    yellow_flags.append(f"КГД ({ub}): найдена налоговая задолженность в реестрах ({cats}).")

    if isinstance(dfo_res, dict) and not dfo_res.get("error"):
        for dcomp in dfo_res.get("companies") or []:
            db = dcomp.get("bin")
            yr = dcomp.get("latest_year")
            rev = dcomp.get("revenue_kzt_k")
            net = dcomp.get("net_profit_kzt_k")
            eq = dcomp.get("equity_kzt_k")
            if isinstance(eq, (int, float)) and eq < 0:
                yellow_flags.append(f"ДФО ({db}, {yr}): отрицательный собственный капитал ({eq:,} тыс. тг).")
            elif isinstance(net, (int, float)) and net < 0:
                yellow_flags.append(f"ДФО ({db}, {yr}): зафиксирован чистый убыток ({net:,} тыс. тг).")
            elif yr is not None:
                metric_parts = []
                if rev is not None:
                    metric_parts.append(f"выручка {rev:,} тыс. тг" if isinstance(rev, (int, float)) else f"выручка {rev}")
                if net is not None:
                    metric_parts.append(f"чистая прибыль {net:,} тыс. тг" if isinstance(net, (int, float)) else f"чистая прибыль {net}")
                if dcomp.get("employees") is not None:
                    metric_parts.append(f"штат {dcomp['employees']}")
                detail_str = f" ({', '.join(metric_parts)})" if metric_parts else ""
                green_signals.append(f"ДФО ({db}, {yr}): открытая финотчетность{detail_str}.")

    if isinstance(gask_res, dict) and not gask_res.get("error") and gask_res.get("hits", 0) > 0:
        first_g = gask_res["items"][0]
        yellow_flags.append(
            f"gov.kz ({first_g.get('agency')}): найдены официальные новости с риск-маркерами ({gask_res['hits']} шт., "
            f"например: '{first_g.get('title')}')."
        )

    if isinstance(corp_res, dict) and not corp_res.get("error"):
        if corp_res.get("gov_contracts_supplier"):
            tot_c = sum(x.get("supplier_contracts_count", 0) for x in corp_res["gov_contracts_supplier"])
            green_signals.append(f"zakup.gov.kz: опыт исполнения госконтрактов как поставщик ({tot_c} записей).")
        if corp_res.get("kase_issuers"):
            codes = ", ".join(str(x.get("code") or x.get("name")) for x in corp_res["kase_issuers"][:3])
            green_signals.append(f"KASE: найден публичный эмитент ({codes}), дополнительное раскрытие отчетности.")
        active_aifc = [x for x in (corp_res.get("aifc_registry") or []) if x.get("active", True)]
        inactive_aifc = [x for x in (corp_res.get("aifc_registry") or []) if not x.get("active", True)]
        if active_aifc:
            green_signals.append(f"МФЦА (AIFC): действующая компания в публичном реестре AFSA ({len(active_aifc)}).")
        if inactive_aifc:
            yellow_flags.append(f"МФЦА (AIFC): в реестре AFSA найден неактивный/ликвидированный статус ({inactive_aifc[0].get('status')}).")
        if corp_res.get("state_participation_eqazyna"):
            green_signals.append(f"e-Qazyna: зафиксировано госучастие ({len(corp_res['state_participation_eqazyna'])}).")

    if isinstance(land_res, dict) and not land_res.get("error"):
        land_text = _norm(str(land_res))
        if any(bad in land_text for bad in ("ижс", "индивидуального жилищного", "дачн", "личного подсобного", "крестьянск")):
            red_flags.append("ЕГКН: целевое назначение участка указывает на ИЖС/дачу/ЛПХ (высокий риск сноса при строительстве МЖК!).")
        elif any(ok in land_text for ok in ("многоквартирн", "мжк", "жилого комплекса", "жилой дом", "квартал", "жилищн")):
            green_signals.append("ЕГКН: участок найден, целевое назначение соответствует жилой застройке.")

    if isinstance(rnu_res, dict) and not rnu_res.get("error") and rnu_res.get("in_rnu"):
        red_flags.append(f"БИН застройщика/SPV числится в Реестре недобросовестных поставщиков zakup.gov.kz: {rnu_res['matches']}.")

    if isinstance(sup_rnu_res, dict) and not sup_rnu_res.get("error") and sup_rnu_res.get("in_rnu"):
        yellow_flags.append(
            f"Организация надзора (авторский/технадзор) числится в РНУ zakup.gov.kz: {sup_rnu_res['matches']}."
        )

    if isinstance(enbek_res, dict) and not enbek_res.get("error") and enbek_res.get("total_ads", 0) > 0:
        if enbek_res.get("construction_roles", 0) > 0:
            green_signals.append(
                f"enbek.kz: активный найм строительного персонала ({enbek_res['construction_roles']} из {enbek_res['sampled']} вакансий)."
            )
        elif enbek_res.get("sales_roles", 0) > 0 and enbek_res.get("construction_roles", 0) == 0:
            yellow_flags.append(
                f"enbek.kz: компания нанимает продажников ({enbek_res['sales_roles']}), строительных вакансий нет."
            )

    if isinstance(price_res, dict) and not price_res.get("error"):
        diff = price_res.get("diff_vs_median_pct")
        if diff is not None:
            in_white_tmp = bool(first_item)
            if diff <= -30.0 and not in_white_tmp:
                red_flags.append(
                    f"Цена {price_per_m2:,} тг/м2 ниже медианы {city} на {abs(diff)}% при отсутствии разрешения на homeportal.kz (классический риск долгостроя)."
                )
            elif diff <= -20.0 and not in_white_tmp:
                yellow_flags.append(
                    f"Существенный дисконт {abs(diff)}% к медиане {city} без видимой гарантии КЖК: требуется усиленная проверка документов."
                )

    # Итоговый светофор и числовой риск-скор
    in_white = bool(first_item)
    has_eco = bool(isinstance(eco_res, dict) and not eco_res.get("error") and eco_res.get("matched", 0) > 0)
    has_delay_yellow = any("отставание" in f.lower() for f in yellow_flags)
    serious_yellows = [
        f for f in yellow_flags
        if not f.startswith("Найдено очередей/карточек ЖК:")
    ]
    if red_flags:
        verdict = "RED_CRITICAL"
    elif in_white and not serious_yellows:
        verdict = "GREEN_VERIFIED"
    elif in_white and has_delay_yellow:
        verdict = "YELLOW_LEGAL_WITH_DELAY"
    elif in_white:
        verdict = "YELLOW_LEGAL_WITH_WARNINGS"
    elif has_approved_expertise or has_eco:
        verdict = "YELLOW_EARLY_STAGE"
    else:
        verdict = "ORANGE_HIGH_RISK"

    risk_score, score_breakdown = _compute_risk_score(
        in_white=in_white,
        red_flags=red_flags,
        yellow_flags=yellow_flags,
        green_signals=green_signals,
        has_approved_expertise=has_approved_expertise,
        has_eco=has_eco,
    )

    # Карта покрытия проверок (честно учитывает вложенные ошибки: ok / partial / error / skipped)
    probe_map = {
        "homeportal": hp_search,
        "blacklists": blacklists,
        "qportal_expertise": qportal_res,
        "ecoportal": eco_res,
        "bin_profiles": bin_profiles or None,
        "kgd_basic": kgd_res,
        "kgd_unreliable": kgd_unrel_res,
        "dfo_financials": dfo_res,
        "gask_news": gask_res,
        "corporate_footprint": corp_res,
        "egkn_land": land_res,
        "zakup_rnu": rnu_res,
        "supervision_rnu": sup_rnu_res,
        "enbek_hiring": enbek_res,
        "krisha_price": price_res,
        "domain": domain_res,
    }
    checks_ok: list[str] = []
    checks_partial: list[str] = []
    checks_error: list[str] = []
    checks_skipped: list[str] = []
    for k_name, val in probe_map.items():
        st = _classify_probe_status(val)
        if st == "skipped":
            checks_skipped.append(k_name)
        elif st == "error":
            checks_error.append(k_name)
        elif st == "partial":
            checks_partial.append(k_name)
        else:
            checks_ok.append(k_name)
    attempted = len(checks_ok) + len(checks_partial) + len(checks_error)
    weighted_ok = len(checks_ok) + 0.5 * len(checks_partial)
    checks_summary = {
        "ok": checks_ok,
        "partial": checks_partial,
        "error": checks_error,
        "skipped": checks_skipped,
        "coverage_pct": round(100.0 * weighted_ok / attempted, 1) if attempted else 0.0,
    }

    manual_checks = [
        "Судебные дела (иски ГАСК о сносе, подрядчиков и дольщиков): https://portal-sot.kz (вход через ЭЦП/eGov Mobile).",
        "Аресты счетов и исполнительные производства ЧСИ по БИН: https://aisoip.adilet.gov.kz/debtors (защищено Turnstile).",
        "Лицензия СМР I или II категории у генподрядчика: https://elicense.kz (защищено капчей).",
        "В офисе продаж запросите: справку об отсутствии залога/обременений на землю (Ф-2), АПЗ, техусловия на тепло/воду/свет, талон уведомления ГАСК о начале СМР.",
        "Сверьте БИН компании в договоре, номер вашей очереди/блока и убедитесь, что подписывается именно зарегистрированный в Казреестре ДДУ с безналичной оплатой через банк.",
    ]

    return {
        "verdict": verdict,
        "risk_score": risk_score,
        "score_breakdown": score_breakdown,
        "checks_summary": checks_summary,
        "target": {"query": q, "bin": target_bin, "city": city, "address": address},
        "red_flags": red_flags,
        "yellow_flags": yellow_flags,
        "green_signals": green_signals,
        "manual_checks": manual_checks,
        "details": {
            "homeportal": {
                "total": hp_search.get("total") if isinstance(hp_search, dict) else 0,
                "top_items": (hp_search.get("items") or [])[:5] if isinstance(hp_search, dict) else [],
                "project_details": hp_details,
            },
            "bin_profiles": bin_profiles,
            "blacklists": blacklists,
            "gask_news": gask_res,
            "qportal_expertise": qportal_res,
            "ecoportal": eco_res,
            "kgd": kgd_res,
            "kgd_unreliable": kgd_unrel_res,
            "dfo_financials": dfo_res,
            "corporate_footprint": corp_res,
            "egkn_land": land_res,
            "zakup_rnu": rnu_res,
            "supervision_rnu": sup_rnu_res,
            "enbek_hiring": enbek_res,
            "krisha_price": price_res,
            "domain": domain_res,
        },
    }


if __name__ == "__main__":
    import json
    sample = search_projects("FORTIS", region="Астана", limit=3)
    print(json.dumps(sample, ensure_ascii=False, indent=2))
