"""Открытый диалог dialog.egov.kz: блоги руководителей, интернет-конференции, опросы.

Что проверено 18.12.2026 из браузера (только поиск, ничего не публиковали):
- API нет, страницы собираются на сервере (HTML);
- поиск: GET /search?searchText=<слова>&searchType=<blogs|conference|surveys>
  &orderBy=<dateDesc|dateAsc|viewDesc|...>&answered=<yes|no>&overdue=<yes|no>
  &categoryBlog=<код>&govAgencyBlog=<код>&beginDate=&endDate=&page=<n>,
  без входа и без cookie, до 10 результатов на странице;
- результат: h3 (заголовок), ul.blog-info (автор блога, рубрика, дата,
  номер вопроса, просмотры), a.readmore (ссылка /blogs/all-questions/<id>
  или /blogs/posts/<id>); ссылка на блог руководителя /blogs/<id>/welcome;
- у части обращений заголовок на сайте показан зашифрованной строкой "ENC:...";
- в текстах обращений граждане пишут ИИН, телефоны и ФИО. Поэтому модуль
  берет из выдачи только служебные поля, а в тексте страницы маскирует
  12-значные номера и телефоны. Хранить и публиковать данные заявителей нельзя.
"""
from __future__ import annotations

import re
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

BASE = "https://dialog.egov.kz"
TIMEOUT = 30
HEADERS = {"User-Agent": "Mozilla/5.0 (kz-osint-sources)"}

CATEGORIES = {"1": "Духовность и религия", "2": "Занятость населения", "3": "Здравоохранение",
              "13": "Земельные вопросы", "4": "Информационно-коммуникационные технологии",
              "5": "Ипотека", "7": "Малый и средний бизнес"}

_IIN = re.compile(r"\b\d{12}\b")
_PHONE = re.compile(r"(\+?7|8)[\s\-()]*\d{3}[\s\-()]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}")


def mask_personal(text: str) -> str:
    """Скрывает ИИН/БИН (12 цифр) и телефоны."""
    return _PHONE.sub("[телефон]", _IIN.sub("[ИИН/БИН]", text))


def search_dialog(query: str, search_type: str = "blogs", order_by: str = "dateDesc",
                  answered: str = "", category: str = "", date_from: str = "",
                  date_to: str = "", page: int = 1) -> list[dict]:
    """Поиск по обращениям в блоги, конференциям и опросам.
    Возвращает заголовок (с маскировкой), блог (должность руководителя), рубрику,
    дату, просмотры и ссылку. Текст обращения не берет."""
    params = {"searchText": query, "searchType": search_type, "orderBy": order_by,
              "answered": answered, "categoryBlog": category,
              "beginDate": date_from, "endDate": date_to, "page": page}
    r = requests.get(f"{BASE}/search", params=params, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    out = []
    for more in soup.select("a.readmore"):
        box = more.parent
        h3 = box.find("h3")
        info = box.select_one("ul.blog-info")
        fields = {}
        if info:
            for li in info.find_all("li"):
                icon = li.find("i")
                cls = " ".join(icon.get("class", [])) if icon else ""
                val = li.get_text(" ", strip=True)
                if "fa-user" in cls:
                    fields["blog"] = val
                elif "fa-tags" in cls:
                    fields["category"] = val
                elif "fa-calendar" in cls:
                    fields["date"] = val
                elif "fa-pencil" in cls:
                    fields["number"] = val
                elif "fa-eye" in cls:
                    fields["views"] = val
        title = h3.get_text(" ", strip=True) if h3 else ""
        out.append({
            "title": None if title.startswith("ENC:") else mask_personal(title),
            **fields,
            "url": urljoin(BASE, more.get("href", "")),
        })
    return out


def get_dialog_page(url: str, max_chars: int = 8000) -> str:
    """Текст страницы вопроса и ответа с маскировкой ИИН и телефонов.
    Разметка: div.b-question (вопрос), div.blog-item и .answer_comment (ответы)."""
    if not url.startswith(BASE):
        raise ValueError("Только страницы dialog.egov.kz")
    r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    for t in soup(["script", "style", "header", "footer", "nav"]):
        t.decompose()
    main = soup.select_one(".blog-view-wrapper") or soup.body
    text = re.sub(r"\n\s*\n+", "\n", main.get_text("\n", strip=True))
    return mask_personal(text)[:max_chars]


TOOLS = [search_dialog, get_dialog_page]

if __name__ == "__main__":
    for it in search_dialog("программное обеспечение"):
        print(it.get("date"), it.get("category"), it.get("blog"), it["url"])
