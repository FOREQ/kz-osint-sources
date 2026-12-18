"""AI TALDAU (ai-taldau.stat.gov.kz): диалоговый помощник БНС по статистике РК.

Отдельный бэкенд от taldau.py и new_taldau.py: принимает вопрос на естественном языке
(ru, kk, en), возвращает ответ с цифрами, таблицей, данными дашборда и при желании
собирает отчет в PDF, DOCX, PPTX и XLSX. Без входа, без ключа, без капчи и без cookie.
Проверено локально 18.12.2026 (запросы к API без браузерной сессии).

Запросы, которые шлет сайт:
    POST https://ai-taldau.stat.gov.kz/api/chat
         заголовки: Content-Type: application/json, Accept: text/event-stream
         тело: {"query", "session_id", "user_id", "language", "clarification_answer"}
         ответ: SSE-поток (Content-Type: text/plain; charset=utf-8), строки data: <JSON>
                типы событий: metadata, progress, text, table, dashboard_data, catalog,
                clarification, chart, export, dashboard, complete, error, end.
    POST https://ai-taldau.stat.gov.kz/api/reports
         тело: {"session_id", "message_id", "user_id", "language"}
         ответ: {"job_id", "status", "files", "status_url"}
    GET  https://ai-taldau.stat.gov.kz<status_url>
         ответ: {"job_id", "status": "done", "files": [{"format", "filename", "title", "download_url"}], "summary"}
    GET  https://ai-taldau.stat.gov.kz<download_url>
         ответ: готовый файл отчета (PDF, DOCX, PPTX или XLSX).

Контрольные значения (только для проверки модуля, не ответ пользователю):
    Вопрос "Численность населения Казахстана на начало 2025 года" (language="ru"):
    20 283 399 человек, показатель entity_id 703831, таблица с 1 строкой (РК, 2025, 20283399.0).
    Отчет POST /api/reports -> 4 файла (pdf, docx, pptx, xlsx) и summary за 2021-2025.
"""

from __future__ import annotations

import json
import os
import secrets
import time
from urllib.parse import unquote, urljoin

import requests

BASE = "https://ai-taldau.stat.gov.kz"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (kz-osint-sources)",
    "Origin": BASE,
    "Referer": f"{BASE}/",
}
TIMEOUT = 120


class LayoutChanged(RuntimeError):
    """Ответ сайта не похож на ожидаемый: сменился запрос или формат."""


def _new_user_id() -> str:
    return "web-" + secrets.token_hex(12)


def _abs_url(path: str | None) -> str | None:
    if not path:
        return None
    return urljoin(BASE + "/", path)


def _normalize_files(files: list[dict] | None) -> list[dict]:
    out = []
    for f in files or []:
        if not isinstance(f, dict):
            continue
        out.append({
            "format": f.get("format"),
            "filename": f.get("filename"),
            "title": f.get("title"),
            "download_url": _abs_url(f.get("download_url") or f.get("url")),
        })
    return out


def ask(
    query: str,
    language: str = "ru",
    session_id: str | None = None,
    user_id: str | None = None,
    clarification_answer: dict | None = None,
    timeout: int = TIMEOUT,
) -> dict:
    """Задать вопрос AI TALDAU и получить ответ с таблицей и данными дашборда.

    POST /api/chat (SSE-поток, ответ обычно идет 15..30 секунд).
    language: "ru", "kk" или "en".
    session_id и user_id: можно передать из прошлого ответа, чтобы продолжить диалог
    или ответить на уточняющий вопрос через clarification_answer
    ({"clarification_id", "slot", "value"}).
    Возвращает {answer, session_id, message_id, user_id, language, table, dashboard_data,
    catalog, clarification, files, summary, data_truncated}.
    """
    uid = (user_id or "").strip() or _new_user_id()
    lang = language if language in ("ru", "kk", "en") else "ru"
    payload = {
        "query": query,
        "session_id": session_id,
        "user_id": uid,
        "language": lang,
        "clarification_answer": clarification_answer,
    }
    r = requests.post(
        f"{BASE}/api/chat",
        json=payload,
        headers={**HEADERS, "Content-Type": "application/json", "Accept": "text/event-stream"},
        stream=True,
        timeout=timeout,
    )
    r.raise_for_status()
    r.encoding = "utf-8"

    answer_parts: list[str] = []
    meta_session_id = session_id
    meta_message_id: str | None = None
    meta_language = lang
    data_truncated = False
    table = None
    dashboard_data = None
    catalog = None
    clarification = None
    files: list[dict] = []
    summary = None
    error_text: str | None = None
    events_count = 0

    for line in r.iter_lines(decode_unicode=True):
        if not line or not line.startswith("data:"):
            continue
        raw = line[5:].strip()
        if not raw or raw == "[DONE]":
            continue
        try:
            ev = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise LayoutChanged(f"AI TALDAU: не удалось разобрать JSON события: {raw[:160]}") from exc
        if not isinstance(ev, dict):
            continue
        events_count += 1
        ev_type = ev.get("type")

        if ev_type == "metadata":
            meta_session_id = ev.get("session_id") or meta_session_id
            meta_message_id = ev.get("message_id") or meta_message_id
            meta_language = ev.get("language") or meta_language
        elif ev_type == "text":
            content = ev.get("content")
            if isinstance(content, str):
                answer_parts.append(content)
        elif ev_type == "table":
            table = {
                "title": ev.get("title"),
                "columns": ev.get("columns") or [],
                "data": ev.get("data") or [],
            }
        elif ev_type == "dashboard_data":
            dashboard_data = {
                "title": ev.get("title"),
                "sections": ev.get("sections") or [],
            }
        elif ev_type == "catalog":
            catalog = {
                "topic": ev.get("topic"),
                "sections": ev.get("sections") or [],
                "indicators": ev.get("indicators") or [],
                "total": ev.get("total"),
            }
        elif ev_type == "clarification":
            clarification = ev.get("clarification")
        elif ev_type == "export":
            files.extend(_normalize_files(ev.get("files")))
        elif ev_type == "dashboard":
            files.extend(_normalize_files(ev.get("files")))
            if ev.get("summary"):
                summary = ev.get("summary")
        elif ev_type == "complete":
            md = ev.get("metadata") or {}
            meta_session_id = md.get("session_id") or meta_session_id
            meta_message_id = md.get("message_id") or meta_message_id
            meta_language = md.get("language") or meta_language
            data_truncated = bool(md.get("data_truncated"))
            if md.get("error") and not "".join(answer_parts).strip():
                error_text = "AI TALDAU вернул флаг error=true в событии complete"
        elif ev_type == "error":
            error_text = str(ev.get("message") or ev.get("content") or "ошибка AI TALDAU")
        elif ev_type == "end":
            break

    answer = "".join(answer_parts).strip()
    if error_text and not answer:
        raise RuntimeError(error_text)
    if events_count == 0 or not any((answer, table, dashboard_data, catalog, clarification, files)):
        raise LayoutChanged("AI TALDAU: пустой поток событий или нет ожидаемых полей ответа")

    return {
        "answer": answer,
        "session_id": meta_session_id,
        "message_id": meta_message_id,
        "user_id": uid,
        "language": meta_language,
        "table": table,
        "dashboard_data": dashboard_data,
        "catalog": catalog,
        "clarification": clarification,
        "files": files,
        "summary": summary,
        "data_truncated": data_truncated,
    }


def create_report(
    session_id: str = "",
    message_id: str = "",
    user_id: str = "",
    language: str = "ru",
    wait: bool = True,
    poll_timeout: int = 60,
    status_url: str | None = None,
    timeout: int = TIMEOUT,
) -> dict:
    """Сформировать отчет AI TALDAU (PDF, DOCX, PPTX, XLSX) по ответу из ask().

    POST /api/reports -> status_url -> опрос GET <status_url> до status="done".
    session_id, message_id и user_id берите из результата ask().
    Если прошлый вызов вернул timed_out=True и status="running"/"queued", передайте
    полученный status_url повторно, чтобы дождаться той же задачи без запуска новой.
    Возвращает {job_id, status, status_url, summary, files, error, timed_out, note}.
    """
    lang = language if language in ("ru", "kk", "en") else "ru"
    if status_url:
        full_status_url = _abs_url(status_url) or ""
        if not full_status_url.startswith(f"{BASE}/api/dashboards/"):
            raise ValueError(f"Ожидается ссылка {BASE}/api/dashboards/...")
        pr = requests.get(full_status_url, headers=HEADERS, timeout=timeout)
        pr.raise_for_status()
        data = pr.json()
        if not isinstance(data, dict) or "status" not in data:
            raise LayoutChanged("AI TALDAU status_url: неожиданный формат ответа")
        resolved_status_url = full_status_url
    else:
        if not (session_id and message_id and user_id):
            raise ValueError("Нужны session_id, message_id и user_id из ask() или готовый status_url")
        r = requests.post(
            f"{BASE}/api/reports",
            json={
                "session_id": session_id,
                "message_id": message_id,
                "user_id": user_id,
                "language": lang,
            },
            headers={**HEADERS, "Content-Type": "application/json"},
            timeout=timeout,
        )
        r.raise_for_status()
        data = r.json()
        if not isinstance(data, dict) or "status" not in data:
            raise LayoutChanged("AI TALDAU /api/reports: неожиданный формат ответа")
        resolved_status_url = _abs_url(data.get("status_url"))

    if wait and resolved_status_url and data.get("status") in ("queued", "running"):
        deadline = time.monotonic() + max(poll_timeout, 1)
        while time.monotonic() < deadline:
            time.sleep(2)
            pr = requests.get(resolved_status_url, headers=HEADERS, timeout=timeout)
            pr.raise_for_status()
            data = pr.json()
            if data.get("status") not in ("queued", "running"):
                break

    status = data.get("status")
    still_pending = status in ("queued", "running")
    timed_out = bool(wait and still_pending)
    note = None
    if timed_out:
        note = (
            f"Отчет не успел собраться за {poll_timeout} с (текущий статус: {status}). "
            "Подождите 10..20 секунд и вызовите ai_taldau_create_report повторно "
            "с этим status_url, чтобы получить готовые файлы."
        )
    elif still_pending:
        note = (
            f"Отчет поставлен в очередь (статус: {status}, wait=False). "
            "Вызовите ai_taldau_create_report с этим status_url, чтобы дождаться готовых файлов."
        )

    return {
        "job_id": data.get("job_id"),
        "status": status,
        "status_url": resolved_status_url,
        "summary": data.get("summary"),
        "files": _normalize_files(data.get("files")),
        "error": data.get("error"),
        "timed_out": timed_out,
        "note": note,
    }


def download_report(
    download_url: str,
    folder: str,
    filename: str | None = None,
    timeout: int = TIMEOUT,
) -> dict:
    """Скачать готовый файл отчета AI TALDAU (PDF, DOCX, PPTX или XLSX) в папку folder.

    download_url берется из create_report()["files"][i]["download_url"].
    Возвращает {path, bytes, content_type}.
    """
    full_url = _abs_url(download_url) or ""
    if not full_url.startswith(f"{BASE}/api/files/"):
        raise ValueError(f"Ожидается ссылка {BASE}/api/files/...")
    r = requests.get(full_url, headers=HEADERS, timeout=timeout)
    r.raise_for_status()

    os.makedirs(folder, exist_ok=True)
    name = os.path.basename(filename) if filename else ""
    if not name:
        cd = r.headers.get("Content-Disposition", "")
        if "filename*=" in cd:
            part = cd.split("filename*=", 1)[1].split(";", 1)[0].strip().strip('"').strip("'")
            if "''" in part:
                part = part.split("''", 1)[1]
            name = os.path.basename(unquote(part))
        elif "filename=" in cd:
            name = os.path.basename(cd.split("filename=", 1)[1].split(";", 1)[0].strip().strip('"').strip("'"))
    if not name:
        name = "ai_taldau_report.bin"

    path = os.path.join(folder, name)
    with open(path, "wb") as fh:
        fh.write(r.content)
    return {
        "path": os.path.abspath(path),
        "bytes": len(r.content),
        "content_type": r.headers.get("Content-Type"),
    }


if __name__ == "__main__":
    res = ask("Численность населения Казахстана на начало 2025 года")
    print("session_id:", res["session_id"], "message_id:", res["message_id"])
    print("answer:", res["answer"][:200])
    print("table:", res["table"])
    if res["session_id"] and res["message_id"]:
        rep = create_report(res["session_id"], res["message_id"], res["user_id"])
        print("report:", rep["status"], [f["format"] for f in rep["files"]])
