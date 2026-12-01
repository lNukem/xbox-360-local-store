"""Конвертация ISO-образов Xbox 360 в формат GOD через iso2god-rs.

Бинарник iso2god (https://github.com/iliazeus/iso2god-rs) устанавливается
в Docker-образ; путь можно переопределить переменной ISO2GOD_PATH.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
from pathlib import Path
from typing import Callable

logger = logging.getLogger(__name__)

PercentCallback = Callable[[int], None]
_PERCENT_RE = re.compile(r"(\d{1,3})\s*%")

# Папка с GOD-контентом внутри результата конвертации
GOD_CONTENT_DIR = "00007000"


class ConverterError(Exception):
    """Ошибка конвертации с понятным сообщением для пользователя."""


class ConverterService:
    """Запуск iso2god-rs как внешнего процесса с разбором прогресса."""

    def __init__(self, binary: str | None = None) -> None:
        self.binary = binary or os.environ.get("ISO2GOD_PATH", "iso2god")

    def is_available(self) -> bool:
        """Проверяет, что бинарник конвертера доступен в системе."""
        return shutil.which(self.binary) is not None

    async def convert(
        self,
        iso_path: Path,
        output_dir: Path,
        progress_cb: PercentCallback | None = None,
    ) -> Path:
        """Конвертирует ISO в GOD.

        Возвращает путь к папке TitleID, внутри которой лежит 00007000.
        """
        iso_path = Path(iso_path)
        output_dir = Path(output_dir)
        if not iso_path.is_file():
            raise ConverterError(f"ISO-файл не найден: {iso_path}")
        if not self.is_available():
            raise ConverterError(
                "Конвертер iso2god не найден в системе "
                f"(искали: {self.binary}). Проверьте установку."
            )

        output_dir.mkdir(parents=True, exist_ok=True)
        logger.info("Конвертация %s -> %s", iso_path, output_dir)

        process = await asyncio.create_subprocess_exec(
            self.binary,
            str(iso_path),
            str(output_dir),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )

        output_tail: list[str] = []
        async for raw_line in self._read_lines(process):
            line = raw_line.strip()
            if not line:
                continue
            output_tail.append(line)
            del output_tail[:-20]  # храним только хвост для диагностики
            match = _PERCENT_RE.search(line)
            if match and progress_cb:
                progress_cb(min(int(match.group(1)), 100))

        return_code = await process.wait()
        if return_code != 0:
            details = "\n".join(output_tail[-5:]) or "нет вывода"
            raise ConverterError(
                f"iso2god завершился с кодом {return_code}. Последние строки:\n{details}"
            )

        god_dir = self._find_god_dir(output_dir)
        logger.info("Конвертация завершена: %s", god_dir)
        if progress_cb:
            progress_cb(100)
        return god_dir

    @staticmethod
    async def _read_lines(process: asyncio.subprocess.Process):
        """Читает stdout построчно; \\r (прогресс-бар) тоже считается разделителем."""
        buffer = b""
        while True:
            chunk = await process.stdout.read(1024)
            if not chunk:
                break
            buffer += chunk
            parts = re.split(b"[\r\n]+", buffer)
            buffer = parts.pop()
            for part in parts:
                yield part.decode("utf-8", errors="replace")
        if buffer:
            yield buffer.decode("utf-8", errors="replace")

    @staticmethod
    def _find_god_dir(output_dir: Path) -> Path:
        """Ищет папку TitleID, содержащую GOD-контент (00007000)."""
        for child in sorted(output_dir.iterdir()):
            if child.is_dir() and (child / GOD_CONTENT_DIR).is_dir():
                return child
        # Нестандартная структура — загружаем всю папку результата
        logger.warning(
            "Папка %s не найдена в %s, загружаю результат целиком",
            GOD_CONTENT_DIR, output_dir,
        )
        return output_dir
