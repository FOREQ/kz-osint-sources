"""elicense.kz: поиск разрешений и уведомлений (лицензий) по БИН или номеру.

Проверено 18.12.2026 из браузера: форма быстрого поиска
(/LicensingContent/SimpleSearchLicense) отправляется GET-запросом, но
обязательно поле Captcha (BotDetect, картинка с символами). Открытого API
не нашли. Поэтому источник доступен только через браузер, функция ниже
не ищет сама, а дает готовую ссылку и описание формы.

Поля формы: IinBinEquality, IinBinStr (ИИН/БИН), NumberNikadUinrdEquality,
NumberNikadUinrdStr (номер), DateIssueEquality, DateIssueStr (дата выдачи),
SearchID, служебные поля BotDetect (LBD_VCID_..., LBD_BackWorkaround_...)
и Captcha.
"""
from __future__ import annotations

SEARCH_URL = "https://elicense.kz/LicensingContent/SimpleSearchLicense"


def find_licenses(bin_: str) -> dict:
    """Без браузера не работает: поиск закрыт капчей. Возвращает инструкцию."""
    return {
        "browser_only": True,
        "reason": "Форма поиска требует ввод капчи (BotDetect), открытого API нет",
        "open": SEARCH_URL,
        "steps": [
            "Открыть страницу поиска",
            f"В поле ИИН/БИН ввести {bin_.strip()}",
            "Ввести символы с картинки и нажать Поиск",
        ],
    }
