"""WHOIS через Hoster.kz (регистратор): только через браузер.

Страница GET https://hoster.kz/whois/?domain=<домен> отдает готовый HTML
(строки div.liner с div.name и div.value), но на автоматические запросы сайт
отвечает 403 с текстом «Автоматический доступ к публичной странице WHOIS запрещен».
Проверено 18.12.2026 локальным прогоном. Обходить запрет не надо: функция ниже
не делает запрос, а возвращает ссылку для ручного просмотра.

Те же данные реестра .kz автоматически отдают nic (nic_kz.py), ps (ps_kz.py)
и whois.kz (whois_kz.py).
"""

from __future__ import annotations

URL = "https://hoster.kz/whois/"


def whois_hoster(domain: str) -> dict:
    """Без браузера не работает: сайт запрещает автоматический доступ. Возвращает инструкцию."""
    domain = domain.strip()
    return {
        "browser_only": True,
        "reason": "Hoster.kz запрещает автоматический доступ к странице WHOIS (ответ 403)",
        "open": f"{URL}?domain={domain}",
        "steps": [
            "Открыть ссылку в браузере",
            "Прочитать блок с данными домена: дата регистрации, оплачен до, DNS, регистратор",
        ],
        "instead": ["nic_whois", "nic_rdap", "ps_whois", "whoiskz_whois"],
    }


if __name__ == "__main__":
    import json
    print(json.dumps(whois_hoster("egov.kz"), ensure_ascii=False, indent=2))
