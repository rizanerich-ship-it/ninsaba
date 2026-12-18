"""Felületi szövegek: nyelvi fájlok (locales/*.json), új nyelv = új fájl."""
from __future__ import annotations

import json
from pathlib import Path

_LOCALES_DIR = Path(__file__).resolve().parent / "locales"
_CACHE: dict[str, dict[str, str]] = {}
_current_lang = "en"


def available_langs() -> list[str]:
    return sorted(p.stem for p in _LOCALES_DIR.glob("*.json"))


def load_lang(lang: str) -> dict[str, str]:
    if lang in _CACHE:
        return _CACHE[lang]
    data: dict[str, str] = {}
    path = _LOCALES_DIR / f"{lang}.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            data = {str(k): str(v) for k, v in raw.items()}
    except (OSError, json.JSONDecodeError):
        data = {}
    _CACHE[lang] = data
    return data


def set_lang(lang: str) -> str:
    """A felület nyelve (ismeretlen → angol). Visszaadja a beállított nyelvet."""
    global _current_lang
    langs = available_langs()
    _current_lang = lang if lang in langs else "en"
    load_lang(_current_lang)
    return _current_lang


def get_lang() -> str:
    return _current_lang


def t(key: str, **kwargs: object) -> str:
    """Fordítás: az aktuális nyelv → angol → a kulcs maga."""
    text = load_lang(_current_lang).get(key)
    if text is None:
        text = load_lang("en").get(key, key)
    if kwargs:
        try:
            text = text.format(**kwargs)
        except (KeyError, IndexError, ValueError):
            pass
    return text
