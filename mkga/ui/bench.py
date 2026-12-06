"""Замер скорости и снимки окон при изменении размера (для `tools/bench_resize.py` и собранного exe).

Режим включается переменной окружения `MKGA_BENCH_RESIZE=1` (ПЕРЕД запуском окна): вместо `mainloop` окно
прогоняет лесенку размеров, печатает строку `BENCH_RESULT {json}` и закрывается. Обычным пользователям
не нужен; нужен, чтобы проверить именно собранный exe (его запускают пункты меню КОМПАС).
"""

from __future__ import annotations

import json
import os
import statistics
import time
from pathlib import Path

from .theme import screen_size

ENV_FLAG = "MKGA_BENCH_RESIZE"
ENV_STEPS = "MKGA_BENCH_STEPS"
ENV_SHOTS = "MKGA_BENCH_SHOTS"
ENV_T0 = "MKGA_BENCH_T0"          # time.time() запуска процесса окна (ставит tools/bench_resize.py): время «от запуска»


def size_ladder(min_w: int, min_h: int, max_w: int, max_h: int, steps: int) -> list[tuple[int, int]]:
    """Размеры от минимума к максимуму и обратно: эквивалент протягивания рамки окна туда и обратно."""
    up = [(min_w + (max_w - min_w) * i // steps, min_h + (max_h - min_h) * i // steps) for i in range(steps + 1)]
    return up + up[-2::-1]


def summarize(times_ms: list[float]) -> dict:
    ordered = sorted(times_ms)
    p95 = ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))]
    return {"steps": len(ordered), "median_ms": round(statistics.median(ordered), 1),
            "p95_ms": round(p95, 1), "max_ms": round(ordered[-1], 1)}


def _png_bytes(width: int, height: int, rgb: bytes) -> bytes:
    import struct
    import zlib

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    stride = width * 3
    raw = b"".join(b"\x00" + rgb[y * stride:(y + 1) * stride] for y in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def _grab_gdi(x: int, y: int, w: int, h: int) -> tuple[int, int, bytes]:
    """Снимок прямоугольника экрана средствами Windows (GDI), без Pillow: работает и в собранном exe."""
    import ctypes
    from ctypes import wintypes

    user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
    for fn in (user32.GetDC, gdi32.CreateCompatibleDC, gdi32.CreateCompatibleBitmap, gdi32.SelectObject):
        fn.restype = ctypes.c_void_p
    user32.GetDC.argtypes = [ctypes.c_void_p]
    gdi32.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
    gdi32.CreateCompatibleBitmap.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
    gdi32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    gdi32.BitBlt.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                             ctypes.c_void_p, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
    gdi32.GetDIBits.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT, wintypes.UINT, ctypes.c_void_p,
                                ctypes.c_void_p, wintypes.UINT]
    gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
    gdi32.DeleteDC.argtypes = [ctypes.c_void_p]
    user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    screen = user32.GetDC(None)
    mem = gdi32.CreateCompatibleDC(screen)
    bmp = gdi32.CreateCompatibleBitmap(screen, w, h)
    gdi32.SelectObject(mem, bmp)
    gdi32.BitBlt(mem, 0, 0, w, h, screen, x, y, 0x00CC0020)       # SRCCOPY

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                    ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", ctypes.c_long),
                    ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wintypes.DWORD),
                    ("biClrImportant", wintypes.DWORD)]

    info = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)  # -h: сверху вниз
    buf = ctypes.create_string_buffer(w * h * 4)
    gdi32.GetDIBits(mem, bmp, 0, h, buf, ctypes.byref(info), 0)
    gdi32.DeleteObject(bmp)
    gdi32.DeleteDC(mem)
    user32.ReleaseDC(None, screen)
    bgra = buf.raw
    rgb = bytearray(w * h * 3)
    rgb[0::3], rgb[1::3], rgb[2::3] = bgra[2::4], bgra[1::4], bgra[0::4]
    return w, h, bytes(rgb)


def grab(root, path: Path) -> bool:
    """Снимок экрана в границах окна: Pillow, если он есть, иначе GDI (Windows). Без обоих снимки пропускаются."""
    root.update()
    x, y, w, h = root.winfo_rootx(), root.winfo_rooty(), root.winfo_width(), root.winfo_height()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        from PIL import ImageGrab
        ImageGrab.grab(bbox=(x, y, x + w, y + h), all_screens=True).save(path)
        return True
    except ImportError:
        pass
    try:
        width, height, rgb = _grab_gdi(x, y, w, h)
    except (AttributeError, OSError):                  # не Windows
        return False
    path.write_bytes(_png_bytes(width, height, rgb))
    return True


# Виджеты, у которых запрашиваемый размер условный: они растягиваются и сжимаются по месту (список, холст, поле журнала).
_FLEXIBLE = ("Canvas", "Treeview", "Text", "Listbox", "TScrollbar", "TSeparator", "TProgressbar", "TPanedwindow")


def find_clipped_widgets(root, *, skip=()) -> list[str]:
    """Найти виджеты, которым не хватило места (обрезание): детектор дефекта 29.11.2026.

    Проверки (только видимые виджеты, окно уже отрисовано):
      * размер меньше запрошенного (`winfo_width/height` < `reqwidth/reqheight`), кроме растягиваемых (список, холст, журнал):
        запрос подписи уже учитывает её шрифт, текст и перенос, поэтому подпись, которой не хватило места, попадает сюда;
      * виджет выходит за границы родителя.
    Возвращает строки вида «путь: что не так»; пустой список значит всё помещается. `skip`: виджеты, которые не проверять
    (например страница в режиме прокрутки, она намеренно больше окна).
    """
    root.update_idletasks()
    problems: list[str] = []
    skipped = {str(w) for w in skip}

    def walk(widget) -> None:
        for child in widget.winfo_children():
            if child.winfo_class() == "Toplevel" or str(child) in skipped:
                continue
            if child.winfo_viewable():
                cls, w, h = child.winfo_class(), child.winfo_width(), child.winfo_height()
                rw, rh = child.winfo_reqwidth(), child.winfo_reqheight()
                label = f"{child} ({cls})"
                if cls not in _FLEXIBLE and (w < rw or h < rh):
                    problems.append(f"{label}: размер {w}x{h} меньше нужного {rw}x{rh}")
                pw, ph = widget.winfo_width(), widget.winfo_height()
                if child.winfo_x() + w > pw + 1 or child.winfo_y() + h > ph + 1:
                    problems.append(f"{label}: выходит за границы родителя {pw}x{ph}")
            walk(child)

    walk(root)
    return problems


def first_frame(win) -> dict:
    """Первый кадр окна по частям (T03), мс: тема (`apply_theme`), построение окна (от конца темы до цикла событий,
    вместе с `fit_min_size`), первый `update()` (показ и отрисовка) и их сумма. Вызывать до первого `update()` окна.
    Если задан `MKGA_BENCH_T0`, добавляется время от запуска процесса (вместе с запуском Python и импортом)."""
    t_build_end = time.perf_counter()
    win.root.update()
    t_shown = time.perf_counter()
    timing = getattr(win.theme, "timing", None) or {}
    res: dict = {}
    if "start" in timing:
        res = {"theme_ms": round((timing["end"] - timing["start"]) * 1000, 1),
               "build_ms": round((t_build_end - timing["end"]) * 1000, 1),
               "first_update_ms": round((t_shown - t_build_end) * 1000, 1),
               "first_frame_ms": round((t_shown - timing["start"]) * 1000, 1)}
    t0 = os.environ.get(ENV_T0)
    if t0:
        try:
            res["since_launch_ms"] = round((time.time() - float(t0)) * 1000, 1)
        except ValueError:
            pass
    return res


def measure_window(win, name: str, *, steps: int = 24, shots: Path | None = None) -> dict:
    """Прогнать лесенку размеров на открытом окне `win` (наследник WindowBase) и вернуть сводку.

    Первым делом замеряется первый кадр (`first_frame`). `steps=0`: только первый кадр, без лесенки."""
    root = win.root
    frame = first_frame(win)
    if steps <= 0:
        return {"target": name, "screen": "x".join(map(str, screen_size(root))),
                "dpi_scale": round(win.theme.px(100) / 100, 2), **frame}
    time.sleep(0.3)
    root.update()
    screen_w, screen_h = screen_size(root)
    start_w, start_h = root.winfo_width(), root.winfo_height()
    min_w, min_h = root.minsize()
    max_w, max_h = int(screen_w * 0.95), int(screen_h * 0.9)
    ladder = size_ladder(min_w, min_h, max_w, max_h, steps)
    times: list[float] = []
    shot_at = {0, steps // 2, steps}                  # минимум, середина, максимум
    shot_paths: list[str] = []
    clipped: list[str] = []
    root.geometry(f"+0+0")                            # растём вправо-вниз от угла: окно не должно уходить за экран
    root.update()
    for i, (w, h) in enumerate(ladder):
        t0 = time.perf_counter()
        root.geometry(f"{w}x{h}")
        root.update()
        times.append((time.perf_counter() - t0) * 1000)
        if i in shot_at:                                  # детектор обрезания на минимуме, середине и максимуме
            time.sleep(0.15)
            root.update()
            skip = (win.page,) if win.scrolling else ()
            clipped += [f"{w}x{h}: {line}" for line in find_clipped_widgets(root, skip=skip)]
        if shots is not None and i in shot_at:
            time.sleep(0.15)                          # дать отложенной перерисовке (чертёж) завершиться
            target = shots / f"{name}_{root.winfo_width()}x{root.winfo_height()}.png"
            if grab(root, target):
                shot_paths.append(str(target))
    root.geometry(f"{start_w}x{start_h}")
    req_w, req_h = win.page.winfo_reqwidth(), win.page.winfo_reqheight()
    return {"target": name, "screen": f"{screen_w}x{screen_h}", "dpi_scale": round(win.theme.px(100) / 100, 2),
            "min_size": f"{min_w}x{min_h}", "req_size": f"{req_w}x{req_h}",
            **summarize(times), **frame, "shots": shot_paths, "clipped": clipped}


def enabled() -> bool:
    return bool(os.environ.get(ENV_FLAG))


def run_instead_of_mainloop(win) -> None:
    """Вызывается из `WindowBase.mainloop` в режиме замера: замерить, напечатать результат, закрыть окно."""
    shots = os.environ.get(ENV_SHOTS)
    name = os.environ.get(ENV_FLAG, "window")
    try:
        res = measure_window(win, name if name != "1" else type(win).__name__,
                             steps=int(os.environ.get(ENV_STEPS, "24")), shots=Path(shots) if shots else None)
        print("BENCH_RESULT " + json.dumps(res, ensure_ascii=False), flush=True)
    finally:
        win.root.destroy()
