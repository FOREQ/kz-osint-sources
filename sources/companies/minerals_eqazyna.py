"""Единая платформа недропользования РК (minerals.e-qazyna.kz):
открытые реестры недропользователей, лицензий, контрактов, объектов ТПИ и углеводородов.

Работает в гостевом режиме без входа, без ЭЦП и без капчи.

Что проверено 31.12.2026:
- Реестр недропользователей:
  GET /ru/guest/reestr/applicant/list?oq=&flApplicantXin=<БИН>&flNameRu=<название>
- Карточка недропользователя (лицензии/контракты, исполнение ЛКУ план/факт, уведомления о нарушениях):
  GET /ru/guest/reestr/applicant/list/<БИН>
- Реестр лицензий на недропользование (ОПИ, ТПИ, разведка, добыча):
  GET /ru/guest/reestr/license/list?oq=&flLocNumber=<номер>&flNameRu=<название>&flOwnerXin=<БИН>
- Реестр контрактов на недропользование:
  GET /ru/guest/reestr/contract/list?oq=&flLocNumber=<номер>&flNameRu=<название>&flOwnerXin=<БИН>
- Карточка лицензии или контракта:
  GET /ru/guest/reestr/contract/list/<id>/View
- Реестр объектов ТПИ (твердые полезные ископаемые):
  GET /ru/guest/reestr/objects-tpi/list?oq=&flNameRu=<название>
- Реестр объектов УВС (углеводороды / нефть и газ):
  GET /ru/guest/reestr/objects-hc/list?oq=&flNameRu=<название>

Приватность: ИИН и ФИО частных лиц (5-я цифра 0..3) и телефоны маскируются; карточка
get_subsoil_user принимает только 12-значный БИН юридического лица и не возвращает ФИО бенефициаров-физлиц.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

_SRC_ROOT = str(Path(__file__).resolve().parent.parent)
if _SRC_ROOT not in sys.path:
    sys.path.append(_SRC_ROOT)
import _http  # noqa: E402

BASE = "https://minerals.e-qazyna.kz"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (kz-osint-sources)",
    "Accept-Language": "ru",
}
TIMEOUT = 30

_INDIVIDUAL_IIN_RE = re.compile(r"(?<!\d)\d{4}[0-3]\d{7}(?!\d)")
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?7|8)[\s\-()]*7(?:\d{2}[\s\-()]*\d{3}|\d{3}[\s\-()]*\d{2})[\s\-()]*\d{2}[\s\-()]*\d{2}(?!\d)")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_INDIVIDUAL_NAME_RE = re.compile(
    r"(?:^|[\s,«\"'(\-])(?:ип|индивидуальн\w*\s+предпринимател\w*|физическ\w*\s+лиц\w*|жеке\s+кәсіпкер)(?:$|[\s,»\"').\-])",
    re.I,
)
_CONTRACT_ID_RE = re.compile(r"/reestr/contract/list/(\d+)/View", re.I)
_BIN_12_RE = re.compile(r"\b(\d{12})\b")


class LayoutChanged(RuntimeError):
    """Верстка портала minerals.e-qazyna.kz изменилась."""


def _clean_text(text: Any) -> str:
    if text is None:
        return ""
    return re.sub(r"\s+", " ", str(text).replace("\xa0", " ")).strip()


def _is_individual_iin(code: str | None) -> bool:
    digits = re.sub(r"\D+", "", str(code or ""))
    return len(digits) == 12 and digits[4] in "0123"


def _is_individual_entity(code: str | None, name: str | None = "", entity_type: str | None = "") -> bool:
    if _is_individual_iin(code):
        return True
    combined = f"{name or ''} {entity_type or ''}"
    return bool(_INDIVIDUAL_NAME_RE.search(combined))


def _mask_private(text: str | None) -> str | None:
    if text is None:
        return None
    s = _clean_text(text)
    if not s or s == "-":
        return None
    s = _INDIVIDUAL_IIN_RE.sub("[ИИН]", s)
    s = _PHONE_RE.sub("[телефон]", s)
    s = _EMAIL_RE.sub("[email]", s)
    return s


def _validate_jur_bin(bin_number: str | int) -> str:
    digits = re.sub(r"\D+", "", str(bin_number or ""))
    if len(digits) != 12:
        raise ValueError(f"Ожидался 12-значный БИН юридического лица, получено: {bin_number!r}")
    if _is_individual_iin(digits):
        raise ValueError("Передан ИИН физлица (5-я цифра 0..3). Модуль работает только с БИН юридических лиц.")
    return digits


def _get_soup(path: str, params: dict[str, Any] | None = None) -> BeautifulSoup:
    url = path if path.startswith("http") else BASE + path
    r = _http.get(url, params=params, headers=HEADERS, timeout=TIMEOUT, requests_mod=requests)
    r.raise_for_status()
    r.encoding = "utf-8"
    return BeautifulSoup(r.text, "html.parser")


def _extract_max_page(soup: BeautifulSoup) -> int:
    pages = [1]
    for a in soup.select(".pagination a, ul.pagination a"):
        txt = _clean_text(a.get_text(" "))
        if txt.isdigit():
            pages.append(int(txt))
    return max(pages)


def _extract_table_rows(soup: BeautifulSoup) -> tuple[list[str], list[tuple[list[str], str | None]]]:
    tbl = soup.select_one("table")
    if tbl is None:
        raise LayoutChanged("minerals.e-qazyna.kz: на странице реестра не найдена таблица результатов")
    headers = [_clean_text(th.get_text(" ")) for th in tbl.select("thead th")]
    rows: list[tuple[list[str], str | None]] = []
    for tr in tbl.select("tbody tr"):
        tds = tr.select("td")
        if not tds:
            continue
        cells = [_clean_text(td.get_text(" ")) for td in tds]
        if len(cells) == 1 and "нет запис" in cells[0].lower():
            continue
        a = tr.find("a", href=True)
        href = urljoin(BASE, a["href"]) if a else None
        rows.append((cells, href))
    return headers, rows


def search_subsoil_users(
    query: str = "",
    bin_number: str = "",
    page: int = 1,
    limit: int = 20,
) -> dict[str, Any]:
    """Поиск недропользователей в открытом реестре minerals.e-qazyna.kz.

    Запрос: GET https://minerals.e-qazyna.kz/ru/guest/reestr/applicant/list

    Параметры:
    - query: часть названия компании (например "ПетроКазахстан", "Мадина");
    - bin_number: 12-значный БИН юридического лица;
    - page: номер страницы (с 1);
    - limit: максимум записей (1..50, по умолчанию 20).
    """
    params: dict[str, Any] = {"oq": ""}
    if bin_number:
        params["flApplicantXin"] = _validate_jur_bin(bin_number)
    if query and _clean_text(query):
        params["flNameRu"] = _clean_text(query)
    page_num = max(1, int(page or 1))
    if page_num > 1:
        params["p"] = page_num

    soup = _get_soup("/ru/guest/reestr/applicant/list", params=params)
    _, raw_rows = _extract_table_rows(soup)
    max_items = max(1, min(int(limit or 20), 50))

    items: list[dict[str, Any]] = []
    for cells, href in raw_rows:
        # Колонки: 0=Действия, 1=БИН/ИИН, 2=Наименование, 3=Период действия, 4=Статус, 5=Тип заявителя
        xin = cells[1] if len(cells) > 1 else ""
        name = cells[2] if len(cells) > 2 else ""
        period = cells[3] if len(cells) > 3 else None
        status = cells[4] if len(cells) > 4 else None
        app_type = cells[5] if len(cells) > 5 else None

        is_priv = _is_individual_entity(xin, name, app_type)
        if is_priv:
            items.append({
                "bin": "[ИИН скрыт]",
                "name": "[Физлицо / ИП скрыто по правилам приватности]",
                "period": period or None,
                "status": status or None,
                "applicant_type": app_type or None,
                "url": None,
            })
        else:
            items.append({
                "bin": xin or None,
                "name": _mask_private(name),
                "period": period or None,
                "status": status or None,
                "applicant_type": app_type or None,
                "url": href,
            })
        if len(items) >= max_items:
            break

    return {
        "query": _clean_text(query) or None,
        "bin": params.get("flApplicantXin"),
        "page": page_num,
        "pages_count": _extract_max_page(soup),
        "count": len(items),
        "items": items,
    }


def get_subsoil_user(bin_number: str) -> dict[str, Any]:
    """Подробная карточка недропользователя (юрлица) по БИН на minerals.e-qazyna.kz.

    Возвращает общие сведения (название, регион, число действующих лицензий и заявок),
    список лицензий/контрактов, сводку исполнения ЛКУ (план/факт финансовых обязательств),
    уведомления о нарушениях и сводную таблицу нарушений. ФИО частных бенефициаров не возвращаются.

    Запрос: GET https://minerals.e-qazyna.kz/ru/guest/reestr/applicant/list/<БИН>
    """
    clean_bin = _validate_jur_bin(bin_number)
    url = f"{BASE}/ru/guest/reestr/applicant/list/{clean_bin}"
    soup = _get_soup(url)

    # Извлекаем ссылки на лицензии и контракты до очистки DOM.
    contracts: list[dict[str, Any]] = []
    seen_cids: set[str] = set()
    for a in soup.select("a[href*='/reestr/contract/list/']"):
        href = a.get("href") or ""
        m = _CONTRACT_ID_RE.search(href)
        if not m or m.group(1) in seen_cids:
            continue
        seen_cids.add(m.group(1))
        contracts.append({
            "object_id": m.group(1),
            "title": _mask_private(a.get_text(" ", strip=True)),
            "url": urljoin(BASE, href),
        })

    # Разбираем таблицы: ЛКУ (Статья/План/Факт/%), Уведомления (Вид уведомления/Состояние), Нарушения (Год/Категория).
    lku_items: list[dict[str, Any]] = []
    notifications: list[dict[str, Any]] = []
    violations: list[dict[str, Any]] = []
    for tbl in soup.select("table"):
        ths = [_clean_text(th.get_text(" ")).lower() for th in tbl.select("thead th")]
        if not ths:
            continue
        if "статья" in ths and "план" in ths and "факт" in ths:
            for tr in tbl.select("tbody tr"):
                cs = [_clean_text(td.get_text(" ")) for td in tr.select("td")]
                if len(cs) >= 8:
                    lku_items.append({
                        "article": cs[1],
                        "unit": cs[2] or None,
                        "plan": cs[5] or None,
                        "fact": cs[6] or None,
                        "pct": cs[7] or None,
                        "status": cs[9] if len(cs) > 9 else None,
                    })
        elif any("вид уведомления" in h for h in ths):
            for tr in tbl.select("tbody tr"):
                cs = [_clean_text(td.get_text(" ")) for td in tr.select("td")]
                if len(cs) >= 6:
                    notifications.append({
                        "report": cs[0] or None,
                        "kind": cs[1] or None,
                        "number": cs[2] or None,
                        "sent_date": cs[3] or None,
                        "due_date": cs[4] or None,
                        "state": cs[5] or None,
                    })
        elif any("категория нарушения" in h for h in ths):
            for tr in tbl.select("tbody tr"):
                cs = [_clean_text(td.get_text(" ")) for td in tr.select("td")]
                if len(cs) >= 3:
                    violations.append({
                        "year": cs[0] or None,
                        "category": cs[1] or None,
                        "details": _mask_private(cs[2]),
                    })

    # Очищаем служебную навигацию и берем заголовок/профиль компании.
    for tag in soup.select("head, header, nav, footer, script, style, .left-side-menu, .navbar-custom"):
        tag.decompose()
    lines = [_clean_text(ln) for ln in soup.get_text("\n").splitlines() if _clean_text(ln)]

    name = None
    region = None
    active_licenses_count: int | None = None
    pending_apps_count: int | None = None
    for idx, ln in enumerate(lines):
        if ln == clean_bin:
            if name is None and idx > 0:
                cand = lines[idx - 1].rstrip(":").strip()
                if cand and cand.lower() not in ("иин/бин", "бин/иин", "бин", "иин", "сведения", "профиль"):
                    name = _mask_private(cand)
            if region is None:
                for off in range(1, 6):
                    if idx + off < len(lines) and any(k in lines[idx + off].lower() for k in ("област", "г. ", "город ")):
                        region = lines[idx + off]
                        break
        elif ln == "действующих лицензий и контрактов" and active_licenses_count is None and idx > 0 and lines[idx - 1].isdigit():
            active_licenses_count = int(lines[idx - 1])
        elif ln == "заявок на рассмотрении" and pending_apps_count is None and idx > 0 and lines[idx - 1].isdigit():
            pending_apps_count = int(lines[idx - 1])

    if not name and not contracts and not lku_items:
        raise LayoutChanged(f"minerals.e-qazyna.kz: карточка недропользователя {clean_bin} не найдена или изменилась верстка")

    return {
        "bin": clean_bin,
        "name": name,
        "region": region,
        "active_licenses_count": active_licenses_count,
        "pending_applications_count": pending_apps_count,
        "contracts_and_licenses": contracts,
        "lku_obligations_sample": lku_items[:30],
        "lku_obligations_total": len(lku_items),
        "notifications": notifications[:20],
        "violations": violations[:20],
        "url": url,
    }


def _search_lic_or_contract(
    endpoint: str,
    query: str = "",
    owner_bin: str = "",
    number: str = "",
    page: int = 1,
    limit: int = 20,
) -> dict[str, Any]:
    params: dict[str, Any] = {"oq": ""}
    if owner_bin:
        params["flOwnerXin"] = _validate_jur_bin(owner_bin)
    if number and _clean_text(str(number)):
        params["flLocNumber"] = _clean_text(str(number))
    if query and _clean_text(query):
        params["flNameRu"] = _clean_text(query)
    page_num = max(1, int(page or 1))
    if page_num > 1:
        params["p"] = page_num

    soup = _get_soup(endpoint, params=params)
    _, raw_rows = _extract_table_rows(soup)
    max_items = max(1, min(int(limit or 20), 50))
    is_contract = "contract" in endpoint

    items: list[dict[str, Any]] = []
    for cells, href in raw_rows:
        cid_m = _CONTRACT_ID_RE.search(href or "")
        owner_xin = cells[4] if len(cells) > 4 else ""
        owner_name = cells[5] if len(cells) > 5 else ""
        priv = _is_individual_entity(owner_xin, owner_name)
        if is_contract:
            tags = cells[6] if len(cells) > 6 else None
            auth_bin = cells[7] if len(cells) > 7 else None
            status = cells[8] if len(cells) > 8 else None
        else:
            tags = None
            auth_bin = cells[6] if len(cells) > 6 else None
            status = cells[7] if len(cells) > 7 else None

        items.append({
            "object_id": cid_m.group(1) if cid_m else None,
            "number": cells[1] if len(cells) > 1 else None,
            "issue_date": cells[2] if len(cells) > 2 else None,
            "type": cells[3] if len(cells) > 3 else None,
            "owner_bin": "[ИИН скрыт]" if priv else (owner_xin or None),
            "owner_name": "[Физлицо / ИП скрыто по правилам приватности]" if priv else _mask_private(owner_name),
            "tags": tags or None,
            "authority_bin": auth_bin or None,
            "status": status or None,
            "url": href,
        })
        if len(items) >= max_items:
            break

    return {
        "query": _clean_text(query) or None,
        "owner_bin": params.get("flOwnerXin"),
        "number": params.get("flLocNumber"),
        "page": page_num,
        "pages_count": _extract_max_page(soup),
        "count": len(items),
        "items": items,
    }


def search_licenses(
    query: str = "",
    owner_bin: str = "",
    number: str = "",
    page: int = 1,
    limit: int = 20,
) -> dict[str, Any]:
    """Поиск лицензий на недропользование (ОПИ, ТПИ, разведка, добыча) на minerals.e-qazyna.kz.

    Запрос: GET https://minerals.e-qazyna.kz/ru/guest/reestr/license/list
    """
    return _search_lic_or_contract(
        "/ru/guest/reestr/license/list",
        query=query,
        owner_bin=owner_bin,
        number=number,
        page=page,
        limit=limit,
    )


def search_contracts(
    query: str = "",
    owner_bin: str = "",
    number: str = "",
    page: int = 1,
    limit: int = 20,
) -> dict[str, Any]:
    """Поиск контрактов на недропользование (ТПИ, углеводороды) на minerals.e-qazyna.kz.

    Запрос: GET https://minerals.e-qazyna.kz/ru/guest/reestr/contract/list
    """
    return _search_lic_or_contract(
        "/ru/guest/reestr/contract/list",
        query=query,
        owner_bin=owner_bin,
        number=number,
        page=page,
        limit=limit,
    )


def get_license_or_contract(object_id: str | int) -> dict[str, Any]:
    """Подробная карточка лицензии или контракта на недропользование по object_id.

    Запрос: GET https://minerals.e-qazyna.kz/ru/guest/reestr/contract/list/<id>/View
    """
    oid = re.sub(r"\D+", "", str(object_id or ""))
    if not oid:
        raise ValueError(f"Ожидался числовой object_id лицензии/контракта, получено: {object_id!r}")
    url = f"{BASE}/ru/guest/reestr/contract/list/{oid}/View"
    soup = _get_soup(url)

    for tag in soup.select("head, header, nav, footer, script, style, .left-side-menu, .navbar-custom"):
        tag.decompose()
    lines = [_clean_text(ln) for ln in soup.get_text("\n").splitlines() if _clean_text(ln)]

    title = None
    status = None
    owner_raw = None
    authority_raw = None
    validity = None
    regions = None

    for idx, ln in enumerate(lines):
        if title is None and (ln.startswith("Лицензия") or ln.startswith("Контракт")) and "№" in ln:
            title = ln
        elif ln == "Статус лицензии/контракта" and idx + 1 < len(lines):
            status = lines[idx + 1]
        elif ln == "Недропользователь" and idx + 1 < len(lines):
            owner_raw = lines[idx + 1]
        elif ln == "Рабочий орган" and idx + 1 < len(lines):
            authority_raw = lines[idx + 1]
        elif ln == "Срок действия с-по" and idx + 1 < len(lines):
            validity = lines[idx + 1]
        elif ln == "Области по контуру" and idx + 1 < len(lines) and lines[idx + 1] not in ("Лицензия", "Контракт", "Контур"):
            regions = lines[idx + 1]

    if not title and not status and not owner_raw:
        raise LayoutChanged(f"minerals.e-qazyna.kz: не удалось разобрать карточку {oid}")

    owner_bin = None
    if owner_raw:
        bm = _BIN_12_RE.search(owner_raw)
        if bm:
            owner_bin = "[ИИН скрыт]" if _is_individual_iin(bm.group(1)) else bm.group(1)
    is_priv_owner = owner_bin == "[ИИН скрыт]" or _is_individual_entity(owner_bin, owner_raw)
    if is_priv_owner:
        owner_bin = "[ИИН скрыт]"

    auth_bin = None
    if authority_raw:
        bm = _BIN_12_RE.search(authority_raw)
        if bm:
            auth_bin = bm.group(1)

    return {
        "object_id": oid,
        "title": _mask_private(title),
        "status": status,
        "owner_bin": owner_bin,
        "owner": "[Физлицо / ИП скрыто по правилам приватности]" if is_priv_owner else _mask_private(owner_raw),
        "authority_bin": auth_bin,
        "validity_period": validity,
        "regions": regions,
        "url": url,
    }


def search_mineral_objects(
    query: str = "",
    kind: str = "tpi",
    page: int = 1,
    limit: int = 20,
) -> dict[str, Any]:
    """Поиск участков и месторождений полезных ископаемых на minerals.e-qazyna.kz.

    Параметры:
    - query: часть названия месторождения/участка;
    - kind: "tpi" (твердые полезные ископаемые, по умолчанию) или "hc" / "hydrocarbons" (углеводороды);
    - page: номер страницы (с 1);
    - limit: максимум записей (1..50, по умолчанию 20).
    """
    norm_kind = _clean_text(kind).lower()
    if norm_kind in ("tpi", "тпи", "solid", "minerals", ""):
        endpoint = "/ru/guest/reestr/objects-tpi/list"
        kind_key = "tpi"
    elif norm_kind in ("hc", "uvs", "увс", "hydrocarbons", "углеводороды", "oil", "gas"):
        endpoint = "/ru/guest/reestr/objects-hc/list"
        kind_key = "hc"
    else:
        raise ValueError("Укажите kind='tpi' (твердые полезные ископаемые) или kind='hc' (углеводороды).")

    params: dict[str, Any] = {"oq": ""}
    if query and _clean_text(query):
        params["flNameRu"] = _clean_text(query)
    page_num = max(1, int(page or 1))
    if page_num > 1:
        params["p"] = page_num

    soup = _get_soup(endpoint, params=params)
    _, raw_rows = _extract_table_rows(soup)
    max_items = max(1, min(int(limit or 20), 50))

    items: list[dict[str, Any]] = []
    for cells, href in raw_rows:
        if kind_key == "tpi":
            # 0=Действия, 1=Id субъекта, 2=Id торга, 3=Наименование (рус.), 4=БИН рабочего органа, 5=Блоки, 6=Статус, 7=Дата
            items.append({
                "kind": "tpi",
                "object_id": cells[1] if len(cells) > 1 else None,
                "auction_id": (cells[2] or None) if len(cells) > 2 else None,
                "name": _mask_private(cells[3] if len(cells) > 3 else None),
                "authority_bin": (cells[4] or None) if len(cells) > 4 else None,
                "blocks": (cells[5] or None) if len(cells) > 5 else None,
                "status": (cells[6] or None) if len(cells) > 6 else None,
                "created_at": (cells[7] or None) if len(cells) > 7 else None,
                "url": href,
            })
        else:
            # 0=Действия, 1=Id объекта, 2=Наименование рус., 3=Наименование каз., 4=Область, 5=Статус, 6=Тэг, 7=Малоизученная, 8=Дата
            items.append({
                "kind": "hc",
                "object_id": cells[1] if len(cells) > 1 else None,
                "name": _mask_private(cells[2] if len(cells) > 2 else None),
                "name_kz": _mask_private(cells[3] if len(cells) > 3 else None),
                "region": (cells[4] or None) if len(cells) > 4 else None,
                "status": (cells[5] or None) if len(cells) > 5 else None,
                "tag": (cells[6] or None) if len(cells) > 6 else None,
                "unexplored": (cells[7] or None) if len(cells) > 7 else None,
                "created_at": (cells[8] or None) if len(cells) > 8 else None,
                "url": href,
            })
        if len(items) >= max_items:
            break

    return {
        "kind": kind_key,
        "query": _clean_text(query) or None,
        "page": page_num,
        "pages_count": _extract_max_page(soup),
        "count": len(items),
        "items": items,
    }


if __name__ == "__main__":
    import json

    print(json.dumps(search_licenses(query="Каз", limit=2), ensure_ascii=False, indent=2))
    print(json.dumps(get_subsoil_user("060740007346"), ensure_ascii=False, indent=2))
