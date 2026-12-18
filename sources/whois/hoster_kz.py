"""WHOIS через Hoster.kz (регистратор). Готовый HTML, без входа.

GET https://hoster.kz/whois/?domain=<домен>
Результат лежит в блоке div.item: строки div.liner, в каждой div.name и div.value
("Дата проверки", "Домен", "DNS-сервера", "Регистратор", поля регистранта и т.д.).
Над блоком краткая сводка: "Занят и оплачен до 05.12.2027", "Зарегистрирован 05.12.2007".
На странице подключена невидимая reCAPTCHA, но обычный GET отдал результат без нее.

Проверено из браузера 18.12.2026 (egov.kz). Перед первым использованием прогнать локально.
"""

from __future__ import annotations

import re

import requests
from bs4 import BeautifulSoup

URL = "https://hoster.kz/whois/"
HEADERS = {"User-Agent": "Mozilla/5.0 (kz-osint-sources)"}


def whois_hoster(domain: str, timeout: int = 30) -> dict:
    """Возвращает {"domain", "paid_until", "registered", "fields": {название: значение}}.

    Повторяющиеся названия (например "Организация" у регистранта и у админ. контакта)
    собираются в список в порядке появления на странице.
    """
    r = requests.get(URL, params={"domain": domain}, headers=HEADERS, timeout=timeout)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    text = soup.get_text(" ", strip=True)

    paid = re.search(r"оплачен до\s*(\d{2}\.\d{2}\.\d{4})", text)
    reg = re.search(r"Зарегистрирован\s*(\d{2}\.\d{2}\.\d{4})", text)

    fields: dict = {}
    for row in soup.select("div.liner"):
        n, v = row.select_one(".name"), row.select_one(".value")
        if not n or not v:
            continue
        key = n.get_text(" ", strip=True)
        val = v.get_text(" ", strip=True)
        if key in fields:
            if not isinstance(fields[key], list):
                fields[key] = [fields[key]]
            fields[key].append(val)
        else:
            fields[key] = val
    return {
        "domain": domain,
        "paid_until": paid.group(1) if paid else None,
        "registered": reg.group(1) if reg else None,
        "fields": fields,
    }


if __name__ == "__main__":
    import json
    print(json.dumps(whois_hoster("egov.kz"), ensure_ascii=False, indent=2))
