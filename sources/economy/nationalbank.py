"""Национальный Банк Казахстана (nationalbank.kz): базовая ставка, официальные курсы,
кредиты банковского сектора (в том числе ипотечные), ключевые цифры с главной страницы.

Что проверено 18.12.2026 из браузера (Астана). Вход не нужен, капчи нет.
- Главная /ru: блок "stats__item" с текущими значениями: цель по инфляции 5%,
  годовая инфляция 9.2%, базовая ставка 15.75%, TONIA 15.10%.
- История базовой ставки: HTML-таблица на странице года
  /ru/news/grafik-prinyatiya-resheniy-po-bazovoy-stavke/rubrics/<id года>
  (2026: 2365, 2027: 2683 и т.д.). Таблица есть в исходном HTML, JS не нужен.
  Колонки: дата, размер ставки %, коридор %, ссылки на пресс-релиз.
- Курсы: XML без ключа
  /rss/get_rates.cfm?fdate=ДД.ММ.ГГГГ  (курсы на дату, 48 валют)
  /rss/rates_all.xml                    (курсы на сегодня)
- Кредиты: страница /ru/news/kredity-bankovskogo-sektora-ekonomike со ссылками
  /file/download/<id> на XLSX. Номер файла меняется при обновлении, поэтому ссылку
  ищем на странице по подписи. В файле "Кредиты банковского сектора экономике"
  строки показателей (в том числе "ипотечное кредитование"), колонки месяцев,
  млн тенге на конец периода.

Перед первым использованием прогнать локально: python nationalbank.py
"""
from __future__ import annotations

import datetime as dt
import io
import re
import xml.etree.ElementTree as ET
from html.parser import HTMLParser

import requests

BASE = "https://nationalbank.kz"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) kz-osint-sources"}
TIMEOUT = 30

BASE_RATE_INDEX = "/ru/news/grafik-prinyatiya-resheniy-po-bazovoy-stavke"
# id страниц по годам, сняты 18.12.2026. Новые годы находятся по ссылкам на странице.
BASE_RATE_YEARS = {
    2027: 2683, 2026: 2365, 2025: 2237, 2024: 2098, 2023: 1843, 2022: 1698, 2021: 1581,
    2020: 1543, 2019: 1544, 2018: 1545, 2017: 1546, 2016: 1547, 2015: 1548,
}
LOANS_PAGE = "/ru/news/kredity-bankovskogo-sektora-ekonomike"


class LayoutChanged(RuntimeError):
    """Ответ пришел, но его структура не совпадает с описанной. Сайт, скорее всего, поменялся."""


def _get(path: str, params: dict | None = None) -> requests.Response:
    r = requests.get(BASE + path, params=params, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    return r


def _num(text: str) -> float | None:
    t = (text or "").replace("\u00a0", "").replace(" ", "").replace(",", ".").strip()
    try:
        return float(t)
    except ValueError:
        return None


class _Tables(HTMLParser):
    """Все таблицы страницы как списки строк с текстом ячеек."""

    def __init__(self):
        super().__init__()
        self.tables: list[list[list[str]]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None
        self._links: list[str] = []
        self.links: list[tuple[str, str]] = []
        self._a_href: str | None = None
        self._a_text: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "table":
            self.tables.append([])
        elif tag == "tr" and self.tables:
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []
        elif tag == "a":
            self._a_href, self._a_text = a.get("href"), []

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append(" ".join(" ".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self._row:
                self.tables[-1].append(self._row)
            self._row = None
        elif tag == "a" and self._a_href is not None:
            self.links.append((" ".join(" ".join(self._a_text).split()), self._a_href))
            self._a_href = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)
        if self._a_href is not None:
            self._a_text.append(data)


# ---------- Текущие значения с главной ----------

def key_rates() -> dict:
    """Текущие значения с главной: цель по инфляции, годовая инфляция, базовая ставка, TONIA.

    Разметка (проверено в браузере 18.12.2026): блоки stats__item бывают и <a>, и <div>,
    внутри <p class="stats__number">15.75%</p> <p class="stats__label">Базовая ставка</p>.
    Поэтому разбираем пары number и label, а не блок целиком.
    Контрольные значения 18.12.2026: цель 5, годовая инфляция 9.2, базовая ставка 15.75, TONIA 15.06.
    """
    html = _get("/ru").text
    out = {}
    pairs = re.findall(
        r'class="stats__number"[^>]*>\s*([\d.,]+)\s*%?\s*</p>\s*<p[^>]*class="stats__label"[^>]*>(.*?)</p>',
        html, re.S)
    for num, label in pairs:
        label = " ".join(re.sub(r"<[^>]+>", " ", label).split())
        if label and label not in out:
            out[label] = float(num.replace(",", "."))
    if "Базовая ставка" not in out:
        raise LayoutChanged("главная nationalbank.kz: нет пары stats__number и stats__label 'Базовая ставка'")
    return out


# ---------- Базовая ставка ----------

def _year_ids() -> dict[int, int]:
    p = _Tables()
    p.feed(_get(BASE_RATE_INDEX + f"/rubrics/{BASE_RATE_YEARS[max(BASE_RATE_YEARS)]}").text)
    ids = dict(BASE_RATE_YEARS)
    for text, href in p.links:
        m = re.search(r"/rubrics/(\d+)$", href or "")
        if m and re.fullmatch(r"\d{4}", text):
            ids[int(text)] = int(m.group(1))
    return ids


def base_rate_history(year_from: int = 2015, year_to: int | None = None) -> list[dict]:
    """История решений по базовой ставке.

    Запрос на каждый год: GET /ru/news/grafik-prinyatiya-resheniy-po-bazovoy-stavke/rubrics/<id>
    Ответ: HTML, таблица "Дата установления базовой ставки | Размер базовой ставки, % |
    Коридор базовой ставки, % | Пресс-релиз ...". Будущие даты помечены "*" и без значения.
    Пример строки 2026: 07.12.2026 | 15,75 | 14,75-16,75
    """
    ids = _year_ids()
    year_to = year_to or max(ids)
    out = []
    for year in range(year_from, year_to + 1):
        if year not in ids:
            continue
        p = _Tables()
        p.feed(_get(f"{BASE_RATE_INDEX}/rubrics/{ids[year]}").text)
        if not p.tables:
            raise LayoutChanged(f"базовая ставка {year}: нет таблицы")
        for row in p.tables[0]:
            if len(row) < 2 or not re.match(r"\d{2}\.\d{2}\.\d{4}", row[0]):
                continue
            date = row[0][:10]
            rate = _num(row[1])
            corr = row[2] if len(row) > 2 else ""
            lo_hi = [_num(x) for x in re.split(r"\s*[-\u2013]\s*", corr) if x.strip()]
            out.append({
                "date": dt.datetime.strptime(date, "%d.%m.%Y").date().isoformat(),
                "rate": rate,
                "corridor_low": lo_hi[0] if len(lo_hi) == 2 else None,
                "corridor_high": lo_hi[1] if len(lo_hi) == 2 else None,
                "planned": "*" in row[0] and rate is None,
            })
    return out


def current_base_rate() -> dict:
    """Последнее состоявшееся решение по базовой ставке."""
    year = dt.date.today().year
    rows = [r for r in base_rate_history(year - 1, year) if r["rate"] is not None]
    if not rows:
        raise LayoutChanged("не нашли ни одного решения по ставке")
    return rows[-1]


# ---------- Курсы валют ----------

def _parse_date(val: dt.date | str | None) -> dt.date:
    """Принимает None/'today'/'сегодня', YYYY-MM-DD, DD.MM.YYYY или DD/MM/YYYY."""
    if val is None:
        return dt.date.today()
    if isinstance(val, dt.datetime):
        return val.date()
    if isinstance(val, dt.date):
        return val
    s = str(val).strip()
    if not s or s.lower() in ("today", "сегодня", "now"):
        return dt.date.today()
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y", "%Y.%m.%d"):
        try:
            return dt.datetime.strptime(s[:10], fmt).date()
        except ValueError:
            pass
    return dt.date.fromisoformat(s)


def exchange_rates(date: dt.date | str | None = None,
                   codes: list[str] | str | None = None) -> dict:
    """Официальные курсы тенге на дату.

    date: None/'сегодня' (по умолчанию сегодня), 'YYYY-MM-DD' или 'DD.MM.YYYY'.
    codes: опционально коды валют, например 'USD,EUR,RUB' или ['USD'] (без фильтра - все 48 валют).
    Запрос: GET /rss/get_rates.cfm?fdate=18.12.2026
    Ответ: XML <rates><date>..</date><item><fullname>ДОЛЛАР США</fullname><title>USD</title>
           <description>464.16</description><quant>1</quant><index>DOWN</index><change>-3.36</change></item>...
    18.12.2026 было 48 валют, USD 464.16.
    """
    date = _parse_date(date)
    want: set[str] = set()
    if isinstance(codes, str):
        want = {c.strip().upper() for c in re.split(r"[\s,;]+", codes) if c.strip()}
    elif codes:
        want = {str(c).strip().upper() for c in codes if str(c).strip()}
    xml = _get("/rss/get_rates.cfm", params={"fdate": date.strftime("%d.%m.%Y")}).content
    root = ET.fromstring(xml)
    items = root.findall(".//item")
    if not items:
        raise LayoutChanged("get_rates.cfm: нет item в XML")
    rates = {}
    for it in items:
        code = (it.findtext("title") or "").strip()
        if want and code.upper() not in want:
            continue
        quant = _num(it.findtext("quant") or "1") or 1
        rate = _num(it.findtext("description") or "")
        rates[code] = {
            "name": (it.findtext("fullname") or "").strip(),
            "rate": rate,
            "quant": quant,
            "per_unit": rate / quant if rate is not None else None,
            "change": _num(it.findtext("change") or ""),
        }
    return {"date": date.isoformat(), "rates": rates}


def exchange_rate_history(currency: str, date_from: dt.date | str, date_to: dt.date | str) -> list[dict]:
    """Курс одной валюты по дням: по запросу get_rates.cfm на каждый день.
    date_from / date_to принимают YYYY-MM-DD или DD.MM.YYYY.
    Для длинных периодов это много запросов, держите период коротким."""
    d0 = _parse_date(date_from)
    d1 = _parse_date(date_to)
    out, d = [], d0
    while d <= d1:
        r = exchange_rates(d, codes=[currency])["rates"].get(currency.upper())
        out.append({"date": d.isoformat(), "rate": r["per_unit"] if r else None})
        d += dt.timedelta(days=1)
    return out


# ---------- Кредиты и ипотека (XLSX) ----------

def _find_file(page: str, title_part: str) -> str:
    p = _Tables()
    p.feed(_get(page).text)
    for text, href in p.links:
        if title_part.lower() in text.lower() and href and "/file/download/" in href:
            return href
    raise LayoutChanged(f"{page}: не нашли файл с подписью '{title_part}'")


def _excel_date(v) -> str | None:
    if isinstance(v, (dt.date, dt.datetime)):
        return v.strftime("%Y-%m")
    if isinstance(v, (int, float)) and 30000 < v < 80000:
        return (dt.date(1899, 12, 30) + dt.timedelta(days=int(v))).strftime("%Y-%m")
    if isinstance(v, str):
        m = re.search(r"(\d{2})\.(\d{2})\.(\d{4})", v)
        if m:
            return f"{m.group(3)}-{m.group(2)}"
    return None


def bank_loans(title: str = "Кредиты банковского сектора экономике") -> dict:
    """Таблица кредитов банковского сектора из XLSX, по строкам показателей.

    Шаги: GET /ru/news/kredity-bankovskogo-sektora-ekonomike, ищем ссылку с подписью title,
    GET /file/download/<id> (XLSX). Строка 5 листа: даты месяцев (числа Excel),
    колонка B: показатели ("Всего", "кредиты населению", "ипотечное кредитование" ...).
    Единицы: млн тенге на конец периода. Даты в ответе это месяц, на начало которого
    (или конец предыдущего) дан остаток; сверяйте с подписью листа.
    Нужен openpyxl.
    """
    import openpyxl  # noqa: WPS433

    href = _find_file(LOANS_PAGE, title)
    content = requests.get(BASE + href, headers=HEADERS, timeout=TIMEOUT).content
    wb = openpyxl.load_workbook(io.BytesIO(content), data_only=True, read_only=True)
    ws = wb.worksheets[0]
    rows = list(ws.iter_rows(values_only=True))
    header_idx, dates = None, []
    for i, row in enumerate(rows[:15]):
        ds = [_excel_date(v) for v in row]
        if sum(1 for d in ds if d) >= 3:
            header_idx, dates = i, ds
            break
    if header_idx is None:
        raise LayoutChanged("XLSX кредитов: не нашли строку с датами")
    series = {}
    for row in rows[header_idx + 1:]:
        label = next((str(v).strip() for v in row[:3] if isinstance(v, str) and v.strip()), None)
        if not label:
            continue
        vals = {dates[j]: row[j] for j in range(len(row)) if j < len(dates) and dates[j]
                and isinstance(row[j], (int, float))}
        if vals:
            key = label
            n = 2
            while key in series:  # "в национальной валюте" встречается дважды
                key = f"{label} ({n})"
                n += 1
            series[key] = vals
    return {"source": BASE + href, "sheet": ws.title, "unit": "млн тенге, на конец периода",
            "series": series}


def mortgage_loans() -> list[dict]:
    """Остаток ипотечных кредитов населению по месяцам (строка "ипотечное кредитование")."""
    t = bank_loans()
    key = next((k for k in t["series"] if "ипотеч" in k.lower()), None)
    if key is None:
        raise LayoutChanged("в XLSX нет строки 'ипотечное кредитование'")
    return [{"month": m, "mln_kzt": v} for m, v in sorted(t["series"][key].items())]


if __name__ == "__main__":
    print("Ключевые значения:", key_rates())
    print("Последнее решение по ставке:", current_base_rate())
    print("USD:", exchange_rates()["rates"].get("USD"))
    print("Ипотека, последние 3 месяца:", mortgage_loans()[-3:])
