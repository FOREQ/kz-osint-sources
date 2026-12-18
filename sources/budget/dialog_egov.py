"""Открытый диалог dialog.egov.kz: блоги руководителей, интернет-конференции, опросы.

Что проверено 18.12.2026 из браузера (только поиск, ничего не публиковали):
- API нет, страницы собираются на сервере (HTML);
- поиск: GET /search?searchText=<слова>&searchType=<blogs|conference|surveys>
  &orderBy=<dateDesc|dateAsc|viewDesc|...>&answered=<yes|no>&overdue=<yes|no>
  &categoryBlog=<код>&govAgencyBlog=<код>&beginDate=&endDate=&page=<n>,
  без входа и без cookie, до 10 результатов на странице;
- без cookie языка сайт отдает казахскую версию (lang="kk"); русский включается
  через GET /application/changelang?lang=ru, как в budget_egov.py;
- поиск по словам на самом сайте работает только для записей блогов (surveys);
  для обращений (blogs) и конференций (conference) сайт на любые слова пишет
  "Нет данных" (проверено в браузере 18.12.2026). Для них искать с пустым
  query и сужать рубрикой, датами и признаком ответа;
- результат: блок с a.readmore (ссылка /blogs/all-questions/<id>,
  /blogs/posts/<id> или /conference/<id>) и ul.blog-info, у каждого li
  подсказка title: "Получатель обращения" или "Автор записи", "Категория
  обращения", "Дата подачи обращения", "Номер обращения", "Количество просмотров";
- у обращений h3 с подсказкой "Отправитель обращения" содержит ФИО гражданина,
  а дальше идет текст обращения. Модуль их не берет: заголовка у обращений нет;
- у конференций заголовок в тексте a.readmore, у записей блогов первый абзац <p>;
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

class LayoutChanged(RuntimeError):
    """Ответ сайта не похож на ожидаемый."""


_IIN = re.compile(r"\b\d{12}\b")
_PHONE = re.compile(r"(\+?7|8)[\s\-()]*\d{3}[\s\-()]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}")


def mask_personal(text: str) -> str:
    """Скрывает ИИН/БИН (12 цифр) и телефоны."""
    return _PHONE.sub("[телефон]", _IIN.sub("[ИИН/БИН]", text))


_session: requests.Session | None = None


def _s() -> requests.Session:
    """Сессия с русской версией сайта."""
    global _session
    if _session is None:
        _session = requests.Session()
        _session.headers.update(HEADERS)
        try:
            _session.get(f"{BASE}/application/changelang", params={"lang": "ru"}, timeout=TIMEOUT)
        except requests.RequestException:
            pass
    return _session


_INFO = {
    "Получатель обращения": "blog", "Автор записи": "blog",
    "Категория обращения": "category",
    "Дата подачи обращения": "date", "Дата создания записи": "date",
    "Номер обращения": "number", "Количество просмотров": "views",
}


def search_dialog(query: str = "", search_type: str = "conference", order_by: str = "dateDesc",
                  answered: str = "", category: str = "", date_from: str = "",
                  date_to: str = "", page: int = 1) -> list[dict]:
    """Поиск по обращениям в блоги (blogs), конференциям (conference) и записям блогов (surveys).

    Слова в query сайт учитывает только для surveys; для blogs и conference оставьте
    query пустым и сужайте рубрикой (category), датами (date_from, date_to в формате
    ДД.ММ.ГГГГ) и признаком ответа (answered = yes или no).
    Возвращает служебные поля: заголовок (конференции и записи блога), блог руководителя,
    рубрику, дату, номер, просмотры и ссылку. ФИО и текст обращений граждан не берет."""
    params = {"searchText": query, "searchType": search_type, "orderBy": order_by,
              "answered": answered, "categoryBlog": category,
              "beginDate": date_from, "endDate": date_to, "page": page}
    r = _s().get(f"{BASE}/search", params=params, timeout=TIMEOUT)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    if soup.html is not None and soup.html.get("lang") not in (None, "ru"):
        raise LayoutChanged(f"dialog.egov.kz отдал версию lang={soup.html.get('lang')}, ожидался ru")
    out = []
    for more in soup.select("a.readmore"):
        box = more.parent
        fields = {}
        info = box.select_one("ul.blog-info")
        if info:
            for li in info.find_all("li"):
                key = _INFO.get((li.get("title") or "").strip())
                if key:
                    fields[key] = li.get_text(" ", strip=True)
        href = more.get("href", "")
        title = None
        link_text = more.get_text(" ", strip=True)
        if link_text and link_text != "Подробнее":
            title = link_text                      # конференции
        elif "/blogs/posts/" in href:
            p = box.find("p")                      # записи блогов руководителей
            title = p.get_text(" ", strip=True)[:300] if p else None
        if title and title.startswith("ENC:"):
            title = None
        out.append({
            "title": mask_personal(title) if title else None,
            **fields,
            "url": urljoin(BASE, href),
        })
    if not out and "Нет данных" not in r.text and "readmore" not in r.text:
        raise LayoutChanged("dialog.egov.kz: в выдаче нет блоков a.readmore и нет надписи 'Нет данных'")
    return out


def get_dialog_page(url: str, max_chars: int = 8000) -> str:
    """Текст страницы вопроса и ответа с маскировкой ИИН и телефонов.
    Разметка: div.b-question (вопрос), div.blog-item и .answer_comment (ответы)."""
    if not url.startswith(BASE):
        raise ValueError("Только страницы dialog.egov.kz")
    r = _s().get(url, timeout=TIMEOUT)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    for t in soup(["script", "style", "header", "footer", "nav"]):
        t.decompose()
    main = soup.select_one(".blog-view-wrapper") or soup.body
    text = re.sub(r"\n\s*\n+", "\n", main.get_text("\n", strip=True))
    return mask_personal(text)[:max_chars]


TOOLS = [search_dialog, get_dialog_page]

if __name__ == "__main__":
    for it in search_dialog(search_type="conference"):
        print(it.get("date"), it.get("category"), it.get("blog"), it["url"])
