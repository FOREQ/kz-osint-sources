"""МФЦА (AIFC, publicreg.myafsa.com) и биржа AIX (aix.kz / aixkz.com).

Открытый публичный реестр компаний и лицензий МФЦА/AFSA (HTML без входа и
капчи) и открытый JSON API биржи Astana International Exchange
(market-backend.aixkz.com) плюс лента новостей и поиска сайта aixkz.com.

Ограничения:
- Таблица обязательных раскрытий эмитентов AIX (RAS) на странице
  issuers-disclosures загружается во фрейме K2 SmartForms (k4txdyb.onk2.com)
  через клиентский JS; в get_aix_security возвращается прямая ссылка на форму
  раскрытий эмитента и прямые ссылки на проспекты (offering_materials), а
  официальные новости и сообщения биржи доступны через get_aix_announcements.
- Персональные данные частных лиц (ИИН, телефоны, домашние адреса) не
  собираются; в карточке МФЦА присутствуют только публичные корпоративные
  сведения, названия ролей/должностей и имена из открытого реестра.

Проверено 25.12.2026 вживую на компаниях МФЦА Solidcore Resources plc
(БИН 230840900131), Bybit Limited (БИН 211140900046), Kaspi Broker Ltd.
(БИН 260940902236), Gulf Binance Company Limited (id 3167) и на эмитентах AIX
KAP (Казатомпром), HSBK (Народный банк), AIRA (Air Astana), CORE (Solidcore).
"""
from __future__ import annotations

import json
import re
from urllib.parse import quote, urljoin

import requests
from bs4 import BeautifulSoup

BASE = "https://publicreg.myafsa.com"
AIFC_BASE = BASE
AIX_API_BASE = "https://market-backend.aixkz.com/api"
AIX_MARKET_BASE = "https://market.aixkz.com"
AIX_SITE_BASE = "https://www.aixkz.com"
AIX_DISCLOSURE_FORM = (
    "https://k4txdyb.onk2.com/Runtime/Runtime/Form/"
    "MRA.Company+Disclosure+Main+Report+Form/?CompanyCode="
)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) kz-osint-sources",
    "Accept-Language": "en-US,en;q=0.9,ru;q=0.8",
}
TIMEOUT = 30

_PLACEHOLDERS = {"", "-", "\u2014", "\u2013", "None", "none", "N/A"}


class LayoutChanged(RuntimeError):
    """Ответ сайта не похож на ожидаемую разметку или структуру JSON."""


def _clean(value: str | None) -> str | None:
    if value is None:
        return None
    text = re.sub(r"\s+", " ", value.replace("\xa0", " ")).strip()
    if text in _PLACEHOLDERS:
        return None
    return text


def _get_html(url: str, params: dict | None = None) -> str:
    r = requests.get(url, params=params, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    return r.text


def _get_json(url: str, params: dict | None = None):
    headers = dict(HEADERS)
    headers["Accept"] = "application/json"
    r = requests.get(url, params=params, headers=headers, timeout=TIMEOUT)
    r.raise_for_status()
    try:
        return r.json()
    except ValueError as exc:
        raise LayoutChanged(f"Ожидался JSON от {url}, получен не-JSON ответ") from exc


def _parse_aifc_roc_rows(html_text: str) -> tuple[list[dict], bool]:
    """Разбор таблицы зарегистрированных компаний со страницы /roc/."""
    soup = BeautifulSoup(html_text, "html.parser")
    table = soup.find("table")
    if table is None:
        raise LayoutChanged("На странице /roc/ МФЦА не найдена таблица результатов")

    rows = table.find_all("tr")
    if not rows:
        raise LayoutChanged("Таблица на странице /roc/ МФЦА пуста (нет заголовка)")

    items: list[dict] = []
    for tr in rows[1:]:
        tds = tr.find_all("td")
        if len(tds) < 6:
            continue
        link = tr.find("a", href=re.compile(r"/details/\d+/"))
        href = link["href"] if link else None
        cid_match = re.search(r"/details/(\d+)/", href or "")
        bin_val = _clean(tds[2].get_text(" ", strip=True))
        company_id = cid_match.group(1) if cid_match else bin_val
        items.append({
            "company_id": company_id,
            "bin": bin_val,
            "name": _clean(tds[1].get_text(" ", strip=True)),
            "legal_form": _clean(tds[0].get_text(" ", strip=True)),
            "address": _clean(tds[3].get_text(" ", strip=True)),
            "registration_date": _clean(tds[4].get_text(" ", strip=True)),
            "status": _clean(tds[5].get_text(" ", strip=True)),
            "register": "roc",
            "url": urljoin(AIFC_BASE, href) if href else None,
        })

    has_next = bool(soup.find("a", string=re.compile(r"next|›|»", re.I)))
    return items, has_next


def _search_aifc_home_post(query: str, limit: int) -> list[dict]:
    """Запасной поиск через форму на главной publicreg.myafsa.com (POST /).

    Находит также признанные иностранные организации (RNAM), которых нет в /roc/,
    например Gulf Binance Company Limited (/details/3167/).
    """
    session = requests.Session()
    session.headers.update(HEADERS)
    r_home = session.get(f"{AIFC_BASE}/", timeout=TIMEOUT)
    r_home.raise_for_status()
    soup = BeautifulSoup(r_home.text, "html.parser")
    csrf_inp = soup.find("input", {"name": "csrfmiddlewaretoken"})
    if not csrf_inp or not csrf_inp.get("value"):
        raise LayoutChanged("На главной странице МФЦА не найден csrfmiddlewaretoken")

    r_post = session.post(
        f"{AIFC_BASE}/",
        data={"csrfmiddlewaretoken": csrf_inp["value"], "company": query},
        headers={"Referer": f"{AIFC_BASE}/"},
        timeout=TIMEOUT,
    )
    r_post.raise_for_status()
    soup_post = BeautifulSoup(r_post.text, "html.parser")

    out: list[dict] = []
    seen: set[str] = set()
    for a in soup_post.find_all("a", href=re.compile(r"^/details/\d+/$")):
        href = a["href"]
        if href in seen:
            continue
        seen.add(href)
        cid = re.search(r"/details/(\d+)/", href).group(1)
        out.append({
            "company_id": cid,
            "bin": cid if len(cid) == 12 else None,
            "name": _clean(a.get_text(" ", strip=True)),
            "legal_form": None,
            "address": None,
            "registration_date": None,
            "status": None,
            "register": "global",
            "url": urljoin(AIFC_BASE, href),
        })
        if len(out) >= limit:
            break
    return out


def find_aifc_company(query: str, limit: int = 10, status: str = "") -> list[dict]:
    """Поиск зарегистрированных в МФЦА (AIFC) компаний по названию или БИН.

    Запрос: GET https://publicreg.myafsa.com/roc/?name=<query> (или ?bin_number=<БИН>).
    Если в основном реестре /roc/ ничего не найдено (например для признанных
    не-МФЦА участников RNAM вроде Gulf Binance), выполняет поиск через главную
    форму publicreg.myafsa.com.

    Возвращает компактный список: company_id (БИН или внутренний id для
    get_aifc_company), bin, name, legal_form, status, registration_date,
    address, register, url.
    """
    q = (query or "").strip()
    if not q:
        return []
    max_items = limit if limit and limit > 0 else 25

    is_bin = bool(re.fullmatch(r"\d{6,12}", q))
    base_params: dict[str, str] = {"bin_number": q} if is_bin else {"name": q}
    if status and status.strip():
        base_params["reg_status"] = status.strip()

    results: list[dict] = []
    seen_ids: set[str] = set()
    page = 1
    max_pages = 3
    while len(results) < max_items and page <= max_pages:
        params = dict(base_params)
        if page > 1:
            params["page"] = str(page)
        html_text = _get_html(f"{AIFC_BASE}/roc/", params=params)
        page_items, has_next = _parse_aifc_roc_rows(html_text)
        if not page_items:
            break
        for it in page_items:
            key = str(it.get("company_id") or it.get("name") or "")
            if key in seen_ids:
                continue
            seen_ids.add(key)
            results.append(it)
            if len(results) >= max_items:
                break
        if not has_next or len(page_items) < 25:
            break
        page += 1

    # Если /roc/ ничего не вернул для текстового запроса, проверяем глобальный поиск МФЦА
    if not results and not is_bin and not status:
        results = _search_aifc_home_post(q, max_items)

    return results[:max_items]


def _parse_aifc_licence_page(licence_number: str) -> dict:
    """Чтение карточки лицензии AFSA (/licence_details/<номер>/)."""
    url = f"{AIFC_BASE}/licence_details/{quote(licence_number.strip(), safe='')}/"
    html_text = _get_html(url)
    soup = BeautifulSoup(html_text, "html.parser")

    info: dict = {
        "licence_number": licence_number,
        "url": url,
    }
    tables = soup.find_all("table")
    if tables:
        tbody = tables[0].find("tbody") or tables[0]
        # На странице лицензии AFSA ячейки <td> лежат прямо внутри <tbody> без <tr>
        cells = tbody.find_all("td")
        if len(cells) >= 6:
            info["subject_of_regulation"] = _clean(cells[0].get_text(" ", strip=True))
            info["active_since"] = _clean(cells[2].get_text(" ", strip=True))
            info["inactive_since"] = _clean(cells[3].get_text(" ", strip=True))
            info["status"] = _clean(cells[4].get_text(" ", strip=True))
            raw_acts = cells[5].get_text("\n", strip=True)
            acts = [
                _clean(line.lstrip("- "))
                for line in raw_acts.splitlines()
                if _clean(line.lstrip("- "))
            ]
            if acts:
                info["activities"] = acts
            if len(cells) >= 8:
                comments = _clean(cells[7].get_text(" ", strip=True))
                if comments:
                    info["comments"] = comments
    return info


def get_aifc_company(company_id_or_bin: str, include_licences: bool = True) -> dict:
    """Карточка компании из публичного реестра МФЦА (publicreg.myafsa.com).

    Запрос: GET https://publicreg.myafsa.com/details/<BIN_или_id>/
    При include_licences=True дополнительно загружает детали лицензий AFSA
    (до 5 лицензий) со страниц /licence_details/<номер>/.

    Возвращает: company_id, bin, name, legal_form, status, registration_date,
    registered_address, email, website, business_nature, licences,
    former_names, activities (ОКЭД), roles (должностные лица без ИИН/адресов),
    share_classes, under_collateral, shareholders, url.
    """
    cid = str(company_id_or_bin or "").strip()
    if not re.fullmatch(r"\d+", cid):
        raise ValueError("company_id_or_bin должен содержать только цифры (БИН или id из find_aifc_company)")

    url = f"{AIFC_BASE}/details/{cid}/"
    html_text = _get_html(url)
    soup = BeautifulSoup(html_text, "html.parser")

    home_pane = soup.find("div", id="home")
    if home_pane is None:
        raise LayoutChanged(f"На странице {url} не найдена вкладка #home с основными сведениями")

    general_table = home_pane.find("table")
    if general_table is None:
        raise LayoutChanged(f"На странице {url} не найдена таблица основных сведений")

    fields: dict[str, str | None] = {}
    licences: list[dict] = []
    for tr in general_table.find_all("tr"):
        tds = tr.find_all("td")
        if len(tds) < 2:
            continue
        key = _clean(tds[0].get_text(" ", strip=True)) or ""
        val_td = tds[1]
        lic_link = val_td.find("a", href=re.compile(r"/licence_details/"))
        if lic_link:
            lic_num = _clean(lic_link.get_text(" ", strip=True))
            full_val = _clean(val_td.get_text(" ", strip=True)) or ""
            lic_status = full_val.replace(lic_num or "", "", 1).strip() if lic_num else full_val
            lic_status = re.sub(r"(\([^)]+\))(?:\s+\1)+", r"\1", lic_status)
            lic_type_m = re.search(r"\(([^)]+)\)", key)
            lic_entry = {
                "licence_number": lic_num,
                "type": _clean(lic_type_m.group(1)) if lic_type_m else key,
                "status": _clean(lic_status),
                "url": urljoin(AIFC_BASE, lic_link["href"]),
            }
            licences.append(lic_entry)
        else:
            fields[key.lower()] = _clean(val_td.get_text(" ", strip=True))

    if include_licences and licences:
        for lic in licences[:5]:
            lic_num = lic.get("licence_number")
            if not lic_num:
                continue
            try:
                details = _parse_aifc_licence_page(lic_num)
                if details.get("status"):
                    lic["status"] = details["status"]
                for k in ("active_since", "inactive_since", "activities", "comments"):
                    if details.get(k):
                        lic[k] = details[k]
            except requests.RequestException:
                continue

    # История наименований (#tab1)
    names_history: list[dict] = []
    tab1 = soup.find("div", id="tab1")
    if tab1:
        for tr in tab1.find_all("tr")[1:]:
            tds = tr.find_all("td")
            if len(tds) >= 2:
                n = _clean(tds[0].get_text(" ", strip=True))
                if n:
                    names_history.append({
                        "name": n,
                        "status": _clean(tds[1].get_text(" ", strip=True)),
                        "effective_date": _clean(tds[2].get_text(" ", strip=True)) if len(tds) > 2 else None,
                        "expiration_date": _clean(tds[3].get_text(" ", strip=True)) if len(tds) > 3 else None,
                    })

    # Виды деятельности (#tab3)
    activities: list[dict] = []
    tab3 = soup.find("div", id="tab3")
    if tab3:
        for tr in tab3.find_all("tr")[1:]:
            tds = tr.find_all("td")
            if len(tds) >= 2:
                code = _clean(tds[0].get_text(" ", strip=True))
                act = _clean(tds[1].get_text(" ", strip=True))
                if code or act:
                    activities.append({"code": code, "activity": act})

    # Должностные лица (#tab4): только публичная роль, имя и даты полномочий
    roles: list[dict] = []
    tab4 = soup.find("div", id="tab4")
    if tab4:
        for tr in tab4.find_all("tr")[1:]:
            tds = tr.find_all("td")
            if len(tds) >= 2:
                role = _clean(tds[0].get_text(" ", strip=True))
                person = _clean(tds[1].get_text(" ", strip=True))
                if role or person:
                    roles.append({
                        "role": role,
                        "name": person,
                        "effective_date": _clean(tds[2].get_text(" ", strip=True)) if len(tds) > 2 else None,
                        "expiration_date": _clean(tds[3].get_text(" ", strip=True)) if len(tds) > 3 else None,
                    })

    # Капитал, обременение, акционеры (#tab5)
    share_classes: list[dict] = []
    under_collateral: str | None = None
    shareholders: list[dict] = []
    tab5 = soup.find("div", id="tab5")
    if tab5:
        for tbl in tab5.find_all("table"):
            headers = [_clean(th.get_text(" ", strip=True)) or "" for th in tbl.find_all("th")]
            header_line = " ".join(headers).lower()
            if "class name" in header_line:
                for tr in tbl.find_all("tr")[1:]:
                    tds = tr.find_all("td")
                    if len(tds) >= 5:
                        cls_name = _clean(tds[0].get_text(" ", strip=True))
                        if not cls_name or cls_name.lower().startswith("total"):
                            continue
                        share_classes.append({
                            "class_name": cls_name,
                            "shares": _clean(tds[1].get_text(" ", strip=True)),
                            "currency": _clean(tds[2].get_text(" ", strip=True)),
                            "price_per_share": _clean(tds[3].get_text(" ", strip=True)),
                            "total_cost": _clean(tds[4].get_text(" ", strip=True)),
                            "treasury_shares": _clean(tds[5].get_text(" ", strip=True)) if len(tds) > 5 else None,
                        })
            elif "under collateral" in header_line:
                for tr in tbl.find_all("tr")[1:]:
                    tds = tr.find_all("td")
                    if tds:
                        under_collateral = _clean(tds[0].get_text(" ", strip=True))
                        break
            elif "name" in header_line and "status" in header_line:
                for tr in tbl.find_all("tr")[1:]:
                    tds = tr.find_all("td")
                    if len(tds) >= 2:
                        sh_name = _clean(tds[0].get_text(" ", strip=True))
                        if not sh_name:
                            continue
                        sh_status = _clean(tds[2].get_text(" ", strip=True)) if len(tds) > 2 else _clean(tds[1].get_text(" ", strip=True))
                        sh_comment = _clean(tds[1].get_text(" ", strip=True)) if len(tds) > 2 else None
                        if sh_comment and sh_status and sh_comment.lower() == sh_status.lower():
                            sh_comment = None
                        item = {"name": sh_name, "status": sh_status}
                        if sh_comment:
                            item["comments"] = sh_comment
                        shareholders.append(item)

    return {
        "company_id": cid,
        "bin": fields.get("bin"),
        "name": fields.get("company name"),
        "legal_form": fields.get("organisational-legal form"),
        "status": fields.get("registration status"),
        "registration_date": fields.get("registration date"),
        "registered_address": fields.get("registered address"),
        "email": fields.get("registered email address"),
        "website": fields.get("website"),
        "business_nature": fields.get("business nature"),
        "licences": licences,
        "names_history": names_history,
        "activities": activities,
        "roles": roles,
        "share_classes": share_classes,
        "under_collateral": under_collateral,
        "shareholders": shareholders,
        "url": url,
    }


def _fetch_aix_records() -> list[dict]:
    data = _get_json(f"{AIX_API_BASE}/table/mw-main-records")
    if not isinstance(data, list) or not data or not isinstance(data[0], dict) or "secCode" not in data[0]:
        raise LayoutChanged("Ответ AIX /api/table/mw-main-records не содержит ожидаемый список бумаг")
    return data


def list_aix_securities(
    query: str | None = None,
    instrument: str | None = None,
    only_active: bool = True,
    limit: int = 20,
) -> list[dict]:
    """Список и поиск ценных бумаг на бирже AIX (Astana International Exchange).

    Запрос: GET https://market-backend.aixkz.com/api/table/mw-main-records
    Фильтрация выполняется на нашей стороне по тикеру (KAP, HSBK, AIRA, CORE, KSPI),
    названию эмитента, ISIN или типу инструмента (например shares, GDR, Bonds, ETF).

    По умолчанию возвращает до limit=20 активных бумаг; limit=0 вернет все подходящие.
    """
    records = _fetch_aix_records()
    q_low = (query or "").strip().lower()
    inst_low = (instrument or "").strip().lower()

    out: list[dict] = []
    for rec in records:
        if only_active and str(rec.get("state") or "").lower() != "active":
            continue
        if inst_low:
            inst_hay = f"{rec.get('instrument') or ''} {rec.get('securityGroup') or ''} {rec.get('assetClass') or ''}".lower()
            if inst_low not in inst_hay:
                continue
        if q_low:
            hay = " ".join(
                str(rec.get(k) or "")
                for k in ("secCode", "shortName", "issuer", "isin", "instrument")
            ).lower()
            if q_low not in hay:
                continue
        code = rec.get("secCode")
        out.append({
            "sec_code": code,
            "issuer": rec.get("issuer"),
            "isin": rec.get("isin"),
            "instrument": rec.get("instrument"),
            "security_group": rec.get("securityGroup"),
            "segment": rec.get("segment"),
            "currency": rec.get("currency"),
            "state": rec.get("state"),
            "listing_date": (str(rec.get("listingDate") or "")[:10] or None),
            "reference_price": rec.get("referencePrice"),
            "last_trade": rec.get("lastTrade"),
            "previous_close": rec.get("previousClose"),
            "volume": rec.get("volume"),
            "url": f"{AIX_MARKET_BASE}/details/{code}/profile" if code else None,
        })

    return out[:limit] if limit and limit > 0 else out


def find_aix_issuer(query: str, limit: int = 15, only_active: bool = True) -> list[dict]:
    """Поиск эмитентов на бирже AIX по названию, тикеру или ISIN.

    Группирует ценные бумаги из GET /api/table/mw-main-records по эмитенту
    (например по запросу 'Kazatomprom' или 'KAP' вернет эмитента со всеми его
    выпусками: акции, ГДР, облигации).
    """
    q = (query or "").strip()
    if not q:
        return []
    matches = list_aix_securities(query=q, only_active=only_active, limit=0)

    grouped: dict[str, dict] = {}
    for sec in matches:
        issuer_name = sec.get("issuer") or "Unknown"
        key = issuer_name.strip().lower()
        if key not in grouped:
            grouped[key] = {
                "issuer": issuer_name,
                "securities_count": 0,
                "securities": [],
            }
        grouped[key]["securities_count"] += 1
        grouped[key]["securities"].append({
            "sec_code": sec.get("sec_code"),
            "isin": sec.get("isin"),
            "instrument": sec.get("instrument"),
            "currency": sec.get("currency"),
            "state": sec.get("state"),
            "listing_date": sec.get("listing_date"),
            "url": sec.get("url"),
        })

    issuers = list(grouped.values())
    return issuers[:limit] if limit and limit > 0 else issuers


def get_aix_security(sec_code: str) -> dict:
    """Подробная карточка ценной бумаги и эмитента на бирже AIX.

    Запросы:
    - GET https://market-backend.aixkz.com/api/profile/<sec_code>
    - GET https://market-backend.aixkz.com/api/symbol/trading-summary/<sec_code>
    - GET https://market-backend.aixkz.com/api/coupon-details/<sec_code> (для облигаций)

    Возвращает параметры выпуска (ISIN, эмитент, количество бумаг, валюта,
    номинал, дата погашения, купон), торговую сводку, список ссылок на проспекты
    и документы размещения (offering_materials), а также прямую ссылку на портал
    раскрытий эмитента (disclosures_portal_url).
    """
    code = (sec_code or "").strip().upper()
    if not code:
        raise ValueError("Укажите тикер ценной бумаги AIX, например KAP, HSBK, AIRA или CORE")

    profile = _get_json(f"{AIX_API_BASE}/profile/{quote(code, safe='.')}")
    if not isinstance(profile, dict) or not profile.get("secCode"):
        raise LayoutChanged(f"Профиль AIX для {code} не содержит ожидаемых полей")

    # Торговая сводка
    trading_summary = None
    try:
        ts = _get_json(f"{AIX_API_BASE}/symbol/trading-summary/{quote(code, safe='.')}")
        if isinstance(ts, dict):
            trading_summary = {
                "previous_close": ts.get("previousClose"),
                "open_price": ts.get("openPrice"),
                "close_price": ts.get("closePrice"),
                "last_trade_price": ts.get("lastTradePrice"),
                "last_trade_date": ts.get("lastTradeDate"),
                "last_trade_volume": ts.get("lastTradeVolume"),
                "number_of_trades": ts.get("numberOfTrades"),
                "total_volume": ts.get("totalVolume"),
                "total_value": ts.get("totalValue"),
            }
    except requests.RequestException:
        trading_summary = None

    # Парсим offeringMaterials (в API это JSON-строка со списком URL)
    offering_materials: list[str] = []
    raw_om = profile.get("offeringMaterials")
    if isinstance(raw_om, list):
        offering_materials = [str(x) for x in raw_om if x]
    elif isinstance(raw_om, str) and raw_om.strip():
        try:
            parsed = json.loads(raw_om)
            if isinstance(parsed, list):
                offering_materials = [str(x) for x in parsed if x]
            elif isinstance(parsed, str):
                offering_materials = [parsed]
        except ValueError:
            offering_materials = [raw_om.strip()]

    maturity = str(profile.get("maturityDate") or "")
    maturity_date = maturity[:10] if maturity and not maturity.startswith("0001-01-01") else None
    issue = str(profile.get("issueDate") or "")
    issue_date = issue[:10] if issue and not issue.startswith("0001-01-01") else None

    short_name = profile.get("shortName") or code
    result: dict = {
        "sec_code": profile.get("secCode"),
        "short_name": short_name,
        "issuer": profile.get("issuer"),
        "security_name": profile.get("securityName"),
        "isin": profile.get("isin"),
        "instrument": profile.get("instrument"),
        "security_group": profile.get("securityGroup"),
        "type_of_equity": profile.get("typeOfEquity"),
        "country": profile.get("country"),
        "state": profile.get("state"),
        "currency": profile.get("currency"),
        "face_currency": profile.get("faceCurrency"),
        "issued_quantity": profile.get("issuedQuantity"),
        "tradeable_quantity": profile.get("tradeableQuantity"),
        "free_float_shares": profile.get("numberOfSharesInFreeFloat"),
        "issue_date": issue_date,
        "maturity_date": maturity_date,
        "face_value": profile.get("faceValue") if str(profile.get("faceValue") or "0") != "0" else None,
        "coupon_rate": profile.get("couponRate") if str(profile.get("couponRate") or "0") != "0" else None,
        "coupon_type": profile.get("couponType"),
        "settlement_model": profile.get("settlementModel"),
        "market_maker": profile.get("marketMaker"),
        "offering_materials": offering_materials,
        "trading_summary": trading_summary,
        "profile_url": f"{AIX_MARKET_BASE}/details/{code}/profile",
        "disclosures_portal_url": f"{AIX_DISCLOSURE_FORM}{quote(str(short_name), safe='')}",
    }

    # Для долговых бумаг пробуем получить расписание купонов
    sec_group = str(profile.get("securityGroup") or "").lower()
    if "debt" in sec_group or "bond" in str(profile.get("instrument") or "").lower():
        try:
            coupons = _get_json(f"{AIX_API_BASE}/coupon-details/{quote(code, safe='.')}")
            if isinstance(coupons, list) and coupons:
                result["coupons_count"] = len(coupons)
                result["coupons_sample"] = [
                    {
                        "period": c.get("coupon_period"),
                        "coupon_date": str(c.get("coupon_date") or "")[:10] or None,
                        "payment_date": str(c.get("payment_commencement_date") or "")[:10] or None,
                        "coupon_rate": c.get("coupon_rate"),
                    }
                    for c in coupons[:6]
                ]
        except requests.RequestException:
            pass

    return result


def get_aix_announcements(
    query: str | None = None,
    lang: str = "ru",
    limit: int = 10,
) -> list[dict]:
    """Официальные новости и сообщения биржи AIX (aixkz.com).

    Без query: читает ленту новостей GET https://www.aixkz.com/<lang>/pages/news.
    С query: ищет по сайту AIX через GET https://www.aixkz.com/<lang>/search?s=<query>
    (возвращает совпадающие новости, пресс-релизы и страницы).

    lang: 'ru', 'en' или 'kz'. Возвращает список {title, date, url}.
    """
    lang_clean = (lang or "ru").strip().lower()
    if lang_clean not in ("ru", "en", "kz"):
        lang_clean = "ru"
    max_items = limit if limit and limit > 0 else 10
    q = (query or "").strip()

    if not q:
        url = f"{AIX_SITE_BASE}/{lang_clean}/pages/news"
        html_text = _get_html(url)
        soup = BeautifulSoup(html_text, "html.parser")
        blocks = soup.select(".news__titleblock")
        if not blocks:
            raise LayoutChanged(f"На странице {url} не найдены блоки новостей (.news__titleblock)")
        out: list[dict] = []
        seen: set[str] = set()
        for blk in blocks:
            a = blk.find("a", href=True)
            if not a:
                continue
            href = urljoin(AIX_SITE_BASE, a["href"])
            if href in seen:
                continue
            seen.add(href)
            date_el = blk.select_one(".news__date")
            out.append({
                "date": _clean(date_el.get_text(" ", strip=True)) if date_el else None,
                "title": _clean(a.get_text(" ", strip=True)),
                "url": href,
            })
            if len(out) >= max_items:
                break
        return out

    url = f"{AIX_SITE_BASE}/{lang_clean}/search"
    html_text = _get_html(url, params={"s": q})
    soup = BeautifulSoup(html_text, "html.parser")
    tabs = soup.select(".tabsblock__contentitem")
    if not tabs:
        raise LayoutChanged(f"На странице поиска AIX {url} не найден контейнер результатов")

    out = []
    seen = set()
    for tab in tabs:
        for a in tab.find_all("a", href=True):
            href = urljoin(AIX_SITE_BASE, a["href"])
            title = _clean(a.get_text(" ", strip=True))
            if not title or href in seen:
                continue
            seen.add(href)
            out.append({
                "title": title,
                "url": href,
            })
            if len(out) >= max_items:
                return out
    return out


if __name__ == "__main__":
    print("=== AIFC: find_aifc_company('Solidcore') ===")
    print(json.dumps(find_aifc_company("Solidcore", limit=5), ensure_ascii=False, indent=2))
    print("\n=== AIX: find_aix_issuer('KAP') ===")
    print(json.dumps(find_aix_issuer("KAP", limit=5), ensure_ascii=False, indent=2))
