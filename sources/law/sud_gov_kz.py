"""Верховный Суд Республики Казахстан (sud.gov.kz): обзоры судебной практики,
постановления пленарного заседания и открытые публикации.

Открытые HTML-страницы портала Верховного Суда (без входа, без ЭЦП и без капчи).

Что проверено 31.12.2026:
- Обзоры и обобщения судебной практики (DOCX/PDF):
  GET https://sud.gov.kz/rus/content/obzory-sudebnoy-praktiki
- Постановления пленарного заседания Верховного Суда (разделы по годам, PDF/DOCX):
  GET https://sud.gov.kz/rus/content/postanovleniya-plenarnogo-zasedaniya
  GET https://sud.gov.kz/rus/content/2026-2 (и подстраницы годов)
- Полнотекстовый поиск публикаций и статистических итогов на портале:
  GET https://sud.gov.kz/rus/search/node/<запрос>
  GET https://sud.gov.kz/rus/news

Ограничения:
- Внешний дашборд статистики http://stat.sud.kz/extensions/DoingBusiness/DoingBusiness.html
  на 31.12.2026 не отвечает по таймауту (ConnectTimeout).
- Поиск конкретных судебных дел по БИН/стороне в Судебном кабинете (https://portal-sot.kz)
  требует авторизации через ЭЦП и вручную выполняется пользователем.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import quote, urljoin

import requests
from bs4 import BeautifulSoup

_SRC_ROOT = str(Path(__file__).resolve().parent.parent)
if _SRC_ROOT not in sys.path:
    sys.path.append(_SRC_ROOT)
import _http  # noqa: E402

BASE = "https://sud.gov.kz"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (kz-osint-sources)",
    "Accept-Language": "ru",
}
TIMEOUT = 30

_INDIVIDUAL_IIN_RE = re.compile(r"(?<!\d)\d{4}[0-3]\d{7}(?!\d)")
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?7|8)[\s\-()]*7(?:\d{2}[\s\-()]*\d{3}|\d{3}[\s\-()]*\d{2})[\s\-()]*\d{2}[\s\-()]*\d{2}(?!\d)")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_DOC_EXT_RE = re.compile(r"\.(pdf|docx?|xlsx?|rtf)(?:$|[?#])", re.I)


class LayoutChanged(RuntimeError):
    """Верстка сайта sud.gov.kz изменилась и не соответствует ожидаемому формату."""


def _clean_text(text: Any) -> str:
    if text is None:
        return ""
    return re.sub(r"\s+", " ", str(text).replace("\xa0", " ")).strip()


def _mask_private(text: str | None) -> str | None:
    if text is None:
        return None
    s = _clean_text(text)
    if not s:
        return None
    s = _INDIVIDUAL_IIN_RE.sub("[ИИН]", s)
    s = _PHONE_RE.sub("[телефон]", s)
    s = _EMAIL_RE.sub("[email]", s)
    return s


def _get_soup(url: str) -> BeautifulSoup:
    r = _http.get(url, headers=HEADERS, timeout=TIMEOUT, requests_mod=requests)
    r.raise_for_status()
    r.encoding = "utf-8"
    return BeautifulSoup(r.text, "html.parser")


def _extract_doc_links(soup: BeautifulSoup) -> list[dict[str, Any]]:
    # Удаляем шапку, меню и подвал, чтобы не подмешивать служебные ссылки навигации.
    for tag in soup.select("header, nav, footer, script, style, #header, #footer, .menu"):
        tag.decompose()
    seen: set[str] = set()
    items: list[dict[str, Any]] = []
    for a in soup.select("a[href]"):
        href = (a.get("href") or "").strip()
        m_ext = _DOC_EXT_RE.search(href)
        if not m_ext:
            continue
        full_url = urljoin(BASE, href)
        if full_url in seen:
            continue
        seen.add(full_url)
        title = _mask_private(a.get_text(" ", strip=True))
        if not title:
            continue
        items.append({
            "title": title,
            "ext": m_ext.group(1).lower(),
            "url": full_url,
        })
    return items


def list_practice_reviews(query: str = "", limit: int = 20) -> dict[str, Any]:
    """Официальные обзоры и обобщения судебной практики Верховного Суда РК (DOCX/PDF).

    Запрос: GET https://sud.gov.kz/rus/content/obzory-sudebnoy-praktiki

    Параметры:
    - query: необязательный фильтр по теме (например "налог", "банкрот", "АППК", "земельн", "трудов");
    - limit: максимум документов в ответе (1..100, по умолчанию 20).
    """
    url = f"{BASE}/rus/content/obzory-sudebnoy-praktiki"
    soup = _get_soup(url)
    items = _extract_doc_links(soup)
    if not items:
        raise LayoutChanged(f"sud.gov.kz: не найдены ссылки на обзоры практики на {url}")

    q = _clean_text(query).lower().replace(chr(0x451), "е")
    if q:
        tokens = [t for t in re.split(r"[\s,.;:]+", q) if len(t) >= 2]
        filtered = [
            it for it in items
            if q in (it["title"] or "").lower().replace(chr(0x451), "е")
            or (tokens and all(tok in (it["title"] or "").lower().replace(chr(0x451), "е") for tok in tokens))
        ]
    else:
        filtered = items

    max_items = max(1, min(int(limit or 20), 100))
    return {
        "query": _clean_text(query) or None,
        "total": len(items),
        "matched": len(filtered),
        "source_url": url,
        "items": filtered[:max_items],
    }


def list_plenary_resolutions(year: str = "2026", query: str = "", limit: int = 20) -> dict[str, Any]:
    """Постановления пленарного заседания Верховного Суда РК (PDF/DOCX).

    Сначала читает индекс годов на /rus/content/postanovleniya-plenarnogo-zasedaniya,
    затем открывает страницу выбранного года (по умолчанию 2026) и возвращает прямые ссылки на документы.

    Параметры:
    - year: год (например "2026"); если страница года не найдена, возвращает доступные разделы годов;
    - query: необязательный фильтр по названию постановления;
    - limit: максимум документов (1..50, по умолчанию 20).
    """
    index_url = f"{BASE}/rus/content/postanovleniya-plenarnogo-zasedaniya"
    soup_idx = _get_soup(index_url)
    year_links: dict[str, str] = {}
    for a in soup_idx.select("a[href]"):
        txt = _clean_text(a.get_text(" "))
        href = (a.get("href") or "").strip()
        if re.fullmatch(r"20\d{2}", txt) and "/rus/content/" in href:
            year_links[txt] = urljoin(BASE, href)

    req_year = _clean_text(str(year or ""))
    target_url = year_links.get(req_year)
    if not target_url and req_year == "2026":
        target_url = f"{BASE}/rus/content/2026-2"
    if not target_url and not req_year and year_links:
        latest_year = sorted(year_links.keys(), reverse=True)[0]
        req_year = latest_year
        target_url = year_links[latest_year]

    if not target_url:
        if year_links:
            return {
                "year": req_year,
                "year_found": False,
                "available_years": sorted(year_links.keys(), reverse=True),
                "query": _clean_text(query) or None,
                "count": 0,
                "source_url": index_url,
                "items": [],
            }
        raise LayoutChanged(f"sud.gov.kz: не найдены разделы постановлений на {index_url}")

    soup_yr = _get_soup(target_url)
    items = _extract_doc_links(soup_yr)
    q = _clean_text(query).lower().replace(chr(0x451), "е")
    if q:
        items = [it for it in items if q in (it["title"] or "").lower().replace(chr(0x451), "е")]

    max_items = max(1, min(int(limit or 20), 50))
    return {
        "year": req_year or None,
        "year_found": True,
        "available_years": sorted(year_links.keys(), reverse=True),
        "query": _clean_text(query) or None,
        "count": len(items),
        "source_url": target_url,
        "items": items[:max_items],
    }


def search_site(query: str = "", limit: int = 15) -> dict[str, Any]:
    """Поиск публикаций, итогов судебной статистики и новостей на портале sud.gov.kz.

    При непустом query использует GET https://sud.gov.kz/rus/search/node/<query>.
    При пустом query возвращает свежую ленту новостей GET https://sud.gov.kz/rus/news.

    Параметры:
    - query: поисковый запрос (например "статистика", "итоги отправления правосудия", "налоговые споры");
    - limit: максимум записей в ответе (1..50, по умолчанию 15).
    """
    q = _clean_text(query)
    max_items = max(1, min(int(limit or 15), 50))

    if not q:
        url = f"{BASE}/rus/news"
        soup = _get_soup(url)
        seen: set[str] = set()
        items: list[dict[str, Any]] = []
        for a in soup.select("a[href*='/rus/news/']"):
            href = (a.get("href") or "").strip()
            full_url = urljoin(BASE, href)
            title = _mask_private(a.get_text(" ", strip=True))
            if not title or len(title) < 8 or full_url in seen:
                continue
            seen.add(full_url)
            items.append({"title": title, "url": full_url})
            if len(items) >= max_items:
                break
        if not items:
            raise LayoutChanged(f"sud.gov.kz: не найдены новости на {url}")
        return {
            "query": None,
            "count": len(items),
            "source_url": url,
            "items": items,
            "note": "Для поиска конкретных судебных дел по БИН требуется ЭЦП в Судебном кабинете: https://portal-sot.kz",
        }

    url = f"{BASE}/rus/search/node/{quote(q, safe='')}"
    soup = _get_soup(url)
    items = []
    seen = set()
    # Drupal search results: ol.search-results li.
    result_nodes = soup.select("ol.search-results li, .search-results .search-result")
    for li in result_nodes:
        a = li.select_one("h3 a[href], .title a[href], a[href]")
        if not a:
            continue
        full_url = urljoin(BASE, (a.get("href") or "").strip())
        title = _mask_private(a.get_text(" ", strip=True))
        if not title or full_url in seen:
            continue
        seen.add(full_url)
        snip_el = li.select_one("p.search-snippet, .search-snippet-info p, p")
        snippet = _mask_private(snip_el.get_text(" ", strip=True)) if snip_el else None
        items.append({"title": title, "snippet": snippet, "url": full_url})
        if len(items) >= max_items:
            break

    if not items:
        main_box = soup.select_one("main, #content, #block-system-main, .region-content")
        body_low = _clean_text(main_box.get_text(" ")).lower() if main_box else _clean_text(soup.get_text(" ")).lower()
        empty_markers = ("ничего не найдено", "не дало результатов", "по вашему запросу ничего", "no results")
        if main_box is not None and not any(m in body_low for m in empty_markers):
            tokens = [t for t in re.split(r"[\s,.;:]+", q.lower().replace(chr(0x451), "е")) if len(t) >= 3]
            for a in main_box.select("a[href*='/rus/news/'], a[href*='/rus/content/']"):
                full_url = urljoin(BASE, (a.get("href") or "").strip())
                title = _mask_private(a.get_text(" ", strip=True))
                if not title or len(title) < 10 or full_url in seen:
                    continue
                tl = title.lower().replace(chr(0x451), "е")
                if tokens and not any(tok in tl for tok in tokens):
                    continue
                seen.add(full_url)
                items.append({"title": title, "snippet": None, "url": full_url})
                if len(items) >= max_items:
                    break

    return {
        "query": q,
        "count": len(items),
        "source_url": url,
        "items": items,
        "note": "Для поиска конкретных судебных дел по БИН требуется ЭЦП в Судебном кабинете: https://portal-sot.kz",
    }


if __name__ == "__main__":
    import json

    print(json.dumps(list_practice_reviews(query="налог", limit=3), ensure_ascii=False, indent=2))
    print(json.dumps(search_site("итоги отправления правосудия", limit=3), ensure_ascii=False, indent=2))
