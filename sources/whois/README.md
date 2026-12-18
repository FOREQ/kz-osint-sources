# WHOIS доменов .kz

Четыре источника, все без входа и без капчи. Браузер для них не нужен.
Проверка на egov.kz и gov.kz из браузера 18.12.2026. Перед первым использованием запустить
каждый файл напрямую и сверить с примером ниже.

Зависимости: `requests`, `beautifulsoup4`.

## nic_kz.py: реестр KazNIC (официальный источник)

| Функция | Запрос |
|---|---|
| `whois_kz(domain)` | `GET https://nic.kz/ru/whois?query=<домен>`, текст в `div.article pre` |
| `rdap_kz(domain)`, `rdap_summary(data)` | `GET https://rdap.nic.kz/domain/<домен>` (JSON, 404 если домена нет) |
| `whois_port43(domain)` | TCP 43, `whois.nic.kz`, запрос `<домен>\r\n` |
| `new_domains()` | главная nic.kz, блок "10 новых доменов" (ссылки `whois?query=`) |
| `parse_whois_text(text)` | разбор текста вида `Domain Name....: egov.kz` |

- Порт 43: адрес `whois.nic.kz` указан самим реестром в поле `port43` ответа RDAP, а сайт whois.kz показывает именно текст этого сервера. Напрямую не проверен: браузер не открывает TCP. Проверить первым делом.
- RDAP удобнее HTML: даты в ISO, статус, NS, регистрант и регистратор отдельными полями.
- `new_domains()` можно использовать для наблюдения за новыми регистрациями.
- Пример (gov.kz): регистрант National Information Technologies, создан 1998-11-10, истекает 2031-01-01. egov.kz создан 2007-12-05.

## ps_kz.py: PS.kz

| Функция | Запрос |
|---|---|
| `whois_ps(domain)` | `POST https://console.ps.kz/domains/graphql?opname=W`, JSON `{"operationName":"W","query":...,"variables":{"d":"<домен>"}}` |

- Публичное поле `whoisNew(domain)`. Старое поле `whois(domain)` требует входа (401), его не трогаем.
- Схема открыта (introspection), можно добавить поля admin, tech, billing, transferredAt, rawData.
- Домен второго уровня зоны (gov.kz) дает ошибку "Invalid domain name".
- Пример (egov.kz): создан 2007-12-05, истекает 2027-12-05, NS ns1, ns3, ns4.nitec.kz, статус clientRenewProhibited.

## hoster_kz.py: Hoster.kz

| Функция | Запрос |
|---|---|
| `whois_hoster(domain)` | только через браузер: возвращает ссылку `https://hoster.kz/whois/?domain=<домен>` и шаги |

- Только через браузер. При локальном прогоне 18.12.2026 сайт ответил 403 с текстом «Автоматический доступ к публичной странице WHOIS запрещен». Функция запрос не делает.
- Автоматически те же данные реестра .kz отдают nic (`nic_kz.py`), ps (`ps_kz.py`) и whois.kz (`whois_kz.py`).
- Пример (egov.kz): "Занят и оплачен до 05.12.2027", "Зарегистрирован 05.12.2007".

## whois_kz.py: whois.kz

| Функция | Запрос |
|---|---|
| `whois_whoiskz(domain)` | `GET https://whois.kz/whois/<домен>`, первый `<pre>` |

- В `<pre>` сырой ответ сервера KazNIC (как с порта 43). Разбор общий с `nic_kz.parse_whois_text`.
- POST `https://whois.kz/whois/bool` на странице проверяет соседние домены, для WHOIS не нужен.

## Что выбрать

Основной: `nic_kz.rdap_kz` (официально, JSON). Запасные: `nic_kz.whois_kz`, `whois_kz.whois_whoiskz`. PS.kz и Hoster.kz дают то же самое через регистраторов, полезны как сверка и если реестр недоступен.

## Что только через браузер

Ничего. Не проверен только порт 43 (см. выше).
