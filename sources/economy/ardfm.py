"""Агентство РК по регулированию и развитию финансового рынка (АРРФР / gov.kz/ardfm).

Открытые реестры лицензированных финансовых организаций и список организаций с признаками
недобросовестной деятельности (нелицензированные брокеры, псевдоинвестпроекты, финансовые пирамиды).
Работает без входа, без ключа API и без капчи.

Что проверено 31.12.2026:
- Список организаций с признаками недобросовестной деятельности (официальный PDF документа
  gov.kz id=318075, обновляется АРРФР):
  GET /api/v1/public/content-manager/documents/318075 -> прямая ссылка на PDF-файл,
  разбираемый встроенным декодером ToUnicode CMap (без внешних PDF-библиотек).
- Реестр микрофинансовых организаций, кредитных товариществ и ломбардов (XLSX, doc id=282950):
  GET /api/v1/public/content-manager/documents/282950 -> последняя выгрузка XLSX (900+ организаций).
- Реестр действующих коллекторских агентств (XLSX, doc id=230091):
  GET /api/v1/public/content-manager/documents/230091 -> последняя выгрузка XLSX.
- SSR-реестры лицензированных организаций на gov.kz/memleket/entities/ardfm/financial-organizations/<id>:
  24 (банки второго уровня), 25 (страховые), 26 (страховые брокеры), 30 (ипотечные),
  37 (кредитные бюро), 42 (кастодианы), 48 (брокеры-дилеры), 50 (управляющие инвестпортфелем),
  183 (УИП пенсионных активов), 250 (сервисные компании), 317 (клиринговые).
- Новости АРРФР о лишении/приостановлении лицензий и предупреждениях:
  GET /api/v2/search?text=<запрос>&period=&content_type=news&projects=ardfm

Приватность: номера телефонов, личные email и возможные ИИН физлиц не возвращаются и маскируются.
"""
from __future__ import annotations

import concurrent.futures
import io
import json
import os
import re
import sys
import tempfile
import threading
import time
import zlib
from pathlib import Path
from typing import Any

import requests
from bs4 import BeautifulSoup

_SRC_ROOT = str(Path(__file__).resolve().parent.parent)
if _SRC_ROOT not in sys.path:
    sys.path.append(_SRC_ROOT)
import _http  # noqa: E402

BASE = "https://www.gov.kz"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (kz-osint-sources)",
    "Accept-Language": "ru",
}
TIMEOUT = 30

BLACKLIST_DOC_ID = "318075"
MFO_REGISTRY_DOC_ID = "282950"
COLLECTORS_REGISTRY_DOC_ID = "230091"

# Категории SSR-реестров АРРФР (/memleket/entities/ardfm/financial-organizations/<id>)
SSR_CATEGORIES: dict[str, tuple[int, str]] = {
    "banks": (24, "Банки второго уровня"),
    "insurance": (25, "Страховые (перестраховочные) организации"),
    "insurance_brokers": (26, "Страховые брокеры"),
    "mortgage": (30, "Ипотечные организации"),
    "credit_bureaus": (37, "Кредитные бюро"),
    "custodians": (42, "Кастодианы"),
    "brokers": (48, "Брокеры-дилеры"),
    "investment_managers": (50, "Управляющие инвестиционным портфелем"),
    "pension_managers": (183, "УИП пенсионных активов"),
    "service_companies": (250, "Сервисные компании"),
    "clearing": (317, "Клиринговые организации"),
}

ALL_CATEGORIES: dict[str, str] = {
    **{k: v[1] for k, v in SSR_CATEGORIES.items()},
    "mfo": "Микрофинансовые организации, кредитные товарищества и ломбарды (XLSX)",
    "collectors": "Действующие коллекторские агентства (XLSX)",
}

_CATEGORY_ALIASES: dict[str, str] = {
    "bank": "banks",
    "banks": "banks",
    "банк": "banks",
    "банки": "banks",
    "бву": "banks",
    "insurance": "insurance",
    "страховые": "insurance",
    "страхование": "insurance",
    "insurance_brokers": "insurance_brokers",
    "страховые брокеры": "insurance_brokers",
    "brokers": "brokers",
    "broker": "brokers",
    "брокеры": "brokers",
    "брокер": "brokers",
    "рцб": "brokers",
    "investment_managers": "investment_managers",
    "уип": "investment_managers",
    "управляющие": "investment_managers",
    "pension_managers": "pension_managers",
    "custodians": "custodians",
    "кастодианы": "custodians",
    "mortgage": "mortgage",
    "ипотечные": "mortgage",
    "credit_bureaus": "credit_bureaus",
    "кредитные бюро": "credit_bureaus",
    "service_companies": "service_companies",
    "clearing": "clearing",
    "mfo": "mfo",
    "мфо": "mfo",
    "микрофинансовые": "mfo",
    "ломбард": "mfo",
    "ломбарды": "mfo",
    "кт": "mfo",
    "collectors": "collectors",
    "collector": "collectors",
    "коллекторы": "collectors",
    "коллекторские": "collectors",
}

_INDIVIDUAL_IIN_RE = re.compile(r"(?<!\d)\d{4}[0-3]\d{7}(?!\d)")
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?7|8)[\s\-()]*7(?:\d{2}[\s\-()]*\d{3}|\d{3}[\s\-()]*\d{2})[\s\-()]*\d{2}[\s\-()]*\d{2}(?!\d)")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_BIN_12_RE = re.compile(r"(?<!\d)(\d{4}[4-6]\d{7})(?!\d)")
_PRIVATE_FIELD_KEYS = ("телефон", "факс", "e-mail", "email", "почта", "мобильн", "контактн")
_QUOTES_RE = re.compile(r"""[«»"'„“”`]+""")

_CACHE: dict[str, tuple[float, Any]] = {}
_CACHE_LOCK = threading.Lock()
_CACHE_TTL = 1800.0
_DISK_CACHE_TTL = 43200.0
_DISK_CACHE_DIR = Path(tempfile.gettempdir()) / "kz_osint_ardfm_cache"


class LayoutChanged(RuntimeError):
    """Формат ответа или файла АРРФР на gov.kz изменился."""


def _disk_cache_enabled() -> bool:
    if os.environ.get("KZ_OSINT_ARDFM_DISK_CACHE", "1").strip().lower() in ("0", "false", "no", "off"):
        return False
    return not _http.is_mocked(requests, "get")


def _disk_cache_path(key: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", key)
    return _DISK_CACHE_DIR / f"{safe}.json"


def _disk_cache_get(key: str) -> Any:
    if not _disk_cache_enabled():
        return None
    path = _disk_cache_path(key)
    try:
        if not path.exists():
            return None
        if (time.time() - path.stat().st_mtime) >= _DISK_CACHE_TTL:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:  # noqa: BLE001
        return None


def _disk_cache_set(key: str, value: dict[str, Any]) -> None:
    if not _disk_cache_enabled():
        return
    tmp: Path | None = None
    try:
        _DISK_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        path = _disk_cache_path(key)
        tmp = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:  # noqa: BLE001
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass


def _cache_get(key: str, *, disk: bool = False) -> Any:
    with _CACHE_LOCK:
        entry = _CACHE.get(key)
        if entry and (time.time() - entry[0]) < _CACHE_TTL:
            return entry[1]
    if disk:
        on_disk = _disk_cache_get(key)
        if on_disk is not None:
            with _CACHE_LOCK:
                _CACHE[key] = (time.time(), on_disk)
            return on_disk
    return None


def _cache_set(key: str, value: Any, *, disk: bool = False) -> Any:
    with _CACHE_LOCK:
        _CACHE[key] = (time.time(), value)
    if disk and isinstance(value, dict):
        _disk_cache_set(key, value)
    return value


def _clean_text(text: Any) -> str:
    if text is None:
        return ""
    return re.sub(r"\s+", " ", str(text).replace("\xa0", " ")).strip()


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


def _norm_match(text: str) -> str:
    s = _QUOTES_RE.sub(" ", (text or "").lower())
    s = s.replace(chr(0x451), "е")
    s = re.sub(r"https?://(?:www\.)?", "", s)
    s = re.sub(r"[\s,.;:/()_-]+", " ", s)
    return s.strip()


def _is_individual_iin(value: str | int | None) -> bool:
    digits = re.sub(r"\D+", "", str(value or ""))
    return len(digits) == 12 and digits[4] in "0123"


def _clean_bin(value: str | int | None) -> str:
    digits = re.sub(r"\D+", "", str(value or ""))
    return digits if (len(digits) == 12 and digits[4] in "456") else ""


def _asset_url(path: str | None) -> str | None:
    if not path:
        return None
    p = str(path).strip()
    if not p:
        return None
    if p.startswith(("http://", "https://")):
        return p
    if p.startswith("/uploads"):
        return BASE + "/api/v1/public/assets" + p[len("/uploads"):]
    if p.startswith("/"):
        return BASE + p
    return f"{BASE}/{p}"


def _fetch_doc_meta(doc_id: str) -> dict[str, Any]:
    url = f"{BASE}/api/v1/public/content-manager/documents/{doc_id}"
    r = _http.get(url, headers={**HEADERS, "Accept": "application/json"}, timeout=TIMEOUT, requests_mod=requests)
    r.raise_for_status()
    try:
        data = r.json()
    except ValueError as exc:
        raise LayoutChanged(f"gov.kz/ardfm: ожидался JSON для документа {doc_id}") from exc
    if not isinstance(data, dict) or not data.get("id"):
        raise LayoutChanged(f"gov.kz/ardfm: неожиданный формат карточки документа {doc_id}")
    files: list[dict[str, Any]] = []
    for key in ("full_text", "other_files"):
        for f in data.get(key) or []:
            if not isinstance(f, dict):
                continue
            furl = _asset_url(f.get("document"))
            if furl:
                files.append({"name": _clean_text(f.get("name") or f.get("title")), "url": furl})
    return {
        "id": str(data.get("id")),
        "title": _clean_text(data.get("title")),
        "updated_date": str(data.get("updated_date") or "")[:10] or None,
        "files": files,
        "url": f"{BASE}/memleket/entities/ardfm/documents/details/{doc_id}?lang=ru",
    }


def _pick_latest_file(files: list[dict[str, Any]], ext: str) -> str:
    ext_l = ext.lower()
    matched = [f["url"] for f in files if f["url"].lower().endswith(ext_l)]
    if not matched:
        raise LayoutChanged(f"АРРФР: среди вложений не найден файл с расширением {ext_l}")
    # URL gov.kz содержат дату /YYYY/M/D/..., сортируем по (year, month, day) и строке URL.
    def _sort_key(u: str) -> tuple[int, int, int, str]:
        m = re.search(r"/(\d{4})/(\d{1,2})/(\d{1,2})/", u)
        if m:
            return (int(m.group(1)), int(m.group(2)), int(m.group(3)), u)
        return (0, 0, 0, u)

    return sorted(matched, key=_sort_key)[-1]


def _extract_pdf_blocks(raw_pdf: bytes) -> list[str]:
    """Извлекает текстовые блоки из PDF (с учетом индивидуальных ToUnicode CMap для каждого шрифта)."""
    if not raw_pdf.startswith(b"%PDF"):
        raise LayoutChanged("АРРФР: скачанный файл списка недобросовестных не является PDF")

    objs: dict[int, bytes] = {}
    for m in re.finditer(rb"(\d+)\s+0\s+obj\b(.*?)endobj", raw_pdf, re.S):
        objs[int(m.group(1))] = m.group(2)

    def _decompress(body: bytes) -> bytes:
        sm = re.search(rb"stream\r?\n(.*?)\r?\nendstream", body, re.S)
        if not sm:
            return b""
        payload = sm.group(1)
        if b"/FlateDecode" in body:
            try:
                return zlib.decompress(payload)
            except zlib.error:
                return b""
        return payload

    def _parse_cmap(data: bytes) -> dict[int, str]:
        txt = data.decode("latin1", errors="ignore")
        cmap: dict[int, str] = {}
        for blk in re.findall(r"beginbfchar(.*?)endbfchar", txt, re.S):
            for cm in re.finditer(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", blk):
                try:
                    cmap[int(cm.group(1), 16)] = bytes.fromhex(cm.group(2)).decode("utf-16-be")
                except Exception:
                    pass
        for blk in re.findall(r"beginbfrange(.*?)endbfrange", txt, re.S):
            for cm in re.finditer(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", blk):
                start, end, dst = int(cm.group(1), 16), int(cm.group(2), 16), int(cm.group(3), 16)
                if end < start or (end - start) > 4096:
                    continue
                for code in range(start, end + 1):
                    cp = dst + (code - start)
                    if 0 <= cp <= 0x10FFFF:
                        cmap[code] = chr(cp)
            for cm in re.finditer(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*\[(.*?)\]", blk, re.S):
                start = int(cm.group(1), 16)
                for idx, hx in enumerate(re.findall(r"<([0-9A-Fa-f]+)>", cm.group(3))):
                    try:
                        cmap[start + idx] = bytes.fromhex(hx).decode("utf-16-be")
                    except Exception:
                        pass
        return cmap

    font_cmaps: dict[int, dict[int, str]] = {}
    for oid, body in objs.items():
        tm = re.search(rb"/ToUnicode\s+(\d+)\s+0\s+R", body)
        if tm:
            tu_id = int(tm.group(1))
            if tu_id in objs:
                font_cmaps[oid] = _parse_cmap(_decompress(objs[tu_id]))

    # Определяем порядок страниц по Kids в /Type/Pages, либо по номеру объекта.
    page_ids: list[int] = []
    for body in objs.values():
        if re.search(rb"/Type\s*/Pages\b", body):
            km = re.search(rb"/Kids\s*\[(.*?)\]", body, re.S)
            if km:
                for pid in re.findall(rb"(\d+)\s+0\s+R", km.group(1)):
                    pi = int(pid)
                    if pi in objs and re.search(rb"/Type\s*/Page\b", objs[pi]) and not re.search(rb"/Type\s*/Pages\b", objs[pi]):
                        if pi not in page_ids:
                            page_ids.append(pi)
    if not page_ids:
        page_ids = [
            oid for oid, body in sorted(objs.items())
            if re.search(rb"/Type\s*/Page\b", body) and not re.search(rb"/Type\s*/Pages\b", body)
        ]

    blocks: list[str] = []
    for pid in page_ids:
        body = objs[pid]
        res_body = body
        rm = re.search(rb"/Resources\s+(\d+)\s+0\s+R", body)
        if rm and int(rm.group(1)) in objs:
            res_body = objs[int(rm.group(1))]
        font_map: dict[str, dict[int, str]] = {}
        fm = re.search(rb"/Font\s*<<(.*?)>>", res_body, re.S)
        if fm:
            for fn, fid in re.findall(rb"(/F\d+)\s+(\d+)\s+0\s+R", fm.group(1)):
                fid_i = int(fid)
                if fid_i in font_cmaps:
                    font_map[fn.decode("ascii")] = font_cmaps[fid_i]

        c_ids: list[int] = []
        cm = re.search(rb"/Contents\s+(\d+)\s+0\s+R", body)
        if cm:
            c_ids = [int(cm.group(1))]
        else:
            ca = re.search(rb"/Contents\s*\[(.*?)\]", body, re.S)
            if ca:
                c_ids = [int(x) for x in re.findall(rb"(\d+)\s+0\s+R", ca.group(1))]

        for cid in c_ids:
            stream = _decompress(objs.get(cid, b"")).decode("latin1", errors="ignore")
            cur_font = ""
            for bt in re.findall(r"BT(.*?)ET", stream, re.S):
                parts: list[str] = []
                for tok in re.finditer(r"(/F\d+)\s+[\d.]+\s+Tf|<([0-9A-Fa-f]{2,})>|\(([^()]*)\)", bt):
                    if tok.group(1):
                        cur_font = tok.group(1)
                    elif tok.group(2):
                        hx = tok.group(2)
                        cmap = font_map.get(cur_font, {})
                        is_single_byte = bool(cmap) and max(cmap) <= 0xFF
                        step = 2 if is_single_byte else (4 if len(hx) % 4 == 0 else 2)
                        for i in range(0, len(hx), step):
                            parts.append(cmap.get(int(hx[i : i + step], 16), ""))
                    elif tok.group(3):
                        parts.append(tok.group(3))
                text = _clean_text("".join(parts))
                if text:
                    blocks.append(text)
    return blocks


def _parse_blacklist_blocks(blocks: list[str]) -> list[dict[str, Any]]:
    """Преобразует плоские текстовые блоки PDF АРРФР в список записей (номер, название, сайт, раздел)."""
    entries: list[dict[str, Any]] = []
    section = "Нелицензированная деятельность на финансовом рынке"
    i = 0
    n = len(blocks)
    while i < n:
        blk = blocks[i]
        low = blk.lower()
        if "привлечению денег от граждан" in low or "гарантированного дохода" in low:
            section = "Признаки финансовой пирамиды / незаконного привлечения средств"
            i += 1
            continue
        if blk.isdigit() and 1 <= int(blk) <= 2000:
            num = int(blk)
            # Собираем следующие текстовые блоки до следующего порядкового номера или смены раздела.
            tail: list[str] = []
            j = i + 1
            while j < n:
                nxt = blocks[j]
                nxt_low = nxt.lower()
                if nxt.isdigit() and 1 <= int(nxt) <= 2000:
                    # Ожидаемый следующий номер в таблице (обычно num+1 или перезапуск с 1 в новом разделе).
                    nxt_num = int(nxt)
                    if nxt_num == num + 1 or (nxt_num == 1 and len(tail) >= 1):
                        break
                if "привлечению денег от граждан" in nxt_low or "компаниялар атауы" in nxt_low:
                    break
                if nxt_low.startswith("список лиц"):
                    break
                tail.append(nxt)
                j += 1
            if tail:
                websites: list[str] = []
                names: list[str] = []
                for t in tail:
                    tl = t.lower()
                    if "нет информации о наличии сайта" in tl or "сайттың болуы туралы" in tl:
                        continue
                    if re.search(r"https?://|t\.me/|instagram\.com|(?<![a-z0-9._%+-])@[a-z0-9_.-]+|\b[a-z0-9-]+\.(?:com|kz|io|org|net|pro|ru|co|biz|info|systems|fund|trade|online|site|club|cc|app|ai)\b", tl):
                        websites.append(t)
                    elif len(t) <= 2 and t in ("*", "-"):
                        continue
                    else:
                        names.append(t)
                name = _clean_text(" ".join(names))
                if not name and websites:
                    name = websites[0]
                if name:
                    entries.append({
                        "number": num,
                        "name": _mask_private(name),
                        "website": _mask_private("; ".join(websites)) if websites else None,
                        "section": section,
                    })
            i = j
            continue
        i += 1
    return entries


def _load_blacklist() -> dict[str, Any]:
    cached = _cache_get("blacklist", disk=True)
    if cached is not None:
        return cached
    meta = _fetch_doc_meta(BLACKLIST_DOC_ID)
    pdf_url = _pick_latest_file(meta["files"], ".pdf")
    r = _http.get(pdf_url, headers=HEADERS, timeout=TIMEOUT, requests_mod=requests)
    r.raise_for_status()
    blocks = _extract_pdf_blocks(r.content)
    entries = _parse_blacklist_blocks(blocks)
    if not entries:
        raise LayoutChanged("АРРФР: не удалось извлечь записи из PDF списка недобросовестных организаций")
    payload = {
        "title": meta["title"],
        "updated_date": meta["updated_date"],
        "source_url": meta["url"],
        "pdf_url": pdf_url,
        "total": len(entries),
        "entries": entries,
    }
    return _cache_set("blacklist", payload, disk=True)


def check_blacklist(query: str = "", limit: int = 30) -> dict[str, Any]:
    """Проверка по официальному черному списку АРРФР (организации с признаками недобросовестной деятельности).

    Включает компании с признаками нелицензированной деятельности (псевдоброкеры, форекс,
    крипто-/инвест-проекты) и организации с признаками финансовых пирамид из документа АРРФР
    на gov.kz (id=318075).

    Параметры:
    - query: название компании/проекта или домен сайта (например "Halykcompany", "tradingteck.com",
      "Каспий нефть"). Если пусто, возвращает первые limit записей списка;
    - limit: максимум записей в ответе (1..100, по умолчанию 30).
    """
    data = _load_blacklist()
    entries = data["entries"]
    max_items = max(1, min(int(limit or 30), 100))
    q_norm = _norm_match(query)

    if not q_norm:
        matches = entries[:max_items]
    else:
        tokens = [t for t in q_norm.split() if len(t) >= 2]
        matches = []
        for it in entries:
            hay = _norm_match(f"{it.get('name') or ''} {it.get('website') or ''}")
            if q_norm in hay or (tokens and all(tok in hay for tok in tokens)):
                matches.append(it)
                if len(matches) >= max_items:
                    break

    return {
        "query": _clean_text(query) or None,
        "found": bool(matches) if q_norm else None,
        "matched_count": len(matches),
        "total_in_blacklist": data["total"],
        "updated_date": data["updated_date"],
        "source_url": data["source_url"],
        "pdf_url": data["pdf_url"],
        "items": matches,
    }


def _load_ssr_category(cat_key: str) -> dict[str, Any]:
    cache_key = f"ssr:{cat_key}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached
    cat_id, cat_title = SSR_CATEGORIES[cat_key]
    url = f"{BASE}/memleket/entities/ardfm/financial-organizations/{cat_id}?lang=ru"
    r = _http.get(url, headers=HEADERS, timeout=TIMEOUT, requests_mod=requests)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    cards = soup.select(".financial-page__list .collapse, .collapse-group > div")
    if not cards:
        raise LayoutChanged(f"АРРФР: на странице {url} не найдены карточки организаций")

    items: list[dict[str, Any]] = []
    for card in cards:
        header = card.select_one(".collapse__header, span.whitespace-pre-line")
        raw_name = _clean_text(header.get_text(" ")) if header else ""
        # Убираем ведущий номер ("1. АО ...")
        name = re.sub(r"^\d+\.\s*", "", raw_name).strip()
        if not name:
            continue

        # Парсим пары поле/значение из тела карточки (исключаем телефоны и личные email).
        fields: dict[str, str] = {}
        bin_val = None
        body_el = card.select_one(".collapse__body") or card
        raw_lines = [_clean_text(x) for x in body_el.get_text("\n").splitlines() if _clean_text(x)]
        # Идем по шаблону: Ключ / ":" / Значение (пропуская пустые значения, если за ними сразу ":")
        idx = 0
        while idx < len(raw_lines):
            if raw_lines[idx] == ":" and idx > 0 and idx + 1 < len(raw_lines):
                if idx + 2 < len(raw_lines) and raw_lines[idx + 2] == ":":
                    idx += 1
                    continue
                k = raw_lines[idx - 1].rstrip(":").strip()
                v = raw_lines[idx + 1].strip()
                kl = k.lower()
                if "бин" in kl and bin_val is None:
                    bm = _BIN_12_RE.search(v)
                    if bm:
                        bin_val = bm.group(1)
                if not any(pk in kl for pk in _PRIVATE_FIELD_KEYS) and v and v != ":":
                    fields[k] = _mask_private(v) or ""
                idx += 2
                continue
            idx += 1

        entry: dict[str, Any] = {
            "category": cat_key,
            "category_name": cat_title,
            "name": _mask_private(name),
            "bin": bin_val,
        }
        # Подбираем ключевые официальные поля (адрес, сайт, лицензия)
        for k, v in fields.items():
            kl = k.lower()
            if not v:
                continue
            if "адрес" in kl and "address" not in entry:
                entry["address"] = v
            elif ("сайт" in kl or "интернет" in kl) and "website" not in entry:
                entry["website"] = v
            elif "лиценз" in kl and "license" not in entry:
                entry["license"] = v
        items.append(entry)

    payload = {
        "category": cat_key,
        "category_name": cat_title,
        "source_url": url,
        "total": len(items),
        "items": items,
    }
    return _cache_set(cache_key, payload)


def _load_mfo_xlsx() -> dict[str, Any]:
    cached = _cache_get("xlsx:mfo", disk=True)
    if cached is not None:
        return cached
    import openpyxl  # noqa: PLC0415

    meta = _fetch_doc_meta(MFO_REGISTRY_DOC_ID)
    xlsx_url = _pick_latest_file(meta["files"], ".xlsx")
    r = _http.get(xlsx_url, headers=HEADERS, timeout=TIMEOUT, requests_mod=requests)
    r.raise_for_status()
    try:
        wb = openpyxl.load_workbook(io.BytesIO(r.content), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001
        raise LayoutChanged("АРРФР: скачанный файл реестра МФО не является корректным XLSX") from exc
    try:
        ws = wb[wb.sheetnames[0]]
        items: list[dict[str, Any]] = []
        header_seen = False
        for row in ws.iter_rows(values_only=True):
            cells = [_clean_text(c) for c in row]
            if not any(cells):
                continue
            if not header_seen:
                joined = " ".join(cells).lower()
                if "бин" in joined and ("наименование" in joined or "лиценз" in joined):
                    header_seen = True
                continue
            if len(cells) >= 4 and cells[0] == "1" and cells[1] == "2" and cells[2] == "3":
                continue
            if cells[0].lower().startswith("итого"):
                continue
            # Колонки: 0=№, 1=Наименование, 2=БИН, 3=Номер лицензии, 4=Дата выдачи, 5=Решение о выдаче, 9=Приостановление/лишение
            name = cells[1] if len(cells) > 1 else ""
            bin_val = _clean_bin(cells[2] if len(cells) > 2 else "")
            if not name and not bin_val:
                continue
            if not bin_val and name.lower() in ("номер", "наименование", ""):
                continue
            lic_num = cells[3] if len(cells) > 3 else ""
            lic_date = (cells[4][:10] if len(cells) > 4 and cells[4] else None)
            suspension = cells[9] if len(cells) > 9 and cells[9] else None
            # Определяем подтип по суффиксу номера лицензии (М=МФО, К=Кредитное товарищество, Л=Ломбард)
            subtype = "Микрофинансовая деятельность"
            if lic_num.upper().endswith((".М", ".M")):
                subtype = "МФО"
            elif lic_num.upper().endswith((".К", ".K")):
                subtype = "Кредитное товарищество"
            elif lic_num.upper().endswith((".Л", ".L")):
                subtype = "Ломбард"
            items.append({
                "category": "mfo",
                "category_name": subtype,
                "name": _mask_private(name),
                "bin": bin_val or None,
                "license_number": lic_num or None,
                "license_date": lic_date,
                "suspension_or_revocation": _mask_private(suspension),
            })
    finally:
        wb.close()

    if not items:
        raise LayoutChanged("АРРФР: не удалось разобрать реестр МФО/ломбардов/КТ из XLSX")
    payload = {
        "category": "mfo",
        "category_name": ALL_CATEGORIES["mfo"],
        "updated_date": meta["updated_date"],
        "source_url": meta["url"],
        "file_url": xlsx_url,
        "total": len(items),
        "items": items,
    }
    return _cache_set("xlsx:mfo", payload, disk=True)


def _load_collectors_xlsx() -> dict[str, Any]:
    cached = _cache_get("xlsx:collectors", disk=True)
    if cached is not None:
        return cached
    import openpyxl  # noqa: PLC0415

    meta = _fetch_doc_meta(COLLECTORS_REGISTRY_DOC_ID)
    xlsx_url = _pick_latest_file(meta["files"], ".xlsx")
    r = _http.get(xlsx_url, headers=HEADERS, timeout=TIMEOUT, requests_mod=requests)
    r.raise_for_status()
    try:
        wb = openpyxl.load_workbook(io.BytesIO(r.content), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001
        raise LayoutChanged("АРРФР: скачанный файл реестра коллекторов не является корректным XLSX") from exc
    try:
        ws = wb[wb.sheetnames[0]]
        items: list[dict[str, Any]] = []
        header_seen = False
        for row in ws.iter_rows(values_only=True):
            cells = [_clean_text(c) for c in row]
            if not any(cells):
                continue
            if not header_seen:
                joined = " ".join(cells).lower()
                if "наименование коллектор" in joined or ("номер учетной" in joined and "бизнес" in joined):
                    header_seen = True
                continue
            # Пропускаем строку нумерации колонок ("1", "2", "3", ...)
            if len(cells) >= 4 and cells[0] == "1" and cells[1] == "2" and cells[2] == "3":
                continue
            reg_num = cells[1] if len(cells) > 1 else ""
            name = cells[2] if len(cells) > 2 else ""
            bin_val = _clean_bin(cells[3] if len(cells) > 3 else "")
            if not name and not bin_val:
                continue
            # Колонку 6 (телефоны/email) намеренно не берем по правилам приватности.
            address = cells[5] if len(cells) > 5 else None
            included_at = (cells[7][:10] if len(cells) > 7 and cells[7] else None)
            excluded_at = (cells[8][:10] if len(cells) > 8 and cells[8] else None)
            items.append({
                "category": "collectors",
                "category_name": "Коллекторское агентство",
                "name": _mask_private(name),
                "bin": bin_val or None,
                "registration_number": reg_num or None,
                "address": _mask_private(address),
                "included_date": included_at,
                "excluded_date": excluded_at,
            })
    finally:
        wb.close()

    if not items:
        raise LayoutChanged("АРРФР: не удалось разобрать реестр коллекторских агентств из XLSX")
    payload = {
        "category": "collectors",
        "category_name": ALL_CATEGORIES["collectors"],
        "updated_date": meta["updated_date"],
        "source_url": meta["url"],
        "file_url": xlsx_url,
        "total": len(items),
        "items": items,
    }
    return _cache_set("xlsx:collectors", payload, disk=True)


def _resolve_category(category: str) -> str:
    raw = _clean_text(category).lower()
    if raw in ALL_CATEGORIES:
        return raw
    if raw in _CATEGORY_ALIASES:
        return _CATEGORY_ALIASES[raw]
    raise ValueError(
        f"Неизвестная категория АРРФР {category!r}. Доступны: {', '.join(ALL_CATEGORIES)}"
    )


def _load_category(cat_key: str) -> dict[str, Any]:
    if cat_key == "mfo":
        return _load_mfo_xlsx()
    if cat_key == "collectors":
        return _load_collectors_xlsx()
    return _load_ssr_category(cat_key)


def list_licensed(
    category: str = "banks",
    query: str = "",
    limit: int = 30,
) -> dict[str, Any]:
    """Поиск по официальным реестрам лицензированных финансовых организаций АРРФР.

    Доступные категории (category):
    - banks (банки второго уровня)
    - insurance (страховые организации)
    - insurance_brokers (страховые брокеры)
    - brokers (брокеры-дилеры на РЦБ)
    - investment_managers (управляющие инвестпортфелем)
    - pension_managers (УИП пенсионных активов)
    - custodians (кастодианы)
    - mortgage (ипотечные организации)
    - credit_bureaus (кредитные бюро)
    - service_companies (сервисные компании)
    - clearing (клиринговые организации)
    - mfo (МФО, кредитные товарищества и ломбарды - полный XLSX реестр АРРФР)
    - collectors (коллекторские агентства - полный XLSX реестр АРРФР)

    Параметры:
    - category: код или русское название категории (по умолчанию "banks");
    - query: необязательный фильтр по названию, БИН (12 цифр) или номеру лицензии;
    - limit: максимум записей в ответе (1..100, по умолчанию 30).
    """
    cat_key = _resolve_category(category)
    if _is_individual_iin(query):
        raise ValueError("Передан ИИН физлица. Реестры АРРФР содержат только юридические лица.")
    data = _load_category(cat_key)
    max_items = max(1, min(int(limit or 30), 100))
    q_bin = _clean_bin(query)
    q_norm = _norm_match(query)

    items = data["items"]
    if q_bin:
        filtered = [it for it in items if (it.get("bin") or "") == q_bin]
    elif q_norm:
        tokens = [t for t in q_norm.split() if len(t) >= 2]
        filtered = []
        for it in items:
            hay = _norm_match(
                f"{it.get('name') or ''} {it.get('license_number') or ''} {it.get('license') or ''} "
                f"{it.get('registration_number') or ''} {it.get('website') or ''}"
            )
            if q_norm in hay or (tokens and all(tok in hay for tok in tokens)):
                filtered.append(it)
    else:
        filtered = items

    return {
        "category": cat_key,
        "category_name": data["category_name"],
        "query": _clean_text(query) or None,
        "total_in_registry": data["total"],
        "matched_count": len(filtered),
        "updated_date": data.get("updated_date"),
        "source_url": data["source_url"],
        "items": filtered[:max_items],
    }


def search_enforcement_news(query: str = "лишении лиценз", limit: int = 10) -> list[dict[str, Any]]:
    """Поиск официальных новостей АРРФР о лишении/приостановлении лицензий и нелегальных схемах.

    Запрос: GET https://www.gov.kz/api/v2/search?text=<query>&period=&content_type=news&projects=ardfm
    """
    q = _clean_text(query) or "лишении лиценз"
    size = max(1, min(int(limit or 10), 50))
    r = _http.get(
        f"{BASE}/api/v2/search",
        params={"text": q, "period": "", "content_type": "news", "projects": "ardfm", "size": size, "page": 1},
        headers={**HEADERS, "Accept": "application/json"},
        timeout=TIMEOUT,
        requests_mod=requests,
    )
    r.raise_for_status()
    try:
        rows = r.json()
    except ValueError as exc:
        raise LayoutChanged("gov.kz/ardfm: ожидался JSON от /api/v2/search") from exc
    if not isinstance(rows, list):
        raise LayoutChanged("gov.kz/ardfm: /api/v2/search вернул не список")
    out: list[dict[str, Any]] = []
    for row in rows[:size]:
        if not isinstance(row, dict):
            continue
        ci = row.get("content_item") or {}
        nid = str(row.get("id") or ci.get("id") or "")
        title = _mask_private(ci.get("title") or row.get("title"))
        out.append({
            "id": nid,
            "title": title,
            "created_date": str(ci.get("created_date") or "")[:19] or None,
            "url": f"{BASE}/memleket/entities/ardfm/press/news/details/{nid}?lang=ru" if nid else None,
        })
    return out


def check_financial_org(query_or_bin: str) -> dict[str, Any]:
    """Сквозная проверка финансовой организации или инвестпроекта по базам АРРФР за 1 вызов.

    Одновременно проверяет:
    1. Черный список АРРФР (организации с признаками недобросовестной деятельности и финпирамид);
    2. Ключевые реестры лицензированных организаций (банки, страховые, брокеры-дилеры,
       управляющие инвестпортфелем, МФО/ломбарды/КТ, коллекторские агентства);
    3. Официальные новости АРРФР о лишении/приостановлении лицензий и предупреждениях.

    Параметры:
    - query_or_bin: название компании/проекта, домен сайта или 12-значный БИН юрлица.
    """
    q = _clean_text(query_or_bin)
    if not q:
        raise ValueError("Укажите название финансовой организации, домен или БИН (12 цифр).")
    if _is_individual_iin(q):
        raise ValueError("Передан ИИН физлица. Модуль АРРФР проверяет только юридические лица и финпроекты.")

    errors: dict[str, str] = {}
    blacklist_res: dict[str, Any] | None = None
    licensed_matches: list[dict[str, Any]] = []
    checked_categories: list[str] = []
    enforcement_news: list[dict[str, Any]] = []

    reg_cats = ("banks", "insurance", "brokers", "investment_managers", "mfo", "collectors")

    def _run_bl() -> dict[str, Any]:
        return check_blacklist(q, limit=10)

    def _run_reg(cat: str) -> dict[str, Any]:
        return list_licensed(cat, query=q, limit=5)

    def _run_news() -> list[dict[str, Any]]:
        return search_enforcement_news(q, limit=5)

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        f_bl = pool.submit(_run_bl)
        f_regs = {cat: pool.submit(_run_reg, cat) for cat in reg_cats}
        f_news = pool.submit(_run_news)

        try:
            blacklist_res = f_bl.result()
        except Exception as exc:  # noqa: BLE001
            errors["blacklist"] = f"{type(exc).__name__}: {exc}"

        for cat in reg_cats:
            try:
                res = f_regs[cat].result()
                checked_categories.append(cat)
                licensed_matches.extend(res["items"])
            except Exception as exc:  # noqa: BLE001
                errors[f"registry_{cat}"] = f"{type(exc).__name__}: {exc}"

        try:
            news_raw = f_news.result()
            action_words = ("лишен", "приостанов", "санкц", "штраф", "принудительн", "ликвидац", "недобросовест", "нелицензир")
            enforcement_news = [n for n in news_raw if any(w in (n.get("title") or "").lower() for w in action_words)]
        except Exception as exc:  # noqa: BLE001
            errors["enforcement_news"] = f"{type(exc).__name__}: {exc}"

    bl_items = (blacklist_res or {}).get("items") or []
    sanction_news = [
        n for n in enforcement_news
        if any(w in (n.get("title") or "").lower() for w in ("лишен", "приостанов", "санкц", "штраф", "принудительн", "ликвидац"))
    ]
    if bl_items:
        verdict = "BLACKLISTED"
        summary = f"ВНИМАНИЕ: найдено совпадений в черном списке АРРФР: {len(bl_items)}."
    elif licensed_matches:
        has_susp = any(it.get("suspension_or_revocation") or it.get("excluded_date") for it in licensed_matches)
        verdict = "LICENSED_WITH_RESTRICTIONS" if (has_susp or sanction_news) else "LICENSED"
        summary = (
            f"Найдена в лицензированных реестрах АРРФР ({len(licensed_matches)} записей)"
            + ("; есть отметки о приостановлении/исключении или новостях о санкциях." if verdict != "LICENSED" else ".")
        )
    elif enforcement_news:
        verdict = "ENFORCEMENT_MENTIONED"
        summary = "В действующих реестрах АРРФР не найдена, но упоминается в новостях регулятора о санкциях/лишении лицензий."
    elif blacklist_res is None and not checked_categories:
        verdict = "CHECK_FAILED"
        summary = "Не удалось проверить организацию: ни черный список, ни реестры АРРФР не ответили (см. errors)."
    else:
        verdict = "NOT_FOUND_IN_ARDFM"
        partial_note = f" (часть реестров не ответила: {len(errors)})" if errors else ""
        summary = (
            f"Не найдена ни в черном списке АРРФР, ни в проверенных лицензированных реестрах{partial_note} "
            "(если проект зарегистрирован в МФЦА/AFSA, проверьте дополнительно через aifc_aix)."
        )

    return {
        "query": q,
        "verdict": verdict,
        "summary": summary,
        "blacklist_matches": bl_items,
        "blacklist_updated_date": (blacklist_res or {}).get("updated_date"),
        "licensed_matches": licensed_matches,
        "checked_categories": checked_categories,
        "enforcement_news": enforcement_news,
        "errors": errors,
        "manual_note": "Компании с лицензией МФЦА (AFSA) учитываются в отдельном реестре aifc_aix (publicreg.myafsa.com).",
    }


if __name__ == "__main__":
    import json

    print(json.dumps(check_blacklist("Halykcompany"), ensure_ascii=False, indent=2))
    print(json.dumps(list_licensed("banks", query="Kaspi", limit=3), ensure_ascii=False, indent=2))
