# Земля (sources/land)

## egkn_gov4c.py: публичная кадастровая карта ЕГКН (map.gov4c.kz/egkn)

Что ищет: земельный участок по кадастровому номеру, по РКА или по адресу; участки в точке (широта, долгота). Вход не нужен.

| Функция | Запрос |
|---|---|
| `search(text, limit, offset, district_code, region_code)` | сессия карты, затем `GET .../map/search?searchText=<текст>&offset=0&limit=10&lang=ru&layers=` |
| `get_parcel(cadastral_number)` | то же, по номеру из 11 цифр (район из номера) |
| `parcels_at(lat, lon, district_code, region_code)` | перевод в EPSG:10946, затем `GET /egkn/rest/map/get?x=<X>&y=<Y>&layers=uk,lands&lang=ru` |
| `parcels_at_xy(x, y, district_code, region_code)` | то же сразу в координатах карты |
| `list_districts()` | `GET /egkn/rest/map/districts?lang=ru` |
| `wms_map_url(bbox, district_id)` | ссылка на картинку слоя участков (GeoServer WMS) |

Сессия, которую делает страница (проверено 18.12.2026 из браузера и из Python с UA модуля):

1. `GET https://map.gov4c.kz/egkn/` - без этой страницы nginx дает 403 на PUT и search;
2. `POST /egkn/rest/cabinet/login` с телом `{}` (анонимный гость, cookie `JSESSIONID` и `MAP_SESSION_ID`);
3. `PUT /egkn/rest/map/district?code=<код района>&srs=<srs>` (Есиль: `code=320`, `srs=10946`).

Без PUT поиск отвечает пустым `{}`. С чужим районом - `count: 0`. Кадастровый номер из 11 цифр сам несет регион и район (`21320072619` -> 21 и 320), `get_parcel` ставит район сам. Для адреса, РКА и точки нужны `district_code` и `region_code`. User-Agent не подменяли. Пустой `{}` без района - `BrowserRequired` (данных нет, это не "участка нет"). Пустой список после выбранного района - участок в этом районе не найден. Контрольный пример ниже только для проверки модуля, не ответ пользователю. `list_districts` работает без сессии. На Windows нужен `truststore` (цепочка Sectigo не проходит через certifi), он подключается в `mcp/server.py`.

Проекция карты EPSG:10946: `+proj=tmerc +lat_0=0 +lon_0=69 +k=1 +x_0=12500000 +y_0=0 +ellps=GRS80 +towgs84=0,0,0,0,0,0,0 +units=m +no_defs`. Для `parcels_at` нужен `pyproj`. Байтерек (51.1283, 71.4305) переходит в (12670133.69, 5669169.24).

Проверка 18.12.2026:
- `21320072619` нашелся; РКА `0201300081181903` нашелся; адрес «ул. Достық, зд. 11» дал 1 участок, «Достық» дал 190;
- номер с дефисами `21-320-072-619` модуль сводит к цифрам и находит; неполный номер сайт не находит;
- точка 12669950.69, 5669069.24 вернула тот же участок.

Пример ответа (сокращено):
```json
{
  "id": "lands21320.7707378",
  "properties": {
    "kad_nomer": "21320072619",
    "rka": "0201300081181903",
    "address_ru": "г. Астана, р-н Есиль, ул. Достық, зд. 11",
    "category_id": "02",
    "right_type_id": "05",
    "tsn_ru": "эксплуатация здания Национальной библиотеки Республики Казахстан",
    "squ": 8190,
    "cost": 109467536,
    "district_id": 254,
    "buildings": []
  }
}
```
Геометрия (по желанию, `geometry=True`) приходит как WKT MULTIPOLYGON в EPSG:10946.

Ограничения:
- WFS GeoServer (`/geoserver/egkn/wfs`, `/geoserver/ows`) закрыт, 403; выгрузки слоев целиком нет;
- в интерфейсе участки рисуются после выбора региона и района; REST то же: сначала PUT района, потом search/get;
- поля `cuser` и `uuser` (сотрудники, вносившие запись) модуль убирает;
- запросы взяты из браузера, перед первым использованием прогнать локально.

## aisgzk.py: карта АИС ГЗК (aisgzk.kz/aisgzk/ru/content/maps)

Что ищет: участок по кадастровому номеру через ArcGIS MapServer за прокси сайта.

- `service_layers(service)`: список слоев, работает: `GET /aisgzk/Proxy/aisgzkZem2/MapServer?f=json&dpi=96&transparent=true&format=png8`. Без `dpi`, `transparent`, `format` прокси отвечает 404.
- `layer_for_district(region, district)`: слой района по имени `U_<регион>_<район>` (например 261 = `U_21_320`, Астана, Есиль).
- `get_parcel(cadastral_number)`: тот же запрос, что шлет сайт: `GET /aisgzk/Proxy/aisgzkZem2/MapServer/find?f=json&searchText=<номер>&contains=false&returnGeometry=true&layers=<слой>&searchFields=KAD_NOMER&sr=3857`.

Сервисы: `aisgzkZem2` (участки, 267 слоев), `aisgzkZemPnt2` (точки участков), `aisgzkEZKK` (адресный регистр: населенный пункт, массив, геоним, недвижимость).

Статус на 18.12.2026: поиск не работает и на самом сайте. `find`, `query`, `identify`, `export` отвечают 404, карта крутится без результата. Модуль при 404 выдает понятную ошибку. Рабочий источник по участкам сейчас ЕГКН.
