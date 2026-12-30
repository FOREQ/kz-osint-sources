"""Локальный индекс действующих НПА с zan.gov.kz.

Индекс это снимок карточек (номер, вид, дата, реквизиты, название, ссылка),
а не текстов. Поиск по нему идет офлайн, без запросов к сайту. Полный текст
найденного акта берется через zan_gov_kz.get_npa_full_text(zan_id).

Файл индекса: data/zan_npa_index.csv.gz (UTF-8, разделитель ";").
Дата снимка записана в data/zan_npa_index.meta.json.

Что убрано при сборке (build_index):
- утратившие силу и исполненные акты (берутся только со статусом new);
- акты с видом ИЗМ (изменения) и ДОП (дополнения);
- акты, название которых начинается с «О внесении изменений/дополнений»;
- акты «О признании утратившим(и) силу ...»;
- местные акты: акиматов, маслихатов, акимов районов, городов, поселков и
  сельских округов (по реквизитам на русском и казахском);
- карточки без реквизитов (это почти всегда местные акты).
Международные договоры, соглашения, конвенции и протоколы оставлены, у них
поле intl = 1.

Сборка делает около 260 запросов по 500 карточек и идет несколько минут.
Запускать с машины, откуда открывается zan.gov.kz (из Казахстана).
"""
from __future__ import annotations

import csv
import datetime as dt
import gzip
import io
import json
import re
import threading
import time
from pathlib import Path

try:
    from . import zan_gov_kz as zan
except ImportError:  # запуск как скрипта
    import zan_gov_kz as zan

DATA_DIR = Path(__file__).resolve().parent / "data"
INDEX_PATH = DATA_DIR / "zan_npa_index.csv.gz"
META_PATH = DATA_DIR / "zan_npa_index.meta.json"
FIELDS = ["id", "types", "intl", "date", "requisites", "title", "url"]

INTL = {"СОГЛ", "КОНВ", "ДОГ", "ПРОТ"}
DROP_TYPES = {"ИЗМ", "ДОП"}
RE_CHANGES = re.compile(r"^\s*О\s+внесении\s+(изменени|дополнени)", re.I)
RE_LOST = re.compile(r"утративш\S*\s+силу", re.I)
RE_LOCAL = re.compile(
    r"аким|маслихат|сельского округа|поселк|ревизионн"
    r"|юстиции [А-Яа-я\- ]*област|юстиции город|Управлени[ея] юстиции"
    r"|әкім|мәслихат|ауылдық|селолық|аудан|облысы|қалалық|кент",
    re.I,
)


def _keep(card: dict) -> bool:
    types = card.get("actTypes") or []
    req = ((card.get("requisites") or {}).get("rus") or "").strip()
    title = (card.get("summary") or {}).get("rus") or ""
    if DROP_TYPES & set(types):
        return False
    if RE_CHANGES.search(title) or RE_LOST.search(title):
        return False
    if not req or RE_LOCAL.search(req):
        return False
    return True


def _row(card: dict) -> dict:
    types = card.get("actTypes") or []
    zid = card.get("id")
    return {
        "id": zid,
        "types": ",".join(types),
        "intl": 1 if INTL & set(types) else 0,
        "date": card.get("stateAgencyApprovalDate") or "",
        "requisites": ((card.get("requisites") or {}).get("rus") or "").strip(),
        "title": ((card.get("summary") or {}).get("rus") or "").strip(),
        "url": f"https://zan.gov.kz/client/#!/doc/{zid}/rus",
    }


def build_index(limit: int = 500, pause: float = 0.3, verbose: bool = True) -> dict:
    """Собирает индекс заново и сохраняет его в data/. Возвращает сводку."""
    client = zan._c()
    rows, seen, raw = [], set(), 0
    page, pages = 1, 1
    while page <= pages:
        body = {"search": "", "page": page, "limit": limit,
                "language": "rus", "status": ["new"]}
        data = client._call("POST", "/api/documents/search", json=body).json()
        pages = data.get("pageCount") or 1
        for card in data.get("list") or []:
            raw += 1
            if card.get("id") in seen or not _keep(card):
                continue
            seen.add(card.get("id"))
            rows.append(_row(card))
        if verbose:
            print(f"страница {page}/{pages}, в индексе {len(rows)}")
        page += 1
        time.sleep(pause)

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=FIELDS, delimiter=";")
    w.writeheader()
    w.writerows(rows)
    with gzip.open(INDEX_PATH, "wt", encoding="utf-8", newline="") as f:
        f.write(buf.getvalue())
    meta = {"snapshot_date": dt.date.today().isoformat(), "active_in_bank": raw,
            "in_index": len(rows),
            "intl": sum(r["intl"] for r in rows)}
    META_PATH.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    with _CACHE_LOCK:
        global _cache, _prepared, _prepared_source
        _cache = None
        _prepared = None
        _prepared_source = None
    return meta


_CACHE_LOCK = threading.Lock()
_cache: list[dict] | None = None
_prepared_source: list[dict] | None = None
# Предвычисленный индекс: (row, title_low, req_low, hay_low, types_set, is_intl)
_prepared: list[tuple[dict, str, str, str, frozenset[str], bool]] | None = None


def _load() -> list[dict]:
    global _cache, _prepared, _prepared_source
    rows = _cache
    if rows is not None:
        return rows
    with _CACHE_LOCK:
        if _cache is None:
            with gzip.open(INDEX_PATH, "rt", encoding="utf-8-sig", newline="") as f:
                _cache = list(csv.DictReader(f, delimiter=";"))
            _prepared = None
            _prepared_source = None
        return _cache


def _load_prepared() -> list[tuple[dict, str, str, str, frozenset[str], bool]]:
    global _prepared, _prepared_source
    rows = _load()
    local_prep = _prepared
    if local_prep is not None and _prepared_source is rows:
        return local_prep
    with _CACHE_LOCK:
        if _prepared is None or _prepared_source is not rows:
            out: list[tuple[dict, str, str, str, frozenset[str], bool]] = []
            for r in rows:
                t_low = r["title"].lower()
                req_low = r["requisites"].lower()
                out.append((
                    r,
                    t_low,
                    req_low,
                    t_low + " " + req_low,
                    frozenset(r["types"].split(",")),
                    r["intl"] == "1",
                ))
            _prepared = out
            _prepared_source = rows
        return _prepared


def index_info() -> dict:
    """Дата снимка и размер индекса."""
    if META_PATH.exists():
        return json.loads(META_PATH.read_text(encoding="utf-8"))
    return {"in_index": len(_load())}


_STOPWORDS = {
    "и", "в", "во", "к", "ко", "о", "об", "по", "на", "из", "от", "до", "за", "с", "со",
    "для", "при", "как", "что", "или", "не", "рк", "республики", "республика", "казахстан",
    "казахстана", "приказ", "закон", "кодекс", "постановление", "правила", "правил",
    "утверждении", "утвердить", "действующий", "действующие", "актуальный", "минздрав",
    "минздрава", "министра", "министерства", "оказания", "государственной", "услуги",
}

_SYNONYMS: dict[str, tuple[str, ...]] = {
    "поликлиник": ("первичн", "медико-санитарн"),
    "пмсп": ("первичн", "медико-санитарн"),
    "медосмотр": ("медицинск", "осмотр"),
    "больниц": ("стационарн",),
    "налог": ("налогов",),
    "пенси": ("пенсион",),
    "школ": ("образован", "средн"),
    "зарплат": ("оплат", "труд"),
}


def _light_stem(word: str) -> str:
    w = re.sub(r"[^а-яәғқңөұүһіa-z0-9-]", "", word.lower())
    if len(w) <= 5 or w.isdigit():
        return w
    # Убираем частые падежные и глагольные окончания, сохраняя основу
    for suffix in (
        "иями", "ями", "ами", "ения", "ение", "ений", "ению", "ением",
        "ться", "тся", "ться", "ого", "его", "ому", "ему", "ыми", "ими",
        "ных", "ным", "ную", "ной", "ная", "ное", "ых", "их", "ой", "ей",
        "ам", "ям", "ом", "ем", "ах", "ях", "ов", "ев", "ия", "ие", "ий",
        "ый", "ая", "ое", "ые", "ие", "ую", "юю", "а", "я", "у", "ю", "е", "и", "ы",
    ):
        if w.endswith(suffix) and len(w) - len(suffix) >= 4:
            return w[:-len(suffix)]
    return w


def find_npa(query: str, act_types: list[str] | str | None = None,
             include_intl: bool = True, date_from: str | None = None,
             date_to: str | None = None, limit: int = 20,
             language: str = "rus",
             status: list[str] | str | None = None) -> list[dict]:
    """Офлайн-поиск по индексу.

    query: слова через пробел. Сначала ищет точное совпадение всех слов в названии
    или реквизитах; если ничего не найдено (например при бытовых формулировках вроде
    «прикрепление к поликлинике»), автоматически переходит к поиску по основам слов
    и синонимам.
    act_types: коды видов, например ["ЗАК", "ПРИК", "ПРАВ"].
    status: опционально; индекс содержит только действующие НПА (new/действующий),
    а при запросе утративших силу (lost/утративший) автоматически обращается к zan.search_npa.
    Ответ: список карточек, сначала наиболее релевантные и новые. Полный текст:
    zan_gov_kz.get_npa_full_text(card["id"]).
    """
    _ = language  # индекс на русском; принимаем параметр, чтобы клиенты не падали с TypeError
    if status is not None:
        st_list = [status] if isinstance(status, str) else list(status)
        st_joined = " ".join(str(s).lower() for s in st_list)
        if any(k in st_joined for k in ("lost", "утрат", "недейств", "отмен", "repeal")):
            res = zan.search_npa(query=query, status=st_list, limit=limit)
            return res.get("items") or []
    words = [w.lower() for w in (query or "").split() if w.strip()]
    if isinstance(act_types, str):
        want = {act_types.strip()} if act_types.strip() else set()
    else:
        want = set(act_types or [])

    prepared = _load_prepared()
    if include_intl and not want and not date_from and not date_to:
        filtered = prepared
    else:
        filtered = [
            item for item in prepared
            if (include_intl or not item[5])
            and (not want or bool(want & item[4]))
            and (not date_from or item[0]["date"] >= date_from)
            and (not date_to or item[0]["date"] <= date_to)
        ]

    # 1. Точное совпадение всех слов (как раньше)
    if not words:
        exact = [item[0] for item in filtered]
        exact.sort(key=lambda r: r["date"], reverse=True)
        return exact[:limit]

    exact = [item[0] for item in filtered if all(w in item[3] for w in words)]
    if exact:
        exact.sort(key=lambda r: r["date"], reverse=True)
        return exact[:limit]

    # 2. Мягкий поиск по основам слов и бытовым синонимам (без стоп-слов)
    stems: list[str] = []
    for w in words:
        clean = re.sub(r"[^а-яәғқңөұүһіa-z0-9-]", "", w)
        if not clean or clean in _STOPWORDS:
            continue
        st = _light_stem(clean)
        if st and st not in stems:
            stems.append(st)
        for syn_key, expansions in _SYNONYMS.items():
            if syn_key in clean:
                for exp in expansions:
                    if exp not in stems:
                        stems.append(exp)
    if not stems:
        return []

    scored: list[tuple[int, str, dict]] = []
    min_hits = 1 if len(stems) <= 2 else 2
    for r, title_low, req_low, _hay, _types, _intl in filtered:
        hits = 0
        score = 0
        for st in stems:
            if st in title_low:
                hits += 1
                score += 4 + min(len(st), 8)
            elif st in req_low:
                hits += 1
                score += 2
        if hits >= min_hits:
            scored.append((score, r["date"], r))
    if not scored and min_hits > 1:
        for r, title_low, _req_low, _hay, _types, _intl in filtered:
            hits = sum(1 for st in stems if st in title_low)
            if hits >= 1:
                scored.append((hits * 4, r["date"], r))
    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [r for _, _, r in scored[:limit]]


TOOLS = [find_npa, index_info]

if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "build":
        print(build_index())
    else:
        q = " ".join(sys.argv[1:]) or "правила документирования"
        for r in find_npa(q, limit=10):
            print(r["id"], r["date"], r["requisites"][:70], "|", r["title"][:80])
