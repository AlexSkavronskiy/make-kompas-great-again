"""Картинки и файлы из буфера обмена и перетаскивание файлов в окно (Windows, только ctypes).

Нужен окну ИИ-агента (задача A17): Ctrl+V вставляет снимок экрана или скопированные в Проводнике файлы, а файл
можно перетащить в окно. tkinter сам этого не умеет (tkdnd в поставку Python не входит), поэтому здесь прямые
вызовы Windows: буфер обмена (CF_DIB, формат «PNG», CF_HDROP) и сообщение WM_DROPFILES (DragAcceptFiles и подмена
оконной процедуры, как в известной маленькой библиотеке windnd).

На других системах функции ничего не делают и возвращают «нет данных»: окно работает, просто без этих удобств.
Перетаскивание можно выключить переменной окружения MKGA_NO_DROP=1 (на случай несовместимости). Ничего из этого не
пишет файлы: только чтение буфера и путей.
"""

from __future__ import annotations

import os
import sys
import time
from typing import Callable

from ..ai.attachments import dib_to_png

__all__ = ["available", "clipboard_files", "clipboard_image", "enable_file_drop"]

CF_DIB = 8
CF_HDROP = 15
CF_DIBV5 = 17
WM_DROPFILES = 0x0233
WM_COPYDATA = 0x004A
WM_COPYGLOBALDATA = 0x0049
MSGFLT_ALLOW = 1
GWLP_WNDPROC = -4
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def available() -> bool:
    """Есть ли эти возможности на этой системе (только Windows)."""
    return sys.platform == "win32"


_API = None


def _api():
    """Функции Windows со строгими типами (свои экземпляры WinDLL, чтобы не трогать общие ctypes.windll)."""
    global _API
    if _API is not None:
        return _API
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    lresult = ctypes.c_ssize_t

    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
    user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE
    user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterClipboardFormatW.restype = wintypes.UINT
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalSize.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalSize.restype = ctypes.c_size_t
    shell32.DragQueryFileW.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
    shell32.DragQueryFileW.restype = wintypes.UINT
    shell32.DragFinish.argtypes = [wintypes.HANDLE]
    shell32.DragFinish.restype = None
    shell32.DragAcceptFiles.argtypes = [wintypes.HWND, wintypes.BOOL]
    shell32.DragAcceptFiles.restype = None

    wndproc = ctypes.WINFUNCTYPE(lresult, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        set_proc = user32.SetWindowLongPtrW
    else:
        set_proc = user32.SetWindowLongW
    set_proc.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
    set_proc.restype = ctypes.c_void_p
    user32.CallWindowProcW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                       wintypes.LPARAM]
    user32.CallWindowProcW.restype = lresult
    filter_ex = getattr(user32, "ChangeWindowMessageFilterEx", None)
    if filter_ex is not None:
        filter_ex.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.DWORD, ctypes.c_void_p]
        filter_ex.restype = wintypes.BOOL

    _API = {"ctypes": ctypes, "user32": user32, "kernel32": kernel32, "shell32": shell32,
            "wndproc": wndproc, "set_proc": set_proc, "filter_ex": filter_ex}
    return _API


def _open_clipboard(api) -> bool:
    for _ in range(10):                       # буфер мог открыть кто-то другой: недолго ждём
        if api["user32"].OpenClipboard(None):
            return True
        time.sleep(0.02)
    return False


def _global_bytes(api, handle) -> bytes | None:
    if not handle:
        return None
    kernel32 = api["kernel32"]
    pointer = kernel32.GlobalLock(handle)
    if not pointer:
        return None
    try:
        size = kernel32.GlobalSize(handle)
        return api["ctypes"].string_at(pointer, size) if size else None
    finally:
        kernel32.GlobalUnlock(handle)


def clipboard_image() -> bytes | None:
    """Картинка из буфера обмена как PNG (None: картинки нет или не Windows).

    Порядок: формат «PNG» (его кладут браузеры и многие программы, сохраняет прозрачность), затем CF_DIB / CF_DIBV5
    (PrintScreen, «Ножницы», КОМПАС). AttachmentError, если картинка в редком формате.
    """
    if not available():
        return None
    api = _api()
    user32 = api["user32"]
    if not _open_clipboard(api):
        return None
    try:
        png_format = user32.RegisterClipboardFormatW("PNG")
        if png_format and user32.IsClipboardFormatAvailable(png_format):
            data = _global_bytes(api, user32.GetClipboardData(png_format))
            if data and data.startswith(PNG_SIGNATURE):
                return data
        for fmt in (CF_DIB, CF_DIBV5):
            if user32.IsClipboardFormatAvailable(fmt):
                data = _global_bytes(api, user32.GetClipboardData(fmt))
                if data:
                    return dib_to_png(data)
        return None
    finally:
        user32.CloseClipboard()


def _drop_paths(api, handle) -> list[str]:
    ctypes = api["ctypes"]
    shell32 = api["shell32"]
    count = shell32.DragQueryFileW(handle, 0xFFFFFFFF, None, 0)
    paths: list[str] = []
    for index in range(min(int(count), 100)):
        length = shell32.DragQueryFileW(handle, index, None, 0)
        buffer = ctypes.create_unicode_buffer(length + 1)
        shell32.DragQueryFileW(handle, index, buffer, length + 1)
        if buffer.value:
            paths.append(buffer.value)
    return paths


def clipboard_files() -> list[str]:
    """Пути файлов, скопированных в Проводнике (CF_HDROP). Пусто, если их нет или не Windows."""
    if not available():
        return []
    api = _api()
    user32 = api["user32"]
    if not user32.IsClipboardFormatAvailable(CF_HDROP) or not _open_clipboard(api):
        return []
    try:
        handle = user32.GetClipboardData(CF_HDROP)
        return _drop_paths(api, handle) if handle else []   # DragFinish не нужен: ручкой владеет буфер
    finally:
        user32.CloseClipboard()


def enable_file_drop(widget, callback: Callable[[list[str]], None]) -> bool:
    """Принимать файлы, перетащенные в окно `widget` (корень Tk): callback(пути) в главном потоке Tk.

    True, если включено. Не Windows или MKGA_NO_DROP=1 -> False, окно работает без перетаскивания.
    """
    if not available() or os.environ.get("MKGA_NO_DROP"):
        return False
    try:
        api = _api()
        widget.update_idletasks()
        hwnd = int(widget.winfo_id())
        filter_ex = api["filter_ex"]
        if filter_ex is not None:   # окно с правами администратора иначе не получает файлы из Проводника
            for message in (WM_DROPFILES, WM_COPYDATA, WM_COPYGLOBALDATA):
                filter_ex(hwnd, message, MSGFLT_ALLOW, None)
        user32 = api["user32"]
        old_proc = None

        def proc(h, message, wparam, lparam):
            if message == WM_DROPFILES:
                try:
                    paths = _drop_paths(api, wparam)
                    api["shell32"].DragFinish(wparam)
                    widget.after_idle(callback, paths)
                except Exception:  # noqa: BLE001 - исключение в оконной процедуре нельзя выпускать
                    pass
                return 0
            return user32.CallWindowProcW(old_proc, h, message, wparam, lparam)

        callback_proc = api["wndproc"](proc)
        old_proc = api["set_proc"](hwnd, GWLP_WNDPROC, api["ctypes"].cast(callback_proc, api["ctypes"].c_void_p))
        if not old_proc:
            return False
        widget._mkga_drop_proc = (callback_proc, old_proc)     # не дать сборщику мусора удалить процедуру
        api["shell32"].DragAcceptFiles(hwnd, True)
        return True
    except Exception:  # noqa: BLE001 - без перетаскивания окно всё равно работает
        return False
