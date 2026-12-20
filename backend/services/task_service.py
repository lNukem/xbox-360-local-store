"""Учёт фоновых задач (установка/удаление) и их прогресса.

Состояние хранится в памяти процесса: фронтенд опрашивает /api/tasks.
"""
from __future__ import annotations

import itertools
import threading

from ..models import TaskInfo, TaskStatus


class TaskService:
    """Потокобезопасный реестр задач в памяти."""

    def __init__(self) -> None:
        self._tasks: dict[str, TaskInfo] = {}
        self._counter = itertools.count(1)
        self._lock = threading.Lock()

    def create(self, kind: str, game_name: str, game_id: str | None = None) -> TaskInfo:
        with self._lock:
            task = TaskInfo(
                id=str(next(self._counter)),
                kind=kind,
                game_id=game_id,
                game_name=game_name,
            )
            self._tasks[task.id] = task
            return task

    def update(
        self,
        task_id: str,
        status: TaskStatus | None = None,
        progress: int | None = None,
        message: str | None = None,
        error: str | None = None,
        result: dict | None = None,
    ) -> TaskInfo | None:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return None
            if status is not None:
                task.status = status
            if progress is not None:
                task.progress = max(0, min(100, progress))
            if message is not None:
                task.message = message
            if error is not None:
                task.error = error
            if result is not None:
                task.result = result
            return task

    def get(self, task_id: str) -> TaskInfo | None:
        with self._lock:
            return self._tasks.get(task_id)

    def list(self) -> list[TaskInfo]:
        with self._lock:
            return sorted(self._tasks.values(), key=lambda t: int(t.id), reverse=True)
