"""Тесты детекта и маршрутизации DLC/TU (dlc_service)."""
from __future__ import annotations

import pytest

from backend.services.dlc_service import (
    DlcFile,
    find_content_payloads,
    read_stfs_header,
)
from backend.services.aurora_sync import find_title_id


def _stfs(content_type: int = 2, title_id: int = 0x5451086D,
          magic: bytes = b"PIRS") -> bytes:
    header = bytearray(0x364)
    header[0:4] = magic
    header[0x344:0x348] = content_type.to_bytes(4, "big")
    header[0x360:0x364] = title_id.to_bytes(4, "big")
    return bytes(header)


def test_read_stfs_header(tmp_path):
    file = tmp_path / "ABC123"
    file.write_bytes(_stfs(content_type=0x000B0000, title_id=0x545407D8))
    assert read_stfs_header(file) == ("000B0000", "545407D8")
    junk = tmp_path / "junk.bin"
    junk.write_bytes(b"not a container at all")
    assert read_stfs_header(junk) is None
    short = tmp_path / "short.bin"
    short.write_bytes(b"CON ")  # заголовок обрезан
    assert read_stfs_header(short) is None


def test_find_payloads_horizon_dump(tmp_path):
    """Дамп стиля Horizon с мусорными именами папок (FFED2000/FFFFFFFF)."""
    dump = tmp_path / "content" / "0000000000000000" / "FFED2000" / "FFFFFFFF"
    dump.mkdir(parents=True)
    (dump / "15E7D80C51B8AEFA").write_bytes(_stfs())
    payloads = find_content_payloads(tmp_path)
    assert payloads == [
        DlcFile(dump / "15E7D80C51B8AEFA", "5451086D", "00000002")
    ]


def test_find_payloads_bare_and_loose_dirs(tmp_path):
    """Голые 00000002/000B0000 и россыпь в DLC/ тоже подхватываются."""
    bare = tmp_path / "00000002"
    bare.mkdir()
    (bare / "file1").write_bytes(_stfs(content_type=2))
    tu = tmp_path / "DLC"
    tu.mkdir()
    (tu / "file2").write_bytes(_stfs(content_type=0x000B0000))
    payloads = find_content_payloads(tmp_path)
    assert {p.content_type for p in payloads} == {"00000002", "000B0000"}


def test_find_payloads_ignores_game_content(tmp_path):
    """GOD-игра (00007000) и XBLA (<TitleID>/00000002) — не DLC."""
    god = tmp_path / "545407D8" / "00007000"
    god.mkdir(parents=True)
    (god / "game").write_bytes(_stfs(content_type=0x00007000))
    xbla = tmp_path / "58411202" / "00000002"
    xbla.mkdir(parents=True)
    (xbla / "arcade").write_bytes(_stfs(content_type=2, title_id=0x58411202))
    assert find_content_payloads(tmp_path) == []


def test_find_payloads_nested_in_title_id(tmp_path):
    """Консольный дамп <TitleID>/{00007000 + 00000002}: DLC подхватываются."""
    god = tmp_path / "434307D4" / "00007000"
    god.mkdir(parents=True)
    (god / "game").write_bytes(_stfs(content_type=0x00007000, title_id=0x434307D4))
    dlc = tmp_path / "434307D4" / "00000002"
    dlc.mkdir(parents=True)
    (dlc / "addon").write_bytes(_stfs(content_type=2, title_id=0x434307D4))
    payloads = find_content_payloads(tmp_path)
    assert payloads == [DlcFile(dlc / "addon", "434307D4", "00000002")]


def test_find_title_id_dlc_container_placeholder(tmp_path):
    """DLC-пак с плейсхолдером FFED2000: TitleID берётся из заголовков."""
    dump = tmp_path / "Content" / "0000000000000000" / "FFED2000" / "FFFFFFFF"
    dump.mkdir(parents=True)
    (dump / "15E7D80C51B8AEFA").write_bytes(_stfs())
    assert find_title_id(tmp_path) == "5451086D"


def test_find_title_id_dlc_container_lowercase_content(tmp_path):
    """Папка content в любом регистре распознаётся как консольная структура."""
    dump = tmp_path / "content" / "0000000000000000" / "FFED2000" / "00000002"
    dump.mkdir(parents=True)
    (dump / "A78A13B309964BE4").write_bytes(_stfs(title_id=0x4156084E))
    assert find_title_id(tmp_path) == "4156084E"


def test_find_title_id_xbla_still_works(tmp_path):
    """XBLA-игра <TitleID>/00000002: TitleID из заголовка совпадает с папкой."""
    xbla = tmp_path / "58411202" / "00000002"
    xbla.mkdir(parents=True)
    (xbla / "arcade").write_bytes(_stfs(content_type=2, title_id=0x58411202))
    assert find_title_id(tmp_path) == "58411202"


def test_collect_local_files_exclude(tmp_path):
    """Исключение пофайловое: игра в content-дереве рядом с DLC не страдает."""
    from backend.services.ftp_service import FTPService
    game_file = tmp_path / "content" / "0000000000000000" / "545107FC" / "00007000" / "game"
    game_file.parent.mkdir(parents=True)
    game_file.write_bytes(b"x")
    dlc_file = tmp_path / "content" / "0000000000000000" / "545107FC" / "00000002" / "dlc"
    dlc_file.parent.mkdir(parents=True)
    dlc_file.write_bytes(b"x")
    readme = tmp_path / "readme.txt"
    readme.write_bytes(b"x")
    files = FTPService._collect_local_files(
        tmp_path, {dlc_file.relative_to(tmp_path)}
    )
    rel = {f.relative_to(tmp_path).as_posix() for f in files}
    assert rel == {
        "content/0000000000000000/545107FC/00007000/game",
        "readme.txt",
    }
    all_files = FTPService._collect_local_files(tmp_path)
    assert len(all_files) == 3


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
