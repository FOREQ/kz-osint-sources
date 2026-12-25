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
- Официальные черные списки ЖК акиматов Алматы и Шымкента через gov.kz.
- Сквозной аудит audit_developer объединяет перечисленные реестры с ЕГКН (целевое назначение земли),
  открытыми эндпоинтами КГД (БИН и фиктивные сделки), РНУ госзакупок, вакансиями enbek.kz,
  медианой цен Krisha и возрастом домена WHOIS.

Персональные данные частных лиц (ИИН, личные телефоны, домашние адреса) не собираются.
"""
from __future__ import annotations

import concurrent.futures
import html as html_lib
import re
import sys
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
    "актюбинская": (57355, "Актюбинская область"),
    "алматинская": (57356, "Алматинская область"),
    "атырауская": (57357, "Атырауская область"),
    "карагандинская": (57360, "Карагандинская область"),
    "костанайская": (57361, "Костанайская область"),
    "мангистауская": (57363, "Мангистауская область"),
    "павлодарская": (57364, "Павлодарская область"),
    "туркестанская": (57366, "Туркестанская область"),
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
    "алматы": ("1033578", "2025-07-12"),
    "шымкент": ("884013", "2024-11-15"),
}

_CACHE: dict[str, tuple[float, Any]] = {}
_CACHE_TTL = 1800.0


class LayoutChanged(RuntimeError):
    """Структура ответа сайта изменилась."""


def _cache_get(key: str) -> Any:
    entry = _CACHE.get(key)
    if entry and (time.time() - entry[0]) < _CACHE_TTL:
        return entry[1]
    return None


def _cache_set(key: str, value: Any) -> Any:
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
        r = requests.get(f"{BASE}/regions", headers=HEADERS, timeout=TIMEOUT)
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

    r = requests.post(f"{BASE}/getobjects", json=payload, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    rows = _unwrap_list(r.json())

    # Если серверный search не нашел (например при поиске по БИН или названию компании),
    # перебираем полный список региона/РК и фильтруем локально.
    if not rows and q:
        fallback_payload = {"region_id": rid} if rid is not None else {}
        r2 = requests.post(f"{BASE}/getobjects", json=fallback_payload, headers=HEADERS, timeout=TIMEOUT)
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
    r = requests.get(f"{BASE}/objects-detail/{oid}", headers=HEADERS, timeout=TIMEOUT)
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
            rr = requests.get(f"{BASE}/public/objects/{oid}/reports", headers=HEADERS, timeout=TIMEOUT)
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
        if re.match(r"^\d+[\.\)]\s+", line) or any(tok in line for tok in ("ЖК ", "МЖК ", "КД ", "МЖД ", "ТК ")):
            lines.append(line)
    res = (pub_date, lines)
    return _cache_set(cache_key, res)


def check_blacklists(query: str = "", bin_number: str = "", region: str = "") -> dict:
    """Проверка застройщика или ЖК сразу по 4 открытым стоп-листам РК:
    1) Республиканский реестр недобросовестных застройщиков ст. 12-1 (бан на 3 года, homeportal.kz),
    2) Список незаконных / проблемных ЖК без разрешений (homeportal.kz),
    3) Объекты со статусом 'Гарантийный случай' (khc.kz),
    4) Официальные черные списки проблемных ЖК акиматов Алматы и Шымкента (gov.kz)."""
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

    # 1. Республиканский реестр ст. 12-1 (homeportal.kz)
    bl_matches: list[dict] = []
    bl_error = ""
    try:
        r = requests.get(
            f"{BASE}/developer-blacklist",
            params={"is_paginate": 1, "page": 1, "per_page": 100},
            headers=HEADERS,
            timeout=TIMEOUT,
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
                        ro = requests.get(
                            f"{BASE}/developer-blacklist/{row['id']}/objects",
                            headers=HEADERS,
                            timeout=TIMEOUT,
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
    except Exception as exc:
        bl_error = str(exc)[:200]

    # 2. Незаконные ЖК без разрешений (homeportal.kz)
    illegal_matches: list[dict] = []
    illegal_error = ""
    try:
        for page in (1, 2, 3):
            r = requests.post(f"{BASE}/illegal-objects", params={"page": page}, headers=HEADERS, timeout=TIMEOUT)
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
    except Exception as exc:
        illegal_error = str(exc)[:200]

    # 3. Гарантийные случаи КЖК (khc.kz, status=3)
    # В API khc.kz нет БИН (только название ЖК). При поиске строго по БИН без названия
    # не возвращаем чужие гарантийные случаи города, чтобы избежать ложного обвинения.
    warranty_cases: list[dict] = []
    khc_error = ""
    khc_note = ""
    q_name_only = _clean_search_query(q) if (q and _clean_bin(q) != q.strip()) else ""
    if target_bin and not q_name_only:
        khc_note = "khc.kz не хранит БИН; для проверки гарантийных случаев передайте название ЖК в query."
    else:
        try:
            target_cities: list[tuple[int, str]] = []
            if reg_low:
                for k, pair in _KHC_CITIES.items():
                    if k in reg_low and pair not in target_cities:
                        target_cities.append(pair)
            if not target_cities:
                target_cities = [(47, "г. Астана"), (46, "г. Алматы"), (45, "г. Шымкент")]
            for cid, cname in target_cities:
                r = requests.get(
                    f"{KHC_API}/houses",
                    params={"city": cid, "lang": "ru", "status": 3},
                    headers=HEADERS,
                    timeout=TIMEOUT,
                )
                if r.status_code != 200:
                    continue
                rows = _unwrap_list(r.json())
                for row in rows:
                    name = str(row.get("NAME") or row.get("name") or "").strip()
                    if q_name_only and not _text_matches(q_name_only, name):
                        continue
                    warranty_cases.append({"id": row.get("ID"), "name": name, "city": cname, "status": "Гарантийный случай"})
        except Exception as exc:
            khc_error = str(exc)[:200]

    # 4. Черные списки акиматов на gov.kz (Алматы, Шымкент)
    akimat_matches: list[dict] = []
    akimat_error = ""
    if q_low and q_low != target_bin:
        try:
            check_cities = [k for k in _AKIMAT_BLACKLIST_NEWS if not reg_low or k in reg_low]
            for ckey in check_cities:
                pub_date, lines = _fetch_akimat_blacklist_lines(ckey)
                for ln in lines:
                    if _text_matches(q, ln):
                        akimat_matches.append({"city": ckey, "list_date": pub_date, "entry": ln})
        except Exception as exc:
            akimat_error = str(exc)[:200]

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

    r = requests.post(f"{QPORTAL_API}/search", json=body, headers=HEADERS, timeout=TIMEOUT)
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
                ri = requests.post(
                    f"{QPORTAL_API}/projectInfo",
                    json={
                        "projectId": item["projectId"],
                        "projectStageStepId": item.get("projectStageStepId") or "design",
                    },
                    headers=HEADERS,
                    timeout=TIMEOUT,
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
        r = requests.get(
            f"{ECOPORTAL_BASE}/Rubric/PublicService/Index",
            params=params,
            headers=HEADERS,
            timeout=45,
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
        r = requests.get(f"{KGD_OPEN_API}/knp-taxpayer", params={"taxpayerCode": bin_val}, headers=HEADERS, timeout=15)
        if r.status_code == 200 and isinstance(r.json(), list) and r.json():
            rec = r.json()[0]
            out["taxpayer_found"] = True
            out["type"] = rec.get("type")
            out["name"] = _ru_text(rec.get("name"))
        else:
            out["taxpayer_found"] = False
    except Exception as exc:
        out["taxpayer_error"] = str(exc)[:140]
    try:
        rf = requests.get(f"{KGD_OPEN_API}/false-deal", params={"iinBin": bin_val}, headers=HEADERS, timeout=15)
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


def audit_developer(query: str = "", bin_number: str = "", address: str = "",
                    city: str = "Астана", price_per_m2: int | None = None,
                    domain: str = "") -> dict:
    """Сквозной OSINT-аудит застройщика и ЖК за 1 вызов (светофор рисков).
    query: название ЖК или застройщика (префиксы 'ЖК'/'ТОО' и кавычки очищаются автоматически).
    bin_number: 12-значный БИН (опционально, если известен).
    address: реальный уличный адрес с улицей/домом, если известен (не дублируйте сюда название ЖК).
    city: город/регион (по умолчанию 'Астана').
    price_per_m2: предлагаемая цена за 1 м2 в тенге (опционально, для сверки с медианой Krisha).
    domain: сайт ЖК/застройщика (опционально, для проверки возраста домена .kz).
    Объединяет: белый реестр и темпы СМР homeportal.kz, 4 черных списка (ст. 12-1, незаконные ЖК,
    гарантийные случаи КЖК, акиматы gov.kz), госэкспертизу ПСД qportal.kz, ОВОС ecoportal.kz,
    открытые проверки КГД (БИН, фиктивные сделки), землю ЕГКН, РНУ госзакупок, вакансии enbek.kz,
    отклонение цены от медианы Krisha и возраст домена .kz."""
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
    all_bins: list[str] = [target_bin] if target_bin else []
    developer_name_found = ""
    hp_items = (hp_search.get("items") or []) if isinstance(hp_search, dict) else []
    first_item = hp_items[0] if hp_items else None
    if hp_items:
        developer_name_found = first_item.get("developer_name") or first_item.get("authorized_name") or ""
        for it in hp_items[:5]:
            for b_cand in (it.get("authorized_bin"), it.get("developer_bin")):
                b_clean = _clean_bin(b_cand)
                if b_clean and b_clean not in all_bins:
                    all_bins.append(b_clean)
            if it.get("latitude") and it.get("longitude"):
                coords_from_hp.append((it.get("latitude"), it.get("longitude")))
        if not target_bin and all_bins:
            target_bin = all_bins[0]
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
        for det in hp_details:
            b_name = (det.get("basic") or {}).get("name") or f"id={det.get('id')}"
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
    elif isinstance(hp_search, dict) and not hp_search.get("error"):
        yellow_flags.append(
            "Объект/застройщик не найден в белом реестре homeportal.kz (нет видимой гарантии КЖК, участия БВУ или разрешения МИО)."
        )

    def _run_qportal():
        q_text = _clean_search_query(q) if (q and _clean_bin(q) != q.strip()) else ""
        res = None
        if q_text:
            res = search_expertise(query=q_text, limit=5, include_details=True)
        if (not res or res.get("returned", 0) == 0) and developer_name_found:
            res = search_expertise(customer=developer_name_found, limit=5, include_details=True)
        if (not res or res.get("returned", 0) == 0) and target_bin:
            res = search_expertise(bin_number=target_bin, limit=5, include_details=True)
        return res or {"returned": 0, "items": []}

    # Фаза 2: параллельно запускаем проверки, зависящие от БИН/координат/названия застройщика
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        f_qp = pool.submit(_safe, _run_qportal)
        f_kgd = [pool.submit(_safe, _kgd_quick_check, b) for b in all_bins[:2]]
        f_land = pool.submit(_safe, _check_land_egkn, cadastrals_from_hp, address, coords_from_hp, q)
        f_rnu = pool.submit(_safe, _check_rnu_zakup, all_bins) if all_bins else None
        f_enbek = pool.submit(_safe, _check_enbek_hiring, developer_name_found or (q if not target_bin else ""))

        qportal_res = f_qp.result()
        kgd_checks = [f.result() for f in f_kgd]
        kgd_res = kgd_checks[0] if len(kgd_checks) == 1 else ({"companies": kgd_checks} if kgd_checks else None)
        land_res = f_land.result()
        rnu_res = f_rnu.result() if f_rnu else None
        enbek_res = f_enbek.result()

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

    if isinstance(land_res, dict) and not land_res.get("error"):
        land_text = _norm(str(land_res))
        if any(bad in land_text for bad in ("ижс", "индивидуального жилищного", "дачн", "личного подсобного", "крестьянск")):
            red_flags.append("ЕГКН: целевое назначение участка указывает на ИЖС/дачу/ЛПХ (высокий риск сноса при строительстве МЖК!).")
        elif any(ok in land_text for ok in ("многоквартирн", "мжк", "жилого комплекса", "жилой дом", "квартал", "жилищн")):
            green_signals.append("ЕГКН: участок найден, целевое назначение соответствует жилой застройке.")

    if isinstance(rnu_res, dict) and not rnu_res.get("error") and rnu_res.get("in_rnu"):
        red_flags.append(f"БИН числится в Реестре недобросовестных поставщиков zakup.gov.kz: {rnu_res['matches']}.")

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

    # Итоговый светофор
    in_white = bool(first_item)
    has_eco = bool(isinstance(eco_res, dict) and not eco_res.get("error") and eco_res.get("matched", 0) > 0)
    if red_flags:
        verdict = "RED_CRITICAL"
    elif in_white and not any("отставание" in f.lower() for f in yellow_flags):
        verdict = "GREEN_VERIFIED"
    elif in_white:
        verdict = "YELLOW_LEGAL_WITH_DELAY"
    elif has_approved_expertise or has_eco:
        verdict = "YELLOW_EARLY_STAGE"
    else:
        verdict = "ORANGE_HIGH_RISK"
        yellow_flags.append(
            "Объект не найден ни в белом реестре homeportal.kz, ни в госэкспертизе qportal.kz, ни на ecoportal.kz."
        )

    manual_checks = [
        "Судебные дела (иски ГАСК о сносе, подрядчиков и дольщиков): https://portal-sot.kz (вход через ЭЦП/eGov Mobile).",
        "Аресты счетов и исполнительные производства ЧСИ по БИН: https://aisoip.adilet.gov.kz/debtors (защищено Turnstile).",
        "Лицензия СМР I или II категории у генподрядчика: https://elicense.kz (защищено капчей).",
        "В офисе продаж запросите: справку об отсутствии залога/обременений на землю (Ф-2), АПЗ, техусловия на тепло/воду/свет, талон уведомления ГАСК о начале СМР.",
        "Сверьте БИН компании в договоре, номер вашей очереди/блока и убедитесь, что подписывается именно зарегистрированный в Казреестре ДДУ с безналичной оплатой через банк.",
    ]

    return {
        "verdict": verdict,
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
            "blacklists": blacklists,
            "qportal_expertise": qportal_res,
            "ecoportal": eco_res,
            "kgd": kgd_res,
            "egkn_land": land_res,
            "zakup_rnu": rnu_res,
            "enbek_hiring": enbek_res,
            "krisha_price": price_res,
            "domain": domain_res,
        },
    }


if __name__ == "__main__":
    import json
    sample = search_projects("FORTIS", region="Астана", limit=3)
    print(json.dumps(sample, ensure_ascii=False, indent=2))
