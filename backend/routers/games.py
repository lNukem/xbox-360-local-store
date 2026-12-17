"""Роуты управления играми: сканирование, установка, удаление, задачи."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import posixpath
import re
import shutil
import time
from pathlib import Path

import httpx
from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import FileResponse

from ..config import CONFIG_DIR, load_settings
from ..models import (
    ConsoleGameDetails,
    Game,
    GameFormat,
    InstalledGame,
    ScanRequest,
    Settings,
    TaskInfo,
    TaskStatus,
)
from ..services.aurora_sync import (
    AuroraSyncError,
    AuroraSyncService,
    build_boxart_image,
    find_title_id,
)
from ..services.converter_service import ConverterError, ConverterService
from ..services.dlc_service import DlcFile, find_content_payloads
from ..services.ftp_service import FTPError, FTPService
from ..services.game_service import GameService
from ..services.i18n import tr
from ..services.metadata_service import MetadataService
from ..services.nova_service import NovaService
from ..services.task_service import TaskService

logger = logging.getLogger(__name__)

router = APIRouter(tags=["games"])

tasks = TaskService()
# GameService пересоздаётся при изменении настроек (ключ API), кэш игр хранится в нём
_game_service: GameService | None = None
_game_service_key: str | None = None

PLACEHOLDER = (
    Path(__file__).resolve().parent.parent.parent
    / "frontend" / "assets" / "no_image_front.webp"
)

# no-cache: обложки могут меняться — браузер обязан перепроверять (ETag → 304)
_NO_CACHE = {"Cache-Control": "no-cache"}


def _image_response(path: Path) -> FileResponse:
    return FileResponse(path, headers=_NO_CACHE)


def _game_service_instance(settings: Settings) -> GameService:
    global _game_service, _game_service_key
    if _game_service is None or _game_service_key != settings.thegamesdb_api_key:
        _game_service = GameService(MetadataService(settings.thegamesdb_api_key))
        _game_service_key = settings.thegamesdb_api_key
    return _game_service


def _ftp(settings: Settings) -> FTPService:
    return FTPService(
        host=settings.console_host,
        port=settings.console_ftp_port,
        user=settings.ftp_user,
        password=settings.ftp_password,
    )


# --------------------------------------------------------------------- #
# Библиотека на сервере
# --------------------------------------------------------------------- #


@router.get("/games", response_model=list[Game])
async def list_games(path: str | None = None) -> list[Game]:
    """Сканирует папку с играми и возвращает список (путь можно передать)."""
    settings = load_settings()
    games_path = path or settings.games_path
    service = _game_service_instance(settings)
    try:
        games = await service.scan(games_path)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    # Обложки докачиваем в фоне, чтобы сканирование оставалось быстрым
    asyncio.create_task(_fill_covers(service, games))
    return games


@router.post("/games/scan", response_model=list[Game])
async def scan_games(request: ScanRequest) -> list[Game]:
    """То же, что GET /games, но путь передаётся в теле запроса."""
    return await list_games(path=request.path)


@router.get("/games/{game_id}/cover")
async def game_cover(game_id: str) -> FileResponse:
    """Отдаёт файл обложки игры (или заглушку)."""
    settings = load_settings()
    service = _game_service_instance(settings)
    cover = service.cover_file(game_id)
    if cover is None:
        cover = PLACEHOLDER
    return _image_response(cover)


@router.get("/games/{game_id}/boxart")
async def game_boxart(game_id: str) -> Response:
    """Собранный боксарт (back + spine + front) для предпросмотра."""
    import io

    settings = load_settings()
    service = _game_service_instance(settings)
    game = service.get(game_id)
    if game is None:
        raise HTTPException(status_code=404, detail=tr("game_not_found"))
    covers_path = game.metadata.covers_path if game.metadata else "covers"
    boxart = await asyncio.to_thread(
        build_boxart_image, Path(game.path), covers_path
    )
    if boxart is None:
        raise HTTPException(status_code=404, detail=tr("boxart_no_cover"))
    buf = io.BytesIO()
    boxart.save(buf, "PNG")
    return Response(buf.getvalue(), media_type="image/png")


@router.get("/games/{game_id}/images/{filename}")
async def game_image(game_id: str, filename: str) -> FileResponse:
    """Отдаёт изображение из папки covers игры (фон, логотип, скриншоты)."""
    settings = load_settings()
    service = _game_service_instance(settings)
    image = service.image_file(game_id, filename)
    if image is None:
        raise HTTPException(status_code=404, detail=tr("image_not_found"))
    return _image_response(image)


# --------------------------------------------------------------------- #
# Установка
# --------------------------------------------------------------------- #


@router.post("/games/{game_id}/install", response_model=TaskInfo, status_code=202)
async def install_game(game_id: str) -> TaskInfo:
    """Запускает установку игры в фоне; прогресс — через /api/tasks/{id}."""
    settings = load_settings()
    service = _game_service_instance(settings)
    game = service.get(game_id)
    if game is None:
        raise HTTPException(
            status_code=404,
            detail=tr("game_not_found_refresh"),
        )
    task = tasks.create(kind="install", game_id=game_id, game_name=game.name)
    asyncio.create_task(_run_install(task.id, game, settings))
    return task


async def _run_install(task_id: str, game: Game, settings: Settings) -> None:
    """Конвейер установки: конвертация (при ISO) -> загрузка по FTP -> очистка."""
    temp_dir = Path(settings.temp_path) / task_id
    # Конвертация занимает первую половину шкалы только для ISO;
    # для GOD загрузка идёт сразу и занимает всю шкалу 0..100.
    upload_base = 50 if game.format == GameFormat.ISO else 0
    upload_span = 100 - upload_base
    try:
        if game.format == GameFormat.ISO:
            tasks.update(task_id, TaskStatus.CONVERTING, 0, tr("task_converting"))
            iso = _largest_iso(Path(game.path))
            god_dir = await ConverterService().convert(
                iso,
                temp_dir,
                progress_cb=lambda pct: tasks.update(
                    task_id, TaskStatus.CONVERTING, pct // 2,
                    tr("task_converting_pct", pct=pct),
                ),
            )
            source, remote_name = god_dir, god_dir.name
        else:
            source, remote_name = Path(game.path), Path(game.path).name

        # DLC/TU-паки лежат в папке игры библиотеки (для ISO — рядом с
        # исходником, во временном GOD-каталоге их нет); в папку игры на
        # консоли они не заливаются — у каждого файла своё место по TitleID.
        # Исключение именно пофайловое: рядом с DLC в той же папке
        # (content/...) может лежать и сама игра.
        payloads = find_content_payloads(Path(game.path))
        exclude = (
            {p.path.relative_to(Path(game.path)) for p in payloads}
            if source == Path(game.path)
            else None
        )

        remote_path = posixpath.join(settings.console_games_path, remote_name)
        tasks.update(task_id, TaskStatus.UPLOADING, upload_base, tr("task_uploading"))
        await _ftp(settings).upload_folder(
            source,
            remote_path,
            progress_cb=lambda sent, total: tasks.update(
                task_id, TaskStatus.UPLOADING,
                upload_base + (sent * upload_span // total) if total else upload_base,
                tr("task_upload_progress", sent=_human(sent), total=_human(total)),
            ),
            exclude=exclude,
        )
        if payloads:
            tasks.update(task_id, TaskStatus.UPLOADING, 100,
                         tr("task_dlc_installing", count=len(payloads)))
        dlc_count = len(await _install_payloads(settings, payloads, game.name))
        tasks.update(task_id, TaskStatus.UPLOADING, 100, tr("task_aurora_sync"))
        _remember_install(settings, remote_name, game, source)
        await _sync_aurora(task_id, source, game, settings)
        done_message = (
            tr("task_done_dlc", count=dlc_count) if dlc_count else tr("task_done")
        )
        tasks.update(task_id, TaskStatus.DONE, 100, done_message)
        logger.info("Игра %r установлена на консоль", game.name)
    except (ConverterError, FTPError) as exc:
        logger.error("Установка %r не удалась: %s", game.name, exc)
        tasks.update(task_id, TaskStatus.ERROR, error=str(exc), message=tr("task_error"))
    except Exception as exc:  # noqa: BLE001
        logger.exception("Неожиданная ошибка при установке %r", game.name)
        tasks.update(task_id, TaskStatus.ERROR, error=str(exc), message=tr("task_error"))
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)  # удаляем временные файлы
        _drop_from_caches(settings)  # на консоли мог появиться новый каталог


def _remember_install(
    settings: Settings, remote_name: str, game: Game, source: Path
) -> None:
    """Запоминает связь папки на консоли с игрой библиотеки.

    Имя GOD-папки может не совпадать с библиотекой (конвертер называет
    её внутренним именем диска или просто TitleID), поэтому связь
    сохраняется явно и используется при сопоставлении.
    """
    mapping = _read_install_map(settings)
    mapping[remote_name] = {
        "game_id": game.id,
        "title_id": find_title_id(source)
        or (game.metadata.title_id if game.metadata else None),
    }
    _write_install_map(settings, mapping)


async def _install_payloads(
    settings: Settings,
    payloads: list[DlcFile],
    game_name: str,
    task_id: str | None = None,
    progress_base: int = 0,
    progress_span: int = 0,
) -> list[DlcFile]:
    """Заливает DLC/TU в консольное хранилище контента.

    Путь каждого файла строится по настоящим TitleID и типу контента из
    его STFS-заголовка (console_games_path — это Content/0000000000000000).
    Ошибки отдельных файлов не рушат установку игры.
    Возвращает список успешно залитых файлов.
    При переданном task_id обновляет прогресс загрузки DLC по байтам.
    """
    installed: list[DlcFile] = []
    ftp = _ftp(settings)
    total = sum(p.path.stat().st_size for p in payloads) or 1
    sent_base = 0

    for payload in payloads:
        remote = posixpath.join(
            settings.console_games_path,
            payload.title_id,
            payload.content_type,
            payload.path.name,
        )

        def _progress(sent_in_file: int, _base: int = sent_base) -> None:
            if task_id is None:
                return
            sent = _base + sent_in_file
            tasks.update(
                task_id, TaskStatus.UPLOADING,
                progress_base + sent * progress_span // total,
                tr("task_upload_progress", sent=_human(sent), total=_human(total)),
            )

        try:
            await ftp.upload_file(payload.path, remote, _progress)
            installed.append(payload)
        except FTPError as exc:
            logger.warning(
                "DLC %s для %r не залит: %s", payload.path.name, game_name, exc
            )
        sent_base += payload.path.stat().st_size
    if payloads:
        logger.info(
            "Для %r установлено DLC/TU: %d из %d",
            game_name, len(installed), len(payloads),
        )
    return installed


def _largest_iso(game_dir: Path) -> Path:
    """Берёт самый большой .iso в папке игры (обычно он один)."""
    isos = sorted(
        (p for p in game_dir.rglob("*") if p.suffix.lower() == ".iso"),
        key=lambda p: p.stat().st_size,
        reverse=True,
    )
    if not isos:
        raise ConverterError(tr("no_iso_in_folder", path=game_dir))
    return isos[0]


async def _sync_aurora(
    task_id: str, source: Path, game: Game, settings: Settings
) -> None:
    """Заливка артов и метаданных в Aurora. Ошибки не рушат установку.

    Арты строятся из covers в папке игры; TitleID ищется в source
    (для ISO это временный GOD-каталог). Aurora увидит игру только после
    своего сканирования — поэтому ждём появления TitleID в content.db.
    """
    try:
        covers_dir = Path(game.path)
        title_id = (
            find_title_id(source)
            or find_title_id(covers_dir)
            or (game.metadata.title_id if game.metadata else None)
        )
        if title_id is None:
            logger.info("У %r нет TitleID — синхронизация с Aurora пропущена",
                        game.name)
            return
        service = AuroraSyncService(_ftp(settings), settings.aurora_data_path)
        result = await service.sync_with_wait(
            covers_dir,
            game.metadata,
            title_id=title_id,
            progress_cb=lambda _e, _t: tasks.update(
                task_id, TaskStatus.UPLOADING, 100,
                tr("task_aurora_wait"),
            ),
        )
        if result is None:
            logger.warning("Арты %r не залиты: Aurora не просканировала игру",
                           game.name)
    except Exception as exc:  # noqa: BLE001 — синхронизация не критична
        logger.warning("Синхронизация с Aurora для %r не удалась: %s",
                       game.name, exc)


# --------------------------------------------------------------------- #
# Консоль
# --------------------------------------------------------------------- #


# Кэш списка игр консоли. Полное сканирование по FTP занимает ~15 секунд
# (у консоли медленный листинг больших каталогов), поэтому:
# - в памяти результат живёт 60 секунд;
# - на диске (config/console_cache.json) — бессрочно: при промахе памяти
#   отдаётся сразу, а свежее сканирование запускается в фоне;
# - refresh=true — принудительное сканирование с ожиданием.
_console_cache: dict[str, tuple[float, list[InstalledGame]]] = {}
_CONSOLE_CACHE_TTL = 60.0
_CACHE_FILE = CONFIG_DIR / "console_cache.json"


def _cache_key(settings: Settings) -> str:
    return f"{settings.console_host}:{settings.console_games_path}"


def _read_disk_cache(key: str) -> list[InstalledGame] | None:
    try:
        data = json.loads(_CACHE_FILE.read_text(encoding="utf-8"))
        return [InstalledGame(**g) for g in data[key]["games"]]
    except Exception:  # noqa: BLE001 — нет файла, битый JSON, нет ключа
        return None


def _write_disk_cache(key: str, games: list[InstalledGame]) -> None:
    try:
        data = json.loads(_CACHE_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        data = {}
    data[key] = {
        "timestamp": time.time(),
        "games": [g.model_dump() for g in games],
    }
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        _CACHE_FILE.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError as exc:
        logger.warning("Не удалось сохранить кэш консоли: %s", exc)


def _drop_from_caches(settings: Settings) -> None:
    """Полный сброс кэша (после установки новой игры)."""
    key = _cache_key(settings)
    _console_cache.pop(key, None)
    try:
        data = json.loads(_CACHE_FILE.read_text(encoding="utf-8"))
        data.pop(key, None)
        _CACHE_FILE.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except Exception:  # noqa: BLE001
        pass


def _remove_cached_game(settings: Settings, folder: str) -> None:
    """Убирает удалённую игру из кэшей, не сбрасывая их целиком."""
    key = _cache_key(settings)
    cached = _console_cache.get(key)
    if cached:
        _console_cache[key] = (
            cached[0],
            [g for g in cached[1] if g.path != folder],
        )
    disk = _read_disk_cache(key)
    if disk is not None:
        _write_disk_cache(key, [g for g in disk if g.path != folder])
    mapping = _read_install_map(settings)
    if mapping.pop(folder, None) is not None:
        _write_install_map(settings, mapping)


async def _scan_console(settings: Settings) -> list[InstalledGame]:
    """Свежайшее сканирование консоли с обновлением обоих кэшей."""
    entries = await _ftp(settings).list_games(settings.console_games_path)
    games = [InstalledGame(name=n, path=p, size=s) for n, p, s in entries]
    _console_cache[_cache_key(settings)] = (time.time(), games)
    _write_disk_cache(_cache_key(settings), games)
    return games


# Системные папки в Content/0000000000000000 — не игры (дашборд, аватары)
_CONSOLE_SYSTEM_FOLDERS = frozenset({"FFFE07DF"})


def _apply_library_names(
    settings: Settings, games: list[InstalledGame]
) -> list[InstalledGame]:
    """Подменяет имена игр на имена из библиотеки, где нашлось совпадение.

    На консоли имя берётся из GOD-контейнера и может отличаться от
    библиотечного («Spidey: Web of Shadows» вместо «Spider-Man: …»).
    Не блокирует: если библиотека ещё не сканировалась — отдаёт как есть.
    """
    games = [g for g in games if g.path.upper() not in _CONSOLE_SYSTEM_FOLDERS]
    service = _game_service_instance(settings)
    if not service._cache:
        return games
    mapping = _read_install_map(settings)
    renamed = []
    for g in games:
        match = _find_library_match(service, g.name, g.path, mapping)
        renamed.append(
            InstalledGame(
                name=match.name if match else g.name, path=g.path, size=g.size
            )
        )
    renamed.sort(key=lambda g: g.name.lower())
    return renamed


@router.get("/console/games", response_model=list[InstalledGame])
async def console_games(refresh: bool = False) -> list[InstalledGame]:
    """Список установленных на консоли игр (по FTP).

    Отдаётся мгновенно из кэша; refresh=true — принудительное
    пересканирование консоли с ожиданием.
    """
    settings = load_settings()
    key = _cache_key(settings)
    cached = _console_cache.get(key)
    if not refresh and cached and time.time() - cached[0] < _CONSOLE_CACHE_TTL:
        return _apply_library_names(settings, cached[1])

    if not refresh:
        disk = _read_disk_cache(key)
        if disk is not None:
            _console_cache[key] = (time.time(), disk)
            # Свежие данные подтянутся в фоне для следующего запроса
            asyncio.create_task(_refresh_console_safely(settings))
            return _apply_library_names(settings, disk)

    try:
        games = await _scan_console(settings)
        return _apply_library_names(settings, games)
    except FTPError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


async def _refresh_console_safely(settings: Settings) -> None:
    try:
        await _scan_console(settings)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Фоновое обновление списка игр консоли не удалось: %s", exc)


# Короткий кэш свободного места: webUI NOVA не хочется дёргать на каждый чих
_disk_cache: tuple[float, dict] | None = None
_DISK_CACHE_TTL = 30.0


@router.get("/console/disk")
async def console_disk() -> dict:
    """Свободное/всего места на диске консоли.

    FTP Aurora не отдаёт размер диска, поэтому данные берутся из webUI
    NOVA (нужны логин/пароль в настройках). None — если webUI недоступен.
    """
    global _disk_cache
    if _disk_cache and time.time() - _disk_cache[0] < _DISK_CACHE_TTL:
        return _disk_cache[1]
    settings = load_settings()
    space = await NovaService(
        settings.console_host, settings.webui_user, settings.webui_password
    ).disk_space()
    result = (
        {"free": space["free"], "total": space["total"]}
        if space
        else {"free": None, "total": None}
    )
    _disk_cache = (time.time(), result)
    return result


@router.delete("/console/games/{name}", response_model=TaskInfo, status_code=202)
async def delete_console_game(name: str) -> TaskInfo:
    """Удаляет игру с консоли в фоне."""
    settings = load_settings()
    task = tasks.create(kind="delete", game_name=name)
    asyncio.create_task(_run_delete(task.id, name, settings))
    return task


async def _run_delete(task_id: str, name: str, settings: Settings) -> None:
    remote_path = posixpath.join(settings.console_games_path, name)
    try:
        tasks.update(task_id, TaskStatus.DELETING, 50, tr("task_deleting"))
        await _ftp(settings).delete_folder(remote_path)
        tasks.update(task_id, TaskStatus.DONE, 100, tr("task_deleted"))
        logger.info("Игра %r удалена с консоли", name)
        _remove_cached_game(settings, name)
    except FTPError as exc:
        logger.error("Удаление %r не удалось: %s", name, exc)
        tasks.update(task_id, TaskStatus.ERROR, error=str(exc), message=tr("task_error"))
    except Exception as exc:  # noqa: BLE001
        logger.exception("Неожиданная ошибка при удалении %r", name)
        tasks.update(task_id, TaskStatus.ERROR, error=str(exc), message=tr("task_error"))


@router.post(
    "/console/games/{name}/sync-assets", response_model=TaskInfo, status_code=202
)
async def sync_console_game_assets(name: str) -> TaskInfo:
    """Заливает арты, метаданные и DLC из библиотеки в Aurora (фоном).

    Игра должна быть найдена в библиотеке сервера и просканирована Aurora.
    Прогресс — через /api/tasks/{id}.
    """
    settings = load_settings()
    service = _game_service_instance(settings)
    await _ensure_library_cache(settings, service)

    entry = _console_entry(settings, name)
    display_name = entry.name if entry else name
    match = _find_library_match(
        service, display_name, name, _read_install_map(settings)
    )
    if match is None:
        raise HTTPException(
            status_code=404,
            detail=tr("console_game_not_in_library"),
        )
    task = tasks.create(kind="sync", game_name=match.name)
    asyncio.create_task(_run_sync_assets(task.id, name, match, settings))
    return task


async def _run_sync_assets(
    task_id: str, name: str, match: Game, settings: Settings
) -> None:
    """Синхронизация в фоне: арты/метаданные Aurora, затем DLC с прогрессом,
    затем чистка старых копий DLC внутри папки игры на консоли."""
    try:
        tasks.update(task_id, TaskStatus.UPLOADING, 5, tr("task_aurora_sync"))
        sync = AuroraSyncService(_ftp(settings), settings.aurora_data_path)
        result = await sync.sync(
            Path(match.path),
            match.metadata,
            title_id=match.metadata.title_id if match.metadata else None,
        )

        library_dir = Path(match.path)
        payloads = find_content_payloads(library_dir)
        if payloads:
            tasks.update(task_id, TaskStatus.UPLOADING, 30,
                         tr("task_dlc_installing", count=len(payloads)))
        installed = await _install_payloads(
            settings, payloads, match.name,
            task_id=task_id, progress_base=30, progress_span=70,
        )
        # Чистим старые копии, которые раньше заливались внутрь папки игры,
        # где консоль их не видит. Удаляются только сами файлы (и опустевшие
        # папки): рядом может лежать сама игра.
        if installed:
            ftp = _ftp(settings)
            game_root = posixpath.join(settings.console_games_path, name)
            for payload in installed:
                rel = payload.path.relative_to(library_dir)
                misplaced = posixpath.join(game_root, *rel.parts)
                try:
                    await ftp.delete_file(misplaced)
                    logger.info(
                        "Удалена неправильно лежащая копия: %s", misplaced
                    )
                except FTPError:
                    continue  # на консоли такой копии нет — и не надо
                parent = posixpath.dirname(misplaced)
                while parent != game_root and parent.startswith(game_root):
                    try:
                        await ftp.remove_dir(parent)
                    except FTPError:
                        break  # папка не пуста — значит, нужна
                    parent = posixpath.dirname(parent)

        done_message = (
            tr("task_done_dlc", count=len(installed))
            if installed
            else tr("task_done")
        )
        tasks.update(
            task_id, TaskStatus.DONE, 100, done_message,
            result={
                "dlc": len(installed),
                "import_required": result.get("import_required", False),
            },
        )
    except (AuroraSyncError, FTPError) as exc:
        logger.error("Синхронизация %r не удалась: %s", name, exc)
        tasks.update(task_id, TaskStatus.ERROR, error=str(exc),
                     message=tr("task_error"))
    except Exception as exc:  # noqa: BLE001
        logger.exception("Неожиданная ошибка при синхронизации %r", name)
        tasks.update(task_id, TaskStatus.ERROR, error=str(exc),
                     message=tr("task_error"))


# --------------------------------------------------------------------- #
# Страница игры на консоли
# --------------------------------------------------------------------- #
# Арты для игр, которых нет в библиотеке сервера, скачиваются с TheGamesDB
# и кэшируются в config/console_meta/<sha1(папка)>/
_CONSOLE_META_DIR = CONFIG_DIR / "console_meta"
_console_meta_inflight: set[str] = set()


def _console_slug(folder: str) -> str:
    return hashlib.sha1(folder.encode("utf-8")).hexdigest()[:12]


def _norm(value: str) -> str:
    """Нормализация имени для сравнения: только буквы и цифры, нижний регистр."""
    return re.sub(r"[^a-zа-яё0-9]+", "", value.lower())


# Карта установок: имя папки на консоли -> игра библиотеки.
# Заполняется при установке через приложение — позволяет связать игру,
# даже когда имя GOD-папки не совпадает с именем в библиотеке
# (например, конвертер назвал папку просто TitleID).
_INSTALL_MAP_FILE = CONFIG_DIR / "console_map.json"
_HEX_FOLDER_RE = re.compile(r"^[0-9A-Fa-f]{8}$")


def _read_install_map(settings: Settings) -> dict:
    try:
        data = json.loads(_INSTALL_MAP_FILE.read_text(encoding="utf-8"))
        return data.get(_cache_key(settings), {})
    except Exception:  # noqa: BLE001 — нет файла или битый JSON
        return {}


def _write_install_map(settings: Settings, mapping: dict) -> None:
    try:
        data = json.loads(_INSTALL_MAP_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        data = {}
    data[_cache_key(settings)] = mapping
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        _INSTALL_MAP_FILE.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError as exc:
        logger.warning("Не удалось сохранить карту установок: %s", exc)


def _library_title_id(game: Game) -> str | None:
    """TitleID игры библиотеки: hex-подпапка или поле title_id в game.yml."""
    return find_title_id(Path(game.path)) or (
        game.metadata.title_id if game.metadata else None
    )


def _find_library_match(
    service: GameService, display_name: str, folder: str,
    install_map: dict | None = None,
) -> Game | None:
    """Ищет игру консоли в библиотеке сервера.

    Порядок: карта установок -> точное совпадение имён -> TitleID
    (для папок, названных hex-кодом).
    """
    if install_map:
        entry = install_map.get(folder)
        if entry:
            game = service._cache.get(entry.get("game_id"))
            if game is not None:
                return game

    targets = {n for n in (_norm(display_name), _norm(folder)) if n}
    if targets:
        for game in service._cache.values():
            candidates = {_norm(game.name), _norm(Path(game.path).name)} - {""}
            if candidates & targets:
                return game

    if _HEX_FOLDER_RE.match(folder):
        wanted = folder.upper()
        for game in service._cache.values():
            if _library_title_id(game) == wanted:
                return game
    return None


async def _ensure_library_cache(settings: Settings, service: GameService) -> None:
    """Сканирует библиотеку, если она ещё не сканировалась в этом процессе."""
    if service._cache:
        return
    try:
        await service.scan(settings.games_path)
    except FileNotFoundError:
        pass


def _read_console_meta(meta_dir: Path) -> dict | None:
    try:
        return json.loads((meta_dir / "meta.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — файла нет или он битый
        return None


async def _ensure_console_meta(
    service: GameService, game_name: str, meta_dir: Path
) -> dict | None:
    """Мета и арты игры консоли: из кэша, либо быстро планируется загрузка.

    Файлы картинок докачиваются в фоне (CDN TheGamesDB бывает очень
    медленным): meta.json пишется сразу после быстрых API-вызовов,
    а эндпоинт картинок отдаёт заглушку, пока файл не докачался.
    """
    cached = _read_console_meta(meta_dir)
    if cached is not None:
        return cached
    slug = meta_dir.name
    if slug in _console_meta_inflight:
        return None  # другой запрос уже готовит — при повторном заходе будет
    _console_meta_inflight.add(slug)
    try:
        plan = await service.metadata.plan_artwork_from_api(game_name)
        if plan is None:
            return None
        files = plan["files"]
        data = {
            "cover": next((n for n in files if n.startswith("cover.")), None),
            "bg": next((n for n in files if n.startswith("bg.")), None),
            "logo": next((n for n in files if n.startswith("logo.")), None),
            "screenshots": sorted(n for n in files if n.startswith("ss_")),
            "overview": plan["overview"],
            "release_date": plan["release_date"],
            "players": plan["players"],
            "genre": plan["genre"],
            "developer": plan["developer"],
        }
        try:
            meta_dir.mkdir(parents=True, exist_ok=True)
            (meta_dir / "meta.json").write_text(
                json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError as exc:
            logger.warning("Не удалось сохранить мету консоли %s: %s", slug, exc)
        asyncio.create_task(_download_console_meta(service, files, meta_dir))
        return data
    finally:
        _console_meta_inflight.discard(slug)


async def _download_console_meta(
    service: GameService, files: dict[str, str], meta_dir: Path
) -> None:
    """Фоновая докачка артов; после завершения чистит meta.json от недокачанного."""
    try:
        await service.metadata.download_artwork(files, meta_dir)
        meta = _read_console_meta(meta_dir)
        if meta is None:
            return
        for key in ("cover", "bg", "logo"):
            if meta.get(key) and not (meta_dir / meta[key]).is_file():
                meta[key] = None
        meta["screenshots"] = [
            n for n in meta.get("screenshots", []) if (meta_dir / n).is_file()
        ]
        (meta_dir / "meta.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except Exception as exc:  # noqa: BLE001 — фоновая задача, просто логируем
        logger.warning("Фоновое скачивание артов %s не удалось: %s", meta_dir.name, exc)


def _console_entry(settings: Settings, folder: str) -> InstalledGame | None:
    """Запись об игре из кэша консоли (память, затем диск)."""
    key = _cache_key(settings)
    cached = _console_cache.get(key)
    games = cached[1] if cached else (_read_disk_cache(key) or [])
    return next((g for g in games if g.path == folder), None)


@router.get("/console/games/{name}/details", response_model=ConsoleGameDetails)
async def console_game_details(name: str) -> ConsoleGameDetails:
    """Данные страницы игры, установленной на консоли.

    Если игра есть в библиотеке сервера — берём её метаданные и арты;
    иначе подтягиваем арты с TheGamesDB в кэш console_meta.
    """
    settings = load_settings()
    service = _game_service_instance(settings)
    await _ensure_library_cache(settings, service)

    entry = _console_entry(settings, name)
    display_name = entry.name if entry else name
    details = ConsoleGameDetails(
        name=display_name, path=name, size=entry.size if entry else 0
    )

    match = _find_library_match(
        service, display_name, name, _read_install_map(settings)
    )
    if match is not None:
        details.library_game_id = match.id
        details.name = match.name
        details.cover_url = (
            match.cover_url
            if match.cover_url
            else (f"/api/games/{match.id}/cover" if service.cover_file(match.id) else None)
        )
        details.bg_url = match.bg_url
        details.logo_url = match.logo_url
        if match.metadata:
            meta = match.metadata
            details.genre = meta.genre
            details.release_date = meta.release_date
            details.developer = meta.developer
            details.age_rating = meta.age_rating
            details.description = meta.description
            details.players = meta.players
            details.localization = meta.localization
            details.screenshots = [
                f"/api/games/{match.id}/images/{s}" for s in meta.screenshots
            ]
        return details

    slug = _console_slug(name)
    artwork = await _ensure_console_meta(
        service, display_name, _CONSOLE_META_DIR / slug
    )
    if artwork:
        base = f"/api/console/meta/{slug}/images"
        details.cover_url = f"{base}/{artwork['cover']}" if artwork["cover"] else None
        details.bg_url = f"{base}/{artwork['bg']}" if artwork["bg"] else None
        details.logo_url = f"{base}/{artwork['logo']}" if artwork["logo"] else None
        details.screenshots = [f"{base}/{s}" for s in artwork["screenshots"]]
        details.description = artwork["overview"]
        details.release_date = artwork["release_date"]
        details.players = artwork["players"]
        details.genre = artwork.get("genre")
        details.developer = artwork.get("developer")
    return details


@router.get("/console/games/{name}/cover")
async def console_game_cover(name: str) -> FileResponse:
    """Обложка игры на консоли для плиток (из библиотеки, кэша или заглушка)."""
    settings = load_settings()
    service = _game_service_instance(settings)
    await _ensure_library_cache(settings, service)

    entry = _console_entry(settings, name)
    display_name = entry.name if entry else name

    match = _find_library_match(
        service, display_name, name, _read_install_map(settings)
    )
    if match is not None:
        cover = service.cover_file(match.id)
        if cover is not None:
            return _image_response(cover)

    meta_dir = _CONSOLE_META_DIR / _console_slug(name)
    meta = _read_console_meta(meta_dir)
    if meta and meta.get("cover"):
        cover = meta_dir / meta["cover"]
        if cover.is_file():
            return _image_response(cover)

    # Подтянем арты в фоне — при следующем открытии обложка уже будет
    asyncio.create_task(_ensure_console_meta(service, display_name, meta_dir))
    return _image_response(PLACEHOLDER)


@router.get("/console/meta/{slug}/images/{filename}")
async def console_meta_image(slug: str, filename: str) -> FileResponse:
    """Отдаёт арт из кэша console_meta (slug — sha1, защита от traversal).

    Пока фоновая загрузка не докачала файл — отдаётся заглушка.
    """
    if not re.fullmatch(r"[0-9a-f]{12}", slug) or Path(filename).name != filename:
        raise HTTPException(status_code=404, detail=tr("image_not_found"))
    file = _CONSOLE_META_DIR / slug / filename
    if not file.is_file():
        return _image_response(PLACEHOLDER)
    return _image_response(file)


# --------------------------------------------------------------------- #
# Копирование с консоли на сервер
# --------------------------------------------------------------------- #


@router.post("/console/games/{name}/download", response_model=TaskInfo, status_code=202)
async def download_console_game(name: str) -> TaskInfo:
    """Копирует игру с консоли в библиотеку сервера (в фоне)."""
    settings = load_settings()
    task = tasks.create(kind="download", game_name=name)
    asyncio.create_task(_run_download(task.id, name, settings))
    return task


async def _run_download(task_id: str, name: str, settings: Settings) -> None:
    """Скачивание по FTP -> права www-data -> индексация в Nextcloud."""
    remote_path = posixpath.join(settings.console_games_path, name)
    local_path = Path(settings.games_path) / name
    try:
        tasks.update(task_id, TaskStatus.UPLOADING, 0, tr("task_downloading"))
        await _ftp(settings).download_folder(
            remote_path,
            local_path,
            progress_cb=lambda received, total: tasks.update(
                task_id, TaskStatus.UPLOADING,
                (received * 100 // total) if total else 0,
                tr(
                    "task_download_progress",
                    received=_human(received), total=_human(total),
                ),
            ),
        )
        tasks.update(task_id, TaskStatus.UPLOADING, 100, tr("task_nextcloud_index"))
        _chown_to_www_data(local_path)
        await _nextcloud_rescan(name)
        tasks.update(task_id, TaskStatus.DONE, 100, tr("task_done"))
        logger.info("Игра %r скопирована на сервер в %s", name, local_path)
    except FTPError as exc:
        logger.error("Скачивание %r не удалось: %s", name, exc)
        tasks.update(task_id, TaskStatus.ERROR, error=str(exc), message=tr("task_error"))
    except Exception as exc:  # noqa: BLE001
        logger.exception("Неожиданная ошибка при скачивании %r", name)
        tasks.update(task_id, TaskStatus.ERROR, error=str(exc), message=tr("task_error"))


def _chown_to_www_data(path: Path) -> None:
    """Рекурсивно отдаёт файлы www-data (uid 33), чтобы их видел Nextcloud.

    Best-effort: работает только в контейнере на Linux с правами root.
    """
    try:
        for entry in [path, *path.rglob("*")]:
            os.chown(entry, 33, 33)
    except (AttributeError, OSError) as exc:
        logger.warning("Не удалось сменить владельца %s: %s", path, exc)


async def _nextcloud_rescan(folder: str) -> None:
    """Просит Nextcloud проиндексировать новую папку через Docker API.

    Сокет Docker монтируется в контейнер опционально; без него папка
    проиндексируется при очередном фоновом сканировании Nextcloud.
    """
    if not Path("/var/run/docker.sock").exists():
        return
    try:
        transport = httpx.AsyncHTTPTransport(uds="/var/run/docker.sock")
        async with httpx.AsyncClient(
            transport=transport, base_url="http://docker", timeout=180
        ) as client:
            resp = await client.post(
                "/containers/nextcloud-app-1/exec",
                json={
                    "User": "www-data",
                    "AttachStdout": True,
                    "AttachStderr": True,
                    "Cmd": [
                        "php", "occ", "files:scan",
                        f"--path=/xbox360/files/{folder}",
                    ],
                },
            )
            resp.raise_for_status()
            exec_id = resp.json()["Id"]
            start = await client.post(
                f"/exec/{exec_id}/start", json={"Detach": False, "Tty": False}
            )
            start.raise_for_status()
        logger.info("Nextcloud проиндексировал папку %s", folder)
    except Exception as exc:  # noqa: BLE001 — индексация не критична
        logger.warning("Не удалось запустить индексацию Nextcloud: %s", exc)


# --------------------------------------------------------------------- #
# Задачи
# --------------------------------------------------------------------- #


@router.get("/tasks", response_model=list[TaskInfo])
async def list_tasks() -> list[TaskInfo]:
    """Все задачи (свежие первыми) для отображения статусов."""
    return tasks.list()


@router.get("/tasks/{task_id}", response_model=TaskInfo)
async def get_task(task_id: str) -> TaskInfo:
    task = tasks.get(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=tr("task_not_found"))
    return task


# --------------------------------------------------------------------- #


async def _fill_covers(service: GameService, games: list[Game]) -> None:
    """Фоновая докачка обложек для игр без локальной обложки."""
    for game in games:
        if game.cover_url is None:
            await service.ensure_cover(game)


def _human(size: int) -> str:
    """Человекочитаемый размер для сообщений о прогрессе."""
    value = float(size)
    units = (tr("unit_b"), tr("unit_kb"), tr("unit_mb"), tr("unit_gb"))
    for unit in units:
        if value < 1024 or unit == units[-1]:
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} {units[-1]}"
