"""Где на диске на самом деле лежат папки программы в AppData (для Проводника и сообщений человеку).

Python из Microsoft Store работает в пакете MSIX: его запись в `%LOCALAPPDATA%` и `%APPDATA%` Windows тихо
перенаправляет в `%LOCALAPPDATA%\\Packages\\<семейство пакета>\\LocalCache\\Local` (и `...\\Roaming`). Сам процесс
видит свой путь как обычно, а Проводник, открытый через `os.startfile`, работает вне пакета и показывает настоящую
(пустую) папку. Замечено владельцем 06.12.2026: «Открыть папку журналов» из хаба под Python из Store вела не туда.

Собранный `MKGA.exe` не упакован, для него `visible_path` возвращает путь без изменений.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Callable


def package_family_name() -> str | None:
    """Имя семейства пакета MSIX текущего процесса или None (не Windows, не упакован, ошибка)."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        fn = ctypes.windll.kernel32.GetCurrentPackageFamilyName
        fn.argtypes = [ctypes.POINTER(wintypes.UINT), wintypes.LPWSTR]
        fn.restype = wintypes.LONG
        length = wintypes.UINT(0)
        if fn(ctypes.byref(length), None) != 122:      # ERROR_INSUFFICIENT_BUFFER; 15700: процесс без пакета
            return None
        buf = ctypes.create_unicode_buffer(length.value)
        if fn(ctypes.byref(length), buf) != 0:
            return None
        return buf.value or None
    except (AttributeError, OSError):
        return None


def visible_path(path: str | Path, *, family: str | None = None, env: dict | None = None,
                 exists: Callable[[Path], bool] | None = None) -> Path:
    """Путь, который увидит Проводник и человек: для упакованного Python папка в `Packages\\...\\LocalCache`.

    Подменяет только пути внутри `%LOCALAPPDATA%`/`%APPDATA%` и только если перенаправленная папка существует
    (иначе запись шла в настоящую папку, например она была создана до установки Python из Store).
    `family`, `env` и `exists` нужны тестам; по умолчанию берутся из процесса.
    """
    path = Path(path)
    if family is None:
        family = package_family_name()
    if not family:
        return path
    env = os.environ if env is None else env
    exists = exists or (lambda p: p.exists())
    local = env.get("LOCALAPPDATA")
    if not local:
        return path
    cache = Path(local) / "Packages" / family / "LocalCache"
    for var, sub in (("LOCALAPPDATA", "Local"), ("APPDATA", "Roaming")):
        base = env.get(var)
        if not base:
            continue
        try:
            rel = _relative(path, Path(base))
        except ValueError:
            continue
        if rel.parts and rel.parts[0].lower() == "packages" and var == "LOCALAPPDATA":
            return path                                 # уже путь внутри пакета
        mapped = cache / sub / rel
        return mapped if exists(mapped) else path
    return path


def _relative(path: Path, base: Path) -> Path:
    """`path` относительно `base` без учёта регистра букв (пути Windows)."""
    p, b = str(path).replace("/", "\\").rstrip("\\"), str(base).replace("/", "\\").rstrip("\\")
    if p.lower() == b.lower():
        return Path()
    if p.lower().startswith(b.lower() + "\\"):
        return Path(*p[len(b) + 1:].split("\\"))
    raise ValueError(path)
