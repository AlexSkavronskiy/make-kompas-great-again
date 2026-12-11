"""Значок мода (T09): выбор значка, рисование значка по умолчанию и установка значка окну Tk.

Откуда берётся значок окна мода:
  * поле `icon` в `mkga-mod.json` (квадратный PNG в папке мода, проверка в `mkga.manifest.check_icon_file`);
  * без поля (или если файл испорчен) значок по умолчанию: скруглённый квадрат в стиле MKGA цвета, который
    выводится из id мода, с белой первой буквой id; окна разных модов так всё равно различаются;
  * хаб (и окна без мода) получают значок MKGA (`mkga/ui/icon.py`).

Почему значок ставится ПОСЛЕ показа окна (в Windows у окон модов в панели задач было перо Tk): в Tk 8.6 для Windows
`wm iconphoto -default` и `wm iconbitmap -default` до первого показа окна меняют значок класса НЕ того окна (у окна
ещё нет «обёртки» верхнего уровня, Tk берёт дочернее окно, см. WinSetIcon в tkWinWm.c), и панель задач
показывает значок класса TkTopLevel, то есть перо. Кроме того, Tk берёт для заголовка только картинки ровно 16 и 32
пикселя. Поэтому `WindowIcon` ставит значок при событии <Map> каждого окна верхнего уровня (главного и дочерних),
а в Windows ещё и сам отдаёт окну значки нужного системе размера (WM_SETICON, ICON_BIG и ICON_SMALL с учётом
масштаба экрана). Ошибки не глотаются молча: они собираются в `WindowIcon.problems` и пишутся в журнал окна.
"""

from __future__ import annotations

import base64
import colorsys
import hashlib
import math
import os
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Callable, Iterable

from .. import png
from ..manifest import (ICON_MAX_BYTES, ICON_MAX_SIDE, ICON_MIN_SIDE, MANIFEST_NAME, ManifestError,
                        check_icon_file, load_manifest, parse_manifest)
from . import raster

MKGA, FILE, BADGE = "mkga", "file", "badge"
# id «окон без мода»: у них значок MKGA (хаб, запуск без id)
MKGA_IDS = frozenset({"", "app", "hub"})
WINDOW_SIZES = (16, 32, 48, 64)          # картинки для wm iconphoto (16 и 32 Tk берёт в заголовок Windows)


@dataclass(frozen=True)
class IconChoice:
    kind: str                     # MKGA, FILE или BADGE
    mod_id: str = ""
    data: bytes = b""             # PNG из папки мода (для FILE)
    source: str = ""              # откуда взят файл (для журнала)
    problem: str = ""             # почему не взят значок из манифеста (для журнала), "" если всё в порядке

    @property
    def key(self) -> str:
        if self.kind == FILE:
            return "file:" + hashlib.sha1(self.data).hexdigest()
        return f"{self.kind}:{self.mod_id}"


def choose_icon(mod_dir: str | Path | None, mod_id: str) -> IconChoice:
    """Значок для окна мода `mod_id`, лежащего в папке `mod_dir` (ctx.mod_dir)."""
    if mod_id in MKGA_IDS:
        return IconChoice(MKGA, mod_id)
    if mod_dir is None or not (Path(mod_dir) / MANIFEST_NAME).is_file():
        return IconChoice(BADGE, mod_id)
    try:
        manifest = load_manifest(mod_dir)
        path = check_icon_file(mod_dir, manifest)
        if path is None:
            return IconChoice(BADGE, mod_id)
        data = path.read_bytes()
        _decoded(data)                                  # испорченный PNG выяснится здесь, а не в окне
    except (ManifestError, png.PngError, OSError) as e:
        return IconChoice(BADGE, mod_id, problem=f"значок мода не подошёл ({e}), взят значок по умолчанию")
    return IconChoice(FILE, mod_id, data=data, source=str(path))


def choose_for_context(ctx) -> IconChoice:
    return choose_icon(getattr(ctx, "mod_dir", None), getattr(ctx, "mod_id", "") or "")


def choose_from_zip(zip_path: str | Path, mod_id: str) -> IconChoice:
    """Значок мода из архива (мод в поставке, ещё не установленный): архив не распаковывается."""
    try:
        with zipfile.ZipFile(zip_path) as zf:
            names = set(zf.namelist())
            prefix = ""
            if MANIFEST_NAME not in names:
                roots = {n.split("/", 1)[0] for n in names if "/" in n}
                if len(roots) != 1 or f"{next(iter(roots))}/{MANIFEST_NAME}" not in names:
                    return IconChoice(BADGE, mod_id)
                prefix = next(iter(roots)) + "/"
            import json
            manifest = parse_manifest(json.loads(zf.read(prefix + MANIFEST_NAME).decode("utf-8")))
            if not manifest.icon:
                return IconChoice(BADGE, mod_id)
            name = prefix + PurePosixPath(manifest.icon).as_posix()
            info = zf.getinfo(name)
            if info.file_size > ICON_MAX_BYTES:
                raise ManifestError("файл значка слишком большой")
            data = zf.read(name)
        px = _decoded(data)
        if px.width != px.height or not ICON_MIN_SIDE <= px.width <= ICON_MAX_SIDE:
            raise ManifestError(f"значок {px.width}x{px.height}")
    except (KeyError, ValueError, OSError, zipfile.BadZipFile) as e:   # ManifestError и PngError это ValueError
        return IconChoice(BADGE, mod_id, problem=f"значок в архиве не подошёл ({e})")
    return IconChoice(FILE, mod_id, data=data, source=f"{zip_path}!{name}")


# --- рисование -------------------------------------------------------------------------------------------------

_decoders: dict[str, png.Downscaler] = {}
_rendered: dict[tuple[str, int], bytes] = {}


def _decoded(data: bytes) -> png.Pixels:
    key = hashlib.sha1(data).hexdigest()
    scaler = _decoders.get(key)
    if scaler is None:
        scaler = _decoders[key] = png.Downscaler(png.decode(data))
    return scaler.source


def badge_color(mod_id: str) -> str:
    """Цвет значка по умолчанию: оттенок из хеша id, яркость такая, чтобы белая буква читалась (контраст >= 4.5)."""
    digest = hashlib.sha256(mod_id.encode("utf-8")).digest()
    hue = int.from_bytes(digest[:2], "big") / 65536.0
    light = 0.42
    while True:
        r, g, b = colorsys.hls_to_rgb(hue, light, 0.58)
        if _contrast_with_white((r, g, b)) >= 4.5 or light <= 0.2:
            break
        light -= 0.02
    return "#{:02X}{:02X}{:02X}".format(round(r * 255), round(g * 255), round(b * 255))


def _contrast_with_white(rgb: tuple[float, float, float]) -> float:
    def lin(c: float) -> float:
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    lum = 0.2126 * lin(rgb[0]) + 0.7152 * lin(rgb[1]) + 0.0722 * lin(rgb[2])
    return 1.05 / (lum + 0.05)


def _arc(cx: float, cy: float, rx: float, ry: float, a0: float, a1: float, steps: int = 10) -> list[tuple[float, float]]:
    """Дуга в координатах буквы (y вниз), углы в градусах: 0 справа, 90 внизу."""
    return [(cx + rx * math.cos(math.radians(a0 + (a1 - a0) * i / steps)),
             cy + ry * math.sin(math.radians(a0 + (a1 - a0) * i / steps))) for i in range(steps + 1)]


# Штриховой шрифт для первой буквы id (id начинается с латинской буквы): буква в квадрате 0..1, y вниз.
GLYPHS: dict[str, list[list[tuple[float, float]]]] = {
    "a": [[(0, 1), (0.5, 0), (1, 1)], [(0.22, 0.64), (0.78, 0.64)]],
    "b": [[(0, 0), (0, 1)], [(0, 0), (0.55, 0)] + _arc(0.55, 0.25, 0.37, 0.25, -90, 90)[1:] + [(0, 0.5)],
          [(0, 0.5), (0.6, 0.5)] + _arc(0.6, 0.75, 0.4, 0.25, -90, 90)[1:] + [(0, 1)]],
    "c": [_arc(0.55, 0.5, 0.5, 0.5, 45, 315, 16)],
    "d": [[(0, 0), (0, 1)], [(0, 0), (0.4, 0)] + _arc(0.4, 0.5, 0.6, 0.5, -90, 90, 14)[1:] + [(0, 1)]],
    "e": [[(0.95, 0), (0, 0), (0, 1), (0.95, 1)], [(0, 0.5), (0.75, 0.5)]],
    "f": [[(0.95, 0), (0, 0), (0, 1)], [(0, 0.5), (0.75, 0.5)]],
    "g": [_arc(0.55, 0.5, 0.5, 0.5, -45, -360, 18) + [(0.55, 0.5)]],
    "h": [[(0, 0), (0, 1)], [(1, 0), (1, 1)], [(0, 0.5), (1, 0.5)]],
    "i": [[(0.5, 0), (0.5, 1)], [(0.2, 0), (0.8, 0)], [(0.2, 1), (0.8, 1)]],
    "j": [[(0.9, 0), (0.9, 0.68)] + _arc(0.5, 0.68, 0.4, 0.32, 0, 180)[1:]],
    "k": [[(0, 0), (0, 1)], [(0.95, 0), (0, 0.6)], [(0.32, 0.4), (1, 1)]],
    "l": [[(0, 0), (0, 1), (0.9, 1)]],
    "m": [[(0, 1), (0, 0), (0.5, 0.62), (1, 0), (1, 1)]],
    "n": [[(0, 1), (0, 0), (1, 1), (1, 0)]],
    "o": [_arc(0.5, 0.5, 0.5, 0.5, 0, 360, 20)],
    "p": [[(0, 1), (0, 0), (0.55, 0)] + _arc(0.55, 0.27, 0.45, 0.27, -90, 90)[1:] + [(0, 0.54)]],
    "q": [_arc(0.5, 0.5, 0.5, 0.5, 0, 360, 20), [(0.6, 0.68), (1, 1.04)]],
    "r": [[(0, 1), (0, 0), (0.55, 0)] + _arc(0.55, 0.27, 0.45, 0.27, -90, 90)[1:] + [(0, 0.54)],
          [(0.4, 0.54), (1, 1)]],
    "s": [_arc(0.5, 0.26, 0.48, 0.26, -20, -270, 10) + _arc(0.5, 0.74, 0.5, 0.26, -90, 160, 10)[1:]],
    "t": [[(0, 0), (1, 0)], [(0.5, 0), (0.5, 1)]],
    "u": [[(0, 0), (0, 0.62)] + _arc(0.5, 0.62, 0.5, 0.38, 180, 0, 12)[1:] + [(1, 0)]],
    "v": [[(0, 0), (0.5, 1), (1, 0)]],
    "w": [[(0, 0), (0.24, 1), (0.5, 0.4), (0.76, 1), (1, 0)]],
    "x": [[(0, 0), (1, 1)], [(1, 0), (0, 1)]],
    "y": [[(0, 0), (0.5, 0.5), (1, 0)], [(0.5, 0.5), (0.5, 1)]],
    "z": [[(0, 0), (1, 0), (0, 1), (1, 1)]],
}


def polyline_sdf(points: list[tuple[float, float]], width: float) -> Callable[[float, float], float]:
    """Расстояние до ломаной толщиной width (как raster.Image.polyline), с быстрым выходом вне габарита."""
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    margin = width + 2.0
    x0, x1, y0, y1 = min(xs) - margin, max(xs) + margin, min(ys) - margin, max(ys) + margin
    segs = list(zip(points, points[1:]))

    def sdf(px: float, py: float) -> float:
        if px < x0 or px > x1 or py < y0 or py > y1:
            return margin
        best = 1e9
        for (ax, ay), (bx, by) in segs:
            dx, dy = bx - ax, by - ay
            t = ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy or 1.0)
            t = 0.0 if t < 0.0 else 1.0 if t > 1.0 else t
            d = math.hypot(px - (ax + t * dx), py - (ay + t * dy))
            if d < best:
                best = d
        return best - width / 2.0
    return sdf


def union_sdf(parts: Iterable[Callable[[float, float], float]]) -> Callable[[float, float], float]:
    parts = list(parts)
    return lambda px, py: min(p(px, py) for p in parts)  # noqa: E731


def polygon_sdf(points: list[tuple[float, float]]) -> Callable[[float, float], float]:
    """Расстояние до многоугольника со знаком (<0 внутри), правило чётности."""
    n = len(points)

    def sdf(px: float, py: float) -> float:
        best, inside = 1e18, False
        for i in range(n):
            (ax, ay), (bx, by) = points[i], points[i - 1]
            dx, dy = bx - ax, by - ay
            t = ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy or 1.0)
            t = 0.0 if t < 0.0 else 1.0 if t > 1.0 else t
            d = (px - ax - t * dx) ** 2 + (py - ay - t * dy) ** 2
            if d < best:
                best = d
            if (ay > py) != (by > py) and px < ax + (py - ay) * (bx - ax) / (by - ay):
                inside = not inside
        d = math.sqrt(best)
        return -d if inside else d
    return sdf


def draw_badge(mod_id: str, size: int) -> raster.Image:
    """Значок по умолчанию: скруглённый квадрат цвета из id и белая первая буква id."""
    img = raster.Image(size, size)
    img.rrect(0, 0, size, size, size * 0.22, badge_color(mod_id))
    letter = (mod_id[:1] or "m").lower()
    strokes = GLYPHS.get(letter, GLYPHS["m"])
    box_w, box_h = size * 0.40, size * 0.46
    ox, oy = (size - box_w) / 2.0, (size - box_h) / 2.0
    width = max(1.3, size * 0.105)
    pts = [[(ox + x * box_w, oy + y * box_h) for x, y in stroke] for stroke in strokes]
    img.fill_sdf(union_sdf(polyline_sdf(p, width) for p in pts), "#FFFFFF")
    return img


def png_bytes(choice: IconChoice, size: int) -> bytes:
    """PNG значка размера size x size (кэшируется в процессе)."""
    key = (choice.key, size)
    cached = _rendered.get(key)
    if cached is not None:
        return cached
    if choice.kind == FILE:
        scaler = _decoders.get(choice.key[5:])
        if scaler is None:
            _decoded(choice.data)
            scaler = _decoders[choice.key[5:]]
        data = png.encode(scaler.size(size))
    elif choice.kind == BADGE:
        if size < 64:                                # мелкие из одного рисунка 64: быстрее и одинаково
            data = png.encode(png.Downscaler(png.decode(png_bytes(choice, 64))).size(size))
        else:
            data = draw_badge(choice.mod_id, size).to_png()
    else:
        from . import icon
        data = icon.png_bytes(size)
    _rendered[key] = data
    return data


def base64_png(choice: IconChoice, size: int) -> str:
    return base64.b64encode(png_bytes(choice, size)).decode("ascii")


# --- установка значка окну Tk --------------------------------------------------------------------------------

_WM_SETICON, _ICON_SMALL, _ICON_BIG = 0x0080, 0, 1
# HICON значков на весь процесс: окно хаба пересоздаётся при смене темы, и новый значок на каждое окно
# оставлял бы в процессе объекты GDI (по нескольку на каждую смену темы, замер 11.12.2026).
_PROCESS_HICONS: dict[tuple, int] = {}
_SM_CXICON, _SM_CXSMICON = 11, 49


class WindowIcon:
    """Значок главного окна и всех его дочерних окон (Toplevel) одного интерпретатора Tk."""

    def __init__(self, root, choice: IconChoice, log: Callable[[str], None] | None = None):
        self.root = root
        self.choice = choice
        self.problems: list[str] = []
        self.applied: set[str] = set()
        self.photos: list = []
        self._hicons: dict[int, int] = {}
        self._log = log
        if choice.problem:
            self._problem(choice.problem)

    def _problem(self, text: str) -> None:
        self.problems.append(text)
        if self._log is not None:
            try:
                self._log(f"Значок окна: {text}")
            except Exception:  # журнал недоступен: остаётся self.problems
                pass

    def install(self) -> None:
        import tkinter as tk
        try:
            self.photos = [tk.PhotoImage(master=self.root, data=base64_png(self.choice, s)) for s in WINDOW_SIZES]
        except (tk.TclError, ValueError, OSError) as e:
            self._problem(f"картинка значка не создана: {e}")
            if self.choice.kind != MKGA:                        # последняя попытка: значок MKGA
                self.choice = IconChoice(MKGA, self.choice.mod_id)
                try:
                    self.photos = [tk.PhotoImage(master=self.root, data=base64_png(self.choice, s))
                                   for s in WINDOW_SIZES]
                except (tk.TclError, ValueError, OSError) as e2:
                    self._problem(f"и значок MKGA не создан: {e2}")
                    return
            else:
                return
        # X11 и macOS: значок по умолчанию для всех будущих окон. В Windows до показа окна это не помогает
        # (см. описание модуля), поэтому ниже то же повторяется при <Map>.
        self._iconphoto(".", default=True)
        for cls in ("Tk", "Toplevel"):
            self.root.bind_class(cls, "<Map>", self._on_map, add="+")
            self.root.bind_class(cls, "<Destroy>", self._on_destroy, add="+")

    def _iconphoto(self, path: str, *, default: bool = False) -> bool:
        import tkinter as tk
        args = ["wm", "iconphoto", path] + (["-default"] if default else []) + [str(p) for p in self.photos]
        try:
            self.root.tk.call(*args)
            return True
        except tk.TclError as e:
            self._problem(f"wm iconphoto {path}: {e}")
            return False

    def _on_map(self, event) -> None:
        import tkinter as tk
        path = str(event.widget)
        if path in self.applied or not self.photos:
            return
        try:
            if self.root.tk.getboolean(self.root.tk.call("wm", "overrideredirect", path)):
                self.applied.add(path)                       # подсказки и всплывающие окна без рамки
                return
        except tk.TclError:
            return                                           # окно уже закрыто
        self.applied.add(path)
        self._iconphoto(path)
        if path == ".":
            self._iconphoto(".", default=True)               # теперь у окна есть обёртка: значок класса окон Tk
        if os.name == "nt":
            self._set_win32_icons(path)

    def _on_destroy(self, event) -> None:
        self.applied.discard(str(event.widget))

    # Windows: значки ровно того размера, что просит система (с учётом масштаба экрана), прямо из PNG.
    def _set_win32_icons(self, path: str) -> None:
        try:
            import ctypes
            from ctypes import wintypes
            user32 = ctypes.WinDLL("user32", use_last_error=True)   # свой экземпляр: argtypes не мешают другим модулям
            user32.CreateIconFromResourceEx.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.BOOL,
                                                        wintypes.DWORD, ctypes.c_int, ctypes.c_int, wintypes.UINT]
            user32.CreateIconFromResourceEx.restype = ctypes.c_void_p
            user32.SendMessageW.argtypes = [ctypes.c_void_p, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
            user32.SendMessageW.restype = ctypes.c_ssize_t
            hwnd = int(self.root.tk.call("wm", "frame", path), 16)
            for which, metric, fallback in ((_ICON_BIG, _SM_CXICON, 32), (_ICON_SMALL, _SM_CXSMICON, 16)):
                size = max(16, min(256, int(user32.GetSystemMetrics(metric)) or fallback))
                hicon = self._hicons.get(size) or _PROCESS_HICONS.get((self.choice.key, size))
                if hicon is None:
                    data = png_bytes(self.choice, size)
                    buf = ctypes.create_string_buffer(data, len(data))
                    hicon = user32.CreateIconFromResourceEx(buf, len(data), True, 0x00030000, size, size, 0)
                    if not hicon:
                        self._problem(f"Windows не создал значок {size}x{size} (ошибка {ctypes.get_last_error()})")
                        continue
                    _PROCESS_HICONS[(self.choice.key, size)] = hicon   # значок живёт, пока живёт процесс
                self._hicons[size] = hicon
                user32.SendMessageW(hwnd, _WM_SETICON, which, hicon)
        except Exception as e:  # noqa: BLE001  значок не должен ронять окно, но и молча пропадать не должен
            self._problem(f"значок для панели задач Windows не поставлен: {type(e).__name__}: {e}")

