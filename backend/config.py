"""Загрузка и сохранение настроек.

Приоритет: переменные окружения > config.json > значения по умолчанию.
Пароль FTP по требованиям безопасности задаётся через переменную окружения
FTP_PASSWORD и в логи не выводится.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from .models import Settings, SettingsUpdate

logger = logging.getLogger(__name__)

CONFIG_DIR = Path(os.environ.get("CONFIG_DIR", "config"))
CONFIG_FILE = CONFIG_DIR / "config.json"

# Соответствие переменных окружения полям настроек
_ENV_MAP = {
    "CONSOLE_HOST": "console_host",
    "CONSOLE_FTP_PORT": "console_ftp_port",
    "FTP_USER": "ftp_user",
    "FTP_PASSWORD": "ftp_password",
    "GAMES_PATH": "games_path",
    "CONSOLE_GAMES_PATH": "console_games_path",
    "TEMP_PATH": "temp_path",
    "THEGAMESDB_API_KEY": "thegamesdb_api_key",
}


def load_settings() -> Settings:
    """Читает config.json (если есть) и накладывает переменные окружения."""
    data: dict = {}
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            logger.error("Не удалось прочитать %s: %s", CONFIG_FILE, exc)

    for env_name, field in _ENV_MAP.items():
        value = os.environ.get(env_name)
        if value is not None and value != "":
            if field == "console_ftp_port":
                try:
                    value = int(value)
                except ValueError:
                    logger.warning("Некорректное значение %s=%r, игнорирую", env_name, value)
                    continue
            data[field] = value

    return Settings(**data)


def save_settings(update: SettingsUpdate) -> Settings:
    """Применяет частичное обновление и перезаписывает config.json."""
    current = load_settings()
    patch = update.model_dump(exclude_none=True)
    # Пустой или замаскированный пароль означает «оставить как есть»
    for field in ("ftp_password", "webui_password"):
        if patch.get(field) in ("", "********"):
            del patch[field]

    merged = current.model_dump()
    merged.update(patch)

    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(
        json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    logger.info("Настройки сохранены в %s", CONFIG_FILE)
    return Settings(**merged)
