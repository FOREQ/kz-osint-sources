"""Потокобезопасный пул HTTP keep-alive соединений (requests.Session) для модулей sources/.

Экономит 150-300 мс на повторных запросах к одному хосту за счет переиспользования TCP/TLS.
Сессии создаются лениво per-thread (после truststore.inject_into_ssl, без замедления импорта).
Если в модульном тесте подменен requests.get/post/head/request, прозрачно делегирует в него.
"""
from __future__ import annotations

import threading
import weakref
from http.cookiejar import DefaultCookiePolicy
from typing import Any

import requests
from requests.adapters import HTTPAdapter

_ORIG_GET = requests.get
_ORIG_POST = requests.post
_ORIG_HEAD = requests.head
_ORIG_REQUEST = requests.request
_ORIG_BY_METHOD = {
    "get": _ORIG_GET,
    "post": _ORIG_POST,
    "head": _ORIG_HEAD,
    "request": _ORIG_REQUEST,
}

_TLS = threading.local()


def is_mocked(requests_mod: Any = requests, method: str = "get") -> bool:
    """Возвращает True, если requests.<method> подменен (например в unittest.mock)."""
    m = method.lower()
    fn = getattr(requests_mod, m, None)
    orig = _ORIG_BY_METHOD.get(m)
    return fn is not None and orig is not None and fn is not orig


def get_session() -> requests.Session:
    """Возвращает per-thread requests.Session с пулом keep-alive (pool_maxsize=16),
    отключенным хранением cookie (stateless) и автоматическим закрытием сокетов при сборке."""
    sess = getattr(_TLS, "session", None)
    if sess is None:
        sess = requests.Session()
        # Отключаем накопление Set-Cookie между независимыми запросами к госсайтам.
        sess.cookies.set_policy(DefaultCookiePolicy(allowed_domains=[]))
        adapter = HTTPAdapter(pool_connections=16, pool_maxsize=16)
        sess.mount("https://", adapter)
        sess.mount("http://", adapter)
        weakref.finalize(sess, adapter.close)
        _TLS.session = sess
    return sess


def request(
    method: str,
    url: str,
    *,
    timeout: float | tuple[float, float] = 30,
    requests_mod: Any = requests,
    **kwargs: Any,
) -> requests.Response:
    """Выполняет HTTP-запрос с переиспользованием соединений (или через mock в тестах)."""
    if timeout is None:
        raise ValueError("Параметр timeout не может быть None")
    m = method.lower()
    if is_mocked(requests_mod, m):
        return getattr(requests_mod, m)(url, timeout=timeout, **kwargs)
    if is_mocked(requests_mod, "request"):
        return requests_mod.request(method.upper(), url, timeout=timeout, **kwargs)
    return get_session().request(method.upper(), url, timeout=timeout, **kwargs)


def get(
    url: str,
    *,
    timeout: float | tuple[float, float] = 30,
    requests_mod: Any = requests,
    **kwargs: Any,
) -> requests.Response:
    return request("GET", url, timeout=timeout, requests_mod=requests_mod, **kwargs)


def post(
    url: str,
    *,
    timeout: float | tuple[float, float] = 30,
    requests_mod: Any = requests,
    **kwargs: Any,
) -> requests.Response:
    return request("POST", url, timeout=timeout, requests_mod=requests_mod, **kwargs)


def head(
    url: str,
    *,
    timeout: float | tuple[float, float] = 30,
    requests_mod: Any = requests,
    **kwargs: Any,
) -> requests.Response:
    return request("HEAD", url, timeout=timeout, requests_mod=requests_mod, **kwargs)
