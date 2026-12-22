# Статистический бенчмарк kz-osint-sources

Воспроизводимый набор из **20 бытовых запросов** по 7 доменам открытых данных Казахстана (без упоминания MCP, API или имен инструментов в промптах) с автоматической проверкой по свежим эталонам и статистическими тестами значимости.

## Состав набора (`tasks.json`)

- **law (3):** приказы Минздрава (`prikrep.txt`, `medosmotr.txt`), Закон об ИИ.
- **companies (3):** тикеры KASE (`KZTK`, `HSBK`), годовая отчетность в ДФО.
- **procurement (3):** счетчик договоров заказчика, свежий договор поставщика с PDF, реестр недобросовестных поставщиков.
- **land (3):** бытовой адрес в Астане (`Астана Достык 11`), координаты в Алматы (`43.2382, 76.9455`), адрес в Алматы.
- **stats (3):** население РК и топ-3 региона, годовая инфляция, безработица.
- **economy (3):** базовая ставка и коридор НБРК, курс USD/KZT, аналитика Krisha.kz по Алматы.
- **whois (2):** домены `egov.kz` и `kase.kz`.

## Запуск

```bash
# Базовое A/B-сравнение: Luna (low) с MCP против Luna (low) только с веб-поиском (20 пар задач)
python benchmarks/kz_osint_bench.py --arms codex_mcp_low,codex_web_low --repeats 1

# Усиленный научный прогон по всем 3 платформам (3 повтора = 60 пар на режим, параллельно)
python benchmarks/kz_osint_bench.py --arms codex_mcp_low,codex_web_low,claude_sonnet_mcp_low,claude_sonnet_web_low,agy_helium_mcp_low,agy_helium_web_low --repeats 3 --parallel-arms --out benchmarks/runs/ab_60

# Сравнение с Grok CLI
python benchmarks/kz_osint_bench.py --arms codex_mcp_low,claude_sonnet_mcp_low,agy_helium_mcp_low,grok_mcp,codex_web_low --repeats 3 --parallel-arms

# Повторный расчет статистики по готовым сырым результатам
python benchmarks/kz_osint_bench.py --analyze benchmarks/runs/ab_60/raw_results.json
```

## Что считается в отчете (`report.md`, `report.json`, `results.csv`)

- Доля точных ответов и **95% доверительный интервал Вилсона**.
- **Точный двусторонний парный тест МакНемара (`p-value`)** по разнице точности между режимами на одинаковых задачах.
- **Парный перестановочный тест (10 000 перестановок, `p-value`)** по разнице времени ответа.
- Медиана и среднее времени ответа, среднее число вызовов MCP и веб-поиска, разбивка по 7 доменам.
