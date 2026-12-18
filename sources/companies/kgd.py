"""КГД МФ РК: поиск налогоплательщика (юрлицо по БИН и названию).

Что проверено 18.12.2026 из браузера:
- форма на kgd.gov.kz/ru/pages/info-services/find-taxpayer закрыта reCAPTCHA,
  без браузера ее не пройти;
- у КГД есть официальный API того же сервиса, описание на
  kgd.gov.kz/ru/pages/api-services/find-taxpayer. Нужен токен в заголовке
  X-Portal-Token. Токен выдают по заявке: кнопка "Создать обращение" на той
  же странице.

Запрос ниже взят из описания КГД, сам вызов не проверен: токена нет.
В описании адрес дан как "[portal-host]/services/isnaportalsync/public/taxpayer-data",
хост не указан. По умолчанию подставлен https://kgd.gov.kz, его можно
заменить переменной KGD_PORTAL_HOST.
"""
from __future__ import annotations

import os

import requests

PATH = "/services/isnaportalsync/public/taxpayer-data"
TIMEOUT = 30


def _host() -> str:
    return os.environ.get("KGD_PORTAL_HOST", "https://kgd.gov.kz").rstrip("/")


def _token(token: str | None) -> str:
    t = token or os.environ.get("KGD_PORTAL_TOKEN")
    if not t:
        raise RuntimeError(
            "Нужен токен КГД (X-Portal-Token): передайте token или задайте KGD_PORTAL_TOKEN. "
            "Без токена поиск возможен только вручную в браузере (форма с капчей)."
        )
    return t


def find_taxpayer(bin_: str, name: str | None = None, nonresident: bool = False,
                  token: str | None = None) -> list[dict]:
    """Юрлицо по БИН (и по желанию названию).

    GET <host>/services/isnaportalsync/public/taxpayer-data
        ?taxpayerCode=<БИН>&taxpayerType=UL|UL_NR&name=<название>
    Заголовок: X-Portal-Token: <токен>
    Ответ: {"taxpayerPortalSearchResponses": [{code, taxpayerType,
    registrationType {code, ru, kk, en}, beginDate, endDate, endReasonCode,
    additionalInfo, taxOrg, messageResult, errorMessage}]}

    Только юрлица: поиск ИП и частной практики идет по ИИН, его здесь не делаем.
    """
    params = {"taxpayerCode": bin_.strip(), "taxpayerType": "UL_NR" if nonresident else "UL"}
    if name:
        params["name"] = name
    r = requests.get(
        _host() + PATH, params=params,
        headers={"X-Portal-Token": _token(token), "Accept": "application/json"},
        timeout=TIMEOUT,
    )
    r.raise_for_status()
    return r.json().get("taxpayerPortalSearchResponses", [])


MANUAL_URL = "https://kgd.gov.kz/ru/pages/info-services/find-taxpayer"
