"""Точка входа FastAPI-приложения Xbox 360 Local Store."""
from __future__ import annotations

import logging
import mimetypes
import sys
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .routers import games, settings

BASE_DIR = Path(__file__).resolve().parent.parent
LOG_DIR = Path("logs")

LOG_DIR.mkdir(parents=True, exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.FileHandler(LOG_DIR / "app.log", encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
logger = logging.getLogger(__name__)

mimetypes.add_type("image/webp", ".webp")  # в образе нет webp в mime.types

app = FastAPI(
    title="Xbox 360 Local Store",
    description="Управление играми Xbox 360 (RGH/JTAG): сканирование, установка и удаление по FTP",
    version="1.0.0",
)

app.include_router(games.router, prefix="/api")
app.include_router(settings.router, prefix="/api")


@app.get("/healthz", include_in_schema=False)
async def healthz() -> dict:
    """Простой health-проб для k8s (liveness/readiness)."""
    return {"status": "ok"}


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Единый обработчик ошибок: фронтенду возвращается понятное сообщение."""
    logger.exception("Ошибка при обработке %s %s", request.method, request.url.path)
    return JSONResponse(status_code=500, content={"detail": str(exc)})


# Фронтенд раздаётся как статика с корня (index.html, app.js, styles.css)
frontend_path = BASE_DIR / "frontend"
if frontend_path.exists():
    app.mount("/", StaticFiles(directory=frontend_path, html=True), name="frontend")
else:
    logger.warning("Папка фронтенда %s не найдена", frontend_path)

logger.info("Xbox 360 Local Store запущен")
