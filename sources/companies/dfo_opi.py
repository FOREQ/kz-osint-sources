"""Депозитарий финансовой отчетности (opi.dfo.kz): поиск организации
и список ее отчетов.

Без входа. Поиск: обычная HTML-страница по GET-запросу, отчеты: JSON.
Проверено 18.12.2026 из браузера на АО "Казахтелеком" (БИН 941240000193,
внутренний id объекта 278746111668000000).
"""
from __future__ import annotations

import concurrent.futures
import html
import os
import re
import sys
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit

import requests

_SRC_ROOT = str(Path(__file__).resolve().parent.parent)
if _SRC_ROOT not in sys.path:
    sys.path.append(_SRC_ROOT)
import _http  # noqa: E402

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
    r = _http.get(f"{BASE}/ru/opi/list", params=params, headers=HEADERS, timeout=TIMEOUT, requests_mod=requests)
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
    r = _http.get(f"{BASE}/ru/report-json/{object_id}/get-plugins", headers=HEADERS, timeout=TIMEOUT, requests_mod=requests)
    r.raise_for_status()
    return r.json()


def get_reports(object_id: str, plugin_id: str) -> list[dict]:
    """Отчеты одного вида. GET /ru/report-json/<id>/get-reports?pluginId=<PluginId>
    -> [{ReportId, LoadDate}]"""
    r = _http.get(
        f"{BASE}/ru/report-json/{object_id}/get-reports",
        params={"pluginId": plugin_id}, headers=HEADERS, timeout=TIMEOUT, requests_mod=requests,
    )
    r.raise_for_status()
    return r.json()


def get_report_sections(object_id: str, plugin_id: str, report_id: int | str) -> list[dict]:
    """Разделы отчета. GET /ru/report-json/<id>/get-nodes?pluginId=..&reportId=..
    -> [{NodeId, NodeName}]: Информация об отчете, Профиль, Финансовая
    отчетность, Пояснительная записка, Решение об утверждении, Аудиторский
    отчет, Прикрепленные файлы."""
    r = _http.get(
        f"{BASE}/ru/report-json/{object_id}/get-nodes",
        params={"pluginId": plugin_id, "reportId": report_id},
        headers=HEADERS, timeout=TIMEOUT, requests_mod=requests,
    )
    r.raise_for_status()
    return r.json()


def _resolve_object_id(bin_or_name_or_id: str) -> str:
    q = str(bin_or_name_or_id or "").strip()
    if not q:
        raise ValueError("Укажите БИН, название организации или object_id")
    if re.fullmatch(r"\d{15,20}", q):
        return q
    found = find_company(q)
    if not found:
        raise ValueError(f"Организация {q!r} не найдена в ДФО (opi.dfo.kz)")
    return found[0]["object_id"]


def get_financials(bin_or_name_or_id: str) -> dict:
    """Финансовые показатели организации за доступные годы из аналитического API ДФО.
    Принимает БИН (12 цифр), название организации или внутренний object_id.
    GET /ru/opi-analytics/profile?ObjectId=<id>
    Возвращает реквизиты (ОКЭД, регион, дата регистрации), сводку отчетов и массив fin
    по годам (в тыс. тенге): выручка (revenue), себестоимость (cogs), валовая (gross),
    операционная (opProfit) и чистая прибыль (net), штат (employees), активы (assets),
    деньги (cash), долг (debt), капитал (equity), налоги (taxes), дивиденды (dividends)."""
    object_id = _resolve_object_id(bin_or_name_or_id)
    r = _http.get(
        f"{BASE}/ru/opi-analytics/profile",
        params={"ObjectId": object_id},
        headers=HEADERS,
        timeout=TIMEOUT,
        requests_mod=requests,
    )
    r.raise_for_status()
    data = r.json()
    if isinstance(data, dict):
        data["units"] = "тыс. тенге (кроме employees - чел.)"
        data["url"] = f"{BASE}/ru/opi/list/{object_id}/view"
    return data


def get_audit_reports(bin_or_name_or_id: str) -> dict:
    """Список аудиторских отчетов организации (PDF) с прямыми ссылками для скачивания.
    Принимает БИН (12 цифр), название организации или object_id.
    GET /ru/render-blocks/<id>/card-audit-reports (без входа и без браузера).
    Возвращает год, дату отчета, аудитора, заключение, размер и прямую ссылку url."""
    object_id = _resolve_object_id(bin_or_name_or_id)
    r = _http.get(
        f"{BASE}/ru/render-blocks/{object_id}/card-audit-reports",
        headers=HEADERS,
        timeout=TIMEOUT,
        requests_mod=requests,
    )
    r.raise_for_status()
    raw = r.json()
    items = []
    for it in (raw.get("items") or []) if isinstance(raw, dict) else []:
        dl = it.get("downloadUrl") or ""
        items.append({
            "description": it.get("description"),
            "year_begin": it.get("yearBegin"),
            "year_end": it.get("yearEnd"),
            "report_date": it.get("reportDate"),
            "auditor": it.get("auditor"),
            "opinion": it.get("opinion"),
            "ext": it.get("ext"),
            "size": it.get("size"),
            "url": urljoin(BASE, dl) if dl else None,
        })
    return {"object_id": object_id, "count": len(items), "items": items}


_NODE_FILE_RE = re.compile(
    r"<a[^>]+class=['\"][^'\"]*ov-nodefile[^'\"]*['\"][^>]*href=['\"](?P<href>[^'\"]+)['\"][^>]*>(?P<body>.*?)</a>",
    re.S | re.I,
)
_NODE_NAME_RE = re.compile(r"<span[^>]+class=['\"][^'\"]*ov-nodefile-name[^'\"]*['\"][^>]*>(.*?)</span>", re.S | re.I)
_NODE_META_RE = re.compile(r"<span[^>]+class=['\"][^'\"]*ov-nodefile-meta[^'\"]*['\"][^>]*>(.*?)</span>", re.S | re.I)


def _parse_node_files(html_text: str) -> list[dict]:
    files = []
    for m in _NODE_FILE_RE.finditer(html_text):
        body = m.group("body")
        nm = _NODE_NAME_RE.search(body)
        mt = _NODE_META_RE.search(body)
        files.append({
            "name": _text(nm.group(1)) if nm else "",
            "meta": _text(mt.group(1)) if mt else "",
            "url": urljoin(BASE, html.unescape(m.group("href"))),
        })
    return files


def get_report_files(object_id: str, plugin_id: str, report_id: int | str,
                     node_id: int | str | None = None) -> dict:
    """Прямые ссылки на прикрепленные файлы отчета ДФО (Пояснительная записка, Аудиторский отчет,
    Решение об утверждении, Прикрепленные файлы) без браузера и без входа.
    GET /ru/render-blocks/<id>/get-node-data?pluginId=..&reportId=..&nodeId=..
    Если node_id не указан, автоматически обходит все разделы отчета с файлами и возвращает
    единый список прямых ссылок (скачиваются через dfo_download_file)."""
    oid = _resolve_object_id(object_id)
    if node_id is not None:
        nodes = [{"NodeId": int(node_id), "NodeName": f"node_{node_id}"}]
    else:
        all_nodes = get_report_sections(oid, plugin_id, report_id)
        # Пропускаем интерактивные таблицы формы (Финансовая отчетность/Профиль/Информация) -
        # их числовые итоги отдает dfo_get_financials.
        skip_words = ("финансовая отчетность", "информация об отчете", "профиль")
        nodes = [
            n for n in all_nodes
            if not any(w in str(n.get("NodeName") or "").lower() for w in skip_words)
        ] or all_nodes

    def _fetch_node_files(node: dict) -> list[dict]:
        nid = node.get("NodeId")
        nname = node.get("NodeName") or f"node_{nid}"
        r = _http.get(
            f"{BASE}/ru/render-blocks/{oid}/get-node-data",
            params={"pluginId": plugin_id, "reportId": report_id, "nodeId": nid},
            headers=HEADERS,
            timeout=TIMEOUT,
            requests_mod=requests,
        )
        if r.status_code != 200:
            return []
        r.encoding = "utf-8"
        return [{"node_id": nid, "node_name": nname, **f} for f in _parse_node_files(r.text)]

    found_files: list[dict] = []
    if len(nodes) > 1:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(nodes))) as pool:
            for batch in pool.map(_fetch_node_files, nodes):
                found_files.extend(batch)
    elif nodes:
        found_files.extend(_fetch_node_files(nodes[0]))
    return {
        "object_id": oid,
        "plugin_id": plugin_id,
        "report_id": report_id,
        "count": len(found_files),
        "files": found_files,
        "note": (
            "Файлы скачиваются напрямую без браузера через dfo_download_file(url, save_to). "
            "Интерактивные таблицы формы 665 закрыты токеном на /grid-data (401); их числовые "
            "показатели за все годы возвращает dfo_get_financials."
        ),
    }


def download_file(url: str, save_to: str, timeout: int = 120) -> dict:
    """Скачать файл с opi.dfo.kz (ссылка из get_report_files или get_audit_reports) в указанный
    путь save_to (или в папку save_to, если передана директория). Без браузера и без папки Downloads."""
    full = urljoin(BASE + "/", str(url or "").strip())
    host = urlsplit(full).netloc.lower()
    if host != "opi.dfo.kz":
        raise ValueError("Ожидается прямая ссылка с домена opi.dfo.kz")
    r = _http.get(full, headers=HEADERS, timeout=timeout, stream=True, requests_mod=requests)
    try:
        r.raise_for_status()
        cd = r.headers.get("Content-Disposition") or ""
        fname = None
        m_star = re.search(r"filename\*\s*=\s*UTF-8''([^;\r\n]+)", cd, re.I)
        if m_star:
            fname = unquote(m_star.group(1)).strip().strip('"')
        else:
            m_plain = re.search(r'filename\s*=\s*"?([^";\r\n]+)"?', cd, re.I)
            if m_plain:
                fname = m_plain.group(1).strip()
        if not fname:
            fname = os.path.basename(urlsplit(full).path) or "dfo_file.pdf"
        safe_fname = re.sub(r'[<>:"/\\|?*]+', "_", fname).strip() or "dfo_file.pdf"

        dest = os.path.abspath(save_to)
        if os.path.isdir(dest) or save_to.endswith(("/", "\\")):
            os.makedirs(dest, exist_ok=True)
            out_path = os.path.join(dest, safe_fname)
        else:
            os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
            out_path = dest

        total = 0
        with open(out_path, "wb") as fh:
            for chunk in r.iter_content(chunk_size=65536):
                if chunk:
                    fh.write(chunk)
                    total += len(chunk)
        content_type = r.headers.get("Content-Type", "")
    finally:
        r.close()
    return {
        "path": out_path,
        "bytes": total,
        "filename": safe_fname,
        "content_type": content_type,
        "url": full,
    }


def get_profile_page(object_id: str) -> dict:
    """Финансовый профиль организации (выручка, прибыль, активы, штат, налоги по годам).
    Использует открытый JSON API /ru/opi-analytics/profile (цифры в тыс. тенге из формы 665)."""
    return get_financials(object_id)


def company_reports(bin_or_name: str, include_empty: bool = False) -> dict:
    """Все вместе: найти организацию и перечислить ее отчеты по видам (по умолчанию без пустых видов)."""
    found = find_company(bin_or_name)
    if not found:
        return {"found": []}
    obj = found[0]
    types = get_report_types(obj["object_id"])
    non_empty = [t for t in types if t.get("ReportsCount")]
    reports_by_idx: dict[int, list[dict]] = {}
    if len(non_empty) > 1:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(non_empty))) as pool:
            futs = {
                idx: pool.submit(get_reports, obj["object_id"], t["PluginId"])
                for idx, t in enumerate(types)
                if t.get("ReportsCount")
            }
            for idx, fut in futs.items():
                reports_by_idx[idx] = fut.result()
    elif non_empty:
        for idx, t in enumerate(types):
            if t.get("ReportsCount"):
                reports_by_idx[idx] = get_reports(obj["object_id"], t["PluginId"])

    filled = []
    for idx, t in enumerate(types):
        if idx in reports_by_idx:
            filled.append({**t, "reports": reports_by_idx[idx]})
        elif include_empty:
            filled.append({**t, "reports": []})
    return {"company": obj, "report_types": filled, "other_matches": found[1:5]}


if __name__ == "__main__":
    import json
    print(json.dumps(find_company("941240000193"), ensure_ascii=False, indent=1))
