"""adilet.zan.kz: ссылки, поиск, тексты НПА через old.adilet.zan.kz и переход к zan.gov.kz.

Что проверено 22.12.2026 локально (с системными сертификатами через truststore):
- новый фронт adilet.zan.kz (SPA) просит авторизацию на /api/documents/search (401);
- официальный зеркальный интерфейс old.adilet.zan.kz отдает открытый HTML без входа и без капчи:
  - GET https://old.adilet.zan.kz/rus/search/docs?fulltext=<слова>
  - GET https://old.adilet.zan.kz/rus/docs/<номер> (например V2000021642 -> 39 091 символ в <article>);
- переход от номера adilet к карточке zan.gov.kz (find_zan_id) сначала ищет по номеру в
  локальном офлайн-индексе zan_index (мгновенно, без сети), затем по словам названия и через zan_gov_kz.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import requests
from bs4 import BeautifulSoup

_SRC_ROOT = str(Path(__file__).resolve().parent.parent)
if _SRC_ROOT not in sys.path:
    sys.path.append(_SRC_ROOT)
import _http  # noqa: E402

from zan_gov_kz import get_npa, search_npa

try:
    import zan_index
except ImportError:
    zan_index = None

BASE = "https://old.adilet.zan.kz"
ADILET = "https://adilet.zan.kz"
HEADERS = {"User-Agent": "Mozilla/5.0 (kz-osint-sources)"}
TIMEOUT = 30

# Формат номера: буква вида акта + 2 цифры года + 8 цифр, например
# Z2600000320 (закон 2026 года № 320), V2000021642 (приказ, рег. № 21642),
# P1500000234 (постановление Правительства)
NGR_RE = re.compile(r"([A-Z]\d{10})")


class LayoutChanged(RuntimeError):
    """Ответ сайта не похож на ожидаемый: сменилась разметка или адрес."""


def adilet_url(adilet_number: str, lang: str = "rus") -> str:
    """Ссылка на акт на adilet: https://adilet.zan.kz/<rus|kaz>/docs/<номер>"""
    lang = "kaz" if lang == "kaz" else "rus"
    return f"{ADILET}/{lang}/docs/{adilet_number}"


def parse_adilet_number(value: str) -> dict:
    """Разбирает номер или ссылку adilet: вид акта (первая буква), год, номер."""
    m = NGR_RE.search(value)
    if not m:
        raise ValueError("Не похоже на номер adilet: " + value)
    n = m.group(1)
    return {"adilet_number": n, "letter": n[0], "year": 2000 + int(n[1:3]),
            "number": int(n[3:])}


def search_docs(query: str, lang: str = "rus", limit: int = 10) -> list[dict]:
    """Поиск НПА на old.adilet.zan.kz без входа и без капчи.
    GET https://old.adilet.zan.kz/<rus|kaz>/search/docs?fulltext=<query>
    Возвращает [{adilet_number, title, url, old_url}].
    Контрольный запрос (22.12.2026): "правил прикрепления физических лиц" -> V2000021642."""
    lang = "kaz" if lang == "kaz" else "rus"
    r = _http.get(f"{BASE}/{lang}/search/docs", params={"fulltext": query},
                  headers=HEADERS, timeout=TIMEOUT, requests_mod=requests)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    out: list[dict] = []
    seen: set[str] = set()
    for a in soup.select(f'a[href*="/{lang}/docs/"]'):
        href = a.get("href") or ""
        m = NGR_RE.search(href)
        if not m:
            continue
        ngr = m.group(1)
        if ngr in seen:
            continue
        title = a.get_text(" ", strip=True)
        if not title:
            continue
        seen.add(ngr)
        out.append({
            "adilet_number": ngr,
            "title": title,
            "url": f"{ADILET}/{lang}/docs/{ngr}",
            "old_url": f"{BASE}/{lang}/docs/{ngr}",
        })
        if len(out) >= limit:
            break
    return out


def get_doc(adilet_number: str, lang: str = "rus", save_to: str | None = None) -> dict:
    """Полный текст НПА с old.adilet.zan.kz по номеру adilet (например V2000021642).
    GET https://old.adilet.zan.kz/<rus|kaz>/docs/<номер>
    Если указан save_to (путь к файлу, лучше абсолютный), сохраняет полный текст в UTF-8
    напрямую на диск без обрезки и возвращает метаданные с размером файла."""
    lang = "kaz" if lang == "kaz" else "rus"
    ngr = parse_adilet_number(adilet_number)["adilet_number"]
    url = f"{BASE}/{lang}/docs/{ngr}"
    r = _http.get(url, headers=HEADERS, timeout=TIMEOUT, requests_mod=requests)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    article = soup.select_one("article") or soup.select_one("#content")
    if article is None:
        raise LayoutChanged(f"old.adilet.zan.kz: на странице {ngr} не найден блок текста article")
    for tag in article(["script", "style"]):
        tag.decompose()
    text = re.sub(r"\n{3,}", "\n\n", article.get_text("\n", strip=True))
    if not text:
        raise LayoutChanged(f"old.adilet.zan.kz: пустой текст документа {ngr}")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    if save_to:
        out_path = Path(save_to).expanduser().resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text, encoding="utf-8", newline="\n")
        return {
            "adilet_number": ngr,
            "title": title,
            "url": f"{ADILET}/{lang}/docs/{ngr}",
            "old_url": url,
            "saved_to": str(out_path),
            "chars": len(text),
            "bytes": out_path.stat().st_size,
            "preview": text[:400],
        }
    return {
        "adilet_number": ngr,
        "title": title,
        "url": f"{ADILET}/{lang}/docs/{ngr}",
        "old_url": url,
        "text": text,
    }


def _check_candidates(ids: list[str], num: str, checked: set[str]) -> dict | None:
    for zid in ids:
        s = str(zid)
        if not s or s in checked:
            continue
        checked.add(s)
        card = get_npa(s)
        if card.get("adilet_number") == num:
            return card
    return None


def find_zan_id(adilet_number: str, title_words: str = "", max_candidates: int = 10) -> dict | None:
    """Находит карточку zan.gov.kz для номера adilet (например V2000021642 -> zan_id 148575).
    title_words необязателен: сначала ищет по номеру в локальном индексе zan_index,
    затем по словам названия в zan_index и через онлайн-поиск zan.gov.kz."""
    parsed = parse_adilet_number(adilet_number)
    num = parsed["adilet_number"]
    checked: set[str] = set()

    if zan_index is not None:
        # 1. Быстрый офлайн-поиск по цифровому номеру (например рег. номер 21642 в реквизитах)
        by_num = zan_index.find_npa(str(parsed["number"]), limit=max_candidates)
        hit = _check_candidates([x["id"] for x in by_num], num, checked)
        if hit:
            return hit
        # 2. Офлайн-поиск по title_words (целиком, затем по наиболее длинным словам)
        if title_words.strip():
            by_title = zan_index.find_npa(title_words, limit=max_candidates)
            hit = _check_candidates([x["id"] for x in by_title], num, checked)
            if hit:
                return hit
            words = sorted((w for w in re.findall(r"[А-Яа-яA-Za-z0-9]{5,}", title_words)),
                           key=len, reverse=True)
            for w in words[:3]:
                by_w = zan_index.find_npa(w, limit=max_candidates)
                hit = _check_candidates([x["id"] for x in by_w], num, checked)
                if hit:
                    return hit

    # 3. Онлайн-поиск zan.gov.kz
    if title_words.strip():
        found = search_npa(title_words, limit=max_candidates)
        hit = _check_candidates([it["zan_id"] for it in found["items"]], num, checked)
        if hit:
            return hit
    return None


TOOLS = [adilet_url, parse_adilet_number, search_docs, get_doc, find_zan_id]

if __name__ == "__main__":
    print(search_docs("правил прикрепления физических лиц", limit=3))
    d = get_doc("V2000021642")
    print("DOC:", d["adilet_number"], len(d["text"]), d["title"][:80])
    card = find_zan_id("V2000021642", "прикрепления организаций ПМСП")
    print("ZAN:", card["zan_id"] if card else None)
