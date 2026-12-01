"""Тесты сопоставления игр консоли с библиотекой сервера."""
from __future__ import annotations

from types import SimpleNamespace

from backend.models import Game, GameMetadata
from backend.routers.games import _find_library_match


def _game(game_id: str, name: str, path: str, title_id: str | None = None) -> Game:
    meta = GameMetadata(name=name, title_id=title_id) if title_id else None
    return Game(id=game_id, name=name, path=path, metadata=meta)


def _service(*games: Game):
    return SimpleNamespace(_cache={g.id: g for g in games})


def test_match_by_install_map():
    service = _service(_game("g1", "Spider-Man: Web of Shadows", "/games/SM WoS"))
    mapping = {"41560815": {"game_id": "g1", "title_id": "41560815"}}
    match = _find_library_match(service, "Spidey: Web of Shadows", "41560815", mapping)
    assert match.id == "g1"


def test_match_by_exact_normalized_name():
    service = _service(_game("g1", "Tekken 6", "/games/Tekken 6"))
    match = _find_library_match(service, "Tekken 6", "Tekken 6", {})
    assert match.id == "g1"


def test_match_hex_folder_by_metadata_title_id():
    service = _service(
        _game("g1", "Spider-Man: Web of Shadows", "/games/SM WoS", "4E4D07FC")
    )
    match = _find_library_match(service, "Spidey", "4e4d07fc", {})
    assert match.id == "g1"


def test_match_hex_folder_by_god_layout(tmp_path):
    god = tmp_path / "My Game" / "41560817" / "00007000"
    god.mkdir(parents=True)
    service = _service(_game("g1", "My Game", str(tmp_path / "My Game")))
    match = _find_library_match(service, "Другое имя", "41560817", {})
    assert match.id == "g1"


def test_no_match():
    service = _service(_game("g1", "Halo 3", "/games/Halo 3"))
    assert _find_library_match(service, "Tekken 6", "Tekken 6", {}) is None
    assert _find_library_match(service, "X", "FFFFFFFF", {}) is None


def test_install_map_stale_entry_falls_through():
    """Запись в карте указывает на удалённую из библиотеки игру — ищем дальше."""
    service = _service(_game("g1", "Tekken 6", "/games/Tekken 6"))
    mapping = {"Tekken 6": {"game_id": "gone", "title_id": None}}
    match = _find_library_match(service, "Tekken 6", "Tekken 6", mapping)
    assert match.id == "g1"
