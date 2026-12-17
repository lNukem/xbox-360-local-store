"""Работа с FTP-сервером консоли Xbox 360 (Aurora/FSD).

Особенности FTP консоли, которые учитывает сервис:
- NLST игнорирует аргумент пути — листинг всегда идёт для текущего каталога,
  поэтому перед чтением делается CWD в нужную папку;
- NLST возвращает строки в длинном формате LIST
  ("drwxrwxrwx 1 root root 0 Jan 01 2000 Hdd1") — они разбираются парсером;
- MLSD не поддерживается.

ftplib — синхронная библиотека, поэтому все операции обёрнуты в
asyncio.to_thread, чтобы не блокировать event loop FastAPI.
При обрыве соединения выполняется переподключение (до retries попыток).
"""
from __future__ import annotations

import asyncio
import ftplib
import logging
import posixpath
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable

from .i18n import tr

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[int, int], None]  # (байт отправлено, байт всего)

# Глобальная сериализация FTP-операций: у Aurora лимит ~3 одновременных
# соединения, а удаление файлов не работает, пока другая сессия находится
# внутри того же каталога — поэтому тяжёлые операции не должны пересекаться
_OPERATION_LOCK = threading.Lock()

# Строка длинного формата: perms, ссылки, владелец, группа, размер, дата, имя
_LONG_LINE_RE = re.compile(
    r"^([d-])\S*\s+\d+\s+\S+\s+\S+\s+(\d+)\s+\w+\s+\d+\s+[\d:]+\s+(.+)$"
)

# GOD-контейнер: магия STFS и смещение отображаемого имени (UTF-16BE, 0x80 байт)
_STFS_MAGICS = (b"CON ", b"LIVE", b"PIRS")
_STFS_NAME_OFFSET = 0x411
_STFS_NAME_SIZE = 0x80
_STFS_HEADER_END = _STFS_NAME_OFFSET + _STFS_NAME_SIZE

# Папка TitleID в корне Content/0000000000000000 — место DLC/TU (и XBLA).
# Если внутри только доп. контент, это не игра, а склад допов к ней —
# в списке игр такая папка дублирует саму игру (имя в STFS то же).
_HEX8_NAME_RE = re.compile(r"^[0-9A-Fa-f]{8}$")
_DLC_ONLY_SUBDIRS = frozenset({"00000002", "000B0000", "FFFFFFFF"})


class _AbortTransfer(Exception):
    """Служебное исключение для досрочного обрыва RETR после чтения заголовка."""


class FTPError(Exception):
    """Ошибка FTP-операции с понятным сообщением для пользователя."""


class FTPService:
    """FTP-клиент для загрузки, удаления и листинга игр на консоли."""

    def __init__(
        self,
        host: str,
        port: int = 21,
        user: str = "xbox",
        password: str = "xbox",
        timeout: int = 15,
        retries: int = 3,
        workers: int = 3,  # у FTP Aurora лимит ~3 одновременных соединения
    ) -> None:
        self.host = host
        self.port = port
        self.user = user
        self._password = password
        self.timeout = timeout
        self.retries = retries
        self.workers = workers  # параллельных FTP-соединений при листинге

    # ------------------------------------------------------------------ #
    # Подключение и навигация (синхронно, выполняется в потоке)
    # ------------------------------------------------------------------ #

    def _connect(self) -> ftplib.FTP:
        """Открывает соединение с повторными попытками."""
        last_error: Exception | None = None
        for attempt in range(1, self.retries + 1):
            try:
                ftp = ftplib.FTP()
                ftp.connect(self.host, self.port, timeout=self.timeout)
                ftp.login(self.user, self._password)
                ftp.voidcmd("TYPE I")
                return ftp
            except Exception as exc:  # noqa: BLE001 — любые ошибки сокета/FTP
                last_error = exc
                logger.warning(
                    "FTP: попытка %d/%d подключения к %s:%d не удалась: %s",
                    attempt, self.retries, self.host, self.port, exc,
                )
                if attempt < self.retries:
                    time.sleep(2)
        raise FTPError(
            tr(
                "ftp_connect_failed",
                host=self.host, port=self.port, error=last_error,
            )
        )

    @staticmethod
    def _normalize(path: str) -> str:
        """Приводит путь к виду /Hdd1/Games (консоль понимает только такие)."""
        normalized = path.replace("\\", "/").strip().rstrip("/")
        if not normalized.startswith("/"):
            normalized = "/" + normalized
        return normalized

    def _mkdirs(self, ftp: ftplib.FTP, remote_dir: str) -> None:
        """Создаёт цепочку каталогов, игнорируя уже существующие."""
        ftp.cwd("/")  # путь всегда строим от корня
        for part in remote_dir.strip("/").split("/"):
            try:
                ftp.mkd(part)
            except ftplib.error_perm:
                pass  # каталог уже существует
            ftp.cwd(part)
        ftp.cwd("/")

    def _is_dir(self, ftp: ftplib.FTP, name: str) -> bool:
        """Определяет каталог через CWD (для серверов с коротким форматом NLST)."""
        try:
            ftp.cwd(name)
            ftp.cwd("..")
            return True
        except ftplib.error_perm:
            return False

    @staticmethod
    def _safe_size(ftp: ftplib.FTP, name: str) -> int:
        try:
            return ftp.size(name) or 0
        except Exception:  # noqa: BLE001 — часть серверов не поддерживает SIZE
            return 0

    def _list_dir(self, ftp: ftplib.FTP, path: str) -> list[tuple[str, bool, int]]:
        """Содержимое папки: [(имя, это_каталог, размер)].

        Работает и с длинным форматом NLST (Aurora/FSD), и с коротким.
        Путь абсолютный — CWD работает из любого текущего каталога,
        лишние обращения к серверу не нужны.
        """
        try:
            ftp.cwd(path)
        except ftplib.error_perm as exc:
            raise FTPError(tr("ftp_folder_not_found", path=path, error=exc)) from exc

        entries: list[tuple[str, bool, int]] = []
        for line in ftp.nlst():
            match = _LONG_LINE_RE.match(line)
            if match:
                name = match.group(3).strip()
                if name in (".", "..", ""):
                    continue
                entries.append((name, match.group(1) == "d", int(match.group(2))))
            else:
                name = posixpath.basename(line.rstrip("/"))
                if name in (".", "..", ""):
                    continue
                is_dir = self._is_dir(ftp, name)
                size = 0 if is_dir else self._safe_size(ftp, name)
                entries.append((name, is_dir, size))
        return entries

    # ------------------------------------------------------------------ #
    # Операции (синхронно)
    # ------------------------------------------------------------------ #

    @staticmethod
    def _collect_local_files(
        local_path: Path, exclude: set[Path] | None = None
    ) -> list[Path]:
        """Файлы папки для загрузки; exclude — относительные пути файлов,
        которые пропускаются (DLC уезжают в своё место по TitleID, а папка
        может содержать и саму игру — исключать целиком её нельзя)."""
        files = [f for f in local_path.rglob("*") if f.is_file()]
        if exclude:
            files = [
                f for f in files if f.relative_to(local_path) not in exclude
            ]
        return files

    def _upload_folder_sync(
        self,
        local_path: Path,
        remote_path: str,
        progress_cb: ProgressCallback | None,
        exclude: set[Path] | None = None,
    ) -> None:
        # Заранее считаем общий размер для прогресса
        files = self._collect_local_files(local_path, exclude)
        total = sum(f.stat().st_size for f in files)
        sent = 0

        with _OPERATION_LOCK:
            ftp = self._connect()
            try:
                for local_file in files:
                    rel = local_file.relative_to(local_path)
                    remote_dir = posixpath.join(remote_path, *rel.parts[:-1])
                    self._mkdirs(ftp, remote_dir)
                    ftp.cwd("/" + remote_dir.strip("/"))

                    with open(local_file, "rb") as fh:
                        def _on_block(block: bytes, sent_ref=[sent]) -> None:
                            sent_ref[0] += len(block)
                            if progress_cb:
                                progress_cb(sent_ref[0], total)

                        ftp.storbinary(f"STOR {local_file.name}", fh, callback=_on_block)
                        sent += local_file.stat().st_size
                    logger.debug("Загружен файл %s -> %s", local_file, remote_dir)
            finally:
                try:
                    ftp.quit()
                except Exception:  # noqa: BLE001
                    ftp.close()

    def _download_folder_sync(
        self,
        remote_path: str,
        local_path: Path,
        progress_cb: ProgressCallback | None,
    ) -> None:
        with _OPERATION_LOCK:
            ftp = self._connect()
            try:
                files = self._collect_remote_files(ftp, remote_path, local_path)
                total = sum(size for _, _, size in files)
                received = 0
                for remote_file, local_file, _size in files:
                    local_file.parent.mkdir(parents=True, exist_ok=True)

                    with open(local_file, "wb") as fh:
                        def _on_block(block: bytes, recv_ref=[received]) -> None:
                            fh.write(block)
                            recv_ref[0] += len(block)
                            if progress_cb:
                                progress_cb(recv_ref[0], total)

                        ftp.retrbinary(
                            f"RETR {remote_file}", _on_block, blocksize=262144,
                        )
                        received += _size
                    logger.debug("Скачан файл %s -> %s", remote_file, local_file)
            finally:
                try:
                    ftp.quit()
                except Exception:  # noqa: BLE001
                    ftp.close()

    def _collect_remote_files(
        self, ftp: ftplib.FTP, remote: str, local: Path
    ) -> list[tuple[str, Path, int]]:
        """Плоский список (удалённый файл, локальный файл, размер)."""
        result: list[tuple[str, Path, int]] = []
        for name, is_dir, size in self._list_dir(ftp, remote):
            if is_dir:
                result += self._collect_remote_files(
                    ftp, posixpath.join(remote, name), local / name
                )
            else:
                result.append((posixpath.join(remote, name), local / name, size))
        return result

    def _delete_folder_sync(self, remote_path: str) -> None:
        with _OPERATION_LOCK:
            ftp = self._connect()
            try:
                self._delete_recursive(ftp, remote_path)
            finally:
                try:
                    ftp.quit()
                except Exception:  # noqa: BLE001
                    ftp.close()

    def _delete_recursive(self, ftp: ftplib.FTP, path: str) -> None:
        for name, is_dir, _size in self._list_dir(ftp, path):
            full = posixpath.join(path, name)
            if is_dir:
                self._delete_recursive(ftp, full)
            else:
                self._remove_with_retry(ftp, full, is_dir=False)
        self._remove_with_retry(ftp, path, is_dir=True)

    def _delete_file_sync(self, remote_path: str) -> None:
        with _OPERATION_LOCK:
            ftp = self._connect()
            try:
                self._remove_with_retry(ftp, remote_path, is_dir=False)
            finally:
                try:
                    ftp.quit()
                except Exception:  # noqa: BLE001
                    ftp.close()

    def _remove_dir_sync(self, remote_path: str) -> None:
        """RMD пустой папки; на непустой консоль ответит ошибкой."""
        with _OPERATION_LOCK:
            ftp = self._connect()
            try:
                self._remove_with_retry(ftp, remote_path, is_dir=True)
            finally:
                try:
                    ftp.quit()
                except Exception:  # noqa: BLE001
                    ftp.close()

    @staticmethod
    def _remove_with_retry(ftp: ftplib.FTP, path: str, is_dir: bool) -> None:
        """DELE/RMD с повторами: консоль может кратковременно блокировать файл."""
        last_error: Exception | None = None
        for attempt in range(3):
            try:
                (ftp.rmd if is_dir else ftp.delete)(path)
                return
            except ftplib.error_perm as exc:
                last_error = exc
                logger.warning(
                    "FTP: удаление %s, попытка %d/3: %s", path, attempt + 1, exc
                )
                time.sleep(1)
        raise FTPError(tr("ftp_delete_refused", path=path, error=last_error))

    def _scan_game(
        self, ftp: ftplib.FTP, game_dir: str
    ) -> tuple[str | None, int]:
        """Один обход папки игры: возвращает (имя из STFS-заголовка, размер).

        Заодно с суммированием размера находит файлы-контейнеры в подпапках
        типа контента (00007000 — GOD, 00000002 — XBLA, 000D0000 и т.д.).
        Имя читается из самого приоритетного типа; при неудаче — из остальных.
        """
        candidates: dict[str, str] = {}  # тип контента -> первый файл
        total = 0
        stack = [game_dir]
        while stack:
            current = stack.pop()
            try:
                entries = self._list_dir(ftp, current)
            except FTPError:
                continue
            for name, is_dir, size in entries:
                full = posixpath.join(current, name)
                if is_dir:
                    stack.append(full)
                else:
                    total += size
                    parent = posixpath.basename(current).upper()
                    if re.fullmatch(r"[0-9A-F]{8}", parent) and parent not in candidates:
                        candidates[parent] = full

        # Сначала типы с играми, потом всё остальное (например, title updates)
        priority = ("00007000", "00000002", "000D0000")
        ordered = sorted(
            candidates.items(),
            key=lambda kv: priority.index(kv[0]) if kv[0] in priority else 99,
        )
        display_name = None
        for _type, file in ordered:
            display_name = self._read_god_header(ftp, file)
            if display_name:
                break
        return display_name, total

    def _read_god_header(self, ftp: ftplib.FTP, file_path: str) -> str | None:
        """Читает отображаемое имя игры из заголовка GOD-контейнера (STFS).

        Скачиваются только первые ~4 КБ файла, передача обрывается.
        """
        buf = bytearray()

        def _collect(block: bytes) -> None:
            buf.extend(block)
            if len(buf) >= _STFS_HEADER_END:
                raise _AbortTransfer

        try:
            ftp.retrbinary(f"RETR {file_path}", _collect, blocksize=4096)
        except _AbortTransfer:
            try:
                ftp.voidresp()  # забираем ответ сервера на оборванную передачу
            except Exception:  # noqa: BLE001
                pass
        except Exception:  # noqa: BLE001
            return None

        if len(buf) < _STFS_HEADER_END or bytes(buf[:4]) not in _STFS_MAGICS:
            return None
        raw = bytes(buf[_STFS_NAME_OFFSET:_STFS_HEADER_END])
        name = raw.decode("utf-16-be", errors="ignore").split("\x00")[0].strip()
        return name or None

    def _list_games_sync(self, remote_path: str) -> list[tuple[str, str, int]]:
        """Возвращает [(отображаемое имя, имя папки, размер)] для папок игр.

        Игры обрабатываются параллельно пулом из `workers` FTP-соединений.
        """
        with _OPERATION_LOCK:
            ftp = self._connect()
            try:
                entries = self._list_dir(ftp, remote_path)
            finally:
                try:
                    ftp.quit()
                except Exception:  # noqa: BLE001
                    ftp.close()

            dir_names = [name for name, is_dir, _size in entries if is_dir]
            if not dir_names:
                return []

            workers = min(self.workers, len(dir_names))
            chunks = [dir_names[i::workers] for i in range(workers)]
            games: list[tuple[str, str, int]] = []
            with ThreadPoolExecutor(max_workers=workers) as pool:
                for chunk_result in pool.map(
                    lambda chunk: self._list_games_worker(remote_path, chunk), chunks
                ):
                    games.extend(chunk_result)
            games.sort(key=lambda g: g[0].lower())
            return games

    def _is_dlc_only_folder(self, ftp: ftplib.FTP, path: str) -> bool:
        """Папка TitleID только с доп. контентом (00000002/000B0000/FFFFFFFF).

        Такие папки создаёт установка DLC — показывать их в списке игр
        нельзя: заголовок DLC содержит имя игры, и она задваивается.
        Одиночная XBLA-игра (<TitleID>/00000002) тоже попадёт под фильтр —
        сознательная цена за отсутствие дублей.
        """
        try:
            entries = self._list_dir(ftp, path)
        except FTPError:
            return False
        sub_dirs = {
            name.upper() for name, is_dir, _size in entries
            if is_dir and _HEX8_NAME_RE.match(name)
        }
        return bool(sub_dirs) and sub_dirs <= _DLC_ONLY_SUBDIRS

    def _list_games_worker(
        self, remote_path: str, names: list[str]
    ) -> list[tuple[str, str, int]]:
        """Обрабатывает свою порцию игр на отдельном FTP-соединении."""
        ftp = self._connect()
        result: list[tuple[str, str, int]] = []
        try:
            for name in names:
                full = posixpath.join(remote_path, name)
                if _HEX8_NAME_RE.match(name) and self._is_dlc_only_folder(ftp, full):
                    continue  # склад DLC/TU, а не игра
                try:
                    display_name, size = self._scan_game(ftp, full)
                except Exception:  # noqa: BLE001 — соединение могло оборваться
                    logger.warning("FTP: переподключение при обработке %s", full)
                    try:
                        ftp.quit()
                    except Exception:  # noqa: BLE001
                        ftp.close()
                    ftp = self._connect()
                    try:
                        display_name, size = self._scan_game(ftp, full)
                    except Exception:  # noqa: BLE001
                        logger.error("FTP: не удалось прочитать %s", full)
                        display_name, size = None, 0
                result.append((display_name or name, name, size))
        finally:
            try:
                ftp.quit()
            except Exception:  # noqa: BLE001
                ftp.close()
        return result

    def _download_file_sync(self, remote_path: str, local_path: Path) -> None:
        remote_path = self._normalize(remote_path)
        with _OPERATION_LOCK:
            ftp = self._connect()
            try:
                local_path.parent.mkdir(parents=True, exist_ok=True)
                with open(local_path, "wb") as fh:
                    ftp.retrbinary(
                        f"RETR {remote_path}", fh.write, blocksize=262144
                    )
            finally:
                try:
                    ftp.quit()
                except Exception:  # noqa: BLE001
                    ftp.close()

    def _upload_file_sync(
        self,
        local_path: Path,
        remote_path: str,
        progress_cb: Callable[[int], None] | None = None,
    ) -> None:
        remote_path = self._normalize(remote_path)
        remote_dir = posixpath.dirname(remote_path)
        with _OPERATION_LOCK:
            ftp = self._connect()
            try:
                self._mkdirs(ftp, remote_dir)
                ftp.cwd("/" + remote_dir.strip("/"))
                sent = 0
                with open(local_path, "rb") as fh:
                    def _on_block(block: bytes, sent_ref=[sent]) -> None:
                        sent_ref[0] += len(block)
                        if progress_cb:
                            progress_cb(sent_ref[0])

                    ftp.storbinary(
                        f"STOR {posixpath.basename(remote_path)}", fh,
                        callback=_on_block,
                    )
            finally:
                try:
                    ftp.quit()
                except Exception:  # noqa: BLE001
                    ftp.close()

    def _list_dir_public(self, path: str) -> list[tuple[str, bool, int]]:
        """Листинг папки на отдельном соединении (под общим локом)."""
        with _OPERATION_LOCK:
            ftp = self._connect()
            try:
                return self._list_dir(ftp, self._normalize(path))
            finally:
                try:
                    ftp.quit()
                except Exception:  # noqa: BLE001
                    ftp.close()

    # ------------------------------------------------------------------ #
    # Асинхронный интерфейс
    # ------------------------------------------------------------------ #

    async def upload_folder(
        self,
        local_path: str | Path,
        remote_path: str,
        progress_cb: ProgressCallback | None = None,
        exclude: set[Path] | None = None,
    ) -> None:
        """Рекурсивно загружает локальную папку на консоль.

        exclude — пути файлов (относительно local_path), которые не заливаются.
        """
        local = Path(local_path)
        if not local.is_dir():
            raise FTPError(tr("local_folder_not_found", path=local))
        remote_path = self._normalize(remote_path)
        logger.info("Загрузка %s -> %s", local, remote_path)
        await asyncio.to_thread(
            self._upload_folder_sync, local, remote_path, progress_cb, exclude
        )

    async def download_folder(
        self,
        remote_path: str,
        local_path: str | Path,
        progress_cb: ProgressCallback | None = None,
    ) -> None:
        """Рекурсивно скачивает папку с консоли на сервер."""
        local = Path(local_path)
        remote_path = self._normalize(remote_path)
        logger.info("Скачивание с консоли %s -> %s", remote_path, local)
        await asyncio.to_thread(
            self._download_folder_sync, remote_path, local, progress_cb
        )

    async def delete_folder(self, remote_path: str) -> None:
        """Рекурсивно удаляет папку на консоли."""
        remote_path = self._normalize(remote_path)
        logger.info("Удаление с консоли: %s", remote_path)
        await asyncio.to_thread(self._delete_folder_sync, remote_path)

    async def delete_file(self, remote_path: str) -> None:
        """Удаляет один файл на консоли."""
        remote_path = self._normalize(remote_path)
        await asyncio.to_thread(self._delete_file_sync, remote_path)

    async def remove_dir(self, remote_path: str) -> None:
        """Удаляет пустую папку на консоли (RMD)."""
        remote_path = self._normalize(remote_path)
        await asyncio.to_thread(self._remove_dir_sync, remote_path)

    async def list_games(self, remote_path: str) -> list[tuple[str, str, int]]:
        """Список установленных игр: [(отображаемое имя, имя папки, размер)]."""
        return await asyncio.to_thread(
            self._list_games_sync, self._normalize(remote_path)
        )

    async def download_file(self, remote_path: str, local_path: str | Path) -> None:
        """Скачивает один файл с консоли."""
        await asyncio.to_thread(
            self._download_file_sync, remote_path, Path(local_path)
        )

    async def upload_file(
        self,
        local_path: str | Path,
        remote_path: str,
        progress_cb: Callable[[int], None] | None = None,
    ) -> None:
        """Загружает один файл на консоль (каталоги создаются).

        progress_cb — колбэк с числом отправленных байт этого файла.
        """
        await asyncio.to_thread(
            self._upload_file_sync, Path(local_path), remote_path, progress_cb
        )

    async def list_dir(self, remote_path: str) -> list[tuple[str, bool, int]]:
        """Содержимое папки: [(имя, это_каталог, размер)]."""
        return await asyncio.to_thread(self._list_dir_public, remote_path)
