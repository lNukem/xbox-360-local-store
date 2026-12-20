"""Тесты FTP-сервиса с подменой ftplib.FTP фейковым сервером."""
from __future__ import annotations

import ftplib
import posixpath

import pytest

from backend.services import ftp_service
from backend.services.ftp_service import FTPError, FTPService


class FakeFTP:
    """Имитация FTP-сервера консоли с файловой системой в памяти.

    Файловая система — вложенные словари: dict = каталог, int = размер файла.
    """

    # Сколько первых подключений должно упасть (для теста переподключения)
    fail_connects: int = 0
    instances: list["FakeFTP"] = []

    def __init__(self) -> None:
        self.cwd_path = "/"
        self.fs: dict = {}
        FakeFTP.instances.append(self)

    # -- соединение ----------------------------------------------------

    def connect(self, host: str, port: int, timeout: int = 0) -> None:
        if FakeFTP.fail_connects > 0:
            FakeFTP.fail_connects -= 1
            raise OSError("connection refused")

    def login(self, user: str, password: str) -> None:
        if not user:
            raise ftplib.error_perm("530 Login failed")

    def voidcmd(self, _cmd: str) -> None:
        pass

    def quit(self) -> None:
        pass

    def close(self) -> None:
        pass

    # -- навигация ------------------------------------------------------

    def _resolve(self, path: str) -> str:
        if not path.startswith("/"):
            path = posixpath.join(self.cwd_path, path)
        return posixpath.normpath(path)

    def _node(self, path: str):
        node = self.fs
        path = self._resolve(path)
        if path == "/":
            return node
        for part in path.strip("/").split("/"):
            if not isinstance(node, dict) or part not in node:
                raise ftplib.error_perm("550 Not found")
            node = node[part]
        return node

    def cwd(self, path: str) -> None:
        node = self._node(path)
        if not isinstance(node, dict):
            raise ftplib.error_perm("550 Not a directory")
        self.cwd_path = self._resolve(path)

    def mkd(self, path: str) -> None:
        resolved = self._resolve(path)
        parent = self._node(posixpath.dirname(resolved))
        name = posixpath.basename(resolved)
        if name in parent:
            raise ftplib.error_perm("550 File exists")
        parent[name] = {}

    def nlst(self, path: str = ".") -> list[str]:
        node = self._node(path)
        if isinstance(node, dict):
            base = self._resolve(path)
            return [posixpath.join(base, name) for name in node]
        return [self._resolve(path)]

    # -- файлы ------------------------------------------------------------

    def storbinary(self, cmd: str, fh, callback=None) -> None:
        name = cmd.split(" ", 1)[1]
        node = self._node(self.cwd_path)
        size = 0
        while block := fh.read(8192):
            size += len(block)
            if callback:
                callback(block)
        node[name] = size

    def size(self, path: str) -> int:
        node = self._node(path)
        if isinstance(node, dict):
            raise ftplib.error_perm("550 Is a directory")
        return node

    def delete(self, path: str) -> None:
        resolved = self._resolve(path)
        parent = self._node(posixpath.dirname(resolved))
        name = posixpath.basename(resolved)
        if name not in parent or isinstance(parent[name], dict):
            raise ftplib.error_perm("550 Not found")
        del parent[name]

    def rmd(self, path: str) -> None:
        resolved = self._resolve(path)
        parent = self._node(posixpath.dirname(resolved))
        name = posixpath.basename(resolved)
        node = parent.get(name)
        if not isinstance(node, dict) or node:
            raise ftplib.error_perm("550 Directory not empty")
        del parent[name]


@pytest.fixture(autouse=True)
def fake_ftp(monkeypatch: pytest.MonkeyPatch):
    FakeFTP.fail_connects = 0
    FakeFTP.instances = []
    monkeypatch.setattr(ftp_service.ftplib, "FTP", FakeFTP)
    monkeypatch.setattr(ftp_service.time, "sleep", lambda _s: None)
    yield FakeFTP


def make_service(workers: int = 1) -> FTPService:
    # workers=1: в тестах фейк один на всех, параллельность недопустима
    return FTPService("192.168.10.50", 21, "xbox", "xbox", retries=3, workers=workers)


# --------------------------------------------------------------------- #


async def test_upload_folder_recursively(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "a.bin").write_bytes(b"x" * 100)
    (tmp_path / "sub" / "b.bin").write_bytes(b"y" * 50)

    progress: list[tuple[int, int]] = []
    await make_service().upload_folder(
        tmp_path, "/Hdd1/Games/MyGame", lambda sent, total: progress.append((sent, total))
    )

    fs = FakeFTP.instances[0].fs
    assert fs["Hdd1"]["Games"]["MyGame"]["a.bin"] == 100
    assert fs["Hdd1"]["Games"]["MyGame"]["sub"]["b.bin"] == 50
    assert progress[-1] == (150, 150)


async def test_delete_and_list_shared_fs(monkeypatch):
    """Удаление и листинг проверяем через единый подготовленный инстанс."""
    service = make_service()

    # Подменяем _connect, чтобы вернуть заранее наполненный фейк
    prepared = FakeFTP()
    prepared.fs = {
        "Hdd1": {
            "Games": {
                "GameA": {"file1.bin": 100, "dlc": {"file2.bin": 20}},
                "GameB": {"g.bin": 7},
            }
        }
    }
    monkeypatch.setattr(service, "_connect", lambda: prepared)

    # Листинг: две игры с рекурсивными размерами
    # (отображаемое имя совпадает с именем папки — GOD-заголовков нет)
    games = await service.list_games("/Hdd1/Games")
    assert sorted(games) == [
        ("GameA", "GameA", 120),
        ("GameB", "GameB", 7),
    ]

    # Рекурсивное удаление
    await service.delete_folder("/Hdd1/Games/GameA")
    assert prepared.fs == {"Hdd1": {"Games": {"GameB": {"g.bin": 7}}}}


async def test_delete_missing_folder_raises(monkeypatch):
    service = make_service()
    prepared = FakeFTP()
    prepared.fs = {}
    monkeypatch.setattr(service, "_connect", lambda: prepared)

    with pytest.raises(FTPError, match="не найдена"):
        await service.delete_folder("/Hdd1/Games/Nope")


async def test_reconnect_on_failure():
    FakeFTP.fail_connects = 2  # первые две попытки падают
    service = make_service()
    ftp = service._connect()  # третья попытка успешна (retries=3)
    assert isinstance(ftp, FakeFTP)


async def test_error_after_retries_exceeded():
    FakeFTP.fail_connects = 5
    with pytest.raises(FTPError, match="Не удалось подключиться"):
        make_service()._connect()

# --------------------------------------------------------------------- #
# Имитация FTP консоли Aurora: NLST игнорирует путь и отдаёт длинный
# формат, MLSD нет, имена игр читаются из GOD-заголовков
# --------------------------------------------------------------------- #


def make_god_header(display_name: str, total_size: int = 8192) -> bytes:
    """Синтезирует начало GOD-контейнера с именем по смещению 0x411 (UTF-16BE)."""
    header = bytearray(total_size)
    header[0:4] = b"CON "
    encoded = display_name.encode("utf-16-be")
    header[0x411:0x411 + len(encoded)] = encoded
    return bytes(header)


class AuroraFTP(FakeFTP):
    """Фейк в стиле Aurora: NLST всегда листит текущий каталог длинным форматом."""

    def __init__(self) -> None:
        super().__init__()
        self.god_data: dict[str, bytes] = {}  # абсолютный путь -> байты файла

    def nlst(self, _path: str = ".") -> list[str]:
        node = self._node(self.cwd_path)
        lines = []
        for name, value in node.items():
            if isinstance(value, dict):
                lines.append(f"drwxrwxrwx   1 root root             0 Jan 20 2026 {name}")
            else:
                lines.append(f"-rwxrwxrwx   1 root root         {value} Nov 22 2005 {name}")
        return lines

    def voidresp(self) -> str:
        return "226 Transfer complete"

    def retrbinary(self, cmd: str, callback, blocksize: int = 8192) -> None:
        path = self._resolve(cmd.split(" ", 1)[1])
        data = self.god_data.get(path, b"")
        for offset in range(0, len(data), blocksize):
            callback(data[offset:offset + blocksize])


async def test_aurora_style_listing_with_god_names(monkeypatch):
    """Aurora: имена игр читаются из GOD-заголовков, размеры — из листинга."""
    service = make_service()
    prepared = AuroraFTP()
    prepared.fs = {
        "Hdd1": {
            "Content": {
                "0000000000000000": {
                    "4D530805": {
                        "00007000": {"64314BE3A1A936235E17": 45056},
                    },
                    "Battlefield Hardline RUSSOUND": {"setup.bin": 5},
                }
            }
        }
    }
    prepared.god_data[
        "/Hdd1/Content/0000000000000000/4D530805/00007000/64314BE3A1A936235E17"
    ] = make_god_header("Alan Wake")
    monkeypatch.setattr(service, "_connect", lambda: prepared)

    games = await service.list_games("/Hdd1/Content/0000000000000000")
    assert sorted(games) == [
        ("Alan Wake", "4D530805", 45056),
        ("Battlefield Hardline RUSSOUND", "Battlefield Hardline RUSSOUND", 5),
    ]


async def test_listing_hides_dlc_only_title_folders(monkeypatch):
    """Папка TitleID только с DLC/TU (создана установкой допов) — не игра."""
    service = make_service()
    prepared = AuroraFTP()
    prepared.fs = {
        "Hdd1": {
            "Content": {
                "0000000000000000": {
                    "BioShock Infinite": {"00007000": {"GAME": 40000}},
                    "5454085D": {"00000002": {"DLC1": 5000}},  # склад DLC
                    "41560815": {"00000002": {"D1": 1}, "000B0000": {"TU": 2}},
                    "4D530805": {"00007000": {"64314BE3": 45056}},  # игра в hex-папке
                }
            }
        }
    }
    prepared.god_data[
        "/Hdd1/Content/0000000000000000/BioShock Infinite/00007000/GAME"
    ] = make_god_header("BioShock Infinite")
    prepared.god_data[
        "/Hdd1/Content/0000000000000000/4D530805/00007000/64314BE3"
    ] = make_god_header("Alan Wake")
    monkeypatch.setattr(service, "_connect", lambda: prepared)

    games = await service.list_games("/Hdd1/Content/0000000000000000")
    assert sorted(games) == [
        ("Alan Wake", "4D530805", 45056),
        ("BioShock Infinite", "BioShock Infinite", 40000),
    ]


async def test_aurora_style_delete(monkeypatch):
    """Aurora: рекурсивное удаление через CWD-навигацию."""
    service = make_service()
    prepared = AuroraFTP()
    prepared.fs = {
        "Hdd1": {
            "Content": {
                "0000000000000000": {
                    "4D530805": {"00007000": {"64314BE3A1A936235E17": 45056}},
                }
            }
        }
    }
    monkeypatch.setattr(service, "_connect", lambda: prepared)

    await service.delete_folder("/Hdd1/Content/0000000000000000/4D530805")
    assert prepared.fs == {"Hdd1": {"Content": {"0000000000000000": {}}}}


async def test_path_normalization():
    """Пути с обратными слэшами (из проводника Windows) нормализуются."""
    assert FTPService._normalize(r"\Xbox360\System\Hdd1\Games") == "/Xbox360/System/Hdd1/Games"
    assert FTPService._normalize("Hdd1/Games/") == "/Hdd1/Games"
    assert FTPService._normalize("/Hdd1/Games") == "/Hdd1/Games"


async def test_listing_parallel_workers():
    """Параллельный листинг: каждый воркер — своё соединение, ФС общая."""
    shared_fs = {
        "Hdd1": {
            "Content": {
                "0000000000000000": {
                    f"GAME{i:04d}": {"00007000": {f"F{i:04d}": 1000 + i}}
                    for i in range(10)
                }
            }
        }
    }
    god_data = {
        f"/Hdd1/Content/0000000000000000/GAME{i:04d}/00007000/F{i:04d}":
        make_god_header(f"Game {i}")
        for i in range(10)
    }

    class SharedAuroraFTP(AuroraFTP):
        def __init__(self) -> None:
            super().__init__()
            self.fs = shared_fs
            self.god_data = god_data

    service = make_service(workers=4)
    service._connect = lambda: SharedAuroraFTP()  # у каждого воркера свой фейк

    games = await service.list_games("/Hdd1/Content/0000000000000000")
    assert len(games) == 10
    for i, (display, folder, size) in enumerate(games):
        assert display == f"Game {i}"  # сортировка по имени
        assert folder == f"GAME{i:04d}"
        assert size == 1000 + i
