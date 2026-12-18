"""Портал открытых данных data.egov.kz: поиск наборов данных и поиск
юрлица в наборе gbd_ul ("Регистрационные данные юридических лиц, филиалов
и представительств Казахстана").

Что проверено 18.12.2026 из браузера:
- поиск по каталогу наборов (/datasets/search?text=...) открыт, обычная HTML-страница;
- API v4 без ключа отвечает 403 {"error": "API key is required"};
- просмотр данных на сайте (вкладка "Данные") закрыт reCAPTCHA.
Значит, данные набора доступны только через API с ключом. Ключ бесплатный,
его выдают после регистрации на портале (через egov). Без ключа модуль умеет
только искать наборы.
"""
from __future__ import annotations

import html
import json
import os
import re

import requests

BASE = "https://data.egov.kz"
HEADERS = {"User-Agent": "Mozilla/5.0 (kz-osint-sources)"}
TIMEOUT = 30
LEGAL_ENTITIES = "gbd_ul"


def _key(api_key: str | None) -> str:
    k = api_key or os.environ.get("DATA_EGOV_API_KEY")
    if not k:
        raise RuntimeError(
            "Нужен ключ API data.egov.kz: передайте api_key или задайте DATA_EGOV_API_KEY"
        )
    return k


def find_datasets(text: str, lang: str = "ru") -> list[dict]:
    """Поиск наборов данных по словам. Без ключа.
    Запрос: GET /datasets/search?text=<слова>&lang=ru
    Ответ: HTML, наборы в ссылках /datasets/view?index=<код набора>."""
    r = requests.get(f"{BASE}/datasets/search", params={"text": text, "lang": lang},
                     headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    out, seen = [], set()
    for m in re.finditer(r'<a[^>]+href="(/datasets/view\?index=([^"&]+)[^"]*)"[^>]*>(.*?)</a>', r.text, re.S):
        index = html.unescape(m.group(2))
        title = html.unescape(re.sub(r"<[^>]+>", "", m.group(3))).strip()
        if not title or index in seen:
            continue
        seen.add(index)
        out.append({"index": index, "title": title, "url": BASE + html.unescape(m.group(1))})
    return out


def get_mapping(dataset: str, version: str | None = None, api_key: str | None = None) -> dict:
    """Поля набора и их типы. GET /api/v4/mapping/<набор>[/<версия>]?apiKey=..."""
    path = f"/api/v4/mapping/{dataset}" + (f"/{version}" if version else "")
    r = requests.get(BASE + path, params={"apiKey": _key(api_key)}, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    return r.json()


def query_dataset(dataset: str, query: dict | None = None, version: str = "v1",
                  size: int = 20, offset: int = 0, api_key: str | None = None) -> list[dict]:
    """Запрос к набору в синтаксисе Elasticsearch, как в документации портала:
    GET /api/v4/<набор>/<версия>?apiKey=..&source={"size":20,"query":{...}}"""
    source = {"size": size, "from": offset}
    if query:
        source["query"] = query
    r = requests.get(
        f"{BASE}/api/v4/{dataset}/{version}",
        params={"apiKey": _key(api_key), "source": json.dumps(source, ensure_ascii=False)},
        headers=HEADERS, timeout=TIMEOUT,
    )
    r.raise_for_status()
    return r.json()


def _fields(dataset: str, version: str, api_key: str | None) -> list[str]:
    m = get_mapping(dataset, version, api_key)
    try:
        return list(m[dataset]["mappings"][version]["properties"].keys())
    except (KeyError, TypeError):
        return []


def find_company(bin_or_name: str, api_key: str | None = None, version: str = "v1",
                 size: int = 10) -> list[dict]:
    """Юрлицо по БИН или названию в наборе gbd_ul.

    Точные имена полей набора не проверены (без ключа mapping не отдается),
    поэтому функция сначала читает mapping и берет поле с "bin" в имени для
    БИН, а для названия ищет по всем полям (_all) с нечетким совпадением.
    """
    q = bin_or_name.strip()
    if re.fullmatch(r"\d{12}", q):
        fields = _fields(LEGAL_ENTITIES, version, api_key)
        bin_field = next((f for f in fields if "bin" in f.lower()), "bin")
        query = {"bool": {"must": [{"match": {bin_field: q}}]}}
    else:
        query = {"match": {"_all": {"query": q, "operator": "and"}}}
    return query_dataset(LEGAL_ENTITIES, query, version=version, size=size, api_key=api_key)


if __name__ == "__main__":
    print(json.dumps(find_datasets("юридические лица")[:10], ensure_ascii=False, indent=1))
