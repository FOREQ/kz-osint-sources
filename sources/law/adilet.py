"""adilet.zan.kz: ссылки на НПА и переход от номера adilet к zan.gov.kz.

Что проверено 18.12.2026: в браузере adilet.zan.kz не
открылся, браузер показал ошибку сертификата (ERR_CERT_AUTHORITY_INVALID,
сайт подписан национальным удостоверяющим центром, которого нет в списке
доверенных у этого браузера). Предупреждение мы не обходили, поэтому разметку
поиска adilet не разбирали.

Тексты и карточки тех же актов отдает zan.gov.kz (см. zan_gov_kz.py). Номер
adilet там лежит в поле ngr карточки, но искать по нему API не умеет. Поэтому
переход сделан так: ищем по словам из названия, открываем найденные карточки
и сверяем ngr.
"""
from __future__ import annotations

import re

from zan_gov_kz import get_npa, search_npa

ADILET = "https://adilet.zan.kz"

# Формат номера: буква вида акта + 2 цифры года + 8 цифр, например
# Z2600000320 (закон 2026 года № 320), V2000021642 (приказ, рег. № 21642),
# P1500000234 (постановление Правительства)
NGR_RE = re.compile(r"^[A-Z]\d{10}$")


def adilet_url(adilet_number: str, lang: str = "rus") -> str:
    """Ссылка на акт на adilet: https://adilet.zan.kz/<rus|kaz>/docs/<номер>"""
    return f"{ADILET}/{lang}/docs/{adilet_number}"


def parse_adilet_number(value: str) -> dict:
    """Разбирает номер или ссылку adilet: вид акта (первая буква), год, номер."""
    m = re.search(r"([A-Z]\d{10})", value)
    if not m:
        raise ValueError("Не похоже на номер adilet: " + value)
    n = m.group(1)
    return {"adilet_number": n, "letter": n[0], "year": 2000 + int(n[1:3]),
            "number": int(n[3:])}


def find_zan_id(adilet_number: str, title_words: str, max_candidates: int = 10) -> dict | None:
    """Находит карточку zan.gov.kz для номера adilet.
    title_words: 2-4 характерных слова из названия акта.
    Возвращает get_npa() первой карточки, у которой ngr совпал, или None."""
    num = parse_adilet_number(adilet_number)["adilet_number"]
    found = search_npa(title_words, limit=max_candidates)
    for it in found["items"]:
        card = get_npa(it["zan_id"])
        if card.get("adilet_number") == num:
            return card
    return None


TOOLS = [adilet_url, parse_adilet_number, find_zan_id]
