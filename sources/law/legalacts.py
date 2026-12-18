"""Открытые НПА legalacts.egov.kz: проекты НПА на публичном обсуждении.

Что проверено 18.12.2026 из браузера:
- API нет, страницы собираются на сервере (HTML);
- поиск: GET /list?searchValue=<слова>&page=<n>, работает без входа и без
  cookie, на странице 5 проектов;
- карточка проекта: GET /npa/view?id=<id>, текст проекта в docx:
  GET /application/downloadnpa?id=<id>;
- без cookie языка сайт отдает казахскую версию; язык меняется ссылкой
  GET /application/changelang?lang=<код> (у соседнего портала budget.egov.kz
  коды ru и kk, здесь, судя по общему движку, те же; не проверено);
- в форме расширенного поиска есть поля searchType (EXACT, PART), status
  (IN_PROGRESS, IN_PUBLIC_DISCUSSION, IN_ONLINE_DISCUSSION, IN_ARCHIVE), typeId,
  governmentId, categoryId, createBeginDate/createEndDate,
  pastBeginDate/pastEndDate. При передаче в адресе status не отфильтровал
  выдачу (пришли и архивные проекты), поэтому модуль фильтрует по статусу сам;
- выдача по словам неточная: в первых строках бывают старые проекты, где
  слова встречаются только в тексте. Проверяйте заголовок.
"""
from __future__ import annotations

import re

import requests
from bs4 import BeautifulSoup

BASE = "https://legalacts.egov.kz"
TIMEOUT = 30
HEADERS = {"User-Agent": "Mozilla/5.0 (kz-osint-sources)"}

TYPE_IDS = {"629": "Проект Закона", "747": "Приказ", "3813": "Постановление",
            "4910": "Решение", "6819": "Указ", "89978": "Распоряжение"}
STATUSES = {"IN_PROGRESS": "На рассмотрении", "IN_PUBLIC_DISCUSSION": "На публичном обсуждении",
            "IN_ONLINE_DISCUSSION": "На онлайн обсуждении", "IN_ARCHIVE": "Архив"}

_session: requests.Session | None = None


def _s(lang: str = "ru") -> requests.Session:
    global _session
    if _session is None:
        _session = requests.Session()
        _session.headers.update(HEADERS)
        try:
            _session.get(f"{BASE}/application/changelang", params={"lang": lang}, timeout=TIMEOUT)
        except requests.RequestException:
            pass
    return _session


def _field(text: str, label: str) -> str | None:
    m = re.search(label + r"\s*:?\s*\n?\s*([^\n]+)", text)
    return m.group(1).strip() if m else None


def search_drafts(query: str, page: int = 1, search_type: str = "PART",
                  type_id: str | None = None, only_status: str | None = None) -> list[dict]:
    """Поиск проектов НПА.
    Запрос: GET /list?searchValue=<слова>&searchType=PART&page=<n>[&typeId=..]
    Разбор: каждый проект в div.contentlist; заголовок h3 > a (href /npa/view?id=..),
    ниже строки "Статус:", "Тип НПА:", "Дата создания:", "Публичное обсуждение до:"
    (на казахской версии подписи на казахском).
    only_status: подстрока статуса для фильтра на нашей стороне, например
    "обсуждении" или "Архив"."""
    params = {"searchValue": query, "searchType": search_type, "page": page}
    if type_id:
        params["typeId"] = type_id
    r = _s().get(f"{BASE}/list", params=params, timeout=TIMEOUT)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    out = []
    for box in soup.select("div.contentlist"):
        a = box.select_one("h3 a")
        if not a:
            continue
        m = re.search(r"id=(\d+)", a.get("href", ""))
        did = m.group(1) if m else None
        text = box.get_text("\n", strip=True)
        item = {
            "id": did,
            "title": a.get_text(" ", strip=True),
            "status": _field(text, "Статус") or _field(text, "Мәртебесі"),
            "type": _field(text, "Тип НПА"),
            "created": _field(text, "Дата создания"),
            "discussion_until": _field(text, "Публичное обсуждение до"),
            "url": f"{BASE}/npa/view?id={did}",
            "docx_url": f"{BASE}/application/downloadnpa?id={did}",
        }
        if only_status and only_status.lower() not in (item["status"] or "").lower():
            continue
        out.append(item)
    return out


def get_draft(draft_id: str | int) -> dict:
    """Карточка проекта: GET /npa/view?id=<id>.
    На странице: заголовок, "Статус", "Версия проекта", "Тип НПА",
    "Дата создания", "Публичное обсуждение до", даты онлайн-обсуждения,
    "Приложенные документы", "Полное содержание" (таблица: наименование,
    госорган-разработчик, цели и сроки и т.д.)."""
    r = _s().get(f"{BASE}/npa/view", params={"id": draft_id}, timeout=TIMEOUT)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    for t in soup(["script", "style"]):
        t.decompose()
    main = soup.select_one(".maincontent") or soup.body
    text = re.sub(r"\n\s*\n+", "\n", main.get_text("\n", strip=True))
    return {
        "id": str(draft_id),
        "status": _field(text, "Статус"),
        "type": _field(text, "Тип НПА"),
        "created": _field(text, "Дата создания"),
        "discussion_until": _field(text, "Публичное обсуждение до"),
        "online_start": _field(text, "Дата запуска онлайн-обсуждения"),
        "online_end": _field(text, "Дата окончания онлайн-обсуждения"),
        "developer": _field(text, "Государственный орган-разработчик"),
        "text": text[:20000],
        "url": f"{BASE}/npa/view?id={draft_id}",
        "docx_url": f"{BASE}/application/downloadnpa?id={draft_id}",
    }


TOOLS = [search_drafts, get_draft]

if __name__ == "__main__":
    for it in search_drafts("искусственный интеллект"):
        print(it["id"], it["status"], it["created"], "|", it["title"][:90])
