"""Размещение окна агента рядом с КОМПАС-3D («Рядом с КОМПАС»).

Кнопка в окне агента делит монитор, на котором открыт КОМПАС: КОМПАС — слева,
агент — справа (или наоборот, side="left"). Это однократная помощь пользователю:
штатный Win+Left/Right тоже работает. Окно КОМПАС перемещается ТОЛЬКО по нажатию
кнопки. Используется лишь чтение/перемещение верхнеуровневых окон через user32:
без хуков, без внедрения в процесс КОМПАС.

Все координаты — физические пиксели (процесс агента DPI-aware, прямоугольники
от GetWindowRect тоже физические). Ширина агента приходит уже масштабированной
вызывающим кодом (460 px при 96 DPI).

Модуль обязан импортироваться и на Linux: ctypes.windll / ctypes.WinDLL
создаются только внутри Win32.__init__ и tk_hwnd, всё остальное — чистая
арифметика над Rect.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

__all__ = [
    "Rect",
    "split_rects",
    "frame_margins",
    "expand",
    "Win32",
    "place_beside_kompas",
    "tk_hwnd",
    "KOMPAS_NOT_FOUND",
    "NOT_WINDOWS",
    "AGENT_MIN_WIDTH",
    "KOMPAS_MIN_WIDTH",
]

#: Минимальная разумная ширина окна агента, px.
AGENT_MIN_WIDTH = 320
#: Минимальная разумная ширина окна КОМПАС, px.
KOMPAS_MIN_WIDTH = 640

#: Сообщение, когда КОМПАС-3D не запущен.
KOMPAS_NOT_FOUND = "КОМПАС не найден: запустите КОМПАС-3D"
#: Сообщение, когда функция вызвана не в Windows.
NOT_WINDOWS = "Разместить окно рядом с КОМПАС можно только в Windows"
#: Сообщение, когда не удалось определить окно агента.
AGENT_WINDOW_UNKNOWN = "Не удалось определить окно агента"


@dataclass(frozen=True)
class Rect:
    """Прямоугольник в физических пикселях (right/bottom в ширину не входят)."""

    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return self.right - self.left

    @property
    def height(self) -> int:
        return self.bottom - self.top


def split_rects(
    work: Rect,
    agent_width: int,
    side: str = "right",
    min_kompas: int = KOMPAS_MIN_WIDTH,
) -> tuple[Rect, Rect]:
    """Разбить рабочую область монитора на два прямоугольника.

    Возвращает ``(kompas_rect, agent_rect)`` внутри ``work`` (координаты могут
    быть отрицательными — второй монитор). Прямоугольники соприкасаются: без
    зазора и без перекрытия.

    Ширина агента ограничивается ``[320, work.width - min_kompas]``. Если рабочая
    область уже, чем ``min_kompas + 320``, агент получает ``max(320, work.width // 3)``.
    ``side="left"`` зеркалит раскладку (агент слева, КОМПАС справа).
    """
    total = work.width
    min_kompas = max(0, int(min_kompas))
    requested = int(agent_width)

    if total < min_kompas + AGENT_MIN_WIDTH:
        agent_width_px = max(AGENT_MIN_WIDTH, total // 3)
    else:
        agent_width_px = max(AGENT_MIN_WIDTH, min(requested, total - min_kompas))

    # Вырожденный случай: рабочая область уже 320 px — отдаём агенту всё, что есть,
    # чтобы ширина КОМПАС не стала отрицательной.
    agent_width_px = max(0, min(agent_width_px, total))
    kompas_width_px = total - agent_width_px

    if str(side or "").strip().lower() == "left":
        agent_rect = Rect(work.left, work.top, work.left + agent_width_px, work.bottom)
        kompas_rect = Rect(work.left + agent_width_px, work.top, work.right, work.bottom)
    else:
        kompas_rect = Rect(work.left, work.top, work.left + kompas_width_px, work.bottom)
        agent_rect = Rect(work.left + kompas_width_px, work.top, work.right, work.bottom)
    return kompas_rect, agent_rect


def frame_margins(window_rect: Rect, frame_rect: Rect) -> tuple[int, int, int, int]:
    """Невидимые поля окна Windows 10/11: ``(слева, сверху, справа, снизу)``.

    ``window_rect`` — GetWindowRect (прямоугольник вместе с невидимыми полями
    изменения размера), ``frame_rect`` — DwmGetWindowAttribute(
    DWMWA_EXTENDED_FRAME_BOUNDS) (видимая рамка). Значения неотрицательные:
    если DWM вернул рамку больше окна, поле считается нулевым.
    """
    left = frame_rect.left - window_rect.left
    top = frame_rect.top - window_rect.top
    right = window_rect.right - frame_rect.right
    bottom = window_rect.bottom - frame_rect.bottom
    return (max(0, left), max(0, top), max(0, right), max(0, bottom))


def expand(rect: Rect, margins: tuple[int, int, int, int]) -> Rect:
    """Прямоугольник для SetWindowPos, при котором ВИДИМАЯ рамка равна ``rect``."""
    left, top, right, bottom = (int(v) for v in margins)
    return Rect(rect.left - left, rect.top - top, rect.right + right, rect.bottom + bottom)


def _exe_name(path: str) -> str:
    """Имя exe из полного пути Windows в нижнем регистре (без зависимости от os.path)."""
    name = str(path or "").replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    return name.strip().lower()


class Win32:
    """Тонкая обёртка над user32/kernel32/dwmapi. Создаётся только в Windows.

    Каждый метод может бросить OSError; вызывающий код (place_beside_kompas)
    превращает их в понятный пользователю текст.
    """

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    GW_OWNER = 4
    MONITOR_DEFAULTTONEAREST = 2
    DWMWA_EXTENDED_FRAME_BOUNDS = 9
    SW_RESTORE = 9
    SWP_NOZORDER = 0x0004
    SWP_NOACTIVATE = 0x0010

    def __init__(self) -> None:
        if os.name != "nt":
            raise OSError("Win32 доступен только в Windows")
        import ctypes
        from ctypes import wintypes

        self._ctypes = ctypes
        self._wintypes = wintypes
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        try:
            self._dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
        except OSError:
            # Без dwmapi работаем по GetWindowRect (поля будут нулевыми).
            self._dwmapi = None

        class MONITORINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD),
            ]

        self._MONITORINFO = MONITORINFO
        self._WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        self._configure()

    # --- настройка прототипов -------------------------------------------------

    def _configure(self) -> None:
        """Проставить argtypes/restype: важно для 64-битных HWND."""
        ctypes = self._ctypes
        wintypes = self._wintypes
        user32 = self._user32
        kernel32 = self._kernel32

        user32.EnumWindows.argtypes = [self._WNDENUMPROC, wintypes.LPARAM]
        user32.EnumWindows.restype = wintypes.BOOL
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.GetWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        user32.GetWindow.restype = wintypes.HWND
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.GetWindowRect.restype = wintypes.BOOL
        user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        user32.MonitorFromWindow.restype = wintypes.HANDLE
        user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
        user32.GetMonitorInfoW.restype = wintypes.BOOL
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsIconic.restype = wintypes.BOOL
        user32.IsZoomed.argtypes = [wintypes.HWND]
        user32.IsZoomed.restype = wintypes.BOOL
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL
        user32.SetWindowPos.argtypes = [
            wintypes.HWND,
            wintypes.HWND,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        user32.SetWindowPos.restype = wintypes.BOOL

        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL

        if self._dwmapi is not None:
            self._dwmapi.DwmGetWindowAttribute.argtypes = [
                wintypes.HWND,
                wintypes.DWORD,
                ctypes.c_void_p,
                wintypes.DWORD,
            ]
            self._dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long

    def _error(self, what: str) -> OSError:
        """Собрать OSError с текстом последней ошибки Windows."""
        ctypes = self._ctypes
        code = ctypes.get_last_error()
        try:
            text = ctypes.FormatError(code).strip()
        except Exception:  # noqa: BLE001 - текст ошибки не критичен
            text = ""
        if text:
            return OSError(f"{what}: {text} (код {code})")
        return OSError(f"{what}: код ошибки {code}")

    # --- поиск КОМПАС ---------------------------------------------------------

    def find_kompas(self) -> int | None:
        """HWND главного окна KOMPAS.exe (самое большое по площади) или None."""
        return self.find_app_window(("kompas.exe",))

    def find_app_window(self, exe_names: tuple[str, ...]) -> int | None:
        """HWND главного окна программы с одним из имён exe (самое большое по площади) или None.

        Нужно для «Рядом с КОМПАС» у чужих окон: Claude Desktop (claude.exe), VS Code (code.exe).
        """
        names = {name.lower() for name in exe_names}
        ctypes = self._ctypes
        user32 = self._user32
        found: list[int] = []

        @self._WNDENUMPROC
        def _callback(hwnd, _lparam):  # noqa: ANN001 - сигнатура WinAPI
            found.append(int(hwnd))
            return True

        if not user32.EnumWindows(_callback, 0):
            raise self._error("EnumWindows")

        best: int | None = None
        best_area = -1
        for hwnd in found:
            if not self._is_app_window(hwnd, names):
                continue
            try:
                rect = self.window_rect(hwnd)
            except OSError:
                continue
            area = max(0, rect.width) * max(0, rect.height)
            if area > best_area:
                best, best_area = hwnd, area
        return best

    def _is_kompas_window(self, hwnd: int) -> bool:
        """Похоже ли окно на главное окно КОМПАС-3D."""
        return self._is_app_window(hwnd, {"kompas.exe"})

    def _is_app_window(self, hwnd: int, names: set[str]) -> bool:
        """Видимое главное окно (без владельца, с заголовком) процесса с одним из имён exe."""
        ctypes = self._ctypes
        wintypes = self._wintypes
        user32 = self._user32

        if not user32.IsWindowVisible(hwnd):
            return False
        if user32.GetWindow(hwnd, self.GW_OWNER):
            return False  # окно-владелец чужое: это диалог/попап, не главное окно
        if user32.GetWindowTextLengthW(hwnd) <= 0:
            return False  # у главного окна всегда есть заголовок
        pid = wintypes.DWORD(0)
        if not user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)):
            return False
        return self._process_exe_name(int(pid.value)) in names

    def _process_exe_name(self, pid: int) -> str:
        """Имя exe процесса в нижнем регистре ("" если недоступно)."""
        ctypes = self._ctypes
        wintypes = self._wintypes
        kernel32 = self._kernel32
        if not pid:
            return ""
        handle = kernel32.OpenProcess(self.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return ""  # чужой/защищённый процесс — просто пропускаем
        try:
            size = wintypes.DWORD(1024)
            buffer = ctypes.create_unicode_buffer(size.value)
            if not kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                return ""
            return _exe_name(buffer.value)
        finally:
            kernel32.CloseHandle(handle)

    # --- геометрия окон -------------------------------------------------------

    def window_rect(self, hwnd: int) -> Rect:
        """GetWindowRect: внешний прямоугольник вместе с невидимыми полями."""
        ctypes = self._ctypes
        wintypes = self._wintypes
        rc = wintypes.RECT()
        if not self._user32.GetWindowRect(hwnd, ctypes.byref(rc)):
            raise self._error("GetWindowRect")
        return Rect(int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))

    def frame_rect(self, hwnd: int) -> Rect:
        """Видимая рамка (DWMWA_EXTENDED_FRAME_BOUNDS); при сбое — window_rect."""
        ctypes = self._ctypes
        wintypes = self._wintypes
        if self._dwmapi is not None:
            rc = wintypes.RECT()
            try:
                hr = self._dwmapi.DwmGetWindowAttribute(
                    hwnd,
                    self.DWMWA_EXTENDED_FRAME_BOUNDS,
                    ctypes.byref(rc),
                    ctypes.sizeof(rc),
                )
            except OSError:
                hr = -1
            if hr == 0 and rc.right > rc.left and rc.bottom > rc.top:
                return Rect(int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))
        return self.window_rect(hwnd)

    def monitor_work_area(self, hwnd: int) -> Rect:
        """Рабочая область монитора окна (rcWork, без панели задач)."""
        ctypes = self._ctypes
        user32 = self._user32
        monitor = user32.MonitorFromWindow(hwnd, self.MONITOR_DEFAULTTONEAREST)
        if not monitor:
            raise self._error("MonitorFromWindow")
        info = self._MONITORINFO()
        info.cbSize = ctypes.sizeof(info)
        if not user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            raise self._error("GetMonitorInfoW")
        rc = info.rcWork
        return Rect(int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))

    # --- состояние и перемещение ---------------------------------------------

    def is_minimized(self, hwnd: int) -> bool:
        return bool(self._user32.IsIconic(hwnd))

    def is_maximized(self, hwnd: int) -> bool:
        return bool(self._user32.IsZoomed(hwnd))

    def restore(self, hwnd: int) -> None:
        """Восстановить свёрнутое или развёрнутое окно (SW_RESTORE)."""
        # ShowWindow возвращает предыдущее состояние видимости (0 — не ошибка).
        self._user32.ShowWindow(hwnd, self.SW_RESTORE)

    def move(self, hwnd: int, rect: Rect) -> None:
        """SetWindowPos без активации и без изменения Z-порядка."""
        flags = self.SWP_NOZORDER | self.SWP_NOACTIVATE
        ok = self._user32.SetWindowPos(
            hwnd,
            0,
            int(rect.left),
            int(rect.top),
            int(rect.width),
            int(rect.height),
            flags,
        )
        if not ok:
            raise self._error("SetWindowPos")


def _move_visible(api: Win32, hwnd: int, target: Rect) -> None:
    """Переместить окно так, чтобы его ВИДИМАЯ рамка совпала с ``target``."""
    margins = frame_margins(api.window_rect(hwnd), api.frame_rect(hwnd))
    api.move(hwnd, expand(target, margins))


def place_beside_kompas(
    agent_hwnd: int,
    agent_width: int,
    side: str = "right",
    api: Win32 | None = None,
) -> str | None:
    """Разместить окно агента рядом с КОМПАС-3D.

    Находит главное окно КОМПАС, при необходимости восстанавливает его
    (развёрнутое окно игнорирует SetWindowPos), считает раскладку по рабочей
    области монитора КОМПАС и перемещает оба окна с компенсацией невидимых
    рамок (у каждого окна свои поля).

    Возвращает None при успехе или русский текст ошибки. Никогда не бросает
    исключений: OSError превращается в текст.
    """
    try:
        if api is None:
            if os.name != "nt":
                return NOT_WINDOWS
            api = Win32()

        kompas = api.find_kompas()
        if not kompas:
            return KOMPAS_NOT_FOUND

        if api.is_minimized(kompas) or api.is_maximized(kompas):
            api.restore(kompas)  # развёрнутое окно SetWindowPos не двигает

        if not agent_hwnd:
            return AGENT_WINDOW_UNKNOWN

        work = api.monitor_work_area(kompas)
        kompas_rect, agent_rect = split_rects(work, agent_width, side)

        _move_visible(api, kompas, kompas_rect)
        _move_visible(api, agent_hwnd, agent_rect)
        return None
    except OSError as exc:
        return f"Не удалось расположить окна рядом: {exc}"


def tk_hwnd(root) -> int:
    """HWND верхнего окна Tk (Windows): GetParent(root.winfo_id()).

    Tk создаёт своё окно как дочернее к настоящему верхнеуровневому окну,
    поэтому для SetWindowPos нужен родитель.
    """
    if os.name != "nt":
        raise OSError("Получение HWND доступно только в Windows")
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetParent.argtypes = [wintypes.HWND]
    user32.GetParent.restype = wintypes.HWND

    child = int(root.winfo_id())
    parent = int(user32.GetParent(child) or 0)
    return parent or child
