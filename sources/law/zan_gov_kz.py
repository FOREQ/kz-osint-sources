"""Эталонный контрольный банк НПА zan.gov.kz (Минюст): поиск и текст НПА.

Это тот же банк, что показывает adilet.zan.kz, но с JSON API, которым
пользуется сам сайт. Номер adilet (например Z2600000320) хранится в поле
"ngr" карточки документа.

Что проверено 18.12.2026 из браузера (запросы со страницы сайта):
- POST /api/documents/search отвечает JSON, без входа в аккаунт;
- без cookie сессии и заголовка X-CSRF-Token сервер отвечает 403;
- токен сайт берет из скрипта GET /api/user/token.js, который записывает его
  в document.saved; cookie сессии ставится там же;
- GET /api/documents/<id>/<rus|kaz>?withHtml=false&page=1 отдает карточку и
  текст по пунктам (content: список блоков с полями type, level, text);
- даты фильтра в формате ГГГГ-ММ-ДД работают;
- поле status в поиске принимает список (["new"]), строку сервер не принимает (400);
- скачивание PDF /api/documents/<id>/rus/download/pdf из fetch вернуло 403,
  поэтому в модуль не включено;
- поиск по номеру adilet (registryNumber=Z26...) ничего не находит.
Адреса и поля описаны по тому, что видно в браузере.
"""
from __future__ import annotations

import re
import time
from pathlib import Path

import requests

BASE = "https://zan.gov.kz"
TIMEOUT = 30
HEADERS = {
    "User-Agent": "Mozilla/5.0 (kz-osint-sources)",
    "Accept": "application/json",
    "X-Requested-With": "XMLHttpRequest",
}

# Статусы, которые встречались в ответах
STATUS = {"new": "действует", "yts": "утратил силу", "exe": "исполнен"}

# Коды видов актов, которые использует форма расширенного поиска (часть)
ACT_TYPES = {
    "ЗАК": "Закон",
    "ИЗМ": "О внесении изменений",
    "ДОП": "О внесении дополнений",
}


class ZanClient:
    """Сессия с cookie и CSRF-токеном. Токен берется один раз и
    обновляется при ответе 403."""

    def __init__(self) -> None:
        self.s = requests.Session()
        self.s.headers.update(HEADERS)
        self.token: str | None = None

    def _refresh_token(self) -> None:
        # Страница клиента ставит cookie сессии и csrf_token (нужен HTML Accept без X-Requested-With),
        # а token.js требует Referer страницы клиента.
        self.s.get(
            f"{BASE}/client/",
            headers={"Accept": "text/html,application/xhtml+xml,*/*", "X-Requested-With": None},
            timeout=TIMEOUT,
        )
        r = self.s.get(
            f"{BASE}/api/user/token.js",
            headers={"Accept": "*/*", "Referer": f"{BASE}/client/", "X-Requested-With": None},
            timeout=TIMEOUT,
        )
        r.raise_for_status()
        m = re.search(r"document\.saved\s*=\s*['\"]([^'\"]+)['\"]", r.text)
        if not m:
            raise RuntimeError("zan.gov.kz: не найден токен в /api/user/token.js")
        self.token = m.group(1)
        self.s.headers["X-CSRF-Token"] = self.token
        self.s.headers["Referer"] = f"{BASE}/client/"

    def _call(self, method: str, path: str, **kw) -> requests.Response:
        if not self.token:
            self._refresh_token()
        r = self.s.request(method, BASE + path, timeout=TIMEOUT, **kw)
        if r.status_code == 403:
            self._refresh_token()
            r = self.s.request(method, BASE + path, timeout=TIMEOUT, **kw)
        if r.status_code == 503:  # при частых запросах сервер иногда отвечает 503
            time.sleep(2)
            r = self.s.request(method, BASE + path, timeout=TIMEOUT, **kw)
        r.raise_for_status()
        return r


_client: ZanClient | None = None


def _c() -> ZanClient:
    global _client
    if _client is None:
        _client = ZanClient()
    return _client


_STATUS_ALIASES = {
    "new": "new", "действующий": "new", "действует": "new", "действующие": "new",
    "актуальный": "new", "active": "new",
    "old": "old", "утративший": "old", "утратил": "old", "утративший силу": "old",
    "upd": "upd", "измененный": "upd", "изменен": "upd",
    "susp": "susp", "приостановлен": "susp", "приостановленный": "susp",
    "new_not_entered": "new_not_entered", "не введен": "new_not_entered",
}


def _norm_status(status: list[str] | str | None) -> list[str] | None:
    if not status:
        return None
    raw_list = [status] if isinstance(status, str) else list(status)
    out = []
    for item in raw_list:
        key = str(item or "").strip().lower()
        mapped = _STATUS_ALIASES.get(key)
        if mapped:
            out.append(mapped)
        elif key in STATUS:
            out.append(key)
    return out or None


def search_npa(query: str = "", date_from: str | None = None, date_to: str | None = None,
               full_text: bool = False, act_types: list[str] | str | None = None,
               status: list[str] | str | None = None, exclude: str | None = None,
               language: str = "rus", page: int = 1, limit: int = 20) -> dict:
    """Поиск НПА.

    Запрос: POST /api/documents/search, JSON, например
      {"search": "искусственный интеллект", "fullText": true,
       "actTypes": ["ЗАК"], "startStateAgencyApprovalDate": "2026-01-01",
       "endStateAgencyApprovalDate": "2026-12-31", "status": ["new"],
       "page": 1, "limit": 20, "language": "rus"}
    fullText=false ищет только в заголовках (так по умолчанию на сайте).
    Важно: API объединяет несколько слов через ИЛИ (OR), поэтому длинные запросы с full_text=true
    дают сотни тысяч результатов; используйте короткие точные фразы (2-4 слова). Индивидуальные
    кадровые приказы (оклады конкретного РГП и т.п.) не являются НПА и в банке zan.gov.kz не публикуются.
    date_from/date_to: дата принятия, ГГГГ-ММ-ДД.
    status: коды ["new", "old", "upd", "susp"] или русские слова ("действующий").
    Ответ: {"page", "pageCount", "documentsFound", "list": [ {id, status,
      stateAgencyApprovalDate, summary{rus,kaz}, requisites{rus,kaz},
      actTypes, initialPublicationDate, portalPublicationDate} ]}
    """
    body: dict = {"search": query, "page": page, "limit": limit, "language": language}
    if full_text:
        body["fullText"] = True
    if act_types:
        body["actTypes"] = [act_types] if isinstance(act_types, str) else list(act_types)
    norm_st = _norm_status(status)
    if norm_st:
        body["status"] = norm_st
    if exclude:
        body["searchExclude"] = exclude
    if date_from:
        body["startStateAgencyApprovalDate"] = date_from
    if date_to:
        body["endStateAgencyApprovalDate"] = date_to
    data = _c()._call("POST", "/api/documents/search", json=body).json()
    lang = "kaz" if language == "kaz" else "rus"
    items = []
    for d in data.get("list", []):
        items.append({
            "zan_id": d.get("id"),
            "title": (d.get("summary") or {}).get(lang),
            "requisites": (d.get("requisites") or {}).get(lang),
            "status": d.get("status"),
            "status_text": STATUS.get(d.get("status"), d.get("status")),
            "approval_date": d.get("stateAgencyApprovalDate"),
            "published": d.get("initialPublicationDate"),
            "act_types": d.get("actTypes"),
            "url": f"{BASE}/client/#!/doc/{d.get('id')}/{lang}",
        })
    return {"found": data.get("documentsFound"), "page": data.get("page"),
            "pages": data.get("pageCount"), "items": items}


def get_npa(zan_id: str | int, language: str = "rus", page: int = 1) -> dict:
    """Карточка и текст НПА.

    Запрос: GET /api/documents/<zan_id>/<rus|kaz>?withHtml=false&page=<n>
    Ответ: {id, ngr (номер adilet), metadata{title, requisites, status,
      actionDate, legalValidity, publication, ...}, versionDate,
      versionsCount, pagesCount, content[ {type, level, index, text} ], index[...]}
    Большие акты делятся на страницы: смотрите pagesCount и передавайте page.
    """
    lang = "kaz" if language == "kaz" else "rus"
    d = _c()._call("GET", f"/api/documents/{zan_id}/{lang}",
                   params={"withHtml": "false", "page": page}).json()
    md = d.get("metadata") or {}
    lines = [b.get("text", "").strip() for b in d.get("content", []) if b.get("text")]
    return {
        "zan_id": d.get("id"),
        "adilet_number": d.get("ngr"),
        "adilet_url": f"https://adilet.zan.kz/{'rus' if lang == 'rus' else 'kaz'}/docs/{d.get('ngr')}" if d.get("ngr") else None,
        "title": (md.get("title") or {}).get(lang),
        "requisites": (md.get("requisites") or {}).get(lang),
        "status": md.get("status"),
        "status_text": STATUS.get(md.get("status"), md.get("status")),
        "action_date": md.get("actionDate"),
        "version_date": d.get("versionDate"),
        "versions": d.get("versionsCount"),
        "actual_version": d.get("actualVersion"),
        "page": page,
        "pages": d.get("pagesCount"),
        "text": "\n".join(lines),
        "url": f"{BASE}/client/#!/doc/{d.get('id')}/{lang}",
    }


def get_npa_full_text(zan_id: str | int, language: str = "rus", max_pages: int = 50,
                      save_to: str | None = None) -> str | dict:
    """Весь текст акта: склеивает страницы get_npa.
    Если указан save_to (путь к файлу, лучше абсолютный), сохраняет полный текст
    в UTF-8 напрямую на диск без обрезки и возвращает метаданные с размером файла."""
    first = get_npa(zan_id, language, 1)
    parts = [first["text"]]
    for p in range(2, min(first.get("pages") or 1, max_pages) + 1):
        parts.append(get_npa(zan_id, language, p)["text"])
    full_text = "\n".join(parts)
    if save_to:
        out_path = Path(save_to).expanduser().resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(full_text, encoding="utf-8", newline="\n")
        return {
            "zan_id": first.get("zan_id"),
            "adilet_number": first.get("adilet_number"),
            "title": first.get("title"),
            "requisites": first.get("requisites"),
            "status_text": first.get("status_text"),
            "version_date": first.get("version_date"),
            "pages": first.get("pages"),
            "saved_to": str(out_path),
            "chars": len(full_text),
            "bytes": out_path.stat().st_size,
            "preview": full_text[:400],
        }
    return full_text


TOOLS = [search_npa, get_npa, get_npa_full_text]

if __name__ == "__main__":
    res = search_npa("программное обеспечение", limit=5)
    print(res["found"])
    for it in res["items"]:
        print(it["zan_id"], it["status_text"], it["requisites"], "|", it["title"])
