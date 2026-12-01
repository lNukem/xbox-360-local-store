"""Тесты конвертации ISO -> GOD (внешний процесс подменяется фейком)."""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from backend.services.converter_service import ConverterError, ConverterService


class FakeStream:
    """Имитация stdout процесса: отдаёт заранее заданные куски."""

    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = list(chunks)

    async def read(self, _n: int = -1) -> bytes:
        return self._chunks.pop(0) if self._chunks else b""


class FakeProcess:
    def __init__(self, output: bytes, returncode: int = 0) -> None:
        self.stdout = FakeStream([output])
        self._returncode = returncode

    async def wait(self) -> int:
        return self._returncode


def make_converter(monkeypatch: pytest.MonkeyPatch, output: bytes, returncode: int = 0,
                   tmp_path: Path = None) -> ConverterService:
    """Подменяет create_subprocess_exec и возвращает сервис с фейковым бинарником."""
    converter = ConverterService(binary="fake-iso2god")
    monkeypatch.setattr(converter, "is_available", lambda: True)
    calls: list[tuple] = []

    async def fake_exec(*args, **kwargs):
        calls.append(args)
        return FakeProcess(output, returncode)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    converter._calls = calls  # для проверок аргументов
    return converter


async def test_convert_success_parses_progress(monkeypatch, tmp_path):
    iso = tmp_path / "game.iso"
    iso.write_bytes(b"fake")
    out_dir = tmp_path / "out"
    # iso2god создаёт структуру TitleID/00007000 — создаём её заранее
    (out_dir / "4D5307E6" / "00007000").mkdir(parents=True)

    converter = make_converter(
        monkeypatch, b"Converting... 25%\rConverting... 75%\rDone 100%\n"
    )
    progress: list[int] = []
    result = await converter.convert(iso, out_dir, progress_cb=progress.append)

    assert result == out_dir / "4D5307E6"
    assert converter._calls[0][1] == str(iso)  # первый аргумент — ISO
    assert 75 in progress and progress[-1] == 100


async def test_convert_failure_raises_with_output(monkeypatch, tmp_path):
    iso = tmp_path / "game.iso"
    iso.write_bytes(b"fake")
    converter = make_converter(
        monkeypatch, b"error: unsupported image format\n", returncode=1
    )

    with pytest.raises(ConverterError, match="unsupported image format"):
        await converter.convert(iso, tmp_path / "out")


async def test_convert_missing_iso(tmp_path):
    converter = ConverterService(binary="fake-iso2god")
    with pytest.raises(ConverterError, match="не найден"):
        await converter.convert(tmp_path / "no.iso", tmp_path / "out")


async def test_convert_missing_binary(tmp_path):
    iso = tmp_path / "game.iso"
    iso.write_bytes(b"fake")
    converter = ConverterService(binary="/definitely/not/iso2god")
    assert converter.is_available() is False
    with pytest.raises(ConverterError, match="не найден в системе"):
        await converter.convert(iso, tmp_path / "out")


def test_find_god_dir_fallback(tmp_path):
    # Нет папки 00007000 — возвращается вся выходная папка
    (tmp_path / "random_dir").mkdir()
    assert ConverterService._find_god_dir(tmp_path) == tmp_path
