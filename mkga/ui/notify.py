"""Уведомления Windows о событиях ИИ-агента (A21): мигание окна и balloon.

На не-Windows модуль ничего не делает (только вызывает тестовый хук). В Windows
используются только user32/shell32/kernel32 через ctypes, без новых зависимостей.

Как устроено:
  * ``FlashWindowEx(FLASHW_TRAY | FLASHW_TIMERNOFG)`` мигает кнопкой на панели
    задач, пока человек не активирует окно;
  * balloon ``Shell_NotifyIconW(NIF_INFO)`` показывает заголовок и текст. Значок
    живёт в отдельном потоке с собственным message-only окном: иначе щелчок по
    balloon нельзя надёжно поймать (у окна Tk нет доступного оконного класса).
    Щелчок передаётся в Tk через ``root.after(0, on_click)``;
  * значок удаляется при ``<FocusIn>`` и при закрытии (``close()``), мигание
    останавливается там же;
  * звук: ``MessageBeep(MB_OK)``, только если ``sound=True``.

Уведомление не крадёт фокус: SetForegroundWindow не вызывается.
"""

from __future__ import annotations

import ctypes
import inspect
import sys
import threading
from ctypes import wintypes

__all__ = [
    "Notifier",
    "FLASHWINFO",
    "NOTIFYICONDATAW",
    "WNDCLASSW",
    "MSG",
    "LRESULT",
    "TEST_HOOK",
]

IS_WINDOWS = sys.platform == "win32"

# --- Win32 константы ------------------------------------------------------------------------------

FLASHW_STOP = 0x00000000
FLASHW_TRAY = 0x00000002
FLASHW_TIMERNOFG = 0x0000000C

NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004
NIF_INFO = 0x00000010
NIIF_INFO = 0x00000001
NIIF_NOSOUND = 0x00000010
NIN_BALLOONUSERCLICK = 0x00000405

WM_APP = 0x8000
WM_CLOSE = 0x0010
WM_DESTROY = 0x0002
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203

IDI_INFORMATION = 32516
MB_OK = 0x00000000
ERROR_CLASS_ALREADY_EXISTS = 1410

#: Тестовый хук: на не-Windows ``Notifier.notify`` вызывает ``TEST_HOOK(title, text)``.
#: Если хук объявлен с тремя аргументами, третьим передаётся ``on_click``.
#: Можно назначить функцию здесь или передать свой обработчик через ``on_notify``.
TEST_HOOK = None
#: алиас строчными буквами для совместимости: тоже получает (title, text[, on_click])
test_hook = None

# --- ctypes-структуры (корректны и на 64-бит: handles это c_void_p, LRESULT это c_ssize_t) --------

LRESULT = ctypes.c_ssize_t
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t
HWND = wintypes.HWND
HICON = wintypes.HICON
HINSTANCE = wintypes.HINSTANCE
HCURSOR = ctypes.c_void_p
HBRUSH = wintypes.HBRUSH
HMENU = wintypes.HMENU
ATOM = wintypes.ATOM


class FLASHWINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("hwnd", HWND),
        ("dwFlags", wintypes.DWORD),
        ("uCount", wintypes.UINT),
        ("dwTimeout", wintypes.DWORD),
    ]


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class _UTimeoutVersion(ctypes.Union):
    _fields_ = [("uTimeout", wintypes.UINT), ("uVersion", wintypes.UINT)]


class NOTIFYICONDATAW(ctypes.Structure):
    """Полная структура Vista+: размер 976 байт на x64 и 956 на x86."""

    _anonymous_ = ("u",)
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("u", _UTimeoutVersion),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", GUID),
        ("hBalloonIcon", HICON),
    ]


# WINFUNCTYPE есть только в Windows; на других ОС нужен CFUNCTYPE, иначе модуль не импортируется.
_FUNCTYPE = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)
_WNDPROC = _FUNCTYPE(LRESULT, HWND, wintypes.UINT, WPARAM, LPARAM)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", _WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", HINSTANCE),
        ("hIcon", HICON),
        ("hCursor", HCURSOR),
        ("hbrBackground", HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", HWND),
        ("message", wintypes.UINT),
        ("wParam", WPARAM),
        ("lParam", LPARAM),
        ("time", wintypes.DWORD),
        ("pt", POINT),
    ]


class _Win32:
    """Прототипы user32/shell32/kernel32. Создаётся только на Windows."""

    def __init__(self) -> None:
        if not IS_WINDOWS:
            raise OSError("Win32 доступен только в Windows")
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._configure()

    def _configure(self) -> None:
        u = self.user32
        s = self.shell32
        k = self.kernel32
        u.FlashWindowEx.argtypes = [ctypes.POINTER(FLASHWINFO)]
        u.FlashWindowEx.restype = wintypes.BOOL
        u.GetForegroundWindow.argtypes = []
        u.GetForegroundWindow.restype = HWND
        u.MessageBeep.argtypes = [wintypes.UINT]
        u.MessageBeep.restype = wintypes.BOOL
        u.LoadIconW.argtypes = [HINSTANCE, ctypes.c_void_p]
        u.LoadIconW.restype = HICON
        u.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
        u.RegisterClassW.restype = ATOM
        u.UnregisterClassW.argtypes = [wintypes.LPCWSTR, HINSTANCE]
        u.UnregisterClassW.restype = wintypes.BOOL
        u.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            HWND, HMENU, HINSTANCE, ctypes.c_void_p,
        ]
        u.CreateWindowExW.restype = HWND
        u.DestroyWindow.argtypes = [HWND]
        u.DestroyWindow.restype = wintypes.BOOL
        u.DefWindowProcW.argtypes = [HWND, wintypes.UINT, WPARAM, LPARAM]
        u.DefWindowProcW.restype = LRESULT
        u.GetMessageW.argtypes = [ctypes.POINTER(MSG), HWND, wintypes.UINT, wintypes.UINT]
        u.GetMessageW.restype = wintypes.BOOL
        u.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
        u.TranslateMessage.restype = wintypes.BOOL
        u.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
        u.DispatchMessageW.restype = LRESULT
        u.PostMessageW.argtypes = [HWND, wintypes.UINT, WPARAM, LPARAM]
        u.PostMessageW.restype = wintypes.BOOL
        u.PostQuitMessage.argtypes = [ctypes.c_int]
        u.PostQuitMessage.restype = None
        s.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
        s.Shell_NotifyIconW.restype = wintypes.BOOL
        k.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        k.GetModuleHandleW.restype = HINSTANCE

    def frame_hwnd(self, root) -> int:
        """HWND обёртки верхнего окна Tk (``wm frame``), а не дочернего client hwnd."""
        value = root.tk.call("wm", "frame", root._w)
        text = str(value)
        try:
            return int(text, 16)
        except ValueError:
            return int(text)

    def foreground_hwnd(self) -> int:
        return int(self.user32.GetForegroundWindow() or 0)

    def flash(self, hwnd: int, flags: int) -> None:
        if not hwnd:
            return
        info = FLASHWINFO()
        info.cbSize = ctypes.sizeof(info)
        info.hwnd = hwnd
        info.dwFlags = flags
        info.uCount = 0
        info.dwTimeout = 0
        self.user32.FlashWindowEx(ctypes.byref(info))

    def load_info_icon(self) -> int:
        return int(self.user32.LoadIconW(None, ctypes.c_void_p(IDI_INFORMATION)) or 0)

    def message_beep(self) -> None:
        self.user32.MessageBeep(MB_OK)


def _invoke_hook(hook, title, text, on_click) -> None:
    """Вызвать тестовый хук; поддерживаются сигнатуры (title, text[, on_click])."""
    try:
        signature = inspect.signature(hook)
    except (TypeError, ValueError):
        signature = None
    if signature is None:
        hook(title, text)
        return
    params = list(signature.parameters.values())
    if any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params):
        hook(title, text)
        return
    positional = [
        p for p in params
        if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    if len(positional) >= 3:
        hook(title, text, on_click)
    elif len(positional) == 2:
        hook(title, text)
    elif len(positional) == 1:
        hook(title)
    else:
        hook()


class Notifier:
    """Уведомления для окна ``root``.

    На не-Windows конструктор не обращается к Tk, а ``notify`` лишь вызывает
    тестовый хук: модуль безопасно импортировать и использовать без дисплея.
    """

    #: классовый вариант тестового хука (удобно в тестах: Notifier.test_hook = ...)
    test_hook = None

    def __init__(self, root, *, sound: bool = False, on_notify=None):
        self.root = root
        self.sound = bool(sound)
        self.on_notify = on_notify
        self.problems: list[str] = []
        self.last_notification: tuple[str, str] | None = None
        self._win32: _Win32 | None = None
        self._lock = threading.RLock()
        self._closed = False
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._thread_error: Exception | None = None
        self._hwnd = 0
        self._hinstance = 0
        self._class_name = f"MKGA_Notify_{id(self):x}"
        self._callback_message = WM_APP + 0x317
        self._icon_added = False
        self._on_click = None
        self._wndproc = None
        self._hicon = 0
        self._frame_hwnd_cache = 0

        if not IS_WINDOWS:
            return
        try:
            self._win32 = _Win32()
            self._hicon = self._win32.load_info_icon()
            if root is not None:
                root.bind("<FocusIn>", self._on_focus_in, add="+")
                root.bind("<Destroy>", self._on_destroy, add="+")
        except Exception as exc:  # noqa: BLE001 - уведомления не должны ронять окно
            self.problems.append(f"уведомления Windows недоступны: {exc}")

    # ------------------------------------------------------------------ состояние окна

    def is_active(self) -> bool:
        """Активно ли окно: есть фокус Tk, окно не свёрнуто (в Windows ещё и foreground)."""
        if self.root is None:
            return False
        try:
            try:
                state = str(self.root.wm_state())
            except Exception:  # noqa: BLE001 - подделка root в тестах
                state = str(self.root.state())
            if state == "iconic":
                return False
            if self.root.focus_displayof() is None:
                return False
        except Exception:  # noqa: BLE001 - окно уже закрыто
            return False
        if IS_WINDOWS and self._win32 is not None:
            try:
                hwnd = self._win32.frame_hwnd(self.root)
                if hwnd:
                    self._frame_hwnd_cache = hwnd
                    return self._win32.foreground_hwnd() == hwnd
            except Exception:  # noqa: BLE001 - не смогли спросить Win32: верим Tk
                pass
        return True

    def _on_focus_in(self, _event=None) -> None:
        """Окно стало активным: убрать значок и остановить мигание."""
        self.clear()

    def _on_destroy(self, event=None) -> None:
        try:
            if event is None or event.widget is self.root or str(event.widget) == str(self.root):
                self.close()
        except Exception:  # noqa: BLE001 - разрушение окна уже идёт
            pass

    # ------------------------------------------------------------------ публичные действия

    def notify(self, title, text, on_click=None) -> None:
        """Показать уведомление (или только тестовый хук на не-Windows)."""
        title = str(title or "")
        text = str(text or "")
        self.last_notification = (title, text)
        if not IS_WINDOWS:
            hooks = (
                globals().get("TEST_HOOK"),
                globals().get("test_hook"),
                type(self).__dict__.get("test_hook"),
                self.__dict__.get("test_hook"),
                self.on_notify,
            )
            seen = set()
            for hook in hooks:
                if callable(hook) and id(hook) not in seen:
                    seen.add(id(hook))
                    _invoke_hook(hook, title, text, on_click)
            return
        if self._closed or self._win32 is None:
            return
        try:
            self._on_click = on_click
            if not self._ensure_window():
                return
            self._show_balloon(title, text)
            self._flash_window()
            if self.sound:
                self._win32.message_beep()
        except Exception as exc:  # noqa: BLE001 - уведомление не должно ронять окно
            self.problems.append(f"уведомление не показано: {exc}")

    def clear(self) -> None:
        """Убрать значок из области уведомлений и остановить мигание."""
        if not IS_WINDOWS or self._win32 is None:
            return
        with self._lock:
            if self._icon_added and self._hwnd:
                try:
                    data = self._icon_data()
                    self._win32.shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(data))
                except Exception as exc:  # noqa: BLE001
                    self.problems.append(f"значок не удалён: {exc}")
            self._icon_added = False
            try:
                if self.root is not None:
                    self._win32.flash(self._safe_frame_hwnd(), FLASHW_STOP)
            except Exception:  # noqa: BLE001 - окно могло уже закрыться
                pass

    def close(self) -> None:
        """Убрать значок и остановить поток message-only окна."""
        if self._closed:
            return
        self._closed = True
        self.clear()
        if not IS_WINDOWS or self._win32 is None:
            return
        hwnd = self._hwnd
        if hwnd:
            try:
                self._win32.user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            except Exception:  # noqa: BLE001
                pass
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=0.5)

    # ------------------------------------------------------------------ внутреннее

    def _icon_data(self) -> NOTIFYICONDATAW:
        data = NOTIFYICONDATAW()
        data.cbSize = ctypes.sizeof(data)
        data.hWnd = self._hwnd
        data.uID = 1
        return data

    def _show_balloon(self, title: str, text: str) -> None:
        assert self._win32 is not None
        data = self._icon_data()
        data.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP | NIF_INFO
        data.uCallbackMessage = self._callback_message
        data.hIcon = self._hicon
        data.szTip = "ИИ-агент MKGA"
        data.szInfo = text[:255]
        data.szInfoTitle = title[:63]
        data.dwInfoFlags = NIIF_INFO | (0 if self.sound else NIIF_NOSOUND)
        shell = self._win32.shell32
        with self._lock:
            if not self._icon_added:
                if shell.Shell_NotifyIconW(NIM_ADD, ctypes.byref(data)):
                    self._icon_added = True
                else:
                    # Значок с таким id уже есть (например, после сбоя): обновим его.
                    self._icon_added = bool(shell.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(data)))
            else:
                if not shell.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(data)):
                    # Проводник мог перезапуститься: добавим значок заново.
                    self._icon_added = bool(shell.Shell_NotifyIconW(NIM_ADD, ctypes.byref(data)))

    def _flash_window(self) -> None:
        assert self._win32 is not None
        if self.root is None:
            return
        self._win32.flash(self._safe_frame_hwnd(), FLASHW_TRAY | FLASHW_TIMERNOFG)

    def _safe_frame_hwnd(self) -> int:
        """HWND окна; Tk вызываем только из главного потока, из потока значка берём кэш."""
        assert self._win32 is not None
        if threading.current_thread() is threading.main_thread():
            try:
                self._frame_hwnd_cache = self._win32.frame_hwnd(self.root)
            except Exception:  # noqa: BLE001 - окно ещё не показано
                pass
        return self._frame_hwnd_cache

    def _ensure_window(self) -> bool:
        if self._hwnd:
            return True
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, daemon=True, name="mkga-notify")
            self._thread.start()
        if not self._ready.wait(2.0):
            self.problems.append("окно уведомлений не создано вовремя")
            return False
        if self._thread_error is not None:
            self.problems.append(f"окно уведомлений не создано: {self._thread_error}")
            return False
        return bool(self._hwnd)

    def _wnd_proc(self, hwnd, message, wparam, lparam):
        assert self._win32 is not None
        if message == self._callback_message:
            event = int(lparam)
            if event in (WM_LBUTTONUP, WM_LBUTTONDBLCLK, NIN_BALLOONUSERCLICK):
                self._clicked()
            return 0
        if message == WM_CLOSE:
            self._win32.user32.DestroyWindow(hwnd)
            return 0
        if message == WM_DESTROY:
            self._win32.user32.PostQuitMessage(0)
            return 0
        return self._win32.user32.DefWindowProcW(hwnd, message, wparam, lparam)

    def _clicked(self) -> None:
        callback = self._on_click
        self._on_click = None
        self.clear()
        if callback is None or self.root is None:
            return
        try:
            self.root.after(0, callback)
        except Exception:  # noqa: BLE001 - окно могло уже закрыться
            pass

    def _run(self) -> None:
        """Поток со своим message-only окном: сюда приходят события значка."""
        assert self._win32 is not None
        w = self._win32
        try:
            self._hinstance = w.kernel32.GetModuleHandleW(None) or 0
            self._wndproc = _WNDPROC(self._wnd_proc)
            cls = WNDCLASSW()
            cls.lpfnWndProc = self._wndproc
            cls.hInstance = self._hinstance
            cls.lpszClassName = self._class_name
            atom = w.user32.RegisterClassW(ctypes.byref(cls))
            if not atom and ctypes.get_last_error() != ERROR_CLASS_ALREADY_EXISTS:
                raise OSError(f"RegisterClassW: код {ctypes.get_last_error()}")
            hwnd_message = HWND(-3)  # HWND_MESSAGE: message-only окно без видимого окна
            hwnd = w.user32.CreateWindowExW(
                0, self._class_name, "MKGA notifications", 0,
                0, 0, 0, 0, hwnd_message, None, self._hinstance, None,
            )
            if not hwnd:
                raise OSError(f"CreateWindowExW: код {ctypes.get_last_error()}")
            self._hwnd = int(hwnd)
        except Exception as exc:  # noqa: BLE001 - ошибка уйдёт в problems
            self._thread_error = exc
            self._ready.set()
            return
        self._ready.set()
        msg = MSG()
        try:
            while True:
                result = w.user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if result <= 0:
                    break
                w.user32.TranslateMessage(ctypes.byref(msg))
                w.user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            self._hwnd = 0
            try:
                w.user32.UnregisterClassW(self._class_name, self._hinstance)
            except Exception:  # noqa: BLE001
                pass


# Понятные имена для тех, кто предпочитает CamelCase.
FlashInfo = FLASHWINFO
NotifyIconData = NOTIFYICONDATAW
WindowClass = WNDCLASSW