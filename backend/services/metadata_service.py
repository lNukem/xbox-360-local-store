"""Метаданные и обложки игр.

Источники по приоритету:
1. game.yml в папке игры (название, дата выхода, разработчик и т.д.);
2. локальная папка с обложками (по умолчанию ПАПКА_ИГРЫ/covers/);
3. TheGamesDB API (обложка скачивается и кэшируется в covers/);
4. заглушка на фронтенде.
"""
from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path

import httpx
import yaml

from ..models import GameMetadata

logger = logging.getLogger(__name__)

THEGAMESDB_BASE = "https://api.thegamesdb.net/v1"
XBOX360_PLATFORM_ID = 15

COVER_NAMES = ("front", "cover", "boxart")  # приоритетные имена файлов обложки
BG_NAMES = ("bg", "background", "fanart")  # фоновый арт страницы игры
LOGO_NAMES = ("logo", "clearlogo")  # логотип игры
BACK_NAMES = ("back", "backcover")  # задник коробки (опционально, для Aurora)
SPINE_NAMES = ("spine",)  # корешок коробки (опционально, для Aurora)
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp")
CONFIG_NAMES = ("game.yml", "game.yaml")

# Справочники жанров и разработчиков TheGamesDB (кэш на время жизни процесса)
_genres_cache: dict[int, str] = {}
_developers_cache: dict[int, str] = {}


class MetadataService:
    """Чтение game.yml и получение обложек (локально или через API)."""

    def __init__(self, api_key: str = "", timeout: int = 10) -> None:
        self.api_key = api_key
        self.timeout = timeout

    # ------------------------------------------------------------------ #
    # Локальные метаданные
    # ------------------------------------------------------------------ #

    def load_local_metadata(self, game_dir: Path) -> GameMetadata | None:
        """Читает game.yml/game.yaml из папки игры."""
        for name in CONFIG_NAMES:
            cfg = game_dir / name
            if not cfg.is_file():
                continue
            try:
                data = yaml.safe_load(cfg.read_text(encoding="utf-8")) or {}
            except yaml.YAMLError as exc:
                logger.warning("Ошибка разбора %s: %s", cfg, exc)
                return None
            return GameMetadata(
                name=str(data.get("name") or game_dir.name),
                title_id=_as_title_id(data.get("title_id"), cfg),
                release_date=_as_str(data.get("release_date")),
                developer=_as_str(data.get("developer")),
                genre=_as_str(data.get("genre")),
                publisher=_as_str(data.get("publisher")),
                age_rating=_as_str(data.get("age_rating")),
                description=_as_str(data.get("description")),
                players=_as_str(data.get("players")),
                localization=_as_localization(data.get("localization")),
                covers_path=str(data.get("covers_path") or "covers"),
            )
        return None

    def find_image(
        self, game_dir: Path, stems: tuple[str, ...], covers_path: str = "covers"
    ) -> Path | None:
        """Ищет изображение по приоритетным именам (front, bg, logo и т.п.)."""
        covers_dir = game_dir / covers_path
        if not covers_dir.is_dir():
            return None
        for stem in stems:
            for ext in IMAGE_EXTS:
                candidate = covers_dir / f"{stem}{ext}"
                if candidate.is_file():
                    return candidate
        return None

    def find_cover(self, game_dir: Path, covers_path: str = "covers") -> Path | None:
        """Ищет файл обложки в папке обложек игры."""
        cover = self.find_image(game_dir, COVER_NAMES, covers_path)
        if cover is not None:
            return cover
        # Любое первое изображение, если приоритетных имён нет
        covers_dir = game_dir / covers_path
        if not covers_dir.is_dir():
            return None
        images = sorted(
            p for p in covers_dir.iterdir()
            if p.is_file() and p.suffix.lower() in IMAGE_EXTS
        )
        return images[0] if images else None

    def list_screenshots(self, game_dir: Path, covers_path: str = "covers") -> list[str]:
        """Имена файлов скриншотов (все изображения, кроме служебных)."""
        covers_dir = game_dir / covers_path
        if not covers_dir.is_dir():
            return []
        reserved = {
            p
            for p in (
                self.find_cover(game_dir, covers_path),
                self.find_image(game_dir, BG_NAMES, covers_path),
                self.find_image(game_dir, LOGO_NAMES, covers_path),
                self.find_image(game_dir, BACK_NAMES, covers_path),
                self.find_image(game_dir, SPINE_NAMES, covers_path),
            )
            if p is not None
        }
        return [
            p.name
            for p in sorted(covers_dir.iterdir())
            if p.is_file()
            and p.suffix.lower() in IMAGE_EXTS
            and p not in reserved
        ]

    # ------------------------------------------------------------------ #
    # TheGamesDB API
    # ------------------------------------------------------------------ #

    async def fetch_cover_from_api(
        self, game_name: str, game_dir: Path, covers_path: str = "covers"
    ) -> Path | None:
        """Ищет обложку в TheGamesDB и кэширует её в папку covers/ игры."""
        if not self.api_key:
            logger.info(
                "Ключ TheGamesDB не задан, обложка для %r не запрашивается", game_name
            )
            return None
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                game_id = await self._search_game_id(client, game_name)
                if game_id is None:
                    return None
                image_url = await self._get_boxart_url(client, game_id)
                if image_url is None:
                    return None
                response = await client.get(image_url)
                response.raise_for_status()

            covers_dir = game_dir / covers_path
            covers_dir.mkdir(parents=True, exist_ok=True)
            ext = Path(image_url).suffix or ".jpg"
            cover_file = covers_dir / f"front{ext}"
            cover_file.write_bytes(response.content)
            logger.info("Обложка для %r сохранена в %s", game_name, cover_file)
            return cover_file
        except Exception as exc:  # noqa: BLE001 — сеть/API могут падать по-разному
            logger.warning("TheGamesDB недоступен для %r: %s", game_name, exc)
            return None

    async def plan_artwork_from_api(self, game_name: str) -> dict | None:
        """Быстрые вызовы API: подбирает URL артов и текстовые метаданные.

        Возвращает {"files": {имя_файла: url}, "overview": str,
        "release_date": str, "players": str} или None.
        Само скачивание — download_artwork (может идти в фоне).
        """
        if not self.api_key:
            return None
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                game = await self._search_game(client, game_name)
                if game is None:
                    return None
                url_map = await self._get_image_urls(client, game["id"])
                # Справочник жанров крошечный и качается мгновенно, а вот
                # разработчики (~1 МБ) из-за троттлинга CDN недоступны —
                # их не резолвим вовсе.
                genre = await self._resolve(client, "Genres", game.get("genres"))
            files = {
                f"{stem}{Path(url.split('?')[0]).suffix or '.jpg'}": url
                for stem, url in url_map.items()
            }
            return {
                "files": files,
                "overview": game.get("overview"),
                "release_date": game.get("release_date"),
                "players": _as_str(game.get("players")),
                "genre": genre,
                "developer": None,
            }
        except Exception as exc:  # noqa: BLE001
            logger.warning("TheGamesDB: план артов для %r не получен: %s", game_name, exc)
            return None

    async def download_artwork(self, files: dict[str, str], dest_dir: Path) -> None:
        """Скачивает арты параллельно; ошибка одного файла не мешает остальным.

        CDN TheGamesDB бывает сильно троттлирован по соединению,
        поэтому качаем всё одновременно и с большим таймаутом.
        """
        dest_dir.mkdir(parents=True, exist_ok=True)
        async with httpx.AsyncClient(timeout=120) as client:
            await asyncio.gather(*(
                self._download_image(client, url, dest_dir, Path(name).stem)
                for name, url in files.items()
            ))

    @staticmethod
    async def _download_image(
        client: httpx.AsyncClient, url: str, dest_dir: Path, stem: str
    ) -> Path | None:
        """Качает один арт; ошибка одного файла не прерывает остальные."""
        try:
            # Арты бывают тяжёлыми, а CDN медленным — таймаут щедрее обычного
            response = await client.get(url, timeout=120)
            response.raise_for_status()
        except Exception as exc:  # noqa: BLE001 — сеть/CDN могут падать по-разному
            logger.warning("TheGamesDB: не удалось скачать %s: %r", url, exc)
            return None
        ext = Path(url.split("?")[0]).suffix or ".jpg"
        file = dest_dir / f"{stem}{ext}"
        file.write_bytes(response.content)
        return file

    async def _search_game(
        self, client: httpx.AsyncClient, game_name: str
    ) -> dict | None:
        """Ищет игру в TheGamesDB, возвращает первую запись целиком."""
        response = await client.get(
            f"{THEGAMESDB_BASE}/Games/ByGameName",
            params={
                "apikey": self.api_key,
                "name": game_name,
                "filter[platform]": XBOX360_PLATFORM_ID,
                "fields": "players,overview,genres,developers",
            },
        )
        response.raise_for_status()
        games = response.json().get("data", {}).get("games", [])
        return games[0] if games else None

    async def _search_game_id(
        self, client: httpx.AsyncClient, game_name: str
    ) -> int | None:
        game = await self._search_game(client, game_name)
        return game["id"] if game else None

    async def _resolve(
        self, client: httpx.AsyncClient, endpoint: str, ids: list[int] | None
    ) -> str | None:
        """Превращает первый ID из списка в название (жанр/разработчик).

        Справочники TheGamesDB скачиваются один раз и кэшируются.
        """
        if not ids:
            return None
        cache = _genres_cache if endpoint == "Genres" else _developers_cache
        if not cache:
            try:
                response = await client.get(
                    f"{THEGAMESDB_BASE}/{endpoint}",
                    params={"apikey": self.api_key},
                    timeout=30,  # справочник разработчиков весит ~1 МБ
                )
                response.raise_for_status()
                data = response.json().get("data", {}).get(endpoint.lower(), {})
                for key, value in data.items():
                    try:
                        name = value.get("name") if isinstance(value, dict) else value
                        cache[int(key)] = str(name)
                    except (TypeError, ValueError):
                        continue
            except Exception as exc:  # noqa: BLE001
                logger.warning("TheGamesDB: справочник %s недоступен: %s", endpoint, exc)
                return None
        return cache.get(ids[0])

    async def _get_image_urls(
        self, client: httpx.AsyncClient, game_id: int, max_screenshots: int = 6
    ) -> dict[str, str]:
        """Подбирает URL артов по типам: cover, bg, logo, ss_1..N."""
        response = await client.get(
            f"{THEGAMESDB_BASE}/Games/Images",
            params={"apikey": self.api_key, "games_id": game_id},
        )
        response.raise_for_status()
        payload = response.json().get("data", {})
        base_urls = payload.get("base_url", {})
        # medium в разы легче original: CDN TheGamesDB часто троттлит
        # соединение до ~1 КБ/с, полноразмерные арты качались бы часами
        base_url = base_urls.get("medium") or base_urls.get("original", "")
        images = payload.get("images", {}).get(str(game_id), [])
        if not base_url:
            return {}

        def pick(image_type: str, side: str | None = None) -> str | None:
            candidates = [
                img for img in images
                if img.get("type") == image_type
                and (side is None or img.get("side") == side)
            ]
            return f"{base_url}{candidates[0]['filename']}" if candidates else None

        urls: dict[str, str] = {}
        for key, url in {
            "cover": pick("boxart", "front") or pick("boxart"),
            "bg": pick("fanart"),
            "logo": pick("clearlogo"),
        }.items():
            if url:
                urls[key] = url
        screenshots = [img for img in images if img.get("type") == "screenshot"]
        for i, img in enumerate(screenshots[:max_screenshots], start=1):
            urls[f"ss_{i}"] = f"{base_url}{img['filename']}"
        return urls

    async def _get_boxart_url(
        self, client: httpx.AsyncClient, game_id: int
    ) -> str | None:
        response = await client.get(
            f"{THEGAMESDB_BASE}/Games/Images",
            params={"apikey": self.api_key, "games_id": game_id},
        )
        response.raise_for_status()
        payload = response.json().get("data", {})
        base_url = payload.get("base_url", {}).get("original", "")
        images = payload.get("images", {}).get(str(game_id), [])
        front = next(
            (img for img in images if img.get("side") == "front"),
            images[0] if images else None,
        )
        if not front or not base_url:
            return None
        return f"{base_url}{front['filename']}"


def _as_str(value: object) -> str | None:
    return None if value is None else str(value)


_TITLE_ID_RE = re.compile(r"^[0-9A-Fa-f]{8}$")


def _as_title_id(value: object, cfg: Path) -> str | None:
    """TitleID из game.yml: 8 hex-символов, приводится к верхнему регистру."""
    if value is None:
        return None
    text = str(value).strip()
    if _TITLE_ID_RE.match(text):
        return text.upper()
    logger.warning("Некорректный title_id %r в %s — проигнорирован", text, cfg)
    return None


def _as_localization(value: object) -> dict[str, str] | None:
    """Блок localization из game.yml: {text: ru, sound: en} -> dict строк."""
    if not isinstance(value, dict):
        return None
    result = {
        str(k).strip().lower(): str(v).strip().lower()
        for k, v in value.items()
        if v is not None and str(v).strip()
    }
    return result or None
