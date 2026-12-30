# Статистический бенчмарк kz-osint-sources

Воспроизводимый набор из **28 бытовых запросов** (`20 core + 8 extended`) по **8 доменам** открытых данных Казахстана (без упоминания MCP, API или имен инструментов в промптах) с автоматической проверкой по свежим эталонам, статистическими тестами значимости и режимом **Blinded Skill A/B Eval**.

## Состав набора (`tasks.json`)

### Базовый набор (`--suite core`, 20 задач по 7 доменам)

- **law (3):** приказы Минздрава (`prikrep.txt`, `medosmotr.txt`), Закон об ИИ.
- **companies (3):** тикеры KASE (`KZTK`, `HSBK`), годовая отчетность в ДФО.
- **procurement (3):** счетчик договоров заказчика, свежий договор поставщика с PDF, реестр недобросовестных поставщиков.
- **land (3):** бытовой адрес в Астане (`Астана Достык 11`), координаты в Алматы (`43.2382, 76.9455`), адрес в Алматы.
- **stats (3):** население РК и топ-3 региона, годовая инфляция, безработица.
- **economy (3):** базовая ставка и коридор НБРК, курс USD/KZT, аналитика Krisha.kz по Алматы.
- **whois (2):** домены `egov.kz` и `kase.kz`.

### Расширенный набор (`--suite extended`, 8 задач на новые модули)

- **developers (2):** ЖК FORTIS в Астане (`homeportal.kz`), республиканский реестр недобросовестных застройщиков ст. 12-1 (`developers_kz`).
- **companies (3):** открытая проверка БИН и фиктивных сделок КГД (`kgd`), госучастие и ОГУ в Реестре госимущества (`eqazyna`), реестр МФЦА (`aifc_aix`).
- **law (1):** slug и БИН Минфина на едином портале госорганов (`gov_kz`).
- **economy (1):** вакансии программистов и медианная зарплата в Астане (`enbek`).
- **stats (1):** дата последнего среза СБР и 9-значный код КАТО Астаны (`stat_juridical`).

Для полного прогона всех 28 задач используйте `--suite all`.

## Запуск

```bash
# Базовое A/B-сравнение (20 core задач): Luna (low) с MCP против только веб-поиска
python benchmarks/kz_osint_bench.py --arms codex_mcp_low,codex_web_low --repeats 1

# Полный прогон всех 28 задач (core + extended)
python benchmarks/kz_osint_bench.py --suite all --arms agy_helium_mcp_low,agy_helium_web_low --repeats 1

# Полный симметричный прогон 4 модели x 2 режима (8 веток, 3 повтора = 60 прогонов на ветку)
python benchmarks/kz_osint_bench.py --suite core --arms codex_mcp_low,codex_web_low,claude_sonnet_mcp_low,claude_sonnet_web_low,agy_helium_mcp_low,agy_helium_web_low,grok_mcp_low,grok_web_low --repeats 3 --parallel-arms --out benchmarks/runs/ab_4x2_r3

# Повторный расчет статистики по готовым сырым результатам
python benchmarks/kz_osint_bench.py --analyze benchmarks/runs/ab_60/raw_results.json
```

## Blinded Skill A/B Eval (SHIP / DROP gate для правок SKILL.md)

Режим `--skill-eval` сравнивает baseline (`--skill-a`) против кандидата (`--skill-b`) на одной и той же базовой MCP-ветке со случайным чередованием порядка A/B в каждой паре (interleaved A/B, воспроизводимо по `--seed`) и ослеплением логов (`blind_key.json`). Поддерживаются локальные файлы, `none` (замер чистого эффекта скилла) и git-ревизии `git:<rev>:<path>`:

```bash
# Сравнить предыдущую версию SKILL.md против текущей правки
python benchmarks/kz_osint_bench.py --skill-eval \
  --base-arm agy_helium_mcp_low \
  --skill-a git:HEAD~1:skills/kz-factcheck/SKILL.md \
  --skill-b skills/kz-factcheck/SKILL.md \
  --suite all --repeats 2 --skill-eval-gate

# Сравнить режимы MCP compact против minimal на том же скилле
python benchmarks/kz_osint_bench.py --skill-eval \
  --base-arm agy_helium_mcp_low \
  --skill-a skills/kz-factcheck/SKILL.md --mcp-mode-a compact \
  --skill-b skills/kz-factcheck/SKILL.md --mcp-mode-b minimal \
  --suite extended --repeats 1
```

Автоматический вердикт в `report.md` и `report.json`:
- **SHIP:** значимый прирост точности (`p < 0.05`), либо значимое ускорение без потери точности, либо сокращение размера скилла без потери точности.
- **DROP:** регрессия точности (`p < 0.05` или `<= -5 п.п.`), либо нулевой эффект (`zero lift`) при раздувании скилла. С флагом `--skill-eval-gate` завершается с кодом `2`.
- **INCONCLUSIVE:** недостаточно статистической мощности для решения (нужно больше повторов или задач).

## Опубликованные результаты

- **2026-12-22 (480 прогонов: 4 семейства моделей x 2 режима x 20 задач x 3 повтора):** [отчет `report.md`](results/2026-12-22/report.md) | [JSON](results/2026-12-22/report.json) | [CSV](results/2026-12-22/results.csv) | [эталоны](results/2026-12-22/references.json) | [версии CLI](results/2026-12-22/metadata.json)
  - Сводно по 4 моделям (`low`): **MCP `kz-osint` 234/240 (97.5%)** против **веб-поиска 159/240 (66.2%)** (+31.2 п.п., парный перестановочный тест по 20 задачам `p = 0.0034`). Индивидуально на уровне 20 задач прирост значим у 3 из 4 семейств (`Claude Sonnet`, `Grok`, `Gemini Helium`); у `Codex` (+21.7 п.п.) порог `p < 0.05` на уровне 20 задач не достигнут (`p = 0.1152`).
  - На кадастре ЕГКН (`land`): **97.2% против 0.0%**; на госзакупках (`procurement`): **100.0% против 22.2%**; на скачивании НПА (`law`): **100.0% против 75.0%**.

## Что считается в отчете (`report.md`, `report.json`, `results.csv`)

- Доля точных ответов, **95% ДИ Вилсона** (по прогонам) и **95% кластерный бутстрэп-ДИ** (по независимым задачам).
- **Парный перестановочный тест** и **точный двусторонний парный тест МакНемара (`p-value`)** на уровне независимых задач (и дополнительно на уровне прогонов).
- Медиана и среднее времени ответа, среднее число вызовов MCP и веб-поиска, разбивка по доменам, вердикт Blinded Skill A/B Eval и раздел ограничений (Threats to Validity).
