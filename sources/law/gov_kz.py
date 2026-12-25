"""Единый портал государственных органов РК (gov.kz): госорганы, документы, новости и структура.

Открытый публичный JSON/GraphQL API портала gov.kz (без входа, без cookie и без капчи).

Что проверено 25.12.2026:
- список всех проектов/госорганов (4574 записи): GET /api/v1/public/projects;
- каталог верхнего уровня (21 министерство, 20 акиматов, 17 центральных госорганов):
  POST /graphql -> menu_go(org_type: {id: "eq:1|2|3"});
- полнотекстовый поиск по документам, новостям и пресс-релизам:
  GET /api/v2/search?text=<запрос>&period=&content_type=<documents|news|press_releases>[&projects=<slug>]&page=<n>&size=<m>
  (параметр period="" обязателен, без него сервер отвечает 500);
- список и карточка ведомственного документа (включая вложения PDF/DOCX):
  GET /api/v1/public/content-manager/documents?projects=eq:<slug>&sort-by=created_date:DESC
  GET /api/v1/public/content-manager/documents/<id>
  прямые ссылки на файлы: замена префикса /uploads на /api/v1/public/assets (проверено HEAD 200);
- новости и пресс-релизы (лента и полный текст): POST /graphql -> news / press_releases
  (REST /api/v1/public/content-manager/news требует отдельный браузерный тикет и отвечает 400,
  тогда как /api/v2/search и /graphql работают напрямую без сессии);
- карточка и структура госоргана (БИН, руководство, комитеты, департаменты, подведомственные):
  GET /api/v1/public/content-manager/projectdetails?slug=eq:<slug>
  GET /api/v1/public/content-manager/projectdetails?parent_govorg=<id>&size=200
  POST /graphql -> curators(id: "in:<ids>") (телефоны и личные контакты не запрашиваются).
"""
from __future__ import annotations

import re
from typing import Any

import requests
from bs4 import BeautifulSoup

BASE = "https://www.gov.kz"
TIMEOUT = 30
HEADERS = {
    "User-Agent": "Mozilla/5.0 (kz-osint-sources)",
    "Accept": "application/json",
    "Accept-Language": "ru",
}

# Категории верхнего уровня в GraphQL menu_go
ORG_CATEGORIES = {
    "akimats": ("eq:1", "Акиматы"),
    "ministries": ("eq:2", "Министерства"),
    "agencies": ("eq:3", "Госорганы и агентства"),
}

_CATEGORY_ALIASES = {
    "акимат": "akimats",
    "акиматы": "akimats",
    "akimat": "akimats",
    "akimats": "akimats",
    "министерство": "ministries",
    "министерства": "ministries",
    "ministry": "ministries",
    "ministries": "ministries",
    "агентство": "agencies",
    "агентства": "agencies",
    "госорган": "agencies",
    "госорганы": "agencies",
    "agency": "agencies",
    "agencies": "agencies",
}

# Частые сокращения и старые названия для быстрого поиска slug госоргана
_AGENCY_ALIASES = {
    "минфин": "minfin",
    "мф": "minfin",
    "минздрав": "dsm",
    "мз": "dsm",
    "минцифры": "maidd",
    "мцриап": "maidd",
    "миицр": "maidd",
    "мвд": "qriim",
    "мид": "mfa",
    "мнэ": "economy",
    "миннацэкономики": "economy",
    "минобороны": "mod",
    "мо": "mod",
    "минпросвещения": "edu",
    "мп": "edu",
    "мсх": "moa",
    "минсельхоз": "moa",
    "мти": "mti",
    "минторговли": "mti",
    "минтранс": "transport",
    "минтруда": "enbek",
    "мтсзн": "enbek",
    "минэкологии": "ecogeo",
    "мэпр": "ecogeo",
    "минэнерго": "energo",
    "минюст": "adilet",
    "мю": "adilet",
    "мчс": "emer",
    "минкультуры": "mam",
    "мки": "mam",
    "миннауки": "sci",
    "мнво": "sci",
    "мпс": "mps",
    "минпром": "mps",
    "мтс": "tsm",
    "минтуризма": "tsm",
    "мври": "water",
    "минводы": "water",
    "аррфр": "ardfm",
    "азрк": "zk",
    "аспр": "aspr",
    "афм": "afm",
    "адгс": "qyzmet",
    "гп": "prokuror",
    "генпрокуратура": "prokuror",
    "кнб": "knb",
    "вап": "esep",
    "цик": "election",
    "астана": "astana",
    "алматы": "almaty",
    "шымкент": "shymkent",
}

_GQL_MENU_GO = """
query MainPageGovernment($orgType: String!) {
  organizations: menu_go(_sort: "order", org_type: { id: $orgType }, _size: 100) {
    go {
      projects: slug
      name: long_name
    }
  }
}
"""

_GQL_LATEST_NEWS = """
query LatestNews($project: String, $size: Int!, $page: Int!) {
  news(projects: $project, _size: $size, _page: $page, _sort: "created_date:desc") {
    id
    projects
    slug
    title
    created_date
    short_description
    gosorgan {
      shortname
    }
  }
}
"""

_GQL_LATEST_PRESS = """
query LatestPress($project: String, $size: Int!, $page: Int!) {
  press_releases(projects: $project, _size: $size, _page: $page, _sort: "created_date:desc") {
    id
    projects
    title
    created_date
  }
}
"""

_GQL_NEWS_DETAIL = """
query NewsDetail($id: String, $slug: String) {
  news(id: $id, slug: $slug, _size: 1) {
    id
    projects
    slug
    title
    created_date
    short_description
    body
    view_count
    type {
      type
    }
    gosorgan {
      shortname
    }
  }
}
"""

_GQL_PRESS_DETAIL = """
query PressDetail($id: String!) {
  press_releases(id: $id, _size: 1) {
    id
    projects
    title
    created_date
    body
  }
}
"""

_GQL_CURATORS = """
query LeadershipByIds($ids: String!, $size: Int!) {
  curators(id: $ids, _size: $size) {
    id
    lastname
    name
    middlename
    position
    order
    level {
      position
    }
  }
}
"""

_session: requests.Session | None = None
_projects_cache: dict[str, list[dict[str, Any]]] = {}
_top_agencies_cache: dict[str, list[dict[str, Any]]] = {}


class LayoutChanged(RuntimeError):
    """Формат ответа API gov.kz изменился и не соответствует ожидаемой схеме."""


def _s() -> requests.Session:
    global _session
    if _session is None:
        _session = requests.Session()
        _session.headers.update(HEADERS)
    return _session


def _req_json(method: str, path: str, lang: str = "ru", **kwargs: Any) -> Any:
    headers = {"Accept-Language": lang}
    if "headers" in kwargs and kwargs["headers"]:
        headers.update(kwargs.pop("headers"))
    r = _s().request(method, BASE + path, headers=headers, timeout=TIMEOUT, **kwargs)
    r.raise_for_status()
    try:
        return r.json()
    except ValueError as exc:
        raise LayoutChanged(f"gov.kz: ожидался JSON от {path}, получено: {r.text[:200]}") from exc


def _gql(query: str, variables: dict[str, Any] | None = None, lang: str = "ru") -> dict[str, Any]:
    payload: dict[str, Any] = {"query": query}
    if variables is not None:
        payload["variables"] = variables
    data = _req_json(
        "POST",
        "/graphql",
        lang=lang,
        headers={"Content-Type": "application/json"},
        json=payload,
    )
    if not isinstance(data, dict):
        raise LayoutChanged("gov.kz: GraphQL вернул не объект JSON")
    if data.get("errors") and not data.get("data"):
        msg = data["errors"][0].get("message", str(data["errors"][0]))
        raise LayoutChanged(f"gov.kz GraphQL error: {msg}")
    result = data.get("data")
    if not isinstance(result, dict):
        raise LayoutChanged("gov.kz: в ответе GraphQL отсутствует поле data")
    return result


def _clean_project(raw: Any) -> str:
    """Нормализовать slug проекта: убрать квадратные скобки из GraphQL (например '[minfin]' -> 'minfin')."""
    if not raw:
        return ""
    if isinstance(raw, list):
        raw = raw[0] if raw else ""
    text = str(raw).strip()
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1].strip()
    if "," in text:
        text = text.split(",", 1)[0].strip()
    return text.strip("\"'")


def _clean_html(html: str | None, max_chars: int = 8000) -> str:
    if not html:
        return ""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style"]):
        tag.decompose()
    text = soup.get_text("\n", strip=True)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = text.replace("\xa0", " ").strip()
    if max_chars and len(text) > max_chars:
        return text[:max_chars].rstrip() + "..."
    return text


def _asset_url(path: str | None) -> str | None:
    if not path:
        return None
    p = str(path).strip()
    if not p:
        return None
    if p.startswith("http://") or p.startswith("https://"):
        return p
    if p.startswith("/uploads"):
        return BASE + "/api/v1/public/assets" + p[len("/uploads"):]
    if p.startswith("/"):
        return BASE + p
    return f"{BASE}/{p}"


def _doc_url(project: str, doc_id: str | int, lang: str = "ru") -> str:
    proj = _clean_project(project)
    if proj:
        return f"{BASE}/memleket/entities/{proj}/documents/details/{doc_id}?lang={lang}"
    return f"{BASE}/documents/details/{doc_id}?lang={lang}"


def _news_url(project: str, news_id: str | int, kind: str = "news", lang: str = "ru") -> str:
    proj = _clean_project(project)
    section = "press-releases" if kind == "press_releases" else "news"
    if proj:
        return f"{BASE}/memleket/entities/{proj}/press/{section}/details/{news_id}?lang={lang}"
    return f"{BASE}/news/details/{news_id}?lang={lang}"


def _agency_url(slug: str, lang: str = "ru") -> str:
    return f"{BASE}/memleket/entities/{slug}?lang={lang}"


def _resolve_agency(agency: str | None, lang: str = "ru") -> str | None:
    """Преобразовать slug, сокращение или название госоргана в project slug gov.kz."""
    if not agency:
        return None
    raw = agency.strip()
    if not raw:
        return None
    low = raw.lower()
    if low in _AGENCY_ALIASES:
        return _AGENCY_ALIASES[low]
    # Если передан готовый латинский slug (например minfin, dsm, maidd, kazyna), вернуть как есть
    if re.fullmatch(r"[a-z0-9][a-z0-9_-]*", low):
        return low
    # Иначе попробовать найти по каталогу госорганов
    matches = list_ministries(query=raw, limit=1, lang=lang)
    if matches:
        return matches[0]["slug"]
    return low


def _load_top_agencies(lang: str = "ru") -> list[dict[str, Any]]:
    if lang in _top_agencies_cache:
        return _top_agencies_cache[lang]
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for cat_key, (org_type_eq, cat_label) in ORG_CATEGORIES.items():
        data = _gql(_GQL_MENU_GO, {"orgType": org_type_eq}, lang=lang)
        rows = data.get("organizations")
        if not isinstance(rows, list):
            raise LayoutChanged("gov.kz: menu_go вернул неожиданный формат")
        for row in rows:
            go = row.get("go") if isinstance(row, dict) else None
            if not isinstance(go, dict):
                continue
            slug = _clean_project(go.get("projects"))
            title = (go.get("name") or "").strip()
            if not slug or slug in seen:
                continue
            seen.add(slug)
            items.append({
                "slug": slug,
                "title": title,
                "category": cat_key,
                "category_name": cat_label,
                "url": _agency_url(slug, lang=lang),
            })
    _top_agencies_cache[lang] = items
    return items


def _load_all_projects(lang: str = "ru") -> list[dict[str, Any]]:
    if lang in _projects_cache:
        return _projects_cache[lang]
    data = _req_json("GET", "/api/v1/public/projects", lang=lang)
    if not isinstance(data, list):
        raise LayoutChanged("gov.kz: /api/v1/public/projects вернул не список")
    out: list[dict[str, Any]] = []
    for row in data:
        if not isinstance(row, dict) or not row.get("active", True):
            continue
        slug = _clean_project(row.get("slug"))
        title = (row.get("title") or "").strip()
        if not slug or not title:
            continue
        out.append({
            "slug": slug,
            "title": title,
            "category": "project",
            "category_name": "Госорган / подразделение",
            "url": _agency_url(slug, lang=lang),
        })
    _projects_cache[lang] = out
    return out


def list_ministries(
    query: str | None = None,
    category: str | None = None,
    include_all: bool = False,
    limit: int = 30,
    lang: str = "ru",
) -> list[dict[str, Any]]:
    """Список и поиск госорганов РК и их project slug на портале gov.kz.

    Без query возвращает госорганы верхнего уровня (21 министерство, 20 акиматов,
    17 центральных госорганов и агентств) через GraphQL menu_go.
    При передаче query (или include_all=True) дополнительно ищет по полному каталогу
    активных проектов GET /api/v1/public/projects (более 4500 ведомств, комитетов,
    департаментов и районных акиматов), поднимая наверх точные совпадения и ведомства
    верхнего уровня.

    Параметры:
    - query: название, часть названия, сокращение (например "минфин", "минцифры",
      "здравоохранение", "казначейство") или slug ("maidd", "dsm", "minfin");
    - category: фильтр по категории верхнего уровня ("ministries", "akimats", "agencies"
      или по-русски "министерства", "акиматы", "агентства");
    - include_all: искать по всем проектам gov.kz даже без query;
    - limit: максимум записей в ответе (по умолчанию 30).
    """
    top = _load_top_agencies(lang=lang)
    cat_key = _CATEGORY_ALIASES.get(category.strip().lower()) if category else None
    if category and not cat_key:
        raise ValueError(
            "Неизвестная категория. Используйте: ministries (министерства), "
            "akimats (акиматы) или agencies (госорганы/агентства)."
        )

    if not query:
        pool = [it for it in top if not cat_key or it["category"] == cat_key]
        if include_all and not cat_key:
            top_slugs = {it["slug"] for it in pool}
            pool = pool + [it for it in _load_all_projects(lang=lang) if it["slug"] not in top_slugs]
        return pool[: max(1, int(limit))]

    q = query.strip().lower()
    alias_slug = _AGENCY_ALIASES.get(q)
    tokens = [t for t in re.split(r"[\s,.;:«»\"()]+", q) if t]
    stems = [
        t[:-2] if (len(t) >= 6 and re.fullmatch(r"[а-яәіңғүұқөһ-]+", t))
        else (t[:-1] if (len(t) == 5 and re.fullmatch(r"[а-яәіңғүұқөһ-]+", t)) else t)
        for t in tokens
    ]

    top_by_slug = {it["slug"]: it for it in top}
    candidates: list[dict[str, Any]] = [it for it in top if not cat_key or it["category"] == cat_key]
    if not cat_key:
        for proj in _load_all_projects(lang=lang):
            if proj["slug"] not in top_by_slug:
                candidates.append(proj)

    scored: list[tuple[int, int, dict[str, Any]]] = []
    for idx, item in enumerate(candidates):
        slug = item["slug"].lower()
        title_l = item["title"].lower()
        is_top = item["slug"] in top_by_slug
        score = 0
        if alias_slug and slug == alias_slug:
            score = 100
        elif slug == q:
            score = 95
        elif q in title_l:
            score = 80 if is_top else 50
        elif q in slug:
            score = 70 if is_top else 45
        elif tokens and all(t in title_l or t in slug for t in tokens):
            score = 65 if is_top else 35
        elif stems and all(st in title_l or st in slug for st in stems):
            score = 55 if is_top else 25
        if score:
            scored.append((-score, idx, item))

    scored.sort(key=lambda pair: (pair[0], pair[1]))
    return [item for _, _, item in scored[: max(1, int(limit))]]


def search_documents(
    query: str = "",
    agency: str | None = None,
    limit: int = 10,
    page: int = 1,
    lang: str = "ru",
) -> list[dict[str, Any]]:
    """Поиск ведомственных приказов, отчетов и других документов на gov.kz.

    При непустом query использует полнотекстовый поиск:
    GET /api/v2/search?text=<запрос>&period=&content_type=documents[&projects=<slug>]&page=<n>&size=<m>
    Если query пустой, возвращает последние опубликованные документы через:
    GET /api/v1/public/content-manager/documents?sort-by=created_date:DESC[&projects=eq:<slug>]

    Параметры:
    - query: поисковый запрос (например "гражданский бюджет", "искусственный интеллект", "приказ");
    - agency: slug, сокращение или название госоргана (например "minfin", "dsm", "maidd", "минфин");
    - limit: число результатов (по умолчанию 10, максимум 50);
    - page: номер страницы (с 1).
    """
    size = max(1, min(int(limit), 50))
    page_num = max(1, int(page))
    slug = _resolve_agency(agency, lang=lang)
    q = (query or "").strip()

    if not q:
        params: dict[str, Any] = {
            "size": size,
            "page": page_num,
            "sort-by": "created_date:DESC",
        }
        if slug:
            params["projects"] = f"eq:{slug}"
        rows = _req_json("GET", "/api/v1/public/content-manager/documents", lang=lang, params=params)
        if not isinstance(rows, list):
            raise LayoutChanged("gov.kz: content-manager/documents вернул не список")
        out: list[dict[str, Any]] = []
        for row in rows[:size]:
            if not isinstance(row, dict):
                continue
            doc_id = str(row.get("id") or "")
            proj = _clean_project(row.get("projects"))
            type_items = (row.get("type") or {}).get("items") or []
            doc_type = type_items[0].get("type") if type_items and isinstance(type_items[0], dict) else None
            gos_items = (row.get("gosorgan") or {}).get("items") or []
            agency_name = gos_items[0].get("shortname") if gos_items and isinstance(gos_items[0], dict) else None
            out.append({
                "id": doc_id,
                "title": (row.get("title") or "").strip(),
                "agency": proj or None,
                "agency_name": agency_name,
                "type": doc_type,
                "created_date": (row.get("created_date") or "")[:19] or None,
                "updated_date": (row.get("updated_date") or "")[:10] or None,
                "url": _doc_url(proj, doc_id, lang=lang) if doc_id else None,
            })
        return out

    params = {
        "text": q,
        "period": "",
        "content_type": "documents",
        "size": size,
        "page": page_num,
    }
    if slug:
        params["projects"] = slug
    rows = _req_json("GET", "/api/v2/search", lang=lang, params=params)
    if not isinstance(rows, list):
        raise LayoutChanged("gov.kz: /api/v2/search (documents) вернул не список")

    out = []
    for row in rows[:size]:
        if not isinstance(row, dict):
            continue
        ci = row.get("content_item") or {}
        doc_id = str(row.get("id") or ci.get("id") or "")
        proj = _clean_project(ci.get("projects") or slug)
        title = (ci.get("title") or row.get("title") or "").strip()
        out.append({
            "id": doc_id,
            "title": title,
            "agency": proj or None,
            "agency_name": (row.get("project_name") or "").strip() or None,
            "created_date": (ci.get("created_date") or "")[:19] or None,
            "updated_date": (ci.get("updated_date") or "")[:10] or None,
            "url": _doc_url(proj, doc_id, lang=lang) if doc_id else None,
        })
    return out


def get_document(doc_id: str | int, lang: str = "ru", max_chars: int = 8000) -> dict[str, Any]:
    """Детали ведомственного документа gov.kz и прямые ссылки на вложения (PDF/DOCX).

    Запрос: GET /api/v1/public/content-manager/documents/<id>
    Вложения из полей full_text и other_files преобразуются в прямые ссылки
    https://www.gov.kz/api/v1/public/assets/...

    Параметры:
    - doc_id: числовой ID документа или полный URL страницы документа на gov.kz;
    - max_chars: предел длины очищенного текста со страницы (по умолчанию 8000).
    """
    raw = str(doc_id).strip()
    m = re.search(r"/documents/details/(\d+)", raw)
    clean_id = m.group(1) if m else raw
    if not clean_id.isdigit():
        raise ValueError(f"Ожидался числовой ID документа или ссылка gov.kz, получено: {doc_id!r}")

    data = _req_json("GET", f"/api/v1/public/content-manager/documents/{clean_id}", lang=lang)
    if not isinstance(data, dict) or not data.get("id"):
        raise LayoutChanged(f"gov.kz: неожиданный ответ карточки документа {clean_id}")

    proj = _clean_project(data.get("projects"))
    type_items = (data.get("type") or {}).get("items") or []
    doc_type = type_items[0].get("type") if type_items and isinstance(type_items[0], dict) else None
    cat_items = (data.get("cat") or {}).get("items") or []
    doc_cat = cat_items[0].get("title") if cat_items and isinstance(cat_items[0], dict) else None
    gos_items = (data.get("gosorgan") or {}).get("items") or []
    agency_name = gos_items[0].get("shortname") if gos_items and isinstance(gos_items[0], dict) else None

    files: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    for is_main, key in ((True, "full_text"), (False, "other_files")):
        for f in data.get(key) or []:
            if not isinstance(f, dict):
                continue
            url = _asset_url(f.get("document"))
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)
            files.append({
                "name": (f.get("name") or f.get("title") or "").strip() or None,
                "url": url,
                "is_main": is_main,
            })

    text = _clean_html(data.get("content"), max_chars=max_chars)
    return {
        "id": str(data.get("id")),
        "title": (data.get("title") or "").strip(),
        "agency": proj or None,
        "agency_name": agency_name,
        "type": doc_type,
        "category": doc_cat,
        "document_number": (data.get("documentnumber") or "").strip() or None,
        "adilet": (data.get("adilet") or "").strip() or None,
        "created_date": (data.get("created_date") or "")[:19] or None,
        "updated_date": (data.get("updated_date") or "")[:10] or None,
        "text": text or None,
        "files": files,
        "url": _doc_url(proj, data.get("id"), lang=lang),
    }


def search_news(
    query: str = "",
    agency: str | None = None,
    kind: str = "news",
    limit: int = 10,
    page: int = 1,
    lang: str = "ru",
) -> list[dict[str, Any]]:
    """Поиск официальных новостей и пресс-релизов госорганов на gov.kz.

    При непустом query использует GET /api/v2/search с content_type="news" или "press_releases".
    При пустом query возвращает свежую ленту через POST /graphql (news или press_releases).

    Параметры:
    - query: поисковый запрос (например "цифровизация", "искусственный интеллект", "здравоохранение");
    - agency: slug, сокращение или название госоргана (например "minfin", "dsm", "maidd");
    - kind: "news" (новости, по умолчанию) или "press_releases" (пресс-релизы);
    - limit: число результатов (по умолчанию 10, максимум 50);
    - page: номер страницы (с 1).
    """
    norm_kind = "press_releases" if kind in ("press", "press_releases", "press-releases") else "news"
    size = max(1, min(int(limit), 50))
    page_num = max(1, int(page))
    slug = _resolve_agency(agency, lang=lang)
    q = (query or "").strip()

    if not q:
        variables: dict[str, Any] = {"size": size, "page": page_num}
        if slug:
            variables["project"] = f"eq:{slug}"
        gql_query = _GQL_LATEST_PRESS if norm_kind == "press_releases" else _GQL_LATEST_NEWS
        data = _gql(gql_query, variables, lang=lang)
        rows = data.get(norm_kind)
        if not isinstance(rows, list):
            raise LayoutChanged(f"gov.kz: GraphQL {norm_kind} вернул не список")
        out: list[dict[str, Any]] = []
        for row in rows[:size]:
            if not isinstance(row, dict):
                continue
            nid = str(row.get("id") or "")
            proj = _clean_project(row.get("projects") or slug)
            gos = row.get("gosorgan") or {}
            out.append({
                "id": nid,
                "title": (row.get("title") or "").strip(),
                "agency": proj or None,
                "agency_name": gos.get("shortname") if isinstance(gos, dict) else None,
                "created_date": (row.get("created_date") or "")[:19] or None,
                "slug": row.get("slug") or None,
                "kind": norm_kind,
                "url": _news_url(proj, nid, kind=norm_kind, lang=lang) if nid else None,
            })
        return out

    params: dict[str, Any] = {
        "text": q,
        "period": "",
        "content_type": norm_kind,
        "size": size,
        "page": page_num,
    }
    if slug:
        params["projects"] = slug
    rows = _req_json("GET", "/api/v2/search", lang=lang, params=params)
    if not isinstance(rows, list):
        raise LayoutChanged(f"gov.kz: /api/v2/search ({norm_kind}) вернул не список")

    out = []
    for row in rows[:size]:
        if not isinstance(row, dict):
            continue
        ci = row.get("content_item") or {}
        nid = str(row.get("id") or ci.get("id") or "")
        proj = _clean_project(ci.get("projects") or slug)
        title = (ci.get("title") or row.get("title") or "").strip()
        out.append({
            "id": nid,
            "title": title,
            "agency": proj or None,
            "agency_name": (row.get("project_name") or "").strip() or None,
            "created_date": (ci.get("created_date") or "")[:19] or None,
            "slug": ci.get("slug") or row.get("slug") or None,
            "kind": norm_kind,
            "url": _news_url(proj, nid, kind=norm_kind, lang=lang) if nid else None,
        })
    return out


def get_news_item(
    news_id_or_slug: str | int,
    kind: str = "news",
    lang: str = "ru",
    max_chars: int = 8000,
) -> dict[str, Any]:
    """Полный текст новости или пресс-релиза gov.kz через GraphQL.

    Параметры:
    - news_id_or_slug: числовой ID, slug новости или URL страницы новости gov.kz;
    - kind: "news" (по умолчанию) или "press_releases";
    - max_chars: предел длины очищенного текста (по умолчанию 8000).
    """
    norm_kind = "press_releases" if kind in ("press", "press_releases", "press-releases") else "news"
    raw = str(news_id_or_slug).strip()
    m = re.search(r"/details/([^/?#]+)", raw)
    token = m.group(1) if m else raw

    if norm_kind == "press_releases":
        if not token.isdigit():
            raise ValueError("Для press_releases передайте числовой ID записи.")
        data = _gql(_GQL_PRESS_DETAIL, {"id": f"eq:{token}"}, lang=lang)
        rows = data.get("press_releases") or []
    else:
        variables = {"id": f"eq:{token}"} if token.isdigit() else {"slug": f"eq:{token}"}
        data = _gql(_GQL_NEWS_DETAIL, variables, lang=lang)
        rows = data.get("news") or []

    if not isinstance(rows, list) or not rows:
        raise LayoutChanged(f"gov.kz: публикация {token!r} ({norm_kind}) не найдена")

    row = rows[0]
    nid = str(row.get("id") or "")
    proj = _clean_project(row.get("projects"))
    gos = row.get("gosorgan") or {}
    t_obj = row.get("type") or {}
    return {
        "id": nid,
        "title": (row.get("title") or "").strip(),
        "agency": proj or None,
        "agency_name": gos.get("shortname") if isinstance(gos, dict) else None,
        "type": t_obj.get("type") if isinstance(t_obj, dict) else None,
        "created_date": (row.get("created_date") or "")[:19] or None,
        "slug": row.get("slug") or None,
        "kind": norm_kind,
        "short_description": _clean_html(row.get("short_description"), max_chars=1000) or None,
        "text": _clean_html(row.get("body"), max_chars=max_chars) or None,
        "url": _news_url(proj, nid, kind=norm_kind, lang=lang) if nid else None,
    }


def _full_name(person: dict[str, Any]) -> str:
    parts = [person.get("lastname"), person.get("name"), person.get("middlename")]
    return " ".join(str(p).strip() for p in parts if p and str(p).strip())


def get_structure(
    agency: str,
    include_departments: bool = True,
    lang: str = "ru",
) -> dict[str, Any]:
    """Официальная карточка, руководство и структура госоргана РК на gov.kz.

    Запросы:
    - GET /api/v1/public/content-manager/projectdetails?slug=eq:<slug>
    - POST /graphql -> curators(id: "in:<ids>") (только ФИО и официальная должность;
      телефоны и персональные контакты не запрашиваются)
    - GET /api/v1/public/content-manager/projectdetails?parent_govorg=<id>&size=200

    Параметры:
    - agency: slug, сокращение или название госоргана (например "minfin", "dsm", "maidd", "astana");
    - include_departments: включать ли внутренние департаменты и управления (по умолчанию True).
    """
    slug = _resolve_agency(agency, lang=lang)
    if not slug:
        raise ValueError("Укажите slug или название госоргана (например minfin, dsm, maidd).")

    rows = _req_json(
        "GET",
        "/api/v1/public/content-manager/projectdetails",
        lang=lang,
        params={"slug": f"eq:{slug}"},
    )
    if not isinstance(rows, list) or not rows:
        raise LayoutChanged(f"gov.kz: госорган {slug!r} не найден в projectdetails")

    pd = rows[0]
    org_id = pd.get("id")
    type_items = (pd.get("type") or {}).get("items") or []
    org_type = type_items[0].get("name") if type_items and isinstance(type_items[0], dict) else None

    # Руководство: берем ID из supervisors/supervisor и добираем должности через GraphQL
    sup_raw = (pd.get("supervisors") or {}).get("items") or (pd.get("supervisor") or {}).get("items") or []
    sup_ids = [str(item["id"]) for item in sup_raw if isinstance(item, dict) and item.get("id")]
    leadership: list[dict[str, Any]] = []
    if sup_ids:
        gql_data = _gql(
            _GQL_CURATORS,
            {"ids": "in:" + ",".join(sup_ids), "size": max(len(sup_ids), 20)},
            lang=lang,
        )
        curators = gql_data.get("curators") or []
        if isinstance(curators, list):
            for c in curators:
                if not isinstance(c, dict):
                    continue
                lvl = c.get("level") or {}
                order_raw = c.get("order")
                try:
                    order_val = int(order_raw) if order_raw is not None and str(order_raw).isdigit() else 999
                except ValueError:
                    order_val = 999
                leadership.append({
                    "name": _full_name(c),
                    "position": (c.get("position") or "").strip() or None,
                    "level": lvl.get("position") if isinstance(lvl, dict) else None,
                    "order": order_val,
                })
            leadership.sort(key=lambda x: (x["order"], x["name"]))
            for item in leadership:
                item.pop("order", None)

    # Комитеты, подведомственные организации и департаменты
    committees: list[dict[str, Any]] = []
    subordinate_orgs: list[dict[str, Any]] = []
    departments: list[dict[str, Any]] = []
    other_units: list[dict[str, Any]] = []

    if org_id is not None:
        sub_rows = _req_json(
            "GET",
            "/api/v1/public/content-manager/projectdetails",
            lang=lang,
            params={"parent_govorg": org_id, "size": 200},
        )
        if isinstance(sub_rows, list):
            for sub in sub_rows:
                if not isinstance(sub, dict):
                    continue
                sub_name = (sub.get("project_name") or sub.get("long_name") or "").strip()
                if not sub_name:
                    continue
                sub_slug = _clean_project(sub.get("slug")) or None
                sub_bin = (sub.get("bin") or "").strip() or None
                st_items = (sub.get("type") or {}).get("items") or []
                st_name = st_items[0].get("name") if st_items and isinstance(st_items[0], dict) else "Другое"
                entry: dict[str, Any] = {
                    "name": sub_name,
                    "type": st_name,
                }
                if sub_slug:
                    entry["slug"] = sub_slug
                    entry["url"] = _agency_url(sub_slug, lang=lang)
                if sub_bin:
                    entry["bin"] = sub_bin

                st_low = (st_name or "").lower()
                if "комитет" in st_low:
                    committees.append(entry)
                elif "подведомствен" in st_low or "акимат" in st_low:
                    subordinate_orgs.append(entry)
                elif "департамент" in st_low or "управлен" in st_low or "отдел" in st_low or "аппарат" in st_low:
                    if include_departments:
                        departments.append(entry)
                else:
                    other_units.append(entry)

    result: dict[str, Any] = {
        "slug": slug,
        "name": (pd.get("project_name") or pd.get("long_name") or "").strip(),
        "short_name": (pd.get("shortname") or "").strip() or None,
        "bin": (pd.get("bin") or "").strip() or None,
        "type": org_type,
        "url": _agency_url(slug, lang=lang),
        "leadership": leadership,
        "committees": committees,
        "subordinate_organizations": subordinate_orgs,
    }
    if include_departments:
        result["departments"] = departments
    if other_units:
        result["other_units"] = other_units
    return result


TOOLS = [
    list_ministries,
    search_documents,
    get_document,
    search_news,
    get_news_item,
    get_structure,
]


if __name__ == "__main__":
    print("=== Министерства (первые 5) ===")
    for it in list_ministries(category="ministries", limit=5):
        print(f"  {it['slug']:12} | {it['title']}")

    print("\n=== Поиск ведомства: минцифры ===")
    for it in list_ministries("минцифры", limit=3):
        print(f"  {it['slug']:12} | {it['title']}")

    print("\n=== Документы (minfin, запрос: гражданский бюджет) ===")
    docs = search_documents("гражданский бюджет", agency="minfin", limit=3)
    for d in docs:
        print(f"  {d['id']} | {d['created_date']} | {d['title'][:80]}")
    if docs:
        detail = get_document(docs[0]["id"])
        print("  Файлы первого документа:", detail["files"])

    print("\n=== Новости (maidd, запрос: искусственный интеллект) ===")
    news = search_news("искусственный интеллект", agency="maidd", limit=3)
    for n in news:
        print(f"  {n['id']} | {n['created_date']} | {n['title'][:80]}")

    print("\n=== Структура (minfin) ===")
    st = get_structure("minfin", include_departments=False)
    print(f"  {st['name']} (БИН: {st['bin']})")
    print(f"  Руководство ({len(st['leadership'])}):", [(x["name"], x["position"]) for x in st["leadership"][:3]])
    print(f"  Комитеты ({len(st['committees'])}):", [x["name"] for x in st["committees"]])
    print(f"  Подведомственные ({len(st['subordinate_organizations'])}):", [x["name"] for x in st["subordinate_organizations"][:4]])
