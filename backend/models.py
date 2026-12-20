"""Pydantic-модели данных приложения."""
from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field


class GameFormat(str, Enum):
    """Формат хранения игры на сервере."""

    ISO = "iso"  # требуется конвертация в GOD
    GOD = "god"  # уже сконвертированная GOD-папка
    FOLDER = "folder"  # распакованная игра (заливается как есть)


class GameMetadata(BaseModel):
    """Метаданные игры из game.yml или TheGamesDB."""

    name: str
    title_id: str | None = None  # hex вида 4E4D07FC — запасной источник TitleID
    release_date: str | None = None
    developer: str | None = None
    genre: str | None = None
    publisher: str | None = None
    age_rating: str | None = None
    description: str | None = None
    players: str | None = None
    # Языки игры из game.yml: {"text": "ru", "sound": "en"} — произвольные коды
    localization: dict[str, str] | None = None
    covers_path: str = "covers"  # относительно папки игры
    screenshots: list[str] = Field(default_factory=list)


class Game(BaseModel):
    """Игра в библиотеке на сервере."""

    id: str
    name: str
    path: str
    size: int = 0
    modified: datetime | None = None
    format: GameFormat = GameFormat.FOLDER
    installed: bool = False
    cover_url: str | None = None
    bg_url: str | None = None  # фоновый арт для страницы игры
    logo_url: str | None = None  # логотип для страницы игры
    metadata: GameMetadata | None = None


class InstalledGame(BaseModel):
    """Игра, установленная на консоли."""

    name: str
    path: str
    size: int = 0


class TaskStatus(str, Enum):
    """Статус фоновой задачи (установка/удаление)."""

    QUEUED = "queued"  # Ожидание
    CONVERTING = "converting"  # Конвертация
    UPLOADING = "uploading"  # Загрузка
    DELETING = "deleting"  # Удаление
    DONE = "done"  # Готово
    ERROR = "error"  # Ошибка


class TaskInfo(BaseModel):
    """Информация о фоновой задаче для фронтенда."""

    id: str
    game_id: str | None = None
    game_name: str
    kind: str  # install | delete | download | sync
    status: TaskStatus = TaskStatus.QUEUED
    progress: int = 0  # 0..100
    message: str = ""
    error: str | None = None
    result: dict | None = None  # доп. данные по завершении (напр. число DLC)


class Settings(BaseModel):
    """Настройки приложения (config.json + переменные окружения)."""

    console_host: str = "192.168.10.50"
    console_ftp_port: int = 21
    ftp_user: str = "xbox"
    ftp_password: str = "xbox"
    games_path: str = "/data/games"  # папка с играми на сервере
    console_games_path: str = "/Hdd1/Games"  # папка с играми на консоли
    temp_path: str = "/data/tmp"  # временные файлы (результаты конвертации)
    thegamesdb_api_key: str = ""
    library_view: str = "grid"  # grid | list — вид вкладки «Библиотека»
    console_view: str = "list"  # grid | list — вид вкладки «На консоли»
    language: str = "ru"  # ru | en — язык интерфейса
    setup_completed: bool = False  # пройден ли мастер первого запуска
    background: str = "default"  # default | alt | custom — фон интерфейса
    app_title_text: str = "Xbox 360 Local Store"  # текст в шапке
    # Учётные данные webUI Aurora (NOVA, порт 9999) — для свободного места
    webui_user: str = ""
    webui_password: str = ""
    aurora_data_path: str = "/Hdd1/Aurora/Data"  # папка Data дашборда Aurora


class SettingsUpdate(BaseModel):
    """Частичное обновление настроек (пустые поля не применяются)."""

    console_host: str | None = None
    console_ftp_port: int | None = None
    ftp_user: str | None = None
    ftp_password: str | None = None
    games_path: str | None = None
    console_games_path: str | None = None
    temp_path: str | None = None
    thegamesdb_api_key: str | None = None
    library_view: str | None = None
    console_view: str | None = None
    language: str | None = None
    setup_completed: bool | None = None
    background: str | None = None
    app_title_text: str | None = None
    webui_user: str | None = None
    webui_password: str | None = None
    aurora_data_path: str | None = None


class ConsoleGameDetails(BaseModel):
    """Данные страницы игры, установленной на консоли."""

    name: str
    path: str
    size: int = 0
    cover_url: str | None = None
    bg_url: str | None = None
    logo_url: str | None = None
    screenshots: list[str] = Field(default_factory=list)
    genre: str | None = None
    release_date: str | None = None
    developer: str | None = None
    age_rating: str | None = None
    description: str | None = None
    players: str | None = None
    localization: dict[str, str] | None = None
    library_game_id: str | None = None  # если игра нашлась в библиотеке сервера


class ScanRequest(BaseModel):
    """Запрос на сканирование папки с играми (путь можно переопределить)."""

    path: str | None = None
