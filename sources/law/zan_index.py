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
    global _cache
    _cache = None
    return meta


_cache: list[dict] | None = None


def _load() -> list[dict]:
    global _cache
    if _cache is None:
        with gzip.open(INDEX_PATH, "rt", encoding="utf-8-sig", newline="") as f:
            _cache = list(csv.DictReader(f, delimiter=";"))
    return _cache


def index_info() -> dict:
    """Дата снимка и размер индекса."""
    if META_PATH.exists():
        return json.loads(META_PATH.read_text(encoding="utf-8"))
    return {"in_index": len(_load())}


def find_npa(query: str, act_types: list[str] | None = None,
             include_intl: bool = True, date_from: str | None = None,
             date_to: str | None = None, limit: int = 20) -> list[dict]:
    """Офлайн-поиск по индексу.

    query: слова через пробел, все должны встретиться в названии или
    реквизитах (без учета регистра; окончания не учитываются, поэтому
    лучше писать основу слова: «здравоохран», «медицин»).
    act_types: коды видов, например ["ЗАК", "ПРИК", "ПРАВ"].
    Ответ: список карточек, сначала самые новые. Полный текст:
    zan_gov_kz.get_npa_full_text(card["id"]).
    """
    words = [w.lower() for w in query.split() if w.strip()]
    want = set(act_types or [])
    out = []
    for r in _load():
        if not include_intl and r["intl"] == "1":
            continue
        if want and not want & set(r["types"].split(",")):
            continue
        if date_from and r["date"] < date_from:
            continue
        if date_to and r["date"] > date_to:
            continue
        hay = (r["title"] + " " + r["requisites"]).lower()
        if all(w in hay for w in words):
            out.append(r)
    out.sort(key=lambda r: r["date"], reverse=True)
    return out[:limit]


TOOLS = [find_npa, index_info]

if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "build":
        print(build_index())
    else:
        q = " ".join(sys.argv[1:]) or "правила документирования"
        for r in find_npa(q, limit=10):
            print(r["id"], r["date"], r["requisites"][:70], "|", r["title"][:80])
