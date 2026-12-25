"""Электронная биржа труда РК (enbek.kz): открытые вакансии работодателей и зарплатные вилки.

Только открытые вакансии юридических лиц и агрегированная статистика зарплат.
Раздел резюме соискателей не используется; ФИО контактных лиц, телефоны, email
и 12-значные номера (ИИН) не собираются и маскируются в текстовых описаниях.

Что проверено 25.12.2026 прямыми запросами без входа и без капчи:
- Поиск вакансий: GET https://enbek.kz/ru/search/vacancy?prof=<запрос>&region_id=<код>&pou=<id>
  Отдает HTML-страницу Laravel Livewire (по 10 карточек на странице) со встроенным
  wire:snapshot (vacancyCount - число объявлений, vacancyTotal - число рабочих мест,
  countPage - число страниц).
- Постраничная навигация: POST https://enbek.kz/livewire/update с CSRF-токеном и
  snapshot текущей страницы, метод gotoPage(N) (как делает сама страница при клике
  на номер страницы).
- Фильтр по работодателю: внутренний код pou=<id> сочетается с prof и region_id
  (например, АО "Казахтелеком" имеет pou=131685). Поиск по 12-значному БИН на
  сайте enbek.kz не индексируется (возвращает 0 результатов).
- Карточка вакансии: GET https://enbek.kz/ru/vacancy/<id> (принимает числовой ID
  без слага). Содержит JSON-LD JobPosting, структурированные поля вакансии и
  блок работодателя (название, ОКЭД, численность работников, код pou). Блок
  контактов внизу карточки работодателя намеренно игнорируется.

Перед первым использованием прогнать локально: python enbek.py
"""
from __future__ import annotations

import json
import re
import statistics
import time
from urllib.parse import urlencode

import requests
from bs4 import BeautifulSoup

BASE = "https://enbek.kz"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/130.0 Safari/537.36",
    "Accept-Language": "ru-RU,ru;q=0.9",
}
TIMEOUT = 30
PAGE_DELAY = 0.35
MAX_LIMIT = 100

# Коды регионов (2-значные коды КАТО) со страницы /ru/search/vacancy (25.12.2026).
REGION_NAMES: dict[str, str] = {
    "71": "г. Астана",
    "75": "г. Алматы",
    "79": "г. Шымкент",
    "11": "Акмолинская область",
    "15": "Актюбинская область",
    "19": "Алматинская область",
    "23": "Атырауская область",
    "63": "Восточно-Казахстанская область",
    "31": "Жамбылская область",
    "27": "Западно-Казахстанская область",
    "35": "Карагандинская область",
    "39": "Костанайская область",
    "43": "Кызылординская область",
    "47": "Мангистауская область",
    "10": "Область Абай",
    "33": "Область Жетісу",
    "62": "Область Ұлытау",
    "55": "Павлодарская область",
    "59": "Северо-Казахстанская область",
    "61": "Туркестанская область",
}

REGION_ALIASES: dict[str, str] = {
    "астана": "71",
    "нур-султан": "71",
    "алматы": "75",
    "шымкент": "79",
    "акмолинская": "11",
    "кокшетау": "11",
    "актюбинская": "15",
    "актобе": "15",
    "алматинская": "19",
    "конаев": "19",
    "атырауская": "23",
    "атырау": "23",
    "восточно-казахстанская": "63",
    "вко": "63",
    "усть-каменогорск": "63",
    "жамбылская": "31",
    "тараз": "31",
    "западно-казахстанская": "27",
    "зко": "27",
    "уральск": "27",
    "карагандинская": "35",
    "караганда": "35",
    "костанайская": "39",
    "костанай": "39",
    "кызылординская": "43",
    "кызылорда": "43",
    "мангистауская": "47",
    "актау": "47",
    "абай": "10",
    "абайская": "10",
    "семей": "10",
    "жетису": "33",
    "жетісу": "33",
    "жетисуская": "33",
    "талдыкорган": "33",
    "улытау": "62",
    "ұлытау": "62",
    "улытауская": "62",
    "жезказган": "62",
    "павлодарская": "55",
    "павлодар": "55",
    "северо-казахстанская": "59",
    "ско": "59",
    "петропавловск": "59",
    "туркестанская": "61",
    "туркестан": "61",
}


class LayoutChanged(RuntimeError):
    """Ответ пришел, но его структура не совпадает с описанной. Сайт, скорее всего, поменялся."""


_IIN_RE = re.compile(r"(?<!\d)\d{12}(?!\d)")
_EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}")
_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+?\s*7|8)[\s\-().]*\d{3}[\s\-().]*\d{3}[\s\-().]*\d{2}[\s\-().]*\d{2}(?!\d)"
)
_LANDLINE_RE = re.compile(
    r"(?i)(?:тел\.?|телефон|whatsapp|ватсап|звонить)[\s:.\-]*(?:\+?\d[\d\s\-().]{6,16}\d)"
)
_CONTACT_LABEL_RE = re.compile(r"(?i)контакт|телефон|email|e-mail|почт|фио|иин|связ")


def _mask_personal(text: str | None) -> str | None:
    """Скрывает email, телефоны и 12-значные номера (ИИН) в тексте."""
    if text is None:
        return None
    s = " ".join(str(text).split())
    if not s:
        return None
    s = _EMAIL_RE.sub("[email]", s)
    s = _PHONE_RE.sub("[телефон]", s)
    s = _LANDLINE_RE.sub("[телефон]", s)
    s = _IIN_RE.sub("[ИИН/БИН]", s)
    return s


def _sanitize(obj):
    """Рекурсивно очищает строки в словарях и списках от персональных контактов."""
    if isinstance(obj, str):
        return _mask_personal(obj)
    if isinstance(obj, list):
        return [_sanitize(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _sanitize(v) for k, v in obj.items()}
    return obj


def _to_int(text: str | None) -> int | None:
    if not text:
        return None
    digits = re.sub(r"[^\d]", "", text)
    return int(digits) if digits else None


def _parse_salary(text: str | None) -> tuple[int | None, int | None]:
    """Извлекает (salary_from, salary_to) в тенге из строки вида 'от 400 000 до 450 000 тг.'."""
    if not text:
        return None, None
    s = " ".join(text.replace("\u00a0", " ").lower().split())
    m_range = re.search(r"от\s*(\d[\d\s]*\d|\d)\s*до\s*(\d[\d\s]*\d|\d)", s)
    if m_range:
        return _to_int(m_range.group(1)), _to_int(m_range.group(2))
    m_dash = re.search(r"(\d[\d\s]*\d)\s*[-]\s*(\d[\d\s]*\d)", s)
    if m_dash:
        return _to_int(m_dash.group(1)), _to_int(m_dash.group(2))
    m_from = re.search(r"от\s*(\d[\d\s]*\d|\d)", s)
    if m_from:
        return _to_int(m_from.group(1)), None
    m_to = re.search(r"до\s*(\d[\d\s]*\d|\d)", s)
    if m_to:
        return None, _to_int(m_to.group(1))
    m_single = re.search(r"(\d[\d\s]*\d|\d)\s*(?:тг|тенге)", s)
    if m_single:
        v = _to_int(m_single.group(1))
        return v, v
    return None, None


def _resolve_region(region: str | int | None) -> tuple[str | None, str | None]:
    """Преобразует название или код региона в (region_id, каноническое название)."""
    if region is None:
        return None, None
    raw = str(region).strip()
    if not raw:
        return None, None
    if raw.isdigit():
        return raw, REGION_NAMES.get(raw, raw)
    norm = raw.lower().replace("\u0451", "е")
    norm = re.sub(r"\b(?:г\.?|город|область|обл\.?)\b", "", norm)
    norm = " ".join(norm.replace(",", " ").split())
    if norm in REGION_ALIASES:
        rid = REGION_ALIASES[norm]
        return rid, REGION_NAMES[rid]
    for alias, rid in REGION_ALIASES.items():
        if norm == alias or (len(norm) >= 4 and (norm in alias or alias in norm)):
            return rid, REGION_NAMES[rid]
    for rid, name in REGION_NAMES.items():
        if norm in name.lower().replace("\u0451", "е"):
            return rid, name
    available = ", ".join(REGION_NAMES.values())
    raise ValueError(f"Регион не найден: {region}. Доступные регионы: {available}")


def _check_not_blocked(resp: requests.Response, url: str) -> None:
    head = resp.text[:4000].lower()
    if resp.status_code in (403, 429) or "just a moment" in head or "access denied" in head:
        raise LayoutChanged(f"{url}: доступ ограничен сервером (HTTP {resp.status_code})")
    resp.raise_for_status()


def _parse_search_card(card) -> dict | None:
    """Разбирает одну карточку div.item-list со страницы поиска."""
    title_a = card.select_one(".title a")
    if not title_a:
        return None
    href = title_a.get("href") or ""
    vid = None
    wkey = card.get("wire:key") or ""
    m_key = re.search(r"item-(\d+)", wkey)
    if m_key:
        vid = int(m_key.group(1))
    else:
        m_href = re.search(r"~(\d+)$", href)
        if m_href:
            vid = int(m_href.group(1))
    if vid is None:
        return None

    title = _mask_personal(title_a.get_text(" ", strip=True))
    sub_el = card.select_one(".subtitle")
    subtitle = _mask_personal(sub_el.get_text(" ", strip=True)) if sub_el else None
    if subtitle and title and subtitle.lower() == title.lower():
        subtitle = None

    ind_el = card.select_one(".profobl")
    industry = _mask_personal(ind_el.get_text(" ", strip=True)) if ind_el else None

    price_el = card.select_one(".price")
    salary_text = " ".join(price_el.get_text(" ", strip=True).split()) if price_el else None
    salary_from, salary_to = _parse_salary(salary_text)

    co_el = card.select_one("li.company")
    employer = _mask_personal(co_el.get_text(" ", strip=True)) if co_el else None
    employer_full = _mask_personal(co_el.get("title")) if co_el and co_el.get("title") else None

    loc_el = card.select_one("li.location")
    location = _mask_personal(loc_el.get_text(" ", strip=True)) if loc_el else None

    time_el = card.select_one("li.time")
    schedule = _mask_personal(time_el.get_text(" ", strip=True)) if time_el else None

    exp_el = card.select_one("li.experience")
    experience = _mask_personal(exp_el.get_text(" ", strip=True)) if exp_el else None

    edu_el = card.select_one("li.education")
    education = _mask_personal(edu_el.get_text(" ", strip=True)) if edu_el else None

    dt_el = card.select_one(".right-content .text-nowrap")
    published = None
    if dt_el:
        dt_txt = " ".join(dt_el.get_text(" ", strip=True).split())
        m_dt = re.search(r"\d{2}\.\d{2}\.\d{4}", dt_txt)
        published = m_dt.group(0) if m_dt else dt_txt

    url = href if href.startswith("http") else (BASE + href if href else f"{BASE}/ru/vacancy/{vid}")

    row = {
        "id": vid,
        "title": title,
        "employer": employer,
        "region": location,
        "salary_from": salary_from,
        "salary_to": salary_to,
        "salary_text": salary_text or None,
        "schedule": schedule,
        "experience": experience,
        "education": education,
        "published": published,
        "url": url,
    }
    if subtitle:
        row["subtitle"] = subtitle
    if industry:
        row["industry"] = industry
    if employer_full and employer_full != employer:
        row["employer_full"] = employer_full
    return row


def _extract_snapshot(soup: BeautifulSoup) -> tuple[str, dict]:
    """Извлекает строку wire:snapshot и разобранный JSON компонента vacancy-list."""
    for el in soup.find_all(attrs={"wire:snapshot": True}):
        raw = el.get("wire:snapshot") or ""
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if parsed.get("memo", {}).get("name") == "vacancy-list":
            return raw, parsed
    raise LayoutChanged("/ru/search/vacancy: не найден Livewire-компонент vacancy-list")


def _employer_matches(card: dict, needle: str) -> bool:
    """Проверяет, совпадает ли работодатель карточки с фильтром employer."""
    tokens = [t for t in re.split(r"[\s\"'«»().,\-]+", needle.lower().replace("\u0451", "е")) if len(t) >= 2]
    if not tokens:
        return True
    hay = " ".join(
        filter(None, [card.get("employer") or "", card.get("employer_full") or ""])
    ).lower().replace("\u0451", "е")
    return all(tok in hay for tok in tokens)


def _fetch_search(
    params: dict[str, str],
    limit: int,
    employer_filter: str | None = None,
    max_pages: int = 12,
    session: requests.Session | None = None,
) -> dict:
    """Запрашивает /ru/search/vacancy и при необходимости листает страницы через /livewire/update."""
    sess = session or requests.Session()
    sess.headers.update(HEADERS)

    clean_params = {k: v for k, v in params.items() if v}
    r = sess.get(f"{BASE}/ru/search/vacancy", params=clean_params, timeout=TIMEOUT)
    _check_not_blocked(r, r.url)

    soup = BeautifulSoup(r.text, "html.parser")
    snap_str, snap = _extract_snapshot(soup)
    data = snap.get("data", {})
    total_ads = data.get("vacancyCount")
    total_positions = data.get("vacancyTotal")
    total_pages = int(data.get("countPage") or 0)

    csrf_meta = soup.find("meta", attrs={"name": "csrf-token"})
    csrf = csrf_meta["content"] if csrf_meta and csrf_meta.get("content") else None

    seen: set[int] = set()
    items: list[dict] = []

    def _collect(page_soup: BeautifulSoup) -> None:
        for div in page_soup.select("div.item-list"):
            parsed = _parse_search_card(div)
            if not parsed or parsed["id"] in seen:
                continue
            seen.add(parsed["id"])
            if employer_filter and not _employer_matches(parsed, employer_filter):
                continue
            items.append(parsed)
            if len(items) >= limit:
                return

    _collect(soup)

    page = 1
    pages_cap = min(total_pages, max_pages)
    while len(items) < limit and page < pages_cap and csrf:
        page += 1
        time.sleep(PAGE_DELAY)
        payload = {
            "_token": csrf,
            "components": [
                {
                    "snapshot": snap_str,
                    "updates": {},
                    "calls": [{"path": "", "method": "gotoPage", "params": [page]}],
                }
            ],
        }
        r_next = sess.post(
            f"{BASE}/livewire/update",
            json=payload,
            headers={
                "X-Livewire": "",
                "X-CSRF-TOKEN": csrf,
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Referer": r.url,
            },
            timeout=TIMEOUT,
        )
        _check_not_blocked(r_next, f"{BASE}/livewire/update")
        js = r_next.json()
        comps = js.get("components")
        if not isinstance(comps, list) or not comps:
            raise LayoutChanged("/livewire/update: в ответе нет components")
        comp = comps[0]
        snap_str = comp.get("snapshot") or snap_str
        page_html = comp.get("effects", {}).get("html") or ""
        if not page_html:
            break
        _collect(BeautifulSoup(page_html, "html.parser"))

    qs = urlencode(clean_params)
    search_url = f"{BASE}/ru/search/vacancy" + (f"?{qs}" if qs else "")
    return {
        "total_ads": total_ads,
        "total_positions": total_positions,
        "total_pages": total_pages,
        "url": search_url,
        "vacancies": items[:limit],
    }


def _resolve_employer_pou(employer_name: str, session: requests.Session) -> str | None:
    """Находит внутренний код работодателя (pou) на enbek.kz, если поиск однозначен."""
    probe = _fetch_search({"prof": employer_name}, limit=10, employer_filter=employer_name, max_pages=1, session=session)
    matches = probe["vacancies"]
    if not matches:
        return None
    distinct_names = {
        (m.get("employer_full") or m.get("employer") or "").lower().strip()
        for m in matches
    }
    if len(distinct_names) != 1:
        return None
    first_id = matches[0]["id"]
    time.sleep(PAGE_DELAY)
    r = session.get(f"{BASE}/ru/vacancy/{first_id}", timeout=TIMEOUT)
    if r.status_code != 200:
        return None
    m_pou = re.search(r"[?&]pou=(\d+)", r.text) or re.search(r"/ru/предприятие/(\d+)", r.text)
    return m_pou.group(1) if m_pou else None


def search_vacancies(
    query: str | None = None,
    employer: str | None = None,
    region: str | int | None = None,
    limit: int = 15,
) -> dict:
    """Поиск открытых вакансий работодателей на enbek.kz.

    Запрос: GET https://enbek.kz/ru/search/vacancy?prof=...&region_id=...&pou=...
    При необходимости добирает следующие страницы через POST /livewire/update (gotoPage).

    Параметры:
        query: должность или ключевое слово (например, "программист", "инженер").
        employer: название работодателя (например, "Казахтелеком") или внутренний
            код работодателя pou на enbek.kz (например, "131685"). Примечание:
            поиск по 12-значному БИН на enbek.kz не индексируется.
        region: название региона/города ("Астана", "Алматы", "ВКО") или 2-значный
            код КАТО (71, 75, 79, ...).
        limit: сколько вакансий вернуть (от 1 до 100, по умолчанию 15).

    Возвращает словарь:
        total_ads: всего объявлений по запросу на сайте
        total_positions: всего открытых рабочих мест
        returned: сколько вакансий в списке vacancies
        region / region_id: примененный регион
        employer_pou_id: внутренний код работодателя (если определен)
        url: ссылка на поиск на enbek.kz
        vacancies: список словарей (id, title, employer, region, salary_from,
            salary_to, salary_text, schedule, experience, education, published, url).
    Личные телефоны, email и ФИО контактных лиц в ответ не включаются.
    """
    lim = max(1, min(int(limit), MAX_LIMIT))
    region_id, region_name = _resolve_region(region)
    q = (query or "").strip() or None
    emp = str(employer).strip() if employer is not None and str(employer).strip() else None

    sess = requests.Session()
    sess.headers.update(HEADERS)

    params: dict[str, str] = {}
    if region_id:
        params["region_id"] = region_id

    employer_pou_id: str | None = None
    employer_filter: str | None = None
    note: str | None = None

    if emp:
        if emp.isdigit() and len(emp) <= 9:
            employer_pou_id = emp
            params["pou"] = emp
            if q:
                params["prof"] = q
        elif emp.isdigit() and len(emp) == 12:
            # Сайт enbek.kz не индексирует 12-значные БИН, но проверяем напрямую.
            params["prof"] = emp
            res = _fetch_search(params, limit=lim, max_pages=1, session=sess)
            if not res["vacancies"]:
                note = (
                    "enbek.kz не поддерживает поиск по 12-значному БИН. "
                    "Укажите название работодателя (например, 'Казахтелеком') "
                    "или его внутренний код pou."
                )
            return {
                "query": q,
                "employer": emp,
                "employer_pou_id": None,
                "region": region_name,
                "region_id": region_id,
                "total_ads": res["total_ads"],
                "total_positions": res["total_positions"],
                "returned": len(res["vacancies"]),
                "url": res["url"],
                "note": note,
                "vacancies": res["vacancies"],
            }
        else:
            if q:
                pou = _resolve_employer_pou(emp, sess)
                if pou:
                    employer_pou_id = pou
                    params["pou"] = pou
                    params["prof"] = q
                else:
                    params["prof"] = q
                    employer_filter = emp
            else:
                params["prof"] = emp
                employer_filter = emp
    elif q:
        params["prof"] = q

    max_pages = min(12, max(2, (lim + 9) // 10 + (3 if employer_filter else 0)))
    res = _fetch_search(
        params,
        limit=lim,
        employer_filter=employer_filter,
        max_pages=max_pages,
        session=sess,
    )

    out = {
        "query": q,
        "employer": emp,
        "employer_pou_id": employer_pou_id,
        "region": region_name,
        "region_id": region_id,
        "total_ads": res["total_ads"],
        "total_positions": res["total_positions"],
        "returned": len(res["vacancies"]),
        "url": res["url"],
        "vacancies": res["vacancies"],
    }
    if note:
        out["note"] = note
    return out


def salary_summary(
    query: str | None = None,
    employer: str | None = None,
    region: str | int | None = None,
    sample_limit: int = 50,
) -> dict:
    """Сводка зарплатных вилок по открытым вакансиям enbek.kz.

    Собирает выборку до sample_limit (максимум 100) открытых вакансий через
    search_vacancies() и считает рыночные ориентиры в тенге (KZT):
    минимум, 25-й перцентиль, медиану, среднее, 75-й перцентиль, максимум
    и до 5 показательных примеров вакансий (от минимальной к максимальной).
    Для вакансий с диапазоном 'от A до B' при расчете медианы и среднего
    используется середина вилки (A + B) / 2.
    """
    lim = max(1, min(int(sample_limit), MAX_LIMIT))
    res = search_vacancies(query=query, employer=employer, region=region, limit=lim)
    vacs = res["vacancies"]

    lows: list[int] = []
    highs: list[int] = []
    mids: list[int] = []
    priced: list[tuple[int, dict]] = []

    for v in vacs:
        sf = v.get("salary_from")
        st = v.get("salary_to")
        if sf is None and st is None:
            continue
        low = sf if sf is not None else st
        high = st if st is not None else sf
        mid = int(round((low + high) / 2))
        lows.append(low)
        highs.append(high)
        mids.append(mid)
        priced.append((mid, v))

    priced.sort(key=lambda pair: pair[0])

    # Выбираем до 5 представительных примеров по квантилям выборки.
    examples: list[dict] = []
    if priced:
        n = len(priced)
        if n <= 5:
            indices = list(range(n))
        else:
            indices = sorted({0, n // 4, n // 2, (3 * n) // 4, n - 1})
        for idx in indices:
            v = priced[idx][1]
            examples.append({
                "id": v["id"],
                "title": v["title"],
                "employer": v["employer"],
                "region": v["region"],
                "salary_from": v["salary_from"],
                "salary_to": v["salary_to"],
                "url": v["url"],
            })

    p25 = None
    p75 = None
    if len(mids) >= 4:
        qs = statistics.quantiles(mids, n=4)
        p25 = int(round(qs[0]))
        p75 = int(round(qs[2]))

    out = {
        "query": res["query"],
        "employer": res["employer"],
        "employer_pou_id": res["employer_pou_id"],
        "region": res["region"],
        "region_id": res["region_id"],
        "total_ads": res["total_ads"],
        "total_positions": res["total_positions"],
        "sampled": len(vacs),
        "with_salary": len(mids),
        "currency": "KZT",
        "min": min(lows) if lows else None,
        "p25": p25,
        "median": int(round(statistics.median(mids))) if mids else None,
        "avg": int(round(sum(mids) / len(mids))) if mids else None,
        "p75": p75,
        "max": max(highs) if highs else None,
        "url": res["url"],
        "examples": examples,
    }
    if res.get("note"):
        out["note"] = res["note"]
    return out


def _normalize_vacancy_id(vacancy_id: int | str) -> int:
    raw = str(vacancy_id).strip()
    if raw.isdigit():
        return int(raw)
    m = re.search(r"(?:~|/)(\d+)(?:[/?#]|$)", raw)
    if m:
        return int(m.group(1))
    raise ValueError(f"Не удалось извлечь числовой ID вакансии из: {vacancy_id}")


def get_vacancy(vacancy_id: int | str) -> dict:
    """Карточка открытой вакансии enbek.kz без персональных контактов.

    Запрос: GET https://enbek.kz/ru/vacancy/<id>
    Параметры:
        vacancy_id: числовой ID вакансии (например, 6373130), хвост ссылки
            вида 'inzhener-smetchik~6373130' или полный URL карточки.

    Возвращает структурированный словарь: должность, отрасль, зарплата от/до,
    даты публикации и актуальности, тип занятости, график, условия труда, опыт,
    образование, количество мест, обязанности, требования, навыки, личные
    качества, языки, регион, место работы и открытые реквизиты работодателя
    (название, ОКЭД, численность работников, код pou).
    Контактные лица, личные телефоны, email и ИИН исключаются и маскируются.
    """
    vid = _normalize_vacancy_id(vacancy_id)
    url = f"{BASE}/ru/vacancy/{vid}"
    r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    _check_not_blocked(r, url)

    soup = BeautifulSoup(r.text, "html.parser")
    main_box = soup.select_one(".col-lg-9 .bordered-box.item")
    if not main_box:
        raise LayoutChanged(f"{url}: не найден блок карточки вакансии (.bordered-box.item)")

    # JSON-LD JobPosting (дополнительные метаданные: validThrough, полное название).
    ld_data: dict = {}
    ld_tag = soup.find("script", type="application/ld+json")
    if ld_tag and ld_tag.string:
        try:
            ld_data = json.loads(ld_tag.string)
        except json.JSONDecodeError:
            ld_data = {}

    # Внутренний код объявления (например, PR8706e80b1e3721) и дата публикации.
    code = None
    published = None
    for li in main_box.select("ul.info.small li"):
        txt = " ".join(li.get_text(" ", strip=True).split())
        if txt.startswith("ID вакансии"):
            code = txt.replace("ID вакансии", "", 1).strip() or None
        elif "опубликована" in txt.lower():
            m_dt = re.search(r"\d{2}\.\d{2}\.\d{4}", txt)
            published = m_dt.group(0) if m_dt else None

    h4 = main_box.select_one("h4.title")
    title = _mask_personal(h4.get_text(" ", strip=True)) if h4 else _mask_personal(ld_data.get("title"))

    sub_el = main_box.select_one(".subtitle")
    subtitle = _mask_personal(sub_el.get_text(" ", strip=True)) if sub_el else None

    cat_el = main_box.select_one(".category")
    industry = _mask_personal(cat_el.get_text(" ", strip=True)) if cat_el else None

    price_el = main_box.select_one(".price")
    salary_text = " ".join(price_el.get_text(" ", strip=True).split()) if price_el else None
    salary_from, salary_to = _parse_salary(salary_text)

    # Короткие параметры из ul.info (кроме small).
    info_map: dict[str, str] = {}
    for ul in main_box.select("ul.info"):
        if "small" in (ul.get("class") or []):
            continue
        for li in ul.find_all("li", recursive=False):
            lbl_el = li.select_one(".label")
            if not lbl_el:
                continue
            label = " ".join(lbl_el.get_text(" ", strip=True).split())
            if _CONTACT_LABEL_RE.search(label):
                continue
            # Убираем текст метки, чтобы получить чистое значение.
            full_txt = " ".join(li.get_text(" ", strip=True).split())
            val = full_txt[len(label):].strip(" :") if full_txt.startswith(label) else full_txt
            if val:
                info_map[label] = _mask_personal(val) or ""

    # Подробные поля из .single-line (обязанности, требования, навыки, регион и т.д.).
    single_map: dict[str, str] = {}
    for sl in main_box.select(".single-line"):
        lbl_el = sl.select_one(".label")
        val_el = sl.select_one(".value")
        if not lbl_el or not val_el:
            continue
        label = " ".join(lbl_el.get_text(" ", strip=True).split())
        if not label or _CONTACT_LABEL_RE.search(label):
            continue
        val = _mask_personal(val_el.get_text(" ", strip=True))
        if val:
            single_map[label] = val

    def _split_list(val: str | None) -> list[str]:
        if not val:
            return []
        return [part.strip(" .;") for part in val.split(";") if part.strip(" .;")]

    known_single = {
        "Рабочих мест",
        "Профессиональные навыки",
        "Личные качества",
        "Обязанности",
        "Требования",
        "Дополнительные требования",
        "Условия",
        "Дополнительные условия",
        "Знание языков",
        "Регион",
        "Место работы",
        "Описание",
    }
    extra = {
        k: v for k, v in single_map.items()
        if k not in known_single and not _CONTACT_LABEL_RE.search(k)
    }

    # Открытые сведения о работодателе из .item-list.pea (СТРОГО без контактов).
    employer_info: dict = {
        "name": None,
        "full_name": None,
        "pou_id": None,
        "oked": None,
        "employees_count": None,
    }
    pea = soup.select_one("div.item-list.pea")
    if pea:
        emp_a = pea.select_one(".head .title a")
        if emp_a:
            employer_info["name"] = _mask_personal(emp_a.get_text(" ", strip=True))
            if emp_a.get("title"):
                employer_info["full_name"] = _mask_personal(emp_a.get("title"))
            href_emp = emp_a.get("href") or ""
            m_pou = re.search(r"/(\d+)$", href_emp)
            if m_pou:
                employer_info["pou_id"] = int(m_pou.group(1))
        else:
            emp_t = pea.select_one(".head .title")
            if emp_t:
                employer_info["name"] = _mask_personal(emp_t.get_text(" ", strip=True))

        oked_el = pea.select_one(".head .category")
        if oked_el:
            employer_info["oked"] = _mask_personal(oked_el.get_text(" ", strip=True))

        for p_el in pea.find_all("p", recursive=False):
            ptxt = " ".join(p_el.get_text(" ", strip=True).split())
            if "количество работников" in ptxt.lower():
                employer_info["employees_count"] = _to_int(ptxt)
                break

    if employer_info["pou_id"] is None:
        m_pou_any = re.search(r"[?&]pou=(\d+)", r.text)
        if m_pou_any:
            employer_info["pou_id"] = int(m_pou_any.group(1))

    if not employer_info["full_name"]:
        org_name = (ld_data.get("hiringOrganization") or {}).get("name")
        employer_info["full_name"] = _mask_personal(org_name)
    if not employer_info["name"]:
        employer_info["name"] = employer_info["full_name"]

    requirements = single_map.get("Требования") or single_map.get("Дополнительные требования")
    conditions = single_map.get("Условия") or single_map.get("Дополнительные условия")

    result = {
        "id": vid,
        "code": code,
        "title": title,
        "subtitle": subtitle,
        "industry": industry,
        "salary_from": salary_from,
        "salary_to": salary_to,
        "salary_text": salary_text or None,
        "published": published or ld_data.get("datePosted"),
        "valid_through": ld_data.get("validThrough"),
        "employment_type": info_map.get("Тип занятости"),
        "schedule": info_map.get("График работы"),
        "work_conditions": info_map.get("Условия труда"),
        "internship": info_map.get("Стажировка"),
        "experience": info_map.get("Опыт работы"),
        "education": info_map.get("Образование"),
        "positions": _to_int(single_map.get("Рабочих мест")),
        "region": single_map.get("Регион"),
        "workplace": single_map.get("Место работы"),
        "duties": single_map.get("Обязанности") or single_map.get("Описание"),
        "requirements": requirements,
        "conditions": conditions,
        "skills": _split_list(single_map.get("Профессиональные навыки")),
        "personal_qualities": _split_list(single_map.get("Личные качества")),
        "languages": single_map.get("Знание языков"),
        "employer": employer_info,
        "url": url,
    }
    if extra:
        result["extra"] = extra
    return _sanitize(result)


if __name__ == "__main__":
    print("=== 1. Поиск: программист, Астана ===")
    res_prog = search_vacancies(query="программист", region="Астана", limit=15)
    print(
        f"Всего объявлений: {res_prog['total_ads']}, мест: {res_prog['total_positions']}, "
        f"получено: {res_prog['returned']}"
    )
    for item in res_prog["vacancies"][:3]:
        print(" ", item["id"], "|", item["title"], "|", item["employer"], "|", item["salary_text"])

    print("\n=== 2. Сводка зарплат: программист, Астана ===")
    sal = salary_summary(query="программист", region="Астана", sample_limit=50)
    print(json.dumps({k: v for k, v in sal.items() if k != "examples"}, ensure_ascii=False, indent=2))
    print("Примеры:", len(sal["examples"]))

    print("\n=== 3. Работодатель: Казахтелеком ===")
    res_emp = search_vacancies(employer="Казахтелеком", limit=15)
    print(
        f"Всего объявлений: {res_emp['total_ads']}, мест: {res_emp['total_positions']}, "
        f"получено: {res_emp['returned']}"
    )
    for item in res_emp["vacancies"][:3]:
        print(" ", item["id"], "|", item["title"], "|", item["region"], "|", item["salary_text"])

    if res_prog["vacancies"]:
        vid = res_prog["vacancies"][0]["id"]
        print(f"\n=== 4. Карточка вакансии {vid} ===")
        card = get_vacancy(vid)
        print(json.dumps(card, ensure_ascii=False, indent=2))
