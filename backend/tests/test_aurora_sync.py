"""Тесты генератора .asset и синхронизации с Aurora."""
from __future__ import annotations

import sqlite3
import struct

import pytest
from PIL import Image

from backend.models import GameMetadata
from backend.services import aurora_asset
from backend.services.aurora_sync import (
    _content_db_ids,
    build_import_files,
    find_title_id,
    map_genre,
)

# Эталонный заголовок текстуры 96x64, снятый с оригинальной AuroraAsset.dll
DLL_HEADER_96x64 = bytes.fromhex(
    "0000000300000001000000000000000000000000ffff0000ffff0000"
    "01000002000000860007e05f00000c140000000000000a00"
)


def _gradient(w: int, h: int) -> Image.Image:
    img = Image.new("RGBA", (w, h))
    px = img.load()
    for y in range(h):
        for x in range(w):
            px[x, y] = (x % 256, y % 256, ((x // 32) + (y // 32) * 3) * 40 % 256, 255)
    return img


def test_pack_texture_header_matches_dll():
    header, vid = aurora_asset.build_entry(_gradient(96, 64))
    assert header == DLL_HEADER_96x64
    # pitch: 96*4=384 байта -> выравнивание 512, высота 64
    assert len(vid) == 512 * 64
    # пиксель (1,0): A=255 R=1 G=0 B=0 в позиции 4
    assert vid[4:8] == bytes([255, 1, 0, 0])
    # начало второй строки — по pitch, а не по ширине
    assert vid[512:516] == bytes([255, 0, 1, 0])


def test_build_asset_container_layout():
    header, vid = aurora_asset.build_entry(_gradient(32, 32))
    data = aurora_asset.build_asset({aurora_asset.ASSET_BOXART: (header, vid)})

    magic, version, dsize = struct.unpack(">III", data[:12])
    assert magic == 0x52584541  # 'RXEA'
    assert version == 1
    assert dsize == len(vid) == len(data) - 2048

    flags, sscount = struct.unpack(">II", data[12:20])
    assert flags == 1 << aurora_asset.ASSET_BOXART
    assert sscount == 0

    # запись boxart (индекс 2): offset 0, size = len(vid)
    off, size, ext = struct.unpack(">III", data[20 + 2 * 64:20 + 2 * 64 + 12])
    assert (off, size, ext) == (0, len(vid), 0)
    assert data[20 + 2 * 64 + 12:20 + 2 * 64 + 64] == header
    assert data[2048:] == vid


def test_build_asset_screenshot_flags():
    header, vid = aurora_asset.build_entry(_gradient(32, 32))
    data = aurora_asset.build_asset({
        aurora_asset.ASSET_ICON: (header, vid),
        aurora_asset.ASSET_SCREENSHOT_START: (header, vid),
        aurora_asset.ASSET_SCREENSHOT_START + 1: (header, vid),
    })
    flags, sscount = struct.unpack(">II", data[12:20])
    assert flags & 1 << aurora_asset.ASSET_ICON
    assert sscount == 2


def test_compose_boxart_optional_back_spine():
    front = _gradient(60, 80)
    back = _gradient(40, 80)
    spine = _gradient(5, 80)
    full = aurora_asset.compose_boxart(front, back=back, spine=spine)
    assert full.size == (900, 600)
    fallback = aurora_asset.compose_boxart(front)
    assert fallback.size == (900, 600)


def test_compose_boxart_back_covers_spine_zone():
    """back включает корешок: полоса корешка — из back, spine игнорируется."""
    from PIL import Image
    front = Image.new("RGBA", (60, 85), (255, 0, 0, 255))
    back = Image.new("RGBA", (40, 80), (0, 255, 0, 255))
    spine = Image.new("RGBA", (5, 80), (0, 0, 255, 255))
    img = aurora_asset.compose_boxart(front, back=back, spine=spine)
    spine_x = 900 - round(900 * 0.47) - round(900 * 0.03)
    # точка в зоне корешка (front начинается правее) — цвет back
    assert img.getpixel((spine_x + 5, 300))[:3] == (0, 255, 0)
    # без back корешок рисуется из spine
    img2 = aurora_asset.compose_boxart(front, spine=spine)
    assert img2.getpixel((spine_x + 5, 300))[:3] == (0, 0, 255)


def test_compose_boxart_front_does_not_overlap_back():
    """front не залезает на зону back/корешка: шов ровный, без нахлеста."""
    from PIL import Image
    front = Image.new("RGBA", (575, 800), (255, 0, 0, 255))
    back = Image.new("RGBA", (700, 600), (0, 255, 0, 255))
    img = aurora_asset.compose_boxart(front, back=back)
    front_w = round(900 * 0.47)
    seam = 900 - front_w
    assert img.getpixel((seam, 300))[:3] == (255, 0, 0)
    assert img.getpixel((seam - 1, 300))[:3] == (0, 255, 0)


def test_screenshots_exclude_back_and_spine(tmp_path):
    from backend.services.metadata_service import MetadataService
    covers = tmp_path / "covers"
    covers.mkdir()
    for name in ("front.png", "bg.png", "logo.png", "back.png",
                 "spine.png", "ss_1.png"):
        (covers / name).write_bytes(b"x")
    assert MetadataService().list_screenshots(tmp_path, "covers") == ["ss_1.png"]


def test_find_title_id(tmp_path):
    (tmp_path / "41560817" / "00007000").mkdir(parents=True)
    assert find_title_id(tmp_path) == "41560817"
    (tmp_path / "not-a-tid").mkdir()
    assert find_title_id(tmp_path / "not-a-tid") is None


def test_find_title_id_nested_content_layout(tmp_path):
    """Консольная структура Content/0000000000000000/<TitleID> тоже находится."""
    nested = tmp_path / "Content" / "0000000000000000" / "4e4d07fc"
    (nested / "00007000").mkdir(parents=True)
    assert find_title_id(tmp_path) == "4E4D07FC"


def test_find_title_id_content_folders_are_not_title_id(tmp_path):
    """Игра «папкой» без папки TitleID: 00007000 и т.п. — не TitleID."""
    for content_dir in ("00000002", "00007000", "000B0000"):
        (tmp_path / content_dir / "data").mkdir(parents=True)
    assert find_title_id(tmp_path) is None


def test_find_title_id_from_stfs_header(tmp_path):
    """Игра «папкой»: TitleID читается из заголовка GOD-контейнера."""
    header = bytearray(0x364)
    header[0:4] = b"CON "
    header[0x360:0x364] = (0x5454085D).to_bytes(4, "big")
    god_dir = tmp_path / "00007000"
    god_dir.mkdir()
    (god_dir / "AC8512158A33FFBRUS1C").write_bytes(bytes(header))
    (god_dir / "junk.txt").write_bytes(b"junk")  # не контейнер — игнор
    assert find_title_id(tmp_path) == "5454085D"


def test_find_title_id_from_xex(tmp_path):
    """Распакованная XEX-игра: TitleID из execution info в default.xex."""
    import struct
    header = bytearray(0x200)
    header[0:4] = b"XEX2"
    header[0x40:0x44] = b"\x00\x04\x00\x06"      # id записи execution info
    header[0x44:0x48] = (0x80).to_bytes(4, "big")  # смещение записи
    header[0x80:0x90] = struct.pack(
        ">IIII", 0x24367742, 0, 0, 0x545107D1
    )
    (tmp_path / "default.xex").write_bytes(bytes(header))
    assert find_title_id(tmp_path) == "545107D1"


def test_load_local_metadata_title_id(tmp_path):
    from backend.services.metadata_service import MetadataService
    (tmp_path / "game.yml").write_text(
        "name: Tekken 6\ntitle_id: 4e4d07fc\n", encoding="utf-8"
    )
    meta = MetadataService().load_local_metadata(tmp_path)
    assert meta.title_id == "4E4D07FC"


def test_load_local_metadata_title_id_invalid(tmp_path):
    from backend.services.metadata_service import MetadataService
    (tmp_path / "game.yml").write_text(
        "name: X\ntitle_id: не-hex\n", encoding="utf-8"
    )
    meta = MetadataService().load_local_metadata(tmp_path)
    assert meta.title_id is None


def test_load_local_metadata_localization(tmp_path):
    from backend.services.metadata_service import MetadataService
    (tmp_path / "game.yml").write_text(
        "name: X\nlocalization:\n  text: RU\n  sound: en\n", encoding="utf-8"
    )
    meta = MetadataService().load_local_metadata(tmp_path)
    assert meta.localization == {"text": "ru", "sound": "en"}


def test_load_local_metadata_localization_absent(tmp_path):
    from backend.services.metadata_service import MetadataService
    (tmp_path / "game.yml").write_text("name: X\n", encoding="utf-8")
    meta = MetadataService().load_local_metadata(tmp_path)
    assert meta.localization is None


def _make_content_db(path):
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE ContentItems (Id INTEGER PRIMARY KEY, TitleId INTEGER, "
        "TitleName TEXT, Description TEXT, Developer TEXT, ReleaseDate TEXT)"
    )
    con.execute(
        "INSERT INTO ContentItems (Id, TitleId, TitleName) "
        "VALUES (103, 0x41560817, 'Old Name')"
    )
    con.commit()
    con.close()


def test_content_db_ids(tmp_path):
    db = tmp_path / "content.db"
    _make_content_db(db)
    assert _content_db_ids(db, "41560817") == [103]
    assert _content_db_ids(db, "FFFFFFFF") == []


def test_build_import_files():
    meta = GameMetadata(
        name="Modern Warfare 2",
        description="Описание",
        developer="Infinity Ward",
        publisher="Activision",
        release_date="2009-11-10",
        genre="Шутер от первого лица",
    )
    files = build_import_files(meta)
    assert files["titlename.txt"].decode() == "Modern Warfare 2"
    assert files["description.txt"].decode() == "Описание"
    assert files["developer.txt"].decode() == "Infinity Ward"
    assert files["publisher.txt"].decode() == "Activision"
    assert files["releasedate.txt"].decode() == "2009-11-10"
    assert files["genre.txt"].decode() == "Shooter"


def test_build_import_files_skips_invalid_date():
    meta = GameMetadata(name="X", release_date="2009")
    files = build_import_files(meta)
    assert "releasedate.txt" not in files


def test_map_genre():
    assert map_genre("Шутер от первого лица") == "Shooter"
    assert map_genre("Shooter") == "Shooter"
    assert map_genre("Гонки") == "Racing & Flying"
    assert map_genre("Что-то неизвестное") == "Other"
    assert map_genre(None) is None
