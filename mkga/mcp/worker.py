"""Один рабочий поток с COM для обработчиков инструментов MCP (задача A04, шаг 3).

COM-объекты (и КОМПАС) привязаны к потоку, где они созданы, поэтому все вызовы инструментов идут
строго в одном потоке, по одному. Поток запускается при создании `ComWorker`, работает до `shutdown()`
и создаётся демоном: зависший инструмент не мешает процессу завершиться.
"""

from __future__ import annotations

import queue
import threading
from concurrent.futures import Future
from typing import Any, Callable

from ..core.kompas import com_thread


class ComWorker:
    """Очередь задач в одном потоке с `com_thread()`.

    `submit(fn)` возвращает `Future` с результатом `fn()`. Исключение задачи попадает в `Future`,
    поток при этом продолжает работать. После `shutdown()` новые задачи не принимаются.
    """

    def __init__(self) -> None:
        self._queue: queue.Queue = queue.Queue()
        self._closed = False
        self._thread = threading.Thread(target=self._loop, name="mkga-mcp-com", daemon=True)
        self._thread.start()

    def submit(self, fn: Callable[[], Any]) -> Future:
        if self._closed:
            raise RuntimeError("рабочий поток остановлен")
        future: Future = Future()
        self._queue.put((future, fn))
        return future

    def shutdown(self, timeout: float = 5.0) -> None:
        """Дождаться уже поставленных задач и остановить поток (повторный вызов безопасен)."""
        if not self._closed:
            self._closed = True
            self._queue.put(None)
        if threading.current_thread() is not self._thread:
            self._thread.join(timeout)

    def _loop(self) -> None:
        with com_thread():
            while True:
                item = self._queue.get()
                if item is None:
                    return
                future, fn = item
                if not future.set_running_or_notify_cancel():
                    continue
                try:
                    future.set_result(fn())
                except BaseException as e:  # noqa: BLE001 - ошибка задачи не должна ронять поток
                    future.set_exception(e)
