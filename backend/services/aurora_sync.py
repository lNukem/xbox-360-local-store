"""Синхронизация артов и метаданных игры с Aurora на консоли.

Арты: Aurora хранит их в файлах .asset (контейнер RXEA, см. aurora_asset.py)
в папках Data/GameData/<TitleID>_<dbid>/ — их мы генерируем из папки
covers и заливаем напрямую по FTP (Aurora не держит их открытыми,
перезапись работает на ходу).

Метаданные (название, описание, разработчик, дата, жанр): лежат в
SQLite-базе content.db, которую Aurora держит открытой с блокировкой —
перезаписать её по FTP нельзя. Поэтому используется штатный механизм
Aurora «Import»: текстовые файлы кладутся в User/Import/<TitleID>/,
а пользователь один раз нажимает Settings → Assets → Import в Aurora.

dbid — автоинкрементный Id строки ContentItems (content.db) в hex; строка
появляется только после сканирования игры Aurora. Поэтому синхронизация
умеет ждать появления игры в базе (пользователь обычно нажимает
«пересканировать» в Aurora сразу после установки).
"""
from __future__ import annotations

import asyncio
import logging
import posixpath
import re
import sqlite3
import struct
import tempfile
from pathlib import Path

from ..models import GameMetadata
from . import aurora_asset
from .dlc_service import read_stfs_header
from .ftp_service import FTPService
from .i18n import tr
from .metadata_service import (
    BACK_NAMES,
    BG_NAMES,
    COVER_NAMES,
    LOGO_NAMES,
    SPINE_NAMES,
    MetadataService,
)

logger = logging.getLogger(__name__)

# Размеры текстур, которые ожидает Aurora (по образцам с XboxUnity)
BOXART_SIZE = (900, 600)
BACKGROUND_SIZE = (1280, 720)
ICON_SIZE = (64, 64)
BANNER_SIZE = (420, 95)
SCREENSHOT_SIZE = (1280, 720)
MAX_SCREENSHOTS = 20  # в .asset всего 20 слотов под скриншоты

_TITLE_ID_RE = re.compile(r"^[0-9A-Fa-f]{8}$")

# Папки с типами доп. контента: DLC, Title Update и плейсхолдер сцен-релизов
_DLC_TYPE_FOLDERS = frozenset({"00000002", "000B0000", "FFFFFFFF"})

# XEX2 (распакованная игра): TitleID в execution info опциональных заголовков;
# раскладка заголовков варьируется, поэтому ищем сигнатуру записи сканированием
_XEX_MAGIC = b"XEX2"
_XEX_EXEC_INFO_ID = b"\x00\x04\x00\x06"
_XEX_HEADER_SCAN = 0x5000

# Жанры, которые понимает импорт Aurora (фиксированный английский список)
_AURORA_GENRES = (
    "Action & Adventure", "Card & Board", "Classics", "Family", "Fighting",
    "Music", "Other", "Platformer", "Puzzle & Trivia", "Racing & Flying",
    "Role Playing", "Shooter", "Sports & Recreation", "Strategy & Simulation",
)

# Угадывание жанра Aurora по русскому/английскому названию из game.yml
_GENRE_HINTS = (
    (("шутер", "shooter", "fps", "стрелялк"), "Shooter"),
    (("гонк", "racing", "вождени"), "Racing & Flying"),
    (("ролев", "rpg", "role"), "Role Playing"),
    (("файтинг", "fighting", "драк"), "Fighting"),
    (("платформер", "platformer"), "Platformer"),
    (("головоломк", "puzzle", "триви"), "Puzzle & Trivia"),
    (("спорт", "sport", "футбол", "хоккей"), "Sports & Recreation"),
    (("стратег", "strategy", "simul", "симулятор"), "Strategy & Simulation"),
    (("семейн", "family", "детск"), "Family"),
    (("музык", "music", "ритм"), "Music"),
    (("карточ", "настоль", "card", "board"), "Card & Board"),
    (("классик", "classic", "аркад"), "Classics"),
    (("приключен", "adventure", "экшен", "action", "слэшер"), "Action & Adventure"),
)


class AuroraSyncError(Exception):
    """Ошибка синхронизации с Aurora с понятным сообщением.

    code — машинный код ошибки для проверок в коде (текст локализуется).
    """

    def __init__(self, message: str, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code


def _title_id_from_stfs(path: Path) -> str | None:
    """TitleID из заголовка STFS-контейнера (файл GOD-игры)."""
    info = read_stfs_header(path)
    return info[1] if info else None


def _title_id_from_xex(path: Path) -> str | None:
    """TitleID из заголовка default.xex (запись execution info)."""
    try:
        with path.open("rb") as fh:
            header = fh.read(_XEX_HEADER_SCAN)
    except OSError:
        return None
    if len(header) < 0x24 or header[:4] != _XEX_MAGIC:
        return None
    pos = header.find(_XEX_EXEC_INFO_ID)
    while pos != -1:
        offset = int.from_bytes(header[pos + 4:pos + 8], "big")
        if 0 <= offset <= len(header) - 16:
            media_id, _version, _base, title_id = struct.unpack(
                ">IIII", header[offset:offset + 16]
            )
            if media_id and title_id:
                return f"{title_id:08X}"
        pos = header.find(_XEX_EXEC_INFO_ID, pos + 1)
    return None


def _dlc_container_title_id(entry: Path) -> str | None:
    """TitleID из STFS-заголовков внутри контейнера доп. контента.

    Раздачи кладут DLC-паки в папки с плейсхолдерами (FFED2000/FFFFFFFF),
    поэтому имени папки доверять нельзя — TitleID читается из файлов.
    """
    for file in sorted(entry.rglob("*")):
        if file.is_file():
            title_id = _title_id_from_stfs(file)
            if title_id is not None:
                return title_id
    return None


def find_title_id(game_dir: Path) -> str | None:
    """TitleID игры — hex-подпапка вида 41560817 внутри папки игры.

    Ищется как прямо в папке игры, так и в консольной структуре
    Content/0000000000000000/<TitleID>, если игра лежит так.

    Папка-кандидат должна сама содержать hex-подпапку контента
    (00007000 и т.п.) — иначе игры «папкой» без папки TitleID
    (Injustice/00007000/...) ошибочно давали бы TitleID=00000002.
    Если все подпапки кандидата — типы доп. контента (00000002, 000B0000,
    FFFFFFFF), это DLC/TU-пак, а не игра: имя папки может быть
    плейсхолдером, TitleID читается из STFS-заголовков файлов внутри.
    Запасные варианты: заголовок STFS-контейнера (GOD) или default.xex.
    """
    candidates = [game_dir]
    try:
        for entry in game_dir.iterdir():
            if entry.is_dir() and entry.name.lower() == "content":
                candidates.append(entry / "0000000000000000")
    except OSError:
        pass
    for base in candidates:
        try:
            entries = list(base.iterdir())
        except OSError:
            continue
        for entry in entries:
            if not (entry.is_dir() and _TITLE_ID_RE.match(entry.name)):
                continue
            try:
                sub_folders = {
                    sub.name.upper()
                    for sub in entry.iterdir()
                    if sub.is_dir() and _TITLE_ID_RE.match(sub.name)
                }
            except OSError:
                continue
            if not sub_folders:
                continue
            if sub_folders <= _DLC_TYPE_FOLDERS:
                title_id = _dlc_container_title_id(entry)
                if title_id is not None:
                    return title_id
                continue  # плейсхолдер без читаемых заголовков — пропускаем
            return entry.name.upper()
        # Запасной путь: игра «папкой» — читаем заголовок GOD-контейнера
        for entry in entries:
            if not (entry.is_dir() and _TITLE_ID_RE.match(entry.name)):
                continue
            try:
                files = sorted(p for p in entry.iterdir() if p.is_file())
            except OSError:
                continue
            for file in files:
                title_id = _title_id_from_stfs(file)
                if title_id is not None:
                    return title_id
    # Запасной путь: распакованная XEX-игра — TitleID из default.xex в корне
    try:
        for entry in sorted(game_dir.iterdir()):
            if entry.is_file() and entry.suffix.lower() == ".xex":
                title_id = _title_id_from_xex(entry)
                if title_id is not None:
                    return title_id
    except OSError:
        pass
    return None


def map_genre(genre: str | None) -> str | None:
    """Переводит жанр из game.yml в фиксированный список жанров Aurora."""
    if not genre:
        return None
    value = genre.strip()
    if value in _AURORA_GENRES:
        return value
    low = value.lower()
    for hints, aurora_genre in _GENRE_HINTS:
        if any(h in low for h in hints):
            return aurora_genre
    return "Other"


def build_import_files(metadata: GameMetadata) -> dict[str, bytes]:
    """Текстовые файлы для Aurora User/Import/<TitleID>/ из game.yml."""
    files: dict[str, bytes] = {}
    if metadata.name:
        files["titlename.txt"] = metadata.name.encode("utf-8")
    if metadata.description:
        files["description.txt"] = metadata.description.encode("utf-8")
    if metadata.publisher:
        files["publisher.txt"] = metadata.publisher.encode("utf-8")
    if metadata.developer:
        files["developer.txt"] = metadata.developer.encode("utf-8")
    if metadata.release_date:
        # формат импорта строго YYYY-MM-DD
        date = metadata.release_date.strip()[:10]
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
            files["releasedate.txt"] = date.encode("ascii")
    genre = map_genre(metadata.genre)
    if genre:
        files["genre.txt"] = genre.encode("utf-8")
    return files


def _open_image(path: Path | None):
    """Читает картинку в RGBA; None при отсутствии/битом файле."""
    from PIL import Image, UnidentifiedImageError

    if path is None:
        return None
    try:
        return Image.open(path).convert("RGBA")
    except (OSError, UnidentifiedImageError) as exc:
        logger.warning("Не удалось прочитать изображение %s: %s", path, exc)
        return None


def load_cover_images(game_dir: Path, covers_path: str) -> dict:
    """front/bg/logo/back/spine из папки covers в виде PIL-образов."""
    metadata = MetadataService()  # только поиск файлов, без API
    find = metadata.find_image
    cover_file = metadata.find_cover(game_dir, covers_path)
    # find_cover может вернуть «любую первую картинку» — для боксарта
    # нужна именно приоритетная front/cover/boxart
    front_file = find(game_dir, COVER_NAMES, covers_path) or cover_file
    return {
        "front": _open_image(front_file),
        "bg": _open_image(find(game_dir, BG_NAMES, covers_path)),
        "logo": _open_image(find(game_dir, LOGO_NAMES, covers_path)),
        "back": _open_image(find(game_dir, BACK_NAMES, covers_path)),
        "spine": _open_image(find(game_dir, SPINE_NAMES, covers_path)),
    }


def build_boxart_image(game_dir: Path, covers_path: str):
    """Собранный боксарт (back + spine + front) для предпросмотра."""
    images = load_cover_images(game_dir, covers_path)
    if images["front"] is None:
        return None
    return aurora_asset.compose_boxart(
        images["front"], images["bg"],
        back=images["back"], spine=images["spine"],
    )


def _content_db_ids(db_path: Path, title_id: str) -> list[int]:
    """Все Id (dbid) строк ContentItems с данным TitleID."""
    tid = int(title_id, 16)
    con = sqlite3.connect(db_path)
    try:
        rows = con.execute(
            "SELECT Id FROM ContentItems WHERE TitleId = ? ORDER BY Id", (tid,)
        ).fetchall()
        return [int(r[0]) for r in rows]
    finally:
        con.close()


class AuroraSyncService:
    """Заливка .asset и файлов импорта метаданных на консоль."""

    def __init__(self, ftp: FTPService, data_path: str = "/Hdd1/Aurora/Data") -> None:
        self.ftp = ftp
        self.data_path = data_path.rstrip("/")
        # <AuroraRoot>/User/Import — штатная папка импорта метаданных
        self.import_path = posixpath.join(
            posixpath.dirname(self.data_path), "User", "Import"
        )
        self._metadata = MetadataService()  # только поиск файлов, без API

    # ------------------------------------------------------------------ #

    async def _read_content_db(self) -> bytes | None:
        """Скачивает content.db; None — если Aurora на консоли нет."""
        remote = posixpath.join(self.data_path, "Databases", "content.db")
        try:
            with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
                tmp_path = Path(tmp.name)
            await self.ftp.download_file(remote, tmp_path)
            data = tmp_path.read_bytes()
            tmp_path.unlink(missing_ok=True)
            return data
        except Exception as exc:  # noqa: BLE001 — FTP 550 и всё прочее
            logger.info("content.db не прочитан (%s) — Aurora не найдена?", exc)
            return None

    async def find_game_dbids(self, title_id: str) -> list[int] | None:
        """dbid игры в базе Aurora.

        None — Aurora не найдена (нет content.db); пустой список —
        игра ещё не просканирована Aurora.
        """
        data = await self._read_content_db()
        if data is None:
            return None
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
            tmp.write(data)
            tmp_path = Path(tmp.name)
        try:
            return _content_db_ids(tmp_path, title_id)
        except sqlite3.Error as exc:
            logger.warning("Не удалось разобрать content.db: %s", exc)
            return None
        finally:
            tmp_path.unlink(missing_ok=True)

    # ------------------------------------------------------------------ #

    def _build_assets(
        self, game_dir: Path, covers_path: str, title_id: str | None = None
    ) -> tuple[str, dict[str, bytes]]:
        """Генерирует .asset из папки covers (тяжёлая CPU-работа, в потоке).

        title_id можно передать явно: для ISO-установок hex-папка лежит
        во временном GOD-каталоге, а не рядом с covers.
        """
        images = load_cover_images(game_dir, covers_path)
        front, bg, logo = images["front"], images["bg"], images["logo"]
        back, spine = images["back"], images["spine"]

        # Папка — основной источник, явный title_id (из game.yml) — запасной
        title_id = find_title_id(game_dir) or title_id
        if title_id is None:
            raise AuroraSyncError(
                tr("title_id_not_found", path=game_dir),
                code="title_id_not_found",
            )

        assets: dict[str, bytes] = {}
        if front is not None:
            boxart = aurora_asset.compose_boxart(front, bg, back=back, spine=spine)
            assets[f"GC{title_id}.asset"] = aurora_asset.build_asset(
                {aurora_asset.ASSET_BOXART: aurora_asset.build_entry(boxart)}
            )
        if bg is not None:
            bg_img = aurora_asset.cover_fit(bg, BACKGROUND_SIZE)
            assets[f"BK{title_id}.asset"] = aurora_asset.build_asset(
                {aurora_asset.ASSET_BACKGROUND: aurora_asset.build_entry(bg_img)}
            )
        if logo is not None:
            gl = {
                aurora_asset.ASSET_ICON: aurora_asset.build_entry(
                    aurora_asset.contain_fit(logo, ICON_SIZE)
                ),
                aurora_asset.ASSET_BANNER: aurora_asset.build_entry(
                    aurora_asset.contain_fit(logo, BANNER_SIZE)
                ),
            }
            assets[f"GL{title_id}.asset"] = aurora_asset.build_asset(gl)

        ss_entries = {}
        for n, name in enumerate(self._metadata.list_screenshots(game_dir, covers_path)):
            if n >= MAX_SCREENSHOTS:
                break
            img = _open_image(game_dir / covers_path / name)
            if img is None:
                continue
            entry = aurora_asset.ASSET_SCREENSHOT_START + n
            ss_entries[entry] = aurora_asset.build_entry(
                aurora_asset.cover_fit(img, SCREENSHOT_SIZE)
            )
        if ss_entries:
            assets[f"SS{title_id}.asset"] = aurora_asset.build_asset(ss_entries)
        return title_id, assets

    # ------------------------------------------------------------------ #

    async def _upload_bytes(self, content: bytes, remote_path: str) -> None:
        with tempfile.NamedTemporaryFile(delete=False) as tmp:
            tmp.write(content)
            tmp_path = Path(tmp.name)
        try:
            await self.ftp.upload_file(tmp_path, remote_path)
        finally:
            tmp_path.unlink(missing_ok=True)

    async def sync(
        self,
        game_dir: Path,
        metadata: GameMetadata | None,
        title_id: str | None = None,
    ) -> dict:
        """Один проход: арты + файлы импорта метаданных. Кидает AuroraSyncError.

        Возвращает {"title_id", "dbids", "assets": [...],
        "import_files": [...], "import_required": bool}.
        """
        title_id, assets = await asyncio.to_thread(
            self._build_assets, game_dir,
            metadata.covers_path if metadata else "covers",
            title_id,
        )
        dbids = await self.find_game_dbids(title_id)
        if dbids is None:
            raise AuroraSyncError(
                tr("aurora_not_found"), code="aurora_not_found"
            )
        if not dbids:
            raise AuroraSyncError(
                tr("aurora_not_scanned"), code="aurora_not_scanned"
            )

        for dbid in dbids:
            folder = posixpath.join(
                self.data_path, "GameData", f"{title_id}_{dbid:08X}"
            )
            for filename, content in assets.items():
                await self._upload_bytes(content, posixpath.join(folder, filename))

        import_files = (
            build_import_files(metadata) if metadata is not None else {}
        )
        for filename, content in import_files.items():
            await self._upload_bytes(
                content, posixpath.join(self.import_path, title_id, filename)
            )

        logger.info(
            "Aurora sync %s: dbid=%s, артов: %d, файлов импорта: %d",
            title_id, dbids, len(assets), len(import_files),
        )
        return {
            "title_id": title_id,
            "dbids": dbids,
            "assets": sorted(assets),
            "import_files": sorted(import_files),
            "import_required": bool(import_files),
        }

    async def sync_with_wait(
        self,
        game_dir: Path,
        metadata: GameMetadata | None,
        title_id: str | None = None,
        timeout: float = 600,
        interval: float = 20,
        progress_cb=None,
    ) -> dict | None:
        """Ждёт появления игры в content.db (скан Aurora), затем sync.

        Возвращает результат sync или None по таймауту.
        """
        elapsed = 0.0
        while True:
            try:
                return await self.sync(game_dir, metadata, title_id)
            except AuroraSyncError as exc:
                if exc.code != "aurora_not_scanned" or elapsed >= timeout:
                    logger.warning("Синхронизация с Aurora не удалась: %s", exc)
                    return None
                if progress_cb:
                    progress_cb(elapsed, timeout)
                await asyncio.sleep(interval)
                elapsed += interval
