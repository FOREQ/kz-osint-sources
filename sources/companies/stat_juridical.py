"""Бизнес-регистр юридических лиц БНС РК (stat.gov.kz): справка по БИН и справочники СБР.

Что проверено 25.12.2026 живыми запросами:
- поиск юрлиц по БИН (stat.gov.kz/ru/juridical/by/bin/) и по ОКЭД (/ru/juridical/oked/)
  перенесен БНС РК в кабинет пользователя (/ru/cabinet/juridical/by/bin/), где требуется
  регистрация и авторизация;
- прежние открытые эндпоинты /api/juridical/counter/api/ и /api/juridical/gov/ возвращают
  HTTP 404 на stat.gov.kz и HTTP 403 на old.stat.gov.kz и api.stat.gov.kz;
- старые страницы /ru/search-by-bin/index.php возвращают HTTP 403.

Авторизацию модуль не обходит: get_company возвращает инструкцию для ручного просмотра
в браузере и список открытых альтернативных источников репозитория (dfo, zakup, data_egov).

Без входа и без капчи на stat.gov.kz продолжают работать справочные JSON API
Статистического бизнес-регистра:
- GET /api/rcut/<lang> (список ежемесячных срезов СБР);
- GET /api/klazz/213/<parent_id>/<lang> (классификатор КАТО: регионы, районы, населенные пункты).
"""
from __future__ import annotations

import re

import requests

BASE = "https://stat.gov.kz"
HEADERS = {"User-Agent": "Mozilla/5.0 (kz-osint-sources)", "Accept-Language": "ru"}
TIMEOUT = 30

SEARCH_URL = BASE + "/ru/cabinet/juridical/by/bin/"
PUBLIC_NOTICE_URL = BASE + "/ru/juridical/by/bin/"
KATO_VERSION_ID = 213
KATO_KZ_ROOT_ID = 741880
LANGS = ("ru", "kk", "en")


class LayoutChanged(RuntimeError):
    """Ответ пришел, но его структура не совпадает с описанной. Сайт, скорее всего, поменялся."""


def _check_lang(lang: str) -> str:
    value = (lang or "ru").strip().lower()
    if value not in LANGS:
        raise ValueError(f"lang: одно из {LANGS} (получено {lang!r})")
    return value


def _check_bin(bin_number: str) -> str:
    value = re.sub(r"\s+", "", str(bin_number or ""))
    if not re.fullmatch(r"\d{12}", value):
        raise ValueError("БИН должен состоять ровно из 12 цифр")
    return value


def get_company(bin_number: str, lang: str = "ru") -> dict:
    """Справка по юридическому лицу по 12-значному БИН на stat.gov.kz (только через браузер).

    Публичный поиск по БИН и старый API /api/juridical/counter/api/ закрыты БНС РК:
    поиск перенесен в кабинет пользователя (/ru/cabinet/juridical/by/bin/) с авторизацией.
    Функция не обходит вход, а возвращает готовую ссылку, шаги для ручной проверки
    и альтернативные открытые инструменты репозитория.
    """
    clean_bin = _check_bin(bin_number)
    clean_lang = _check_lang(lang)
    prefix = "" if clean_lang == "kk" else f"/{clean_lang}"
    cabinet_url = f"{BASE}{prefix}/cabinet/juridical/by/bin/"
    notice_url = f"{BASE}{prefix}/juridical/by/bin/"
    return {
        "browser_only": True,
        "auth_required": True,
        "bin": clean_bin,
        "lang": clean_lang,
        "reason": (
            "Поиск юридических лиц по БИН на stat.gov.kz перенесен в кабинет пользователя "
            "и требует авторизации; прежний открытый API /api/juridical/counter/api/ "
            "отключен (HTTP 404/403)."
        ),
        "open": cabinet_url,
        "notice_url": notice_url,
        "steps": [
            f"Открыть {cabinet_url} в браузере",
            "Войти в кабинет пользователя stat.gov.kz",
            f"Ввести 12-значный БИН {clean_bin} в форму поиска юридического лица",
            "Просмотреть карточку юрлица: наименование, дату регистрации, ОКЭД, КРП, КАТО и юр. адрес",
        ],
        "instead": [
            "dfo_find_company",
            "dfo_get_financials",
            "zakup_search_organizations",
            "data_egov_find_company",
        ],
    }


def list_rcuts(lang: str = "ru", limit: int = 12) -> list[dict]:
    """Список доступных ежемесячных срезов Статистического бизнес-регистра (СБР).

    Запрос: GET https://stat.gov.kz/api/rcut/<lang> (открытый JSON без входа и капчи).
    lang: 'ru', 'kk' или 'en'. limit: сколько последних срезов вернуть (0 = все).
    Возвращает список словарей [{"id", "name"}], свежие сверху.
    """
    clean_lang = _check_lang(lang)
    url = f"{BASE}/api/rcut/{clean_lang}"
    r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    data = r.json()
    if not isinstance(data, list) or not data or not isinstance(data[0], dict) or "id" not in data[0]:
        raise LayoutChanged(f"{url}: ожидался непустой JSON-список срезов с полем id")
    out = [{"id": item.get("id"), "name": item.get("name")} for item in data]
    return out[:limit] if limit and limit > 0 else out


def get_kato(parent_id: int = KATO_KZ_ROOT_ID, lang: str = "ru") -> list[dict]:
    """Справочник КАТО (классификатор административно-территориальных объектов) из API БНС.

    Запрос: GET https://stat.gov.kz/api/klazz/213/<parent_id>/<lang> (без входа и капчи).
    parent_id: 741880 (по умолчанию) возвращает 21 регион Казахстана; 0 возвращает корень РК;
    для районов и населенных пунктов передайте item_id нужного региона.
    Возвращает список [{"item_id", "parent_id", "code", "name", "short_name", "level",
    "is_leaf", "begin_date"}].
    """
    clean_lang = _check_lang(lang)
    if not isinstance(parent_id, int) or parent_id < 0:
        raise ValueError("parent_id должен быть неотрицательным целым числом")
    url = f"{BASE}/api/klazz/{KATO_VERSION_ID}/{parent_id}/{clean_lang}"
    r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    data = r.json()
    if not isinstance(data, dict) or data.get("success") is not True or not isinstance(data.get("list"), list):
        raise LayoutChanged(f"{url}: неожиданный формат ответа классификатора КАТО")

    short_key = {"ru": "SHOTRNAME", "kk": "SHOTKNAME", "en": "SHORTENAME"}[clean_lang]
    items = []
    for row in data["list"]:
        attrs = row.get("attrs") if isinstance(row.get("attrs"), dict) else {}
        short_attr = attrs.get(short_key) if isinstance(attrs.get(short_key), dict) else {}
        items.append({
            "item_id": row.get("itemId"),
            "parent_id": row.get("parent"),
            "code": row.get("code"),
            "name": row.get("name"),
            "short_name": short_attr.get("val"),
            "level": row.get("level"),
            "is_leaf": bool(row.get("leaf")),
            "begin_date": (row.get("begDate") or "")[:10] or None,
        })
    return items


if __name__ == "__main__":
    import json

    sample_bins = ["990340006003", "941240000193", "000740000728"]
    out = {
        "company_checks": [get_company(b) for b in sample_bins],
        "latest_rcuts": list_rcuts(limit=3),
        "kato_regions_sample": get_kato(KATO_KZ_ROOT_ID)[:3],
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
