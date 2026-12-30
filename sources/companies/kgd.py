"""КГД МФ РК: открытая проверка юрлиц по БИН, реестрам неблагонадежных НП и фиктивных сделок.

Что проверено 25.12.2026 (без токена, без входа и без обхода капчи):
- GET /services/isnaportal/open-api/knp-taxpayer?taxpayerCode=<БИН> - базовые реквизиты юрлица
  (название на ru/kk/en, РНН, тип UL);
- GET /services/isnaportal/open-api/false-deal?iinBin=<БИН> - сделки без фактического выполнения работ;
- GET /services/isnaportal/open-api/tax-org/search?levels=1,2 - справочник 21 ДГД;
- GET /services/isnaportal/open-api/taxpayer-data/export/excel (BANKRUPT, INACTIVE, PSEUDO_ENTERPRISE,
  REGISTRATION_INVALID, REREGISTRATION_INVALID) и /export (AGENT_TAX_OVERDUE, ALL_SOCIAL_TAX_OVERDUE,
  ABSENT_ADDRESS) - актуальные официальные XLSX-реестры по региону ДГД.
- Официальное партнерское API find_taxpayer (/services/isnaportalsync/public/taxpayer-data)
  требует заголовок X-Portal-Token (переменная KGD_PORTAL_TOKEN).

Персональные данные частных лиц (ИИН/РНН руководителей и физлиц) не собираются и отбрасываются.
"""
from __future__ import annotations

import concurrent.futures
import io
import json
import os
import re
import sys
import tempfile
import time
import warnings
from pathlib import Path
from typing import Any

import requests

_SRC_ROOT = str(Path(__file__).resolve().parent.parent)
if _SRC_ROOT not in sys.path:
    sys.path.append(_SRC_ROOT)
import _http  # noqa: E402

BASE = "https://kgd.gov.kz/services/isnaportal/open-api"
PATH = "/services/isnaportalsync/public/taxpayer-data"
HEADERS = {"User-Agent": "Mozilla/5.0 (kz-osint-sources)", "Accept": "application/json"}
TIMEOUT = 30
MANUAL_URL = "https://kgd.gov.kz/ru/pages/info-services/find-taxpayer"

_EXCEL_CATEGORIES = {
    "BANKRUPT",
    "INACTIVE",
    "PSEUDO_ENTERPRISE",
    "REGISTRATION_INVALID",
    "REREGISTRATION_INVALID",
}
_PUBLISHED_CATEGORIES = {
    "AGENT_TAX_OVERDUE",
    "ALL_SOCIAL_TAX_OVERDUE",
    "ABSENT_ADDRESS",
}
DEFAULT_CATEGORIES = (
    "BANKRUPT",
    "INACTIVE",
    "PSEUDO_ENTERPRISE",
    "AGENT_TAX_OVERDUE",
    "ABSENT_ADDRESS",
)

_REGION_FALLBACK: dict[str, tuple[str, str]] = {
    "астана": ("6201", "ДГД по г. Астана"),
    "нур-султан": ("6201", "ДГД по г. Астана"),
    "astana": ("6201", "ДГД по г. Астана"),
    "алматы": ("6001", "ДГД по г. Алматы"),
    "almaty": ("6001", "ДГД по г. Алматы"),
    "шымкент": ("5901", "ДГД по г. Шымкент"),
    "shymkent": ("5901", "ДГД по г. Шымкент"),
    "акмолин": ("0301", "ДГД по Акмолинской области"),
    "актюбин": ("0601", "ДГД по Актюбинской области"),
    "алматинск": ("0901", "ДГД по Алматинской области"),
    "атырау": ("1501", "ДГД по Атырауской области"),
    "западно": ("2701", "ДГД по Западно-Казахстанской области"),
    "жамбыл": ("2101", "ДГД по Жамбылской области"),
    "караганд": ("3001", "ДГД по Карагандинской области"),
    "костанай": ("3901", "ДГД по Костанайской области"),
    "кызылорд": ("3301", "ДГД по Кызылординской области"),
    "мангистау": ("4301", "ДГД по Мангистауской области"),
    "павлодар": ("4501", "ДГД по Павлодарской области"),
    "северо": ("4801", "ДГД по Северо-Казахстанской области"),
    "туркестан": ("5801", "ДГД по Туркестанской области"),
    "восточно": ("1801", "ДГД по Восточно-Казахстанской области"),
    "жетысу": ("7001", "ДГД по области Жетісу"),
    "жетісу": ("7001", "ДГД по области Жетісу"),
    "абай": ("7101", "ДГД по области Абай"),
    "улытау": ("7201", "ДГД по области Ұлытау"),
    "ұлытау": ("7201", "ДГД по области Ұлытау"),
}

_CACHE: dict[str, tuple[float, Any]] = {}
_CACHE_TTL = 3600.0
_DISK_CACHE_TTL = 86400.0
_DISK_CACHE_DIR = Path(tempfile.gettempdir()) / "kz_osint_kgd_cache"


class LayoutChanged(RuntimeError):
    """Структура ответа КГД изменилась."""


def _host() -> str:
    return os.environ.get("KGD_PORTAL_HOST", "https://kgd.gov.kz").rstrip("/")


def _open_base() -> str:
    return _host() + "/services/isnaportal/open-api"


def _token(token: str | None) -> str:
    t = token or os.environ.get("KGD_PORTAL_TOKEN")
    if not t:
        raise RuntimeError(
            "Нужен токен КГД (X-Portal-Token): передайте token или задайте KGD_PORTAL_TOKEN. "
            "Без токена для базовой проверки юрлица используйте kgd_lookup_bin, kgd_check_false_deals "
            "и kgd_check_unreliable."
        )
    return t


def _clean_bin(value: str) -> str:
    digits = re.sub(r"\D+", "", str(value or ""))
    if len(digits) != 12:
        raise ValueError(f"Ожидается 12-значный БИН юридического лица, получено: {value!r}")
    return digits


def _norm(value: Any) -> str:
    return " ".join(str(value or "").lower().replace("\u0451", "е").split())


def find_taxpayer(bin_: str, name: str | None = None, nonresident: bool = False,
                  token: str | None = None) -> list[dict]:
    """Юрлицо по БИН (и по желанию названию) через партнерское API КГД (нужен KGD_PORTAL_TOKEN).

    GET <host>/services/isnaportalsync/public/taxpayer-data
        ?taxpayerCode=<БИН>&taxpayerType=UL|UL_NR&name=<название>
    Только юрлица: поиск ИП и частной практики идет по ИИН, его здесь не делаем.
    """
    params = {"taxpayerCode": bin_.strip(), "taxpayerType": "UL_NR" if nonresident else "UL"}
    if name:
        params["name"] = name
    r = _http.get(
        _host() + PATH, params=params,
        headers={"X-Portal-Token": _token(token), "Accept": "application/json"},
        timeout=TIMEOUT,
        requests_mod=requests,
    )
    r.raise_for_status()
    return r.json().get("taxpayerPortalSearchResponses", [])


def lookup_bin(bin_number: str) -> dict:
    """Открытый поиск юрлица по 12-значному БИН на kgd.gov.kz без токена и без капчи.
    Возвращает название на ru/kk/en, РНН и тип налогоплательщика (только юрлица UL)."""
    b = _clean_bin(bin_number)
    r = _http.get(
        f"{_open_base()}/knp-taxpayer",
        params={"taxpayerCode": b},
        headers=HEADERS,
        timeout=TIMEOUT,
        requests_mod=requests,
    )
    r.raise_for_status()
    data = r.json()
    if not isinstance(data, list):
        raise LayoutChanged("Неожиданный формат ответа knp-taxpayer")
    if not data:
        return {"found": False, "bin": b}
    rec = data[0]
    tp = str(rec.get("type") or "").upper()
    if tp and tp not in ("UL", "UL_NR", "JURIDICAL"):
        return {
            "found": False,
            "bin": b,
            "note": "Указанный номер относится не к юридическому лицу; сведения о частных лицах модуль не выводит.",
        }
    names = rec.get("name") if isinstance(rec.get("name"), dict) else {}
    return {
        "found": True,
        "bin": str(rec.get("code") or b),
        "rnn": rec.get("rnn"),
        "type": tp or "UL",
        "name_ru": names.get("ru"),
        "name_kk": names.get("kk"),
        "name_en": names.get("en"),
    }


def check_false_deals(bin_number: str) -> dict:
    """Открытая проверка юрлица по БИН на сделки без фактического выполнения работ (КГД, без токена)."""
    b = _clean_bin(bin_number)
    r = _http.get(
        f"{_open_base()}/false-deal",
        params={"iinBin": b},
        headers=HEADERS,
        timeout=TIMEOUT,
        requests_mod=requests,
    )
    r.raise_for_status()
    data = r.json()
    if not isinstance(data, list):
        raise LayoutChanged("Неожиданный формат ответа false-deal")
    records = [
        {
            "id": item.get("id"),
            "full_name": item.get("fullName"),
            "act_number": item.get("actNumber"),
            "preparation_date": item.get("preparationDate"),
            "created_date": item.get("createdDate"),
            "court_acts_count": len(item.get("courtActs") or []),
            "counterparty_lists_count": len(item.get("counterpartyLists") or []),
        }
        for item in data[:20]
        if isinstance(item, dict)
    ]
    return {
        "bin": b,
        "has_false_deals": bool(records),
        "count": len(data),
        "records": records,
    }


def _resolve_tax_org(region: str) -> tuple[str, str]:
    raw = str(region or "Астана").strip()
    if re.fullmatch(r"\d{4}", raw):
        return raw, f"ДГД {raw}"
    low = _norm(raw)
    for key, pair in _REGION_FALLBACK.items():
        if key in low:
            return pair
    cached = _CACHE.get("tax_orgs")
    if cached and (time.time() - cached[0]) < _CACHE_TTL:
        orgs = cached[1]
    else:
        r = _http.get(f"{_open_base()}/tax-org/search", params={"levels": "1,2"}, headers=HEADERS, timeout=TIMEOUT, requests_mod=requests)
        r.raise_for_status()
        orgs = r.json() if isinstance(r.json(), list) else []
        _CACHE["tax_orgs"] = (time.time(), orgs)
    for org in orgs:
        if not isinstance(org, dict):
            continue
        title = str(org.get("ru") or org.get("kk") or "")
        if low in _norm(title):
            code = str(org.get("code") or "")
            if code:
                return code, title
    return "6201", "ДГД по г. Астана"


def _load_registry_index(category: str, tax_org_code: str) -> dict[str, list[dict]]:
    cache_key = f"kgd_reg:{category}:{tax_org_code}"
    cached = _CACHE.get(cache_key)
    if cached and (time.time() - cached[0]) < _CACHE_TTL:
        return cached[1]

    disk_file = _DISK_CACHE_DIR / f"{category}_{tax_org_code}.json"
    try:
        if disk_file.exists() and (time.time() - disk_file.stat().st_mtime) < _DISK_CACHE_TTL:
            idx = json.loads(disk_file.read_text(encoding="utf-8"))
            if isinstance(idx, dict):
                _CACHE[cache_key] = (time.time(), idx)
                return idx
    except Exception:
        pass

    if category in _EXCEL_CATEGORIES:
        url = f"{_open_base()}/taxpayer-data/export/excel"
    elif category in _PUBLISHED_CATEGORIES:
        url = f"{_open_base()}/taxpayer-data/export"
    else:
        raise ValueError(f"Неизвестная категория реестра КГД: {category}")

    last_exc: Exception | None = None
    r = None
    for attempt in range(2):
        try:
            r = _http.get(
                url,
                params={"language": "rus", "type": category, "taxOrgCode": tax_org_code},
                headers={"User-Agent": HEADERS["User-Agent"]},
                timeout=90,
                requests_mod=requests,
            )
            r.raise_for_status()
            break
        except requests.exceptions.Timeout as exc:
            last_exc = exc
            if attempt == 0:
                time.sleep(1.0)
                continue
            raise
    if r is None and last_exc is not None:
        raise last_exc

    import openpyxl  # noqa: PLC0415

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        wb = openpyxl.load_workbook(io.BytesIO(r.content), read_only=True, data_only=True)
    ws = wb.active
    ws.reset_dimensions()
    rows_iter = ws.iter_rows(values_only=True)

    header_map: dict[str, int] = {}
    def _scan_header_row(row_vals: tuple) -> None:
        for idx, raw_c in enumerate(row_vals):
            col = _norm(raw_c)
            if not col:
                continue
            if ("бин" in col or "иин" in col) and "руковод" not in col:
                header_map.setdefault("bin", idx)
            elif ("наименован" in col) and "руковод" not in col and "органа" not in col:
                header_map.setdefault("name", idx)
            elif "окэд" in col or "вид экономической" in col:
                header_map.setdefault("oked", idx)
            elif "номер решения" in col or "решение суда" in col or "номер приказа" in col or "номер акта" in col:
                header_map.setdefault("doc_number", idx)
            elif "дата" in col:
                header_map.setdefault("doc_date", idx)
            elif "сумма задолженности" in col:
                header_map.setdefault("debt_total", idx)
            elif "основного долга" in col:
                header_map.setdefault("debt_main", idx)
            elif "пеня" in col:
                header_map.setdefault("penalty", idx)
            elif "штраф" in col:
                header_map.setdefault("fine", idx)

    pending_rows: list[tuple] = []
    for row in rows_iter:
        cells = [_norm(c) for c in row]
        if any(("бин" in c or "иин" in c) and "руковод" not in c for c in cells):
            _scan_header_row(row)
            # У части реестров (например AGENT_TAX_OVERDUE) подзаголовки колонок долга идут на следующей строке
            nxt = next(rows_iter, None)
            if nxt is not None:
                has_12d = any(re.fullmatch(r"\d{12}", re.sub(r"\D+", "", str(c or ""))) for c in nxt)
                if has_12d:
                    pending_rows.append(nxt)
                else:
                    _scan_header_row(nxt)
            break

    index: dict[str, list[dict]] = {}
    bin_idx = header_map.get("bin")
    if bin_idx is not None:
        def _all_data_rows():
            yield from pending_rows
            yield from rows_iter
        for row in _all_data_rows():
            if bin_idx >= len(row) or row[bin_idx] is None:
                continue
            raw_id = re.sub(r"\D+", "", str(row[bin_idx]))
            if len(raw_id) != 12:
                continue
            # Пропускаем записи без корпоративного наименования (физлица не индексируем)
            name_val = row[header_map["name"]] if "name" in header_map and header_map["name"] < len(row) else None
            name_str = str(name_val or "").strip()
            if not name_str:
                continue
            entry: dict[str, Any] = {"category": category, "bin": raw_id, "name": name_str}
            for field in ("oked", "doc_number", "doc_date", "debt_total", "debt_main", "penalty", "fine"):
                cidx = header_map.get(field)
                if cidx is not None and cidx < len(row) and row[cidx] not in (None, ""):
                    entry[field] = row[cidx]
            index.setdefault(raw_id, []).append(entry)
    wb.close()
    _CACHE[cache_key] = (time.time(), index)
    try:
        _DISK_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        disk_file.write_text(json.dumps(index, ensure_ascii=False, default=str), encoding="utf-8")
    except Exception:
        pass
    return index


def check_unreliable(bin_number: str, region: str = "Астана",
                     categories: list[str] | None = None) -> dict:
    """Открытая проверка юрлица по БИН в официальных XLSX-реестрах КГД (без токена и капчи).
    По умолчанию проверяет по региону ДГД: BANKRUPT (банкроты), INACTIVE (бездействующие),
    PSEUDO_ENTERPRISE (лжепредприятия), AGENT_TAX_OVERDUE (налоговая задолженность) и
    ABSENT_ADDRESS (отсутствующие по юрадресу). Данные о физлицах и ИИН руководителей исключены."""
    b = _clean_bin(bin_number)
    tax_org_code, tax_org_name = _resolve_tax_org(region)
    cats = [str(c).strip().upper() for c in (categories or DEFAULT_CATEGORIES)]

    matches: list[dict] = []
    checked: list[str] = []
    errors: dict[str, str] = {}

    def _check_one(cat: str) -> tuple[str, list[dict] | None, str | None]:
        try:
            idx = _load_registry_index(cat, tax_org_code)
            return cat, list(idx.get(b) or []), None
        except Exception as exc:
            return cat, None, str(exc)[:180]

    if len(cats) > 1:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(5, len(cats))) as pool:
            results = list(pool.map(_check_one, cats))
    else:
        results = [_check_one(c) for c in cats]

    for cat, found, err in results:
        if err is not None:
            errors[cat] = err
        else:
            checked.append(cat)
            if found:
                matches.extend(found)

    out: dict[str, Any] = {
        "bin": b,
        "tax_org_code": tax_org_code,
        "tax_org_name": tax_org_name,
        "checked_categories": checked,
        "is_unreliable": bool(matches),
        "hits": len(matches),
        "matches": matches,
    }
    if errors:
        out["errors"] = errors
    return out


if __name__ == "__main__":
    import json
    print(json.dumps(lookup_bin("941240000193"), ensure_ascii=False, indent=2))
