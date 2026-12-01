"""Доступ к webUI Aurora (плагин NOVA, порт 9999).

Используется для сведений, которых нет в FTP: свободное место на диске.
FTP Aurora (FtpDll) не умеет отдавать размер диска ни одной командой,
поэтому берём данные из HTTP-интерфейса NOVA (если он включён и заданы
логин/пароль webUI в настройках приложения).
"""
from __future__ import annotations

import logging
from typing import Any

import httpx

logger = logging.getLogger(__name__)

NOVA_PORT = 9999


class NovaService:
    """Минимальный клиент webUI NOVA с токен-аутентификацией."""

    def __init__(
        self,
        host: str,
        user: str,
        password: str,
        port: int = NOVA_PORT,
        timeout: int = 8,
    ) -> None:
        self.host = host
        self.user = user
        self._password = password
        self.port = port
        self.timeout = timeout

    async def disk_space(self) -> dict[str, int] | None:
        """Возвращает {"free": байты, "total": байты} или None, если недоступно."""
        if not self.user or not self._password:
            return None
        base = f"http://{self.host}:{self.port}"
        try:
            async with httpx.AsyncClient(base_url=base, timeout=self.timeout) as client:
                resp = await client.post(
                    "/authenticate",
                    data={"username": self.user, "password": self._password},
                )
                if resp.status_code != 200:
                    logger.info("NOVA: аутентификация отклонена (%s)", resp.status_code)
                    return None
                token = resp.json().get("token")
                if not token:
                    return None
                # Формат заголовка у разных сборок NOVA отличается — пробуем оба
                for auth in (f"Bearer {token}", token):
                    space = await self._probe_drives(client, auth)
                    if space is not None:
                        return space
        except Exception as exc:  # noqa: BLE001 — webUI может быть просто выключен
            logger.info("NOVA webUI недоступен (%s): %s", self.host, exc)
        return None

    async def _probe_drives(
        self, client: httpx.AsyncClient, auth_header: str
    ) -> dict[str, int] | None:
        headers = {"Authorization": auth_header}
        for path in ("/filebrowser?path=/", "/filebrowser"):
            try:
                resp = await client.get(path, headers=headers)
                if resp.status_code != 200:
                    continue
                found = _find_space(resp.json())
                if found is not None:
                    return found
            except Exception:  # noqa: BLE001
                continue
        return None


def _find_space(payload: Any) -> dict[str, int] | None:
    """Ищет в JSON пару значений free/total (структура NOVA не задокументирована)."""
    if isinstance(payload, dict):
        keys = {str(k).lower(): v for k, v in payload.items()}
        free = next((keys[k] for k in ("free", "freespace", "available") if k in keys), None)
        total = next((keys[k] for k in ("total", "size", "capacity") if k in keys), None)
        if isinstance(free, (int, float)) and isinstance(total, (int, float)):
            return {"free": int(free), "total": int(total)}
        for value in payload.values():
            found = _find_space(value)
            if found is not None:
                return found
    elif isinstance(payload, list):
        for item in payload:
            found = _find_space(item)
            if found is not None:
                return found
    return None
