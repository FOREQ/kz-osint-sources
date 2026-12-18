"""WHOIS через сайт whois.kz. Готовый HTML, без входа и без капчи.

GET https://whois.kz/whois/<домен>
Страница показывает сырой ответ WHOIS-сервера KazNIC в первом теге <pre>
("Whois Server for the .kz and .xn--80ao21a top level domains..."), то есть тот же текст,
что отдает порт 43 whois.nic.kz. Разбор текста общий с nic_kz.parse_whois_text.
POST-запросы https://whois.kz/whois/bool на странице идут уже после загрузки
(проверка соседних доменов), для WHOIS они не нужны.

Проверено из браузера 18.12.2026 (egov.kz). Перед первым использованием прогнать локально.
"""

from __future__ import annotations

import requests
from bs4 import BeautifulSoup

try:
    from .nic_kz import parse_whois_text
except ImportError:  # запуск файла напрямую
    from nic_kz import parse_whois_text

BASE = "https://whois.kz/whois/"
HEADERS = {"User-Agent": "Mozilla/5.0 (kz-osint-sources)"}


def whois_whoiskz(domain: str, timeout: int = 30) -> dict:
    """Возвращает {"domain", "raw", "fields"}; raw пустой, если блока <pre> нет."""
    r = requests.get(BASE + domain, headers=HEADERS, timeout=timeout)
    r.raise_for_status()
    pre = BeautifulSoup(r.text, "html.parser").find("pre")
    raw = pre.get_text() if pre else ""
    return {"domain": domain, "raw": raw, "fields": parse_whois_text(raw)}


if __name__ == "__main__":
    import json
    print(json.dumps(whois_whoiskz("egov.kz")["fields"], ensure_ascii=False, indent=2))
