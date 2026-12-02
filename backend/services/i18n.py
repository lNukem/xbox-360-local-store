"""Серверная локализация сообщений, которые видит пользователь в UI.

Язык берётся из настроек (config.json, поле language) — то же значение,
что выбрано во фронтенде. Словари лежат в backend/locales/<код>.json;
наборы ключей во всех файлах совпадают, отсутствующий ключ берётся
из русской локали.
"""
from __future__ import annotations

import json
from pathlib import Path

LOCALES_DIR = Path(__file__).resolve().parent.parent / "locales"
DEFAULT_LANG = "ru"

_dicts: dict[str, dict[str, str]] = {}


def _lang() -> str:
    """Текущий язык интерфейса из настроек; при ошибке — русский."""
    try:
        from backend.config import load_settings

        return load_settings().language
    except Exception:  # noqa: BLE001 — локализация не должна ничего ронять
        return DEFAULT_LANG


def _dict(lang: str) -> dict[str, str]:
    if lang not in _dicts:
        try:
            _dicts[lang] = json.loads(
                (LOCALES_DIR / f"{lang}.json").read_text(encoding="utf-8")
            )
        except (OSError, json.JSONDecodeError):
            _dicts[lang] = {}
    return _dicts[lang]


def tr(key: str, **params: object) -> str:
    """Переводит ключ на текущий язык и подставляет параметры."""
    template = (
        _dict(_lang()).get(key)
        or _dict(DEFAULT_LANG).get(key)
        or key
    )
    try:
        return template.format(**params)
    except (KeyError, IndexError, ValueError):
        return template
