"""Общий журнал хаба в файле (T06): `%LOCALAPPDATA%\\MKGA\\logs\\hub-<дата>.log`.

В файл попадает то же, что в журнал окна хаба: действия хаба и вывод запущенных модов (строки `[<id мода>] ...`).
Содержимое файлов пользователя туда не пишется, только сообщения и пути. Размер ограничен: файл не больше
`MAX_BYTES` (1 МБ), при переполнении он переименовывается в `hub-<дата>.<n>.log`, а всего в папке остаётся не больше
`MAX_FILES` (5) журналов хаба, самые старые удаляются (это файлы самого MKGA, не пользователя).

Папка: `MKGA_LOG_DIR`, иначе `MKGA_HOME\\logs`, иначе `%LOCALAPPDATA%\\MKGA\\logs` (не Windows: `~/.local/share/MKGA/logs`).
Тесты задают временную папку через `MKGA_LOG_DIR` или параметр окна хаба, настоящую не трогают.
"""

from __future__ import annotations

import os
import re
import threading
import time
from pathlib import Path
from typing import Callable

MAX_BYTES = 1024 * 1024
MAX_FILES = 5
_NAME = re.compile(r"^hub-(\d{4}-\d{2}-\d{2})(?:\.(\d+))?\.log$")


def default_log_dir() -> Path:
    """Папка журналов программы (не папка пользователя)."""
    override = os.environ.get("MKGA_LOG_DIR")
    if override:
        return Path(override)
    home = os.environ.get("MKGA_HOME")
    if home:
        return Path(home) / "logs"
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / "MKGA" / "logs"


class LogFile:
    """Дозапись строк журнала в файл с ротацией. Потокобезопасно; ошибка записи не роняет хаб (запись отключается)."""

    def __init__(self, directory: str | Path, *, max_bytes: int = MAX_BYTES, max_files: int = MAX_FILES,
                 clock: Callable[[], float] = time.time):
        self.directory = Path(directory)
        self.max_bytes = max_bytes
        self.max_files = max(1, max_files)
        self._clock = clock
        self._lock = threading.Lock()
        self.error: str = ""          # последняя ошибка записи (запись после неё отключена)

    def path(self) -> Path:
        """Текущий файл журнала (за сегодня)."""
        return self.directory / f"hub-{time.strftime('%Y-%m-%d', time.localtime(self._clock()))}.log"

    def write(self, text: str) -> None:
        """Дописать сообщение (несколько строк допустимо) с временем в начале каждой строки."""
        if self.error:
            return
        stamp = time.strftime("%H:%M:%S", time.localtime(self._clock()))
        data = "".join(f"{stamp} {line}\n" for line in text.rstrip("\n").split("\n")).encode("utf-8")
        with self._lock:
            try:
                self.directory.mkdir(parents=True, exist_ok=True)
                path = self.path()
                size = path.stat().st_size if path.is_file() else None
                if size is None:
                    self._prune(keep=self.max_files - 1)          # новый день: место под новый файл
                elif size > 0 and size + len(data) > self.max_bytes:
                    self._rotate(path)
                with open(path, "ab") as f:
                    f.write(data)
            except OSError as e:
                self.error = str(e)

    def files(self) -> list[Path]:
        """Журналы хаба в папке, от старых к новым."""
        if not self.directory.is_dir():
            return []
        found = []
        for p in self.directory.iterdir():
            m = _NAME.match(p.name)
            if m and p.is_file():
                index = int(m.group(2)) if m.group(2) else 1 << 30    # текущий файл дня новее своих частей
                found.append(((m.group(1), index), p))
        return [p for _, p in sorted(found)]

    def _rotate(self, path: Path) -> None:
        m = _NAME.match(path.name)
        day = m.group(1) if m else "0000-00-00"
        used = [int(n.group(2)) for p in self.directory.iterdir()
                if (n := _NAME.match(p.name)) and n.group(1) == day and n.group(2)]
        path.rename(path.with_name(f"hub-{day}.{max(used, default=0) + 1}.log"))
        self._prune(keep=self.max_files - 1)                      # место под новый текущий файл

    def _prune(self, keep: int) -> None:
        """Оставить не больше `keep` журналов хаба, удалив самые старые (только свои файлы `hub-*.log`)."""
        files = self.files()
        for old in files[:max(0, len(files) - keep)]:
            try:
                old.unlink()
            except OSError:
                pass
