"""i18n helper: loads locale JSON files and provides t() translation function."""

import json
from pathlib import Path
from typing import Optional

_LOCALES: dict[str, dict[str, str]] = {}
_LOCALE_DIR = Path(__file__).parent


def _load_locale(locale: str) -> dict[str, str]:
    if locale not in _LOCALES:
        path = _LOCALE_DIR / f"{locale}.json"
        fallback = _LOCALE_DIR / "en.json"
        if path.exists():
            with open(path, encoding="utf-8") as f:
                _LOCALES[locale] = json.load(f)
        elif fallback.exists():
            with open(fallback, encoding="utf-8") as f:
                _LOCALES[locale] = json.load(f)
        else:
            _LOCALES[locale] = {}
    return _LOCALES[locale]


def t(key: str, locale: Optional[str] = None, **kwargs: str) -> str:
    """Return translated string for key, formatted with kwargs."""
    from app.config import settings

    loc = locale or settings.default_locale
    strings = _load_locale(loc)

    # Fallback to English
    if key not in strings and loc != "en":
        strings = _load_locale("en")

    text = strings.get(key, key)
    if kwargs:
        try:
            text = text.format(**kwargs)
        except KeyError:
            pass
    return text
