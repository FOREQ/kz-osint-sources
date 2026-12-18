"""WHOIS доменов .kz и .қаз у реестра KazNIC (nic.kz).

Три способа, все без входа и без капчи:
    whois_kz(domain)      HTML-страница https://nic.kz/ru/whois?query=<домен>, текст в div.article pre
    rdap_kz(domain)       RDAP JSON https://rdap.nic.kz/domain/<домен> (для несуществующего домена 404)
    whois_port43(domain)  классический WHOIS, TCP 43, сервер whois.nic.kz
    new_domains()         список "10 новых доменов" с главной страницы nic.kz

HTML и RDAP проверены из браузера 18.12.2026 (gov.kz, egov.kz).
Порт 43: адрес whois.nic.kz указан самим реестром в поле port43 ответа RDAP;
тот же текст, что отдает порт 43, показывает сайт whois.kz. Напрямую порт 43 не проверялся:
браузер не открывает TCP.
"""

from __future__ import annotations

import re
import socket
from urllib.parse import urljoin, urlsplit, parse_qs

import requests
from bs4 import BeautifulSoup

BASE = "https://nic.kz"
RDAP = "https://rdap.nic.kz"
WHOIS_HOST = "whois.nic.kz"
HEADERS = {"User-Agent": "Mozilla/5.0 (kz-osint-sources)"}

_FIELD = re.compile(r"^\s*([A-Za-z][A-Za-z \-/]*?)\s*\.{2,}\s*:\s*(.*)$")


def parse_whois_text(text: str) -> dict:
    """Разбирает текст KazNIC вида 'Domain Name....: egov.kz'.

    Поля внутри блоков (Registrant, Administrative Contact) получают префикс блока.
    Повторяющиеся поля (Name Server) собираются в список.
    """
    out: dict = {}
    section = ""
    for line in text.splitlines():
        if not line.strip():
            continue
        m = _FIELD.match(line)
        if not m:
            head = line.strip().rstrip(":")
            if head and len(head) < 40 and not head.endswith("."):
                section = head
            continue
        key, val = m.group(1).strip(), m.group(2).strip()
        if section and key in ("Name", "Organization Name", "Street Address", "City", "State",
                               "Postal Code", "Country", "Phone Number", "Fax Number", "Email Address",
                               "NIC Handle"):
            key = f"{section}: {key}"
        if key in out:
            if not isinstance(out[key], list):
                out[key] = [out[key]]
            out[key].append(val)
        else:
            out[key] = val
    return out


def whois_kz(domain: str, lang: str = "ru", timeout: int = 30) -> dict:
    """WHOIS через страницу nic.kz. Возвращает {"domain", "raw", "fields"}."""
    r = requests.get(f"{BASE}/{lang}/whois", params={"query": domain}, headers=HEADERS, timeout=timeout)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    pre = soup.select_one("div.article pre") or soup.select_one("pre")
    raw = pre.get_text() if pre else ""
    return {"domain": domain, "raw": raw, "fields": parse_whois_text(raw)}


def rdap_kz(domain: str, timeout: int = 30) -> dict | None:
    """RDAP JSON реестра. None, если домена нет (404).

    Полезные поля: ldhName, status, events (registration, last changed, expiration),
    nameservers, entities (registrant, registrar), port43.
    """
    r = requests.get(f"{RDAP}/domain/{domain}", headers={**HEADERS, "Accept": "application/rdap+json"},
                     timeout=timeout)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return r.json()


def rdap_summary(data: dict) -> dict:
    """Короткая выжимка из ответа RDAP."""
    events = {e.get("eventAction"): e.get("eventDate") for e in data.get("events", [])}
    ents = {}
    for e in data.get("entities", []):
        name = None
        for item in (e.get("vcardArray") or [None, []])[1]:
            if item and item[0] in ("fn", "org"):
                name = item[3]
                break
        for role in e.get("roles", []):
            ents[role] = name
    return {
        "domain": data.get("ldhName"),
        "status": data.get("status"),
        "registered": events.get("registration"),
        "changed": events.get("last changed"),
        "expires": events.get("expiration"),
        "nameservers": [ns.get("ldhName") for ns in data.get("nameservers", [])],
        "registrant": ents.get("registrant"),
        "registrar": ents.get("registrar"),
        "port43": data.get("port43"),
    }


def whois_port43(domain: str, host: str = WHOIS_HOST, timeout: int = 15) -> str:
    """Классический запрос WHOIS по TCP 43. Не проверялся (см. описание модуля)."""
    with socket.create_connection((host, 43), timeout=timeout) as s:
        s.sendall((domain + "\r\n").encode("utf-8"))
        chunks = []
        while True:
            buf = s.recv(4096)
            if not buf:
                break
            chunks.append(buf)
    return b"".join(chunks).decode("utf-8", errors="replace")


def new_domains(lang: str = "ru", timeout: int = 30) -> list[str]:
    """Список свежих доменов с главной nic.kz (блок "10 новых доменов")."""
    r = requests.get(f"{BASE}/{lang}/", headers=HEADERS, timeout=timeout)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    found = []
    for a in soup.select("a[href*='whois?query=']"):
        q = parse_qs(urlsplit(urljoin(BASE, a["href"])).query).get("query", [None])[0]
        if q and q not in found:
            found.append(q)
    return found


if __name__ == "__main__":
    import json
    print(json.dumps(whois_kz("egov.kz")["fields"], ensure_ascii=False, indent=2))
    data = rdap_kz("egov.kz")
    print(json.dumps(rdap_summary(data) if data else None, ensure_ascii=False, indent=2))
