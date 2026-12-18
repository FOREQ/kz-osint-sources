"""WHOIS через PS.kz (регистратор). Публичный GraphQL без входа.

Страница сайта https://www.ps.kz/ru/domains/whois/result?q=<домен> отправляет
POST https://console.ps.kz/domains/graphql?opname=WhoisResultPageQuery.
Поле whoisNew(domain) отвечает без авторизации; старое поле whois(domain) требует входа (401).
Домен второго уровня зоны (например gov.kz) дает ошибку "Invalid domain name".

Проверено из браузера 18.12.2026 (egov.kz: создан 2007-12-05, истекает 2027-12-05,
NS ns1/ns3/ns4.nitec.kz). Перед первым использованием прогнать локально.
"""

from __future__ import annotations

import requests

URL = "https://console.ps.kz/domains/graphql"
HEADERS = {"User-Agent": "Mozilla/5.0 (kz-osint-sources)", "Content-Type": "application/json"}

QUERY = """
query W($d: String!) {
  domains {
    whois {
      whoisNew(domain: $d) {
        status { domainAvailable asciiName reason }
        data {
          domain createdAt updatedAt expiresAt nameservers statuses currentRegistrar
          registrant { name organization country city }
        }
      }
    }
  }
}
"""


def whois_ps(domain: str, query: str = QUERY, timeout: int = 30) -> dict:
    """Возвращает {"available", "reason", "domain", "created", "updated", "expires",
    "nameservers", "statuses", "registrar", "registrant"} или {"error": ...}.

    В схеме есть и другие поля (admin, tech, billing, transferredAt, rawData):
    их можно добавить в запрос, схема открыта для introspection.
    """
    body = {"operationName": "W", "query": query, "variables": {"d": domain}}
    r = requests.post(URL, params={"opname": "W"}, json=body, headers=HEADERS, timeout=timeout)
    r.raise_for_status()
    js = r.json()
    if js.get("errors"):
        return {"domain": domain, "error": "; ".join(e.get("message", "") for e in js["errors"])}
    node = js["data"]["domains"]["whois"]["whoisNew"] or {}
    st = node.get("status") or {}
    d = node.get("data") or {}
    return {
        "domain": d.get("domain") or domain,
        "available": st.get("domainAvailable"),
        "reason": st.get("reason"),
        "created": d.get("createdAt"),
        "updated": d.get("updatedAt"),
        "expires": d.get("expiresAt"),
        "nameservers": d.get("nameservers"),
        "statuses": d.get("statuses"),
        "registrar": d.get("currentRegistrar"),
        "registrant": d.get("registrant"),
    }


if __name__ == "__main__":
    import json
    print(json.dumps(whois_ps("egov.kz"), ensure_ascii=False, indent=2))
