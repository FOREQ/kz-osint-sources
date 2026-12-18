"""Депозитарий финансовой отчетности (opi.dfo.kz): поиск организации
и список ее отчетов.

Без входа. Поиск: обычная HTML-страница по GET-запросу, отчеты: JSON.
Проверено 18.12.2026 из браузера на АО "Казахтелеком" (БИН 941240000193,
внутренний id объекта 278746111668000000).
"""
from __future__ import annotations

import html
import re

import requests

BASE = "https://opi.dfo.kz"
HEADERS = {"User-Agent": "Mozilla/5.0 (kz-osint-sources)", "Accept-Language": "ru"}
TIMEOUT = 30

# Фильтр по умолчанию на сайте: активные и не заблокированные объекты.
DEFAULT_BLOCK = "Active_Свободно"

_CARD = re.compile(
    r'<a[^>]+href="(?P<href>/ru/opi/list/(?P<id>\d+)/view)"[^>]*>(?P<body>.*?)</a>',
    re.S,
)
_SPAN = re.compile(r"<span[^>]*>(.*?)</span>", re.S)


def _text(s: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", s)).strip()


def find_company(bin_or_name: str, only_active: bool = True) -> list[dict]:
    """Поиск по БИН (12 цифр) или по названию на русском.

    Запрос: GET /ru/opi/list?oq=&flBin=<БИН>&flNameRu=<название>&flBlock=Active_Свободно
    Ответ: HTML, каждая организация в карточке-ссылке на /ru/opi/list/<id>/view.
    """
    q = bin_or_name.strip()
    is_bin = bool(re.fullmatch(r"\d{12}", q))
    params = {
        "oq": "",
        "flBin": q if is_bin else "",
        "flNameRu": "" if is_bin else q,
    }
    if only_active:
        params["flBlock"] = DEFAULT_BLOCK
    r = requests.get(f"{BASE}/ru/opi/list", params=params, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    out = []
    for m in _CARD.finditer(r.text):
        spans = [_text(s) for s in _SPAN.findall(m.group("body"))]
        spans = [s for s in spans if s and s != ","]
        bin_ = next((s.replace("БИН:", "").strip() for s in spans if s.startswith("БИН")), None)
        badges = [s for s in spans if s in ("Активный", "Неактивный", "Свободно", "Заблокирован")]
        rest = [s for s in spans if not s.startswith("БИН") and s not in badges]
        out.append({
            "object_id": m.group("id"),
            "bin": bin_,
            "name": rest[0] if rest else None,
            "address": rest[1] if len(rest) > 1 else None,
            "status": badges,
            "url": BASE + m.group("href"),
        })
    return out


def get_report_types(object_id: str) -> list[dict]:
    """Виды отчетов у организации и их число.
    GET /ru/report-json/<id>/get-plugins -> [{PluginId, PluginName, ReportsCount}]
    Например: "665 - для нефинансовых организаций", "189 - ежеквартальная",
    "Аффилированные лица", "Корпоративные события"."""
    r = requests.get(f"{BASE}/ru/report-json/{object_id}/get-plugins", headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    return r.json()


def get_reports(object_id: str, plugin_id: str) -> list[dict]:
    """Отчеты одного вида. GET /ru/report-json/<id>/get-reports?pluginId=<PluginId>
    -> [{ReportId, LoadDate}]"""
    r = requests.get(
        f"{BASE}/ru/report-json/{object_id}/get-reports",
        params={"pluginId": plugin_id}, headers=HEADERS, timeout=TIMEOUT,
    )
    r.raise_for_status()
    return r.json()


def get_report_sections(object_id: str, plugin_id: str, report_id: int | str) -> list[dict]:
    """Разделы отчета. GET /ru/report-json/<id>/get-nodes?pluginId=..&reportId=..
    -> [{NodeId, NodeName}]: Информация об отчете, Профиль, Финансовая
    отчетность, Пояснительная записка, Решение об утверждении, Аудиторский
    отчет, Прикрепленные файлы."""
    r = requests.get(
        f"{BASE}/ru/report-json/{object_id}/get-nodes",
        params={"pluginId": plugin_id, "reportId": report_id},
        headers=HEADERS, timeout=TIMEOUT,
    )
    r.raise_for_status()
    return r.json()


def get_profile_page(object_id: str) -> str:
    """Страница профиля (выручка, прибыль, активы, штат, события) как текст.
    Цифры на странице собраны сайтом из отчетов формы 665."""
    r = requests.get(f"{BASE}/ru/opi/list/{object_id}/view", headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    txt = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", r.text, flags=re.S)
    return re.sub(r"\s+", " ", _text(txt))


def company_reports(bin_or_name: str) -> dict:
    """Все вместе: найти организацию и перечислить ее отчеты по видам."""
    found = find_company(bin_or_name)
    if not found:
        return {"found": []}
    obj = found[0]
    types = get_report_types(obj["object_id"])
    for t in types:
        t["reports"] = get_reports(obj["object_id"], t["PluginId"]) if t.get("ReportsCount") else []
    return {"company": obj, "report_types": types, "other_matches": found[1:]}


if __name__ == "__main__":
    import json
    print(json.dumps(find_company("941240000193"), ensure_ascii=False, indent=1))
