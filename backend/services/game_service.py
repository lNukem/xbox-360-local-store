"""Сканирование библиотеки игр на сервере."""
from __future__ import annotations

import asyncio
import hashlib
import logging
from datetime import datetime
from pathlib import Path

from ..models import Game, GameFormat
from .i18n import tr
from .metadata_service import BG_NAMES, LOGO_NAMES, MetadataService

logger = logging.getLogger(__name__)

ISO_EXT = ".iso"


class GameService:
    """Сканирует папку с играми и собирает информацию о каждой игре."""

    def __init__(self, metadata_service: MetadataService) -> None:
        self.metadata = metadata_service
        self._cache: dict[str, Game] = {}  # последний результат сканирования

    async def scan(self, games_path: str) -> list[Game]:
        """Сканирует папку: каждая подпапка — одна игра."""
        root = Path(games_path)
        if not root.is_dir():
            raise FileNotFoundError(tr("games_folder_not_found", path=root))

        game_dirs = sorted(
            (p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")),
            key=lambda p: p.name.lower(),
        )
        games = await asyncio.gather(*(self._describe(root, d) for d in game_dirs))
        self._cache = {g.id: g for g in games}
        logger.info("Сканирование %s: найдено игр: %d", root, len(games))
        return list(games)

    def get(self, game_id: str) -> Game | None:
        """Возвращает игру из кэша последнего сканирования."""
        return self._cache.get(game_id)

    async def ensure_cover(self, game: Game) -> None:
        """Если локальной обложки нет — пробует скачать из TheGamesDB."""
        covers_path = (
            game.metadata.covers_path if game.metadata else "covers"
        )
        cover = self.metadata.find_cover(Path(game.path), covers_path)
        if cover is None:
            cover = await self.metadata.fetch_cover_from_api(
                game.name, Path(game.path), covers_path
            )
        if cover is not None:
            game.cover_url = f"/api/games/{game.id}/cover"

    def cover_file(self, game_id: str) -> Path | None:
        """Путь к файлу обложки для эндпоинта отдачи картинки."""
        game = self._cache.get(game_id)
        if game is None:
            return None
        covers_path = game.metadata.covers_path if game.metadata else "covers"
        return self.metadata.find_cover(Path(game.path), covers_path)

    def image_file(self, game_id: str, filename: str) -> Path | None:
        """Файл изображения из папки covers (bg, logo, скриншоты).

        Имя файла не должно содержать путей — защита от path traversal.
        """
        if Path(filename).name != filename:
            return None
        game = self._cache.get(game_id)
        if game is None:
            return None
        covers_path = game.metadata.covers_path if game.metadata else "covers"
        file = Path(game.path) / covers_path / filename
        return file if file.is_file() else None

    # ------------------------------------------------------------------ #

    async def _describe(self, root: Path, game_dir: Path) -> Game:
        """Собирает модель Game по папке игры (в потоке, чтобы не блокировать loop)."""
        return await asyncio.to_thread(self._describe_sync, root, game_dir)

    def _describe_sync(self, root: Path, game_dir: Path) -> Game:
        game_id = hashlib.sha1(
            str(game_dir.relative_to(root)).encode("utf-8")
        ).hexdigest()[:12]

        metadata = self.metadata.load_local_metadata(game_dir)
        covers_path = metadata.covers_path if metadata else "covers"
        cover = self.metadata.find_cover(game_dir, covers_path)
        bg = self.metadata.find_image(game_dir, BG_NAMES, covers_path)
        logo = self.metadata.find_image(game_dir, LOGO_NAMES, covers_path)

        screenshots = self.metadata.list_screenshots(game_dir, covers_path)
        if metadata:
            metadata.screenshots = screenshots

        size, modified = self._dir_size_and_mtime(game_dir)
        return Game(
            id=game_id,
            name=metadata.name if metadata else game_dir.name,
            path=str(game_dir),
            size=size,
            modified=modified,
            format=self._detect_format(game_dir),
            cover_url=f"/api/games/{game_id}/cover" if cover else None,
            bg_url=f"/api/games/{game_id}/images/{bg.name}" if bg else None,
            logo_url=f"/api/games/{game_id}/images/{logo.name}" if logo else None,
            metadata=metadata,
        )

    @staticmethod
    def _detect_format(game_dir: Path) -> GameFormat:
        files = [p for p in game_dir.rglob("*") if p.is_file()]
        if any(p.suffix.lower() == ISO_EXT for p in files):
            return GameFormat.ISO
        if any(p.is_dir() and p.name == "00007000" for p in game_dir.rglob("*")):
            return GameFormat.GOD
        return GameFormat.FOLDER

    @staticmethod
    def _dir_size_and_mtime(game_dir: Path) -> tuple[int, datetime | None]:
        total = 0
        latest = 0.0
        for p in game_dir.rglob("*"):
            try:
                stat = p.stat()
            except OSError:
                continue
            if p.is_file():
                total += stat.st_size
            latest = max(latest, stat.st_mtime)
        modified = datetime.fromtimestamp(latest) if latest else None
        return total, modified
