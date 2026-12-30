"""Единый портал Реестра государственного имущества и электронных торгов
e-Qazyna (esepte.e-qazyna.kz и sauda.e-qazyna.kz).

Без входа, без ЭЦП и без капчи (наследник gosreestr.kz и e-auction.gosreestr.kz).
Проверено 25.12.2026:
- Реестр госимущества (esepte.e-qazyna.kz):
  * GET /ru/object/list?oq=&flBin=<БИН>&flNameRu=<название>&flStatus=Active (HTML-карточки)
  * GET /ru/object/card/<object_id>/sc-profile (JSON: реестр, ОГУ, доля госучастия,
    уставный капитал, дивиденды, докапитализация, финансы по годам, инвентаризация,
    обязательства и сводка по подсистемам e-Qazyna)
  * GET /ru/object/card/<object_id>/group?Group=registry|gbdul|address|capital|links|dossier
    (HTML-блоки реквизитов, ГБД ЮЛ, адреса, структуры госпакета акций, связей и досье)
  * GET /ru/object/card/<object_id>/deps?Kind=Subordinated|Constituted&NodeId=<object_id>
    (HTML-списки подчиненных и учрежденных юрлиц)
  * GET /ru/object/card/<object_id>/dossier-folder?Tab=<раздел> (опубликованные файлы досье)
- Электронная торговая площадка (sauda.e-qazyna.kz):
  * GET /ru/list/sql-search?... (открытый JSON API поиска торгов: аренда, приватизация,
    земельные ресурсы, недра, имущество госорганизаций, поиск по БИН продавца или
    балансодержателя, номеру и ключевым словам)
  * GET /ru/list/<auction_id> (карточка торгов, встроенный JSON в атрибуте data-config)

Контрольные объекты проверки:
- РГП на ПХВ "Центр поддержки цифрового правительства" (БИН 990340006003,
  object_id 310050017174000000);
- АО "Национальные информационные технологии" (БИН 000740000728,
  object_id 310049881270000000).
"""
from __future__ import annotations

import concurrent.futures
import json
import re
import sys
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

_SRC_ROOT = str(Path(__file__).resolve().parent.parent)
if _SRC_ROOT not in sys.path:
    sys.path.append(_SRC_ROOT)
import _http  # noqa: E402

BASE = "https://esepte.e-qazyna.kz"
SAUDA_BASE = "https://sauda.e-qazyna.kz"
HEADERS = {"User-Agent": "Mozilla/5.0 (kz-osint-sources)", "Accept-Language": "ru"}
TIMEOUT = 30

DOSSIER_TABS = {
    "AuditReports": "Аудиторские отчеты",
    "FoundingDocuments": "Учредительные документы",
    "DecisionsOfControls": "Решения органов управления",
    "DocumentsOnFhd": "Документы по ФХД",
    "OtherDocumentation": "Прочая документация",
}

AUCTION_STATUS_ALIASES = {
    "active": "ApplicationsAccept",
    "open": "ApplicationsAccept",
    "accepting": "ApplicationsAccept",
    "pending": "Pending",
    "running": "Running",
    "success": "SuccessProtocolSigned",
    "completed": "SuccessProtocolSigned",
    "failed": "FailureProtocolSigned",
    "cancelled": "CancelBeforeStart",
    "canceled": "CancelBeforeStart",
    "nullified": "NullifyResultProtocolSigned",
}

AUCTION_SOURCE_ALIASES = {
    "rent": "Jalga,Arenda",
    "arenda": "Jalga,Arenda",
    "jalga": "Jalga,Arenda",
    "privatization": "Upgs",
    "jekege": "Upgs",
    "land": "LandResources",
    "agri": "AgroJer",
    "subsoil": "Resources",
    "minerals": "Resources",
    "payda": "AuctionSellers",
    "confiscate": "Confiscate",
    "trust": "TmSource,TmSourceV2",
    "bankrupt": "Qaitaru,QaitaruAzamat",
}

OBJECT_TYPE_ALIASES = {
    "land": "Land",
    "agri_land": "LandAgricultural",
    "real_estate": "RealEstate,RealEstateNotFinished",
    "shares": "Shares,Parts",
    "equity": "Shares,Parts",
    "transport": "Transport",
    "subsoil": "Hydrocarbon,SolidMinerals",
    "minerals": "SolidMinerals",
    "hydrocarbon": "Hydrocarbon",
    "equipment": "Machins,MachineryAndEquipments",
}


class LayoutChanged(RuntimeError):
    """Ответ сайта e-qazyna.kz не похож на ожидаемый."""


_OBJ_ID_RE = re.compile(r"/ru/object/card/(\d+)/view")
_BIN_12_RE = re.compile(r"\b\d{12}\b")
_RKA_RE = re.compile(r"\(код РКА:\s*([0-9]+)\)", re.I)
# В РК у юрлиц (БИН) 5-я цифра равна 4, 5 или 6; у физлиц (ИИН) - день месяца (0..3).
_INDIVIDUAL_IIN_RE = re.compile(r"(?<!\d)\d{4}[0-3]\d{7}(?!\d)")
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?7|8)[\s\-()]*\d{3,4}[\s\-()]*\d{2,3}[\s\-()]*\d{2}[\s\-()]*\d{2}(?!\d)")


def _clean_text(text: str | None) -> str:
    if not text:
        return ""
    return re.sub(r"\s+", " ", str(text).replace("\xa0", " ")).strip()


def _mask_private(text: str | None) -> str | None:
    """Скрывает возможные ИИН физлиц и телефонные номера в свободных текстовых полях."""
    if text is None:
        return None
    s = _clean_text(text)
    if not s or s == "-":
        return None
    s = _INDIVIDUAL_IIN_RE.sub("[ИИН]", s)
    s = _PHONE_RE.sub("[телефон]", s)
    return s


def _parse_number(val: str | None) -> float | int | None:
    if val is None:
        return None
    s = _clean_text(val).replace(" ", "").replace("%", "").replace(",", ".")
    if not s or s in ("-", "\u2013"):
        return None
    try:
        f = float(s)
        return int(f) if f.is_integer() and "." not in s else round(f, 2)
    except ValueError:
        return None


def _get_html(url: str, params: dict | None = None) -> str:
    r = _http.get(url, params=params, headers=HEADERS, timeout=TIMEOUT, requests_mod=requests)
    r.raise_for_status()
    r.encoding = "utf-8"
    return r.text


def _get_json(url: str, params: dict | None = None) -> dict | list:
    headers = {**HEADERS, "Accept": "application/json"}
    r = _http.get(url, params=params, headers=headers, timeout=TIMEOUT, requests_mod=requests)
    r.raise_for_status()
    try:
        return r.json()
    except ValueError as exc:
        raise LayoutChanged(f"Ожидался JSON от {url}, получен {r.headers.get('Content-Type')}") from exc


def _parse_kv_dl(html_text: str) -> dict[str, tuple[str, str | None]]:
    """Разбирает HTML-блок <dl class='goc-kv'> в словарь: ключ -> (текст, href)."""
    soup = BeautifulSoup(html_text, "html.parser")
    out: dict[str, tuple[str, str | None]] = {}
    for dt in soup.select("dl.goc-kv dt"):
        dd = dt.find_next_sibling("dd")
        if dd is None:
            continue
        key = _clean_text(dt.get_text(" ")).replace(chr(0x451), "е").replace(chr(0x401), "Е")
        val = _clean_text(dd.get_text(" "))
        link = dd.find("a", href=True)
        href = link["href"] if link else None
        if key:
            out[key] = (val, href)
    return out


def _link_obj(val_tuple: tuple[str, str | None] | None) -> dict | None:
    if not val_tuple:
        return None
    name, href = val_tuple
    if not name or name == "-":
        return None
    m = _OBJ_ID_RE.search(href or "")
    return {
        "object_id": m.group(1) if m else None,
        "name": name,
        "url": urljoin(BASE, href) if href else None,
    }


def _parse_deps_html(html_text: str, limit: int = 50) -> list[dict]:
    soup = BeautifulSoup(html_text, "html.parser")
    items: list[dict] = []
    for box in soup.select(".goc-tree-i"):
        a = box.find("a", href=True)
        if not a:
            continue
        href = a["href"]
        m = _OBJ_ID_RE.search(href)
        meta = box.select_one(".goc-tree-m")
        bin_el = box.select_one(".goc-mono")
        bin_val = _clean_text(bin_el.get_text()) if bin_el else None
        opf = None
        if meta:
            meta_txt = _clean_text(meta.get_text(" "))
            if bin_val and meta_txt.startswith(bin_val):
                meta_txt = meta_txt[len(bin_val):].lstrip(" \u00b7-:")
            opf = meta_txt or None
        items.append({
            "object_id": m.group(1) if m else None,
            "bin": bin_val,
            "name": _clean_text(a.get_text(" ")),
            "opf": opf,
            "url": urljoin(BASE, href),
        })
        if len(items) >= limit:
            break
    return items


def find_state_org(
    bin_or_name: str,
    only_active: bool = True,
    opf: str = "",
    page: int = 1,
    limit: int = 20,
) -> list[dict]:
    """Поиск госорганизаций и компаний с госучастием в Реестре госимущества
    (esepte.e-qazyna.kz): РГП, КГП, ГУ, АО и ТОО с госучастием.

    Принимает БИН (12 цифр) или часть названия организации на русском.
    Параметры:
    - only_active: если True (по умолчанию), только действующие (flStatus=Active).
    - opf: необязательный код ОПФ (например АкционерноеОбщество,
      ГоспредприятиеНаПравеХозяйственногоВедения, ГосударственноеУчреждение).
    - page: номер страницы (по 15 записей на странице на сайте).
    - limit: максимум записей в ответе (по умолчанию 20).

    Запрос: GET https://esepte.e-qazyna.kz/ru/object/list?oq=&flBin=..&flNameRu=..
    """
    q = _clean_text(bin_or_name)
    if not q:
        raise ValueError("Укажите БИН (12 цифр) или название организации")
    is_bin = bool(re.fullmatch(r"\d{12}", q))
    params: dict[str, str | int] = {
        "oq": "",
        "flBin": q if is_bin else "",
        "flNameRu": "" if is_bin else q,
    }
    if only_active:
        params["flStatus"] = "Active"
    if opf:
        params["flOpf"] = opf.strip()
    if page and page > 1:
        params["p"] = int(page)

    html_text = _get_html(f"{BASE}/ru/object/list", params=params)
    soup = BeautifulSoup(html_text, "html.parser")
    if not soup.select("#flBin, .ar-list, .ar-empty"):
        raise LayoutChanged("На странице /ru/object/list не найдены ожидаемые блоки реестра")

    out: list[dict] = []
    for card in soup.select("a.ar-li"):
        href = card.get("href") or ""
        m = _OBJ_ID_RE.search(href)
        if not m:
            continue
        name_el = card.select_one(".ar-li-t")
        bin_el = card.select_one(".ar-bin")
        sub_el = card.select_one(".ar-sub")
        badges = [_clean_text(b.get_text(" ")) for b in card.select(".ar-badge")]
        badges = [b for b in badges if b]

        bin_val = _clean_text(bin_el.get_text()) if bin_el else None
        sub_txt = _clean_text(sub_el.get_text(" ")) if sub_el else ""
        rka_m = _RKA_RE.search(sub_txt)
        rka = rka_m.group(1) if rka_m else None
        addr = _RKA_RE.sub("", sub_txt).strip(" ,")
        if bin_val:
            addr = re.sub(rf"^БИН\s*{re.escape(bin_val)}\s*\u00b7?\s*", "", addr).strip(" ,")

        out.append({
            "object_id": m.group(1),
            "bin": bin_val,
            "name": _clean_text(name_el.get_text(" ")) if name_el else None,
            "address": addr or None,
            "rka": rka,
            "status": badges,
            "url": urljoin(BASE, href),
        })
        if limit and len(out) >= limit:
            break
    return out


def _resolve_org_id(bin_or_name_or_id: str) -> str:
    q = _clean_text(bin_or_name_or_id)
    if not q:
        raise ValueError("Укажите БИН, название организации или object_id")
    if re.fullmatch(r"\d{15,20}", q):
        return q
    found = find_state_org(q, only_active=True, limit=5)
    if not found:
        found = find_state_org(q, only_active=False, limit=5)
    if not found:
        raise ValueError(f"Организация {q!r} не найдена в Реестре госимущества (esepte.e-qazyna.kz)")
    return found[0]["object_id"]


def get_state_org(bin_or_name_or_id: str, include_subordinates: bool = True) -> dict:
    """Полная карточка организации из Реестра госимущества (esepte.e-qazyna.kz).

    Принимает БИН (12 цифр), название организации или внутренний object_id.
    Объединяет открытый JSON API /ru/object/card/<id>/sc-profile и блоки реестра
    (Основные данные, ГБД ЮЛ, Адрес, Уставный капитал и госучастие, Связи, Досье).
    Возвращает реквизиты, ОГУ, собственника, долю госучастия, структуру госпакета акций,
    финансы по годам (в тыс. тенге), инвентаризацию активов, дивиденды, докапитализацию,
    подчиненные и учрежденные юрлица, а также сводку по подсистемам e-Qazyna.
    """
    oid = _resolve_org_id(bin_or_name_or_id)

    # Параллельно забираем sc-profile и 6 блоков карточки (вместо 7 последовательных запросов).
    group_names = ("registry", "gbdul", "address", "capital", "links", "dossier")
    groups: dict[str, str] = {g: "" for g in group_names}

    def _fetch_group(grp: str) -> str:
        try:
            return _get_html(f"{BASE}/ru/object/card/{oid}/group", params={"Group": grp})
        except requests.RequestException:
            return ""

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        f_profile = pool.submit(_get_json, f"{BASE}/ru/object/card/{oid}/sc-profile")
        f_groups = {grp: pool.submit(_fetch_group, grp) for grp in group_names}
        try:
            profile = f_profile.result()
            if not isinstance(profile, dict) or "registry" not in profile:
                raise LayoutChanged(f"Неожиданный формат sc-profile для объекта {oid}")
        except Exception:
            for fut in f_groups.values():
                fut.cancel()
            raise
        for grp, fut in f_groups.items():
            groups[grp] = fut.result()

    reg_kv = _parse_kv_dl(groups["registry"])
    gbd_kv = _parse_kv_dl(groups["gbdul"])
    adr_kv = _parse_kv_dl(groups["address"])
    cap_kv = _parse_kv_dl(groups["capital"])
    lnk_kv = _parse_kv_dl(groups["links"])

    reg = profile.get("registry") or {}

    # Подчиненные и учрежденные организации.
    sub_count = 0
    fnd_count = 0
    if groups["links"]:
        lsoup = BeautifulSoup(groups["links"], "html.parser")
        for btn in lsoup.select("button[data-url]"):
            durl = btn.get("data-url") or ""
            cnt_el = btn.select_one(".goc-count")
            cnt = int(cnt_el.get_text(strip=True)) if cnt_el and cnt_el.get_text(strip=True).isdigit() else 0
            if "Kind=Subordinated" in durl:
                sub_count = cnt
            elif "Kind=Constituted" in durl:
                fnd_count = cnt

    subordinates: list[dict] = []
    founded: list[dict] = []
    if include_subordinates and (sub_count > 0 or fnd_count > 0):
        def _fetch_deps(kind: str) -> list[dict]:
            try:
                html_d = _get_html(f"{BASE}/ru/object/card/{oid}/deps", params={"Kind": kind, "NodeId": oid})
                return _parse_deps_html(html_d, limit=50)
            except requests.RequestException:
                return []

        if sub_count > 0 and fnd_count > 0:
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                f_sub = pool.submit(_fetch_deps, "Subordinated")
                f_fnd = pool.submit(_fetch_deps, "Constituted")
                subordinates = f_sub.result()
                founded = f_fnd.result()
        elif sub_count > 0:
            subordinates = _fetch_deps("Subordinated")
        else:
            founded = _fetch_deps("Constituted")

    # Счетчики документов досье (ключи совпадают с параметром tab в get_org_dossier).
    dossier_counts: dict[str, int] = {}
    if groups["dossier"]:
        dsoup = BeautifulSoup(groups["dossier"], "html.parser")
        for btn in dsoup.select("button.goc-nav-item[data-view]"):
            view = btn.get("data-view") or ""
            if not view.startswith("dossier:"):
                continue
            tab_key = view.split(":", 1)[1]
            cnt_raw = btn.get("data-count")
            if cnt_raw is None:
                cnt_el = btn.select_one(".goc-count")
                cnt_raw = cnt_el.get_text(strip=True) if cnt_el else ""
            if tab_key and str(cnt_raw).isdigit():
                dossier_counts[tab_key] = int(cnt_raw)

    # Компактные финансы по годам (в тыс. тенге).
    finance = [
        {
            "year": row.get("year"),
            "revenue": row.get("revenue"),
            "profit": row.get("profit"),
            "assets": row.get("assets"),
        }
        for row in (profile.get("finance") or [])
        if isinstance(row, dict)
    ]

    # Компактная инвентаризация активов (последние 3 года).
    inventory = []
    for row in (profile.get("inventory") or [])[-3:]:
        if not isinstance(row, dict):
            continue
        cats = [
            {"name": c.get("name"), "cost_kzt": round(c["cost"], 2)}
            for c in (row.get("categories") or [])
            if isinstance(c, dict) and c.get("cost") is not None
        ]
        inventory.append({
            "year": row.get("year"),
            "total_kzt": round(row["total"], 2) if row.get("total") is not None else None,
            "categories": cats,
        })

    # Обязательства (без пунктов notRequired).
    obligations = [
        {"key": ob.get("key"), "title": ob.get("title"), "status": ob.get("status")}
        for ob in (profile.get("obligations") or [])
        if isinstance(ob, dict) and ob.get("status") != "notRequired"
    ]

    # Непустые показатели по подсистемам e-Qazyna.
    systems = []
    for sys_item in profile.get("systems") or []:
        if not isinstance(sys_item, dict):
            continue
        inds = sys_item.get("indicators") or []
        if not inds:
            continue
        compact_inds = []
        for ind in inds:
            vals = ind.get("values") or []
            if not vals:
                continue
            compact_inds.append({
                "code": ind.get("code"),
                "title": ind.get("title"),
                "unit": ind.get("unit"),
                "latest": vals[-1] if not ind.get("yearly") else vals[-5:],
            })
        if compact_inds:
            systems.append({
                "code": sys_item.get("code"),
                "title": sys_item.get("title"),
                "indicators": compact_inds,
            })

    ogu_from_links = _link_obj(lnk_kv.get("Орган гос. управления") or reg_kv.get("Орган гос. управления"))
    if not ogu_from_links and isinstance(reg.get("ogu"), dict):
        ogu_id = reg["ogu"].get("id")
        ogu_from_links = {
            "object_id": str(ogu_id) if ogu_id else None,
            "name": reg["ogu"].get("name"),
            "url": f"{BASE}/ru/object/card/{ogu_id}/view" if ogu_id else None,
        }

    owner_from_links = _link_obj(lnk_kv.get("Собственник") or reg_kv.get("Собственник"))

    registrar = None
    if groups["capital"]:
        csoup = BeautifulSoup(groups["capital"], "html.parser")
        sub = csoup.select_one(".goc-card-s")
        if sub:
            registrar = _clean_text(sub.get_text(" ")).replace("Регистратор:", "").strip() or None

    signals = [
        {"group": s.get("group"), "text": s.get("text"), "tone": s.get("tone")}
        for s in (profile.get("signals") or [])
        if isinstance(s, dict)
    ]

    def _kv_val(kv: dict, key: str) -> str | None:
        v = kv.get(key)
        if not v or not v[0] or v[0] == "-":
            return None
        return v[0]

    return {
        "object_id": str(oid),
        "bin": profile.get("bin") or _kv_val(gbd_kv, "БИН"),
        "name": profile.get("name") or _kv_val(gbd_kv, "Наименование (рус.)"),
        "name_kz": _kv_val(gbd_kv, "Наименование (каз.)"),
        "registry_code": _kv_val(reg_kv, "Идентификатор"),
        "rnn": _kv_val(reg_kv, "РНН"),
        "okpo": _kv_val(reg_kv, "ОКПО"),
        "opf": _kv_val(gbd_kv, "ОПФ") or reg.get("opf"),
        "status": _kv_val(reg_kv, "Статус"),
        "block": _kv_val(reg_kv, "Блокировка") or reg.get("block"),
        "kfs": _kv_val(reg_kv, "КФС") or reg.get("kfs"),
        "kfs_level4": _kv_val(reg_kv, "КФС (уровень 4)"),
        "oked_section": _kv_val(gbd_kv, "Отрасль (уровень 1)"),
        "oked": _kv_val(gbd_kv, "Отрасль (уровень 4)"),
        "registered_at": _kv_val(gbd_kv, "Дата первичной государственной регистрации"),
        "reregistered_at": _kv_val(gbd_kv, "Дата государственной регистрации (перерегистрации)"),
        "last_sync_gbdul": reg.get("lastSyncGbdUl"),
        "address": {
            "country": _kv_val(adr_kv, "Страна"),
            "region": _kv_val(adr_kv, "Область") or reg.get("obl"),
            "district": _kv_val(adr_kv, "Регион"),
            "full": _kv_val(adr_kv, "Адрес"),
            "rka": _kv_val(adr_kv, "Код РКА"),
        },
        "governance": {
            "ogu": ogu_from_links,
            "owner": owner_from_links,
            "subordinates_count": sub_count,
            "founded_count": fnd_count,
            "subordinates": subordinates,
            "founded": founded,
        },
        "capital": {
            "authorized_kzt": reg.get("capital") if reg.get("capital") is not None else _parse_number(_kv_val(cap_kv, "Уставный капитал, \u20b8")),
            "state_share_pct": reg.get("gosParticipation") if reg.get("gosParticipation") is not None else _parse_number(_kv_val(cap_kv, "Гос. участие")),
            "state_contribution_kzt": _parse_number(_kv_val(cap_kv, "Гос. вклад, \u20b8")),
            "state_shares": _parse_number(_kv_val(cap_kv, "Гос. пакет, акций")),
            "free_shares": _parse_number(_kv_val(cap_kv, "Свободные акции")),
            "encumbered_shares": _parse_number(_kv_val(cap_kv, "Обремененные акции")),
            "free_contribution_kzt": _parse_number(_kv_val(cap_kv, "Свободный вклад, \u20b8")),
            "encumbered_contribution_kzt": _parse_number(_kv_val(cap_kv, "Обремененный вклад, \u20b8")),
            "registrar": registrar,
            "charter_increases": reg.get("charter") or [],
            "dividends": reg.get("dividends") or [],
        },
        "finance_units": "тыс. тенге",
        "finance": finance,
        "inventory": inventory,
        "obligations": obligations,
        "dossier_counts": dossier_counts,
        "systems": systems,
        "signals": signals,
        "url": f"{BASE}/ru/object/card/{oid}/view",
    }


def get_org_dossier(
    bin_or_name_or_id: str,
    tab: str = "AuditReports",
    limit: int = 20,
) -> dict:
    """Список опубликованных документов досье организации на esepte.e-qazyna.kz.

    Принимает БИН (12 цифр), название организации или object_id.
    Разделы tab (DOSSIER_TABS):
    - AuditReports: Аудиторские отчеты
    - FoundingDocuments: Учредительные документы
    - DecisionsOfControls: Решения органов управления
    - DocumentsOnFhd: Документы по ФХД
    - OtherDocumentation: Прочая документация

    Запрос: GET /ru/object/card/<id>/dossier-folder?Tab=<tab>
    """
    if tab not in DOSSIER_TABS:
        raise ValueError(f"Неизвестный раздел досье {tab!r}. Доступны: {', '.join(DOSSIER_TABS)}")
    oid = _resolve_org_id(bin_or_name_or_id)
    html_text = _get_html(f"{BASE}/ru/object/card/{oid}/dossier-folder", params={"Tab": tab})
    soup = BeautifulSoup(html_text, "html.parser")

    files: list[dict] = []
    for box in soup.select(".goc-file"):
        ext_el = box.select_one(".goc-ext")
        btn = box.select_one("button[data-pdf-download], button[data-pdf-url]")
        dl_link = box.select_one("a[href*='dossier-download']")
        meta_el = box.select_one(".goc-file-m, .goc-file-s")

        title = None
        filename = None
        dl_href = None
        if btn:
            title = _clean_text(btn.get("data-pdf-title") or btn.get_text(" ")) or None
            filename = _clean_text(btn.get("data-pdf-name")) or None
            dl_href = btn.get("data-pdf-download") or btn.get("data-pdf-url")
        if not dl_href and dl_link:
            dl_href = dl_link.get("href")
        if not title:
            t_el = box.select_one(".goc-file-t")
            title = _clean_text(t_el.get_text(" ")) if t_el else None

        files.append({
            "title": title,
            "filename": filename,
            "ext": _clean_text(ext_el.get_text()).lower() if ext_el else None,
            "meta": _clean_text(meta_el.get_text(" ")) if meta_el else None,
            "download_url": urljoin(BASE, dl_href) if dl_href else None,
        })

    total = len(files)
    if limit and limit > 0:
        files = files[:limit]
    return {
        "object_id": oid,
        "tab": tab,
        "tab_title": DOSSIER_TABS[tab],
        "total": total,
        "count": len(files),
        "files": files,
        "url": f"{BASE}/ru/object/card/{oid}/view",
    }


def _resolve_alias(value: str, aliases: dict[str, str]) -> str:
    v = _clean_text(value)
    if not v:
        return ""
    return aliases.get(v.lower(), v)


def search_auctions(
    query: str = "",
    status: str = "",
    object_type: str = "",
    source: str = "",
    auction_type: str = "",
    seller_bin: str = "",
    balanceholder_bin: str = "",
    auction_number: str = "",
    sort: str = "newest",
    page: int = 1,
    limit: int = 10,
) -> dict:
    """Поиск открытых торгов и аукционов на электронной торговой площадке
    sauda.e-qazyna.kz (аренда, приватизация, земля, недра, имущество госорганизаций).

    Параметры (все необязательны, можно комбинировать):
    - query: ключевые слова для поиска (параметр keywords).
    - status: статус торгов - active (прием заявок), pending, running,
      success (состоялся), failed (не состоялся), cancelled, или нативный код
      (ApplicationsAccept, SuccessProtocolSigned и т.д.). По умолчанию все статусы.
    - object_type: тип объекта - land, agri_land, real_estate, shares, transport,
      subsoil, minerals, hydrocarbon, equipment или нативный код (Land, Shares, Parts...).
    - source: площадка/направление - rent (аренда Jalga/Arenda), privatization (Jekege/Upgs),
      land (LandResources), agri (AgroJer), subsoil (Resources), payda, confiscate,
      trust (доверительное управление), bankrupt или нативный код.
    - auction_type: нативный код вида торгов (например Auction_PriceUpLand).
    - seller_bin: БИН продавца (12 цифр).
    - balanceholder_bin: БИН балансодержателя (12 цифр).
    - auction_number: точный номер торгов.
    - sort: newest (сначала новые, по умолчанию) или oldest (сначала старые/ближайшие).
    - page: номер страницы (1..N, по 20 записей на странице на сайте).
    - limit: сколько записей вернуть (1..50, по умолчанию 10).

    Запрос: GET https://sauda.e-qazyna.kz/ru/list/sql-search?...
    """
    params: dict[str, str | int] = {}
    need_more = False

    if query and _clean_text(query):
        params["keywords"] = _clean_text(query)
    if status:
        params["searchStatus"] = _resolve_alias(status, AUCTION_STATUS_ALIASES)
    if object_type:
        params["objectType"] = _resolve_alias(object_type, OBJECT_TYPE_ALIASES)
    if source:
        params["auctionSource"] = _resolve_alias(source, AUCTION_SOURCE_ALIASES)
        need_more = True
    if auction_type and _clean_text(auction_type):
        params["auctionType"] = _clean_text(auction_type)
    if seller_bin and _clean_text(seller_bin):
        params["sellerBin"] = _clean_text(seller_bin)
        need_more = True
    if balanceholder_bin and _clean_text(balanceholder_bin):
        params["balansHolderBin"] = _clean_text(balanceholder_bin)
        need_more = True
    if auction_number and _clean_text(str(auction_number)):
        params["auctionNumber"] = _clean_text(str(auction_number))
    if need_more:
        params["moreFilters"] = "on"
    if sort and sort.strip().lower() == "newest":
        params["sort"] = "newest"

    start_page = max(1, int(page or 1))
    max_items = max(1, min(int(limit or 10), 50))

    collected: list[dict] = []
    meta: dict = {}
    cur_page = start_page

    while len(collected) < max_items:
        req_params = dict(params)
        if cur_page > 1:
            req_params["p"] = cur_page
        data = _get_json(f"{SAUDA_BASE}/ru/list/sql-search", params=req_params)
        if not isinstance(data, dict) or "items" not in data:
            raise LayoutChanged("Неожиданный формат ответа /ru/list/sql-search")
        meta = data
        batch = data.get("items") or []
        if not batch:
            break
        for it in batch:
            aid = str(it.get("auctionId") or "")
            rel = it.get("url") or (f"/ru/list/{aid}" if aid else "")
            collected.append({
                "auction_id": aid,
                "auction_number": it.get("auctionNumber"),
                "name": _mask_private(it.get("name")),
                "object_type": it.get("objectType"),
                "object_type_code": it.get("objectTypeCode"),
                "auction_type": it.get("auctionType"),
                "kind": it.get("kind"),
                "status": it.get("status"),
                "status_text": it.get("statusText"),
                "start_date": it.get("startDate"),
                "region": it.get("region"),
                "price": it.get("price"),
                "price_unit": it.get("priceUnit"),
                "url": urljoin(SAUDA_BASE, rel) if rel else None,
            })
            if len(collected) >= max_items:
                break
        if not data.get("hasNext"):
            break
        cur_page += 1

    return {
        "total": meta.get("totalHits"),
        "total_kind": meta.get("totalKind"),
        "page": start_page,
        "pages_count": meta.get("pagesCount"),
        "has_next": bool(meta.get("hasNext")),
        "count": len(collected),
        "items": collected,
    }


def _resolve_auction_id(auction_id: str | int) -> str:
    raw = _clean_text(str(auction_id))
    if not raw or not re.fullmatch(r"\d+", raw):
        raise ValueError("Укажите числовой auction_id или номер торгов auction_number")
    # Длинный внутренний идентификатор (15-20 цифр) открывается напрямую.
    if len(raw) >= 15:
        return raw
    # Короткий номер торгов сначала пробуем сопоставить с внутренним auctionId.
    found = search_auctions(auction_number=raw, sort="newest", limit=3)
    for it in found.get("items") or []:
        if str(it.get("auction_number") or "") == raw and it.get("auction_id"):
            return str(it["auction_id"])
    return raw


def get_auction(auction_id: str | int) -> dict:
    """Подробная карточка торгов на sauda.e-qazyna.kz.

    Принимает внутренний auction_id (например 335451145211000000) или номер торгов
    auction_number (например 459021 или 479929).
    Читает встроенный JSON из <div class='auction-card' data-config='...'> на странице
    GET https://sauda.e-qazyna.kz/ru/list/<auction_id>.
    Возвращает очищенные сведения о лоте, ценах, сроках, продавце, балансодержателе
    и прикрепленных файлах (без полигонов геометрии и с маскированием телефонов и ИИН физлиц).
    """
    resolved_id = _resolve_auction_id(auction_id)
    url = f"{SAUDA_BASE}/ru/list/{resolved_id}"
    html_text = _get_html(url)
    soup = BeautifulSoup(html_text, "html.parser")
    card = soup.select_one("div.auction-card[data-config]")
    if not card:
        raise LayoutChanged(f"На странице {url} не найдена карточка торгов (auction-card data-config)")

    try:
        cfg = json.loads(card["data-config"])
    except ValueError as exc:
        raise LayoutChanged(f"Не удалось разобрать JSON data-config на {url}") from exc

    obj = cfg.get("obj") if isinstance(cfg.get("obj"), dict) else {}
    seller_url = obj.get("sellerListUrl") or ""
    m_bin = re.search(r"sellerBin=(\d{12})", seller_url)
    seller_bin = m_bin.group(1) if m_bin else None

    files = []
    for f in cfg.get("files") or []:
        if not isinstance(f, dict):
            continue
        furl = f.get("url")
        files.append({
            "name": f.get("name"),
            "ext": f.get("ext"),
            "url": urljoin(SAUDA_BASE, furl) if furl else None,
        })

    actions = []
    for act in cfg.get("actions") or []:
        if not isinstance(act, dict):
            continue
        aurl = act.get("url")
        actions.append({
            "text": act.get("text"),
            "url": urljoin(SAUDA_BASE, aurl) if aurl else None,
        })

    return {
        "auction_id": resolved_id,
        "auction_number": cfg.get("number"),
        "title": _mask_private(cfg.get("title")),
        "type": cfg.get("typeText"),
        "status": cfg.get("status"),
        "status_text": cfg.get("statusText"),
        "direction": cfg.get("direction"),
        "start_price": cfg.get("startPrice"),
        "winner_price": cfg.get("winnerPrice"),
        "guarantee": cfg.get("guarantee"),
        "price_unit": cfg.get("priceUnit"),
        "start_at": cfg.get("startAt"),
        "accept_apps_till": cfg.get("acceptAppsTill"),
        "views": cfg.get("views"),
        "applications_count": cfg.get("applicationsCount"),
        "entered_count": cfg.get("enteredCount"),
        "repeat_competition": cfg.get("repeatCompetition"),
        "land_ownership": cfg.get("landOwnership"),
        "additional_terms": _mask_private(cfg.get("additionalTerms")),
        "publication": _clean_text(cfg.get("publication")) or None,
        "object_info": _mask_private(obj.get("info")),
        "address": _mask_private(obj.get("address")),
        "seller": _mask_private(obj.get("sellerInfo")),
        "seller_bin": seller_bin,
        "balanceholder": _mask_private(obj.get("balanceholderInfo")),
        "note": _mask_private(obj.get("note")),
        "files": files,
        "actions": actions,
        "url": url,
    }


if __name__ == "__main__":
    print("=== 1. Поиск госорганизаций (ЦПЦП и АО НИТ) ===")
    for test_bin in ("990340006003", "000740000728"):
        found = find_state_org(test_bin)
        print(test_bin, "->", json.dumps(found, ensure_ascii=False))

    print("\n=== 2. Карточка АО НИТ (000740000728) ===")
    nit = get_state_org("000740000728")
    print(json.dumps(nit, ensure_ascii=False, indent=2)[:2500])

    print("\n=== 3. Торги АО НИТ как продавца (sauda.e-qazyna.kz) ===")
    aucs = search_auctions(seller_bin="000740000728", limit=3)
    print(json.dumps(aucs, ensure_ascii=False, indent=2))

    if aucs.get("items"):
        first_num = aucs["items"][0]["auction_number"]
        print(f"\n=== 4. Карточка торгов #{first_num} ===")
        card = get_auction(first_num)
        print(json.dumps(card, ensure_ascii=False, indent=2)[:2000])
