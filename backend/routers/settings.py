"""Роуты настроек приложения."""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, UploadFile
from fastapi.responses import FileResponse, RedirectResponse

from ..config import CONFIG_DIR, load_settings, save_settings
from ..models import Settings, SettingsUpdate
from ..services.i18n import tr

router = APIRouter(prefix="/settings", tags=["settings"])

# Пользовательские картинки брендинга: config/custom_logo.* и custom_bg.*
_IMAGE_MEDIA = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}
_LOGO_MAX_SIZE = 5 * 1024 * 1024
_BG_MAX_SIZE = 15 * 1024 * 1024


def _find_branding_file(prefix: str) -> Path | None:
    for ext in _IMAGE_MEDIA:
        candidate = CONFIG_DIR / f"{prefix}.{ext}"
        if candidate.is_file():
            return candidate
    return None


def _detect_image_ext(data: bytes) -> str | None:
    """Определяет формат по сигнатуре: png, jpg или webp, иначе None."""
    if data.startswith(b"\x89PNG"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if len(data) > 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def _delete_branding_file(prefix: str) -> None:
    for ext in _IMAGE_MEDIA:
        (CONFIG_DIR / f"{prefix}.{ext}").unlink(missing_ok=True)


async def _save_branding_upload(
    file: UploadFile, prefix: str, max_size: int
) -> dict:
    """Общая загрузка картинки брендинга с проверкой сигнатуры и размера."""
    data = await file.read()
    if len(data) > max_size:
        raise HTTPException(
            status_code=413,
            detail=tr("file_too_large", max_mb=max_size // 1024 // 1024),
        )
    ext = _detect_image_ext(data)
    if ext is None:
        raise HTTPException(status_code=415, detail=tr("bad_image_type"))
    _delete_branding_file(prefix)
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    (CONFIG_DIR / f"{prefix}.{ext}").write_bytes(data)
    return {"status": "ok"}


def _mask_secrets(settings: Settings) -> Settings:
    """Пароли наружу не отдаём."""
    if settings.ftp_password:
        settings.ftp_password = "********"
    if settings.webui_password:
        settings.webui_password = "********"
    return settings


@router.get("", response_model=Settings)
async def get_settings() -> Settings:
    """Текущие настройки (пароли маскируются)."""
    return _mask_secrets(load_settings())


@router.put("", response_model=Settings)
async def update_settings(update: SettingsUpdate) -> Settings:
    """Частично обновляет настройки и сохраняет их в config.json."""
    if update.background is not None and update.background not in (
        "default", "alt", "custom",
    ):
        raise HTTPException(
            status_code=422, detail="background: default, alt или custom"
        )
    return _mask_secrets(save_settings(update))


@router.get("/logo", response_model=None)
async def get_logo() -> FileResponse | RedirectResponse:
    """Логотип шапки: пользовательский, либо редирект на стандартный."""
    custom = _find_branding_file("custom_logo")
    if custom is None:
        return RedirectResponse("/assets/logo.webp")
    return FileResponse(
        custom,
        media_type=_IMAGE_MEDIA[custom.suffix[1:]],
        headers={"Cache-Control": "no-cache"},
    )


@router.post("/logo")
async def upload_logo(file: UploadFile) -> dict:
    """Загружает пользовательский логотип (PNG/JPEG/WebP, до 5 МБ)."""
    return await _save_branding_upload(file, "custom_logo", _LOGO_MAX_SIZE)


@router.delete("/logo")
async def reset_logo() -> dict:
    """Удаляет пользовательский логотип — вернётся стандартный."""
    _delete_branding_file("custom_logo")
    return {"status": "ok"}


@router.get("/background", response_model=None)
async def get_background() -> FileResponse | RedirectResponse:
    """Свой фон интерфейса, либо редирект на стандартный."""
    custom = _find_branding_file("custom_bg")
    if custom is None:
        return RedirectResponse("/assets/background.webp")
    return FileResponse(
        custom,
        media_type=_IMAGE_MEDIA[custom.suffix[1:]],
        headers={"Cache-Control": "no-cache"},
    )


@router.post("/background")
async def upload_background(file: UploadFile) -> dict:
    """Загружает свой фон интерфейса (PNG/JPEG/WebP, до 15 МБ)."""
    return await _save_branding_upload(file, "custom_bg", _BG_MAX_SIZE)
