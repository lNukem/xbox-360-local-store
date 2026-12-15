"""Установка DLC и Title Updates в консольное хранилище контента.

Раздачи кладут дополнительный контент рядом с игрой в свободном виде:
- ``content/0000000000000000/<TitleID>/<тип>/<файлы>`` — дамп в стиле
  Horizon; имена папок TitleID/тип при этом могут быть мусорными
  (сцен-релизы любят плейсхолдер FFED2000/FFFFFFFF);
- ``00000002/`` или ``000B0000/`` в корне папки игры;
- ``DLC/`` / ``TU/`` в корне папки игры — россыпь STFS-файлов;
- ``<TitleID>/00000002/`` рядом с ``<TitleID>/00007000/`` — консольный
  дамп «игра + доп. контент» в общей папке TitleID.

Консоль ищет контент строго по пути
``Content/0000000000000000/<TitleID>/<тип контента>/<файл>``, поэтому
настоящие TitleID (смещение 0x360) и тип контента (0x344) читаются из
STFS-заголовка каждого файла — это чинит кривые имена папок раздач.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

# STFS-контейнер: магия и смещения полей заголовка (оба big-endian)
_STFS_MAGICS = (b"CON ", b"LIVE", b"PIRS")
STFS_CONTENT_TYPE_OFFSET = 0x344
STFS_TITLE_ID_OFFSET = 0x360

# Типы контента, которые умеем устанавливать: DLC и Title Update
DLC_CONTENT_TYPES = frozenset({"00000002", "000B0000"})

# Имена папок, в которых раздачи несут доп. контент (корень папки игры)
_HEX8_RE = re.compile(r"^[0-9A-Fa-f]{8}$")
_LOOSE_PAYLOAD_DIR_RE = re.compile(r"(?i)^(dlc|tu|title[ _-]?updates?)$")

# Подпапки TitleID, которые точно не являются самой игрой
_NON_GAME_TYPES = DLC_CONTENT_TYPES | {"FFFFFFFF"}


@dataclass(frozen=True)
class DlcFile:
    """Файл доп. контента с настоящими полями из STFS-заголовка."""

    path: Path
    title_id: str  # "5451086D"
    content_type: str  # "00000002" или "000B0000"


def read_stfs_header(path: Path) -> tuple[str, str] | None:
    """(тип контента, TitleID) из STFS-заголовка файла, иначе None."""
    try:
        with path.open("rb") as fh:
            header = fh.read(STFS_TITLE_ID_OFFSET + 4)
    except OSError:
        return None
    if (
        len(header) < STFS_TITLE_ID_OFFSET + 4
        or header[:4] not in _STFS_MAGICS
    ):
        return None
    content_type = int.from_bytes(
        header[STFS_CONTENT_TYPE_OFFSET:STFS_CONTENT_TYPE_OFFSET + 4], "big"
    )
    title_id = int.from_bytes(
        header[STFS_TITLE_ID_OFFSET:STFS_TITLE_ID_OFFSET + 4], "big"
    )
    if not title_id:
        return None
    return f"{content_type:08X}", f"{title_id:08X}"


def _payload_dirs(game_dir: Path) -> list[Path]:
    """Папки-кандидаты с доп. контентом (только первый уровень игры).

    Папка TitleID с доп. контентом учитывается, только если рядом в ней
    лежит и сама игра (00007000 и т.п.): иначе ``<игра>/<TitleID>/00000002/``
    — это XBLA-игра, а не DLC, и трогать её нельзя.
    """
    try:
        entries = [e for e in game_dir.iterdir() if e.is_dir()]
    except OSError:
        return []
    dirs = []
    for entry in entries:
        if entry.name.lower() == "content":
            dirs.append(entry)  # дамп стиля Horizon, любая глубина внутри
        elif _HEX8_RE.match(entry.name) and entry.name.upper() in DLC_CONTENT_TYPES:
            dirs.append(entry)  # голые 00000002 / 000B0000
        elif _LOOSE_PAYLOAD_DIR_RE.match(entry.name):
            dirs.append(entry)  # DLC/ TU/ "Title Update"/
        elif _HEX8_RE.match(entry.name):
            # Консольный дамп <TitleID>/<тип>: доп. контент — только
            # при наличии соседней папки игры (иначе это XBLA)
            try:
                subs = [
                    s for s in entry.iterdir()
                    if s.is_dir() and _HEX8_RE.match(s.name)
                ]
            except OSError:
                continue
            sub_names = {s.name.upper() for s in subs}
            if sub_names - _NON_GAME_TYPES:
                dirs.extend(
                    s for s in subs if s.name.upper() in DLC_CONTENT_TYPES
                )
    return dirs


def find_content_payloads(game_dir: Path) -> list[DlcFile]:
    """Файлы DLC/TU в папке игры с настоящими TitleID и типом из заголовков."""
    payloads: list[DlcFile] = []
    for base in _payload_dirs(game_dir):
        for file in base.rglob("*"):
            if not file.is_file():
                continue
            info = read_stfs_header(file)
            if info is None:
                continue
            content_type, title_id = info
            if content_type in DLC_CONTENT_TYPES:
                payloads.append(DlcFile(file, title_id, content_type))
    return payloads
