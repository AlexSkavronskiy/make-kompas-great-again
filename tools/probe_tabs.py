"""Проба T10: самодельная полоса вкладок Tk и отрыв вкладки через wm manage / wm forget.

Запускать на Windows ИЗ КОРНЯ репозитория, отдельно при масштабе экрана 100% и 200%:

    python tools/probe_tabs.py
    python tools/probe_tabs.py --auto
    python tools/probe_tabs.py --auto --out build/probe-tabs-100
    python tools/probe_tabs.py --auto --out build/probe-tabs-200

В обычном режиме потяните вкладку вниз или в сторону за полосу: при выходе указателя за полосу больше чем на
30 px вкладка станет отдельным окном. Вернуть её можно кнопкой «Вернуть» в этом окне или перетаскиванием
полосы с названием вкладки на полосу вкладок главного окна. В консоль печатаются сохранность Entry/Text,
фокус, заголовок, iconphoto, геометрия, DPI и время операций.

Режим --auto сам отрывает и возвращает все три вкладки, пишет report.json и снимки PNG (если уже установлен
Pillow: ImageGrab; иначе снимки пропускаются, отчёт всё равно пишется), затем закрывает окна. Папка --out
по умолчанию создаётся во временном каталоге, её путь печатается. Код выхода: 0, если содержимое полей
сохранилось, 1 при расхождении, 2 при ошибке запуска.

Что прислать после проверки:
  * весь вывод консоли для 100% и для 200%;
  * папки с report.json и PNG для обоих масштабов (если PNG нет, только report.json);
  * разрешение экрана, версию Windows и версию Python; отдельно отметить, сохранились ли фокус,
    заголовок, значок и положение нового окна.

Скрипт ничего не пишет в файлы пользователя и не обращается к КОМПАСу. Снимки делаются только в режиме --auto.
"""

from __future__ import annotations

import argparse
import base64
import json
import sys
import tempfile
import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

TEAR_THRESHOLD_PX = 30          # порог именно в пикселях экрана, как в задаче T10
AUTO_PAUSE_MS = 350             # пауза между шагами --auto, чтобы окно успело показаться
TAB_TITLES = ("Обзор", "Заметки", "Параметры")

# Tkinter импортируется только при запуске окна: тест проверяет модуль и argparse на машине без Tk.
tk = None
ttk = None


@dataclass
class ProbeTab:
    """Одна вкладка: полоса на Canvas, рамка с Entry и Text."""

    title: str
    frame: object
    entry: object
    text: object
    detached: bool = False
    last_check: dict = field(default_factory=dict)


def build_parser() -> argparse.ArgumentParser:
    """Аргументы командной строки (без создания окна)."""
    parser = argparse.ArgumentParser(
        description="Проба вкладок Tk для T10: отрыв через wm manage и возврат через wm forget.",
        epilog="Запуск: python tools/probe_tabs.py [--auto] [--out ПАПКА]. Подробности в начале файла.",
    )
    parser.add_argument("--auto", action="store_true",
                        help="автоматически оторвать и вернуть вкладки, записать отчёт и выйти")
    parser.add_argument("--out", type=Path, default=None, metavar="ПАПКА",
                        help="папка для report.json и PNG в режиме --auto (по умолчанию временная)")
    return parser


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Разобрать аргументы; вынесено отдельно, чтобы проверять без дисплея."""
    return build_parser().parse_args(argv)


def outside_distance(x: int, y: int, box: tuple[int, int, int, int]) -> float:
    """Расстояние от точки до прямоугольника: 0 внутри, по горизонтали/вертикали за его краем."""
    x0, y0, x1, y1 = box
    dx = max(x0 - x, 0, x - x1)
    dy = max(y0 - y, 0, y - y1)
    return (dx * dx + dy * dy) ** 0.5


def dpi_info(root) -> dict:
    """Масштаб Tk и DPI: то, что нужно сравнить на Windows при 100% и 200%."""
    fpixels = float(root.winfo_fpixels("1i"))
    scaling = float(root.tk.call("tk", "scaling"))
    return {
        "tk_scaling": round(scaling, 4),
        "winfo_fpixels_1i": round(fpixels, 2),
        "scale_percent": round(fpixels / 96.0 * 100),
        "screen": f"{root.winfo_screenwidth()}x{root.winfo_screenheight()}",
    }


def print_dpi(root) -> dict:
    info = dpi_info(root)
    print(f"DPI: tk scaling = {info['tk_scaling']}, winfo_fpixels('1i') = {info['winfo_fpixels_1i']}, "
          f"масштаб {info['scale_percent']}%, экран {info['screen']}")
    return info


def _load_tk() -> None:
    """Импорт Tk отложен: модуль и его argparse должны импортироваться без Tk и без дисплея."""
    global tk, ttk
    if tk is None:
        import tkinter as tk_module
        from tkinter import ttk as ttk_module
        tk, ttk = tk_module, ttk_module


def _create_root():
    """Окно и тема MKGA; если тему применить не удалось, остаётся обычный ttk."""
    _load_tk()
    theme_module = None
    try:
        from mkga.ui import theme as theme_module
        theme_module.enable_dpi_awareness()          # до tk.Tk(), иначе Windows размоет окно
    except Exception as exc:  # noqa: BLE001 - проба должна открыться и без темы
        print(f"Тема MKGA недоступна, используется обычный ttk: {exc}")
        theme_module = None
    root = tk.Tk()
    theme = None
    if theme_module is not None:
        try:
            theme = theme_module.apply_theme(root, theme_module.palette_by_name("system"))
        except Exception as exc:  # noqa: BLE001
            print(f"Тема MKGA не применилась, используется обычный ttk: {exc}")
    return root, theme


def _fallback_palette() -> SimpleNamespace:
    return SimpleNamespace(bg="#f3f4f7", surface="#ffffff", border="#c5cbd6", text="#1b1f27",
                           muted="#667085", accent="#2563eb", accent_soft="#e6eeff")


def _resolve_out_dir(out: Path | None) -> Path:
    """Папка --out или новый временный каталог; создаётся только для режима --auto."""
    folder = Path(out) if out is not None else Path(tempfile.mkdtemp(prefix="mkga-probe-tabs-"))
    folder.mkdir(parents=True, exist_ok=True)
    return folder


class TabProbe:
    """Окно пробы: Canvas-полоса, три вкладки, отрыв и возврат без пересоздания виджетов."""

    def __init__(self, root, theme, out_dir: Path | None = None):
        self.root = root
        self.theme = theme
        self.palette = theme.palette if theme is not None else _fallback_palette()
        if theme is not None:
            self.px = theme.px
        else:
            scale = float(root.winfo_fpixels("1i")) / 96.0
            self.px = lambda n: max(1, round(n * scale))
        self.out_dir = out_dir
        self.tabs: list[ProbeTab] = []
        self.active = 0
        self.drag: dict | None = None
        self.return_drag: dict | None = None
        self.tab_rects: list[tuple[int, int, int, int]] = []
        self.exit_code = 0
        self.auto: dict | None = None
        self._image_grab = None                 # None: ещё не пробовали, False: Pillow недоступен
        self._build()
        self.root.protocol("WM_DELETE_WINDOW", self.root.destroy)

    # --- построение ---------------------------------------------------------------------
    def _build(self) -> None:
        p, px = self.palette, self.px
        self.root.title("MKGA: проба вкладок T10")
        screen_w, screen_h = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        width, height = min(px(940), int(screen_w * 0.9)), min(px(650), int(screen_h * 0.85))
        self.root.geometry(f"{width}x{height}+{max(0, (screen_w - width) // 2)}+{max(0, (screen_h - height) // 2)}")
        self.root.minsize(px(680), px(440))

        main = ttk.Frame(self.root, padding=px(12))
        main.pack(fill="both", expand=True)
        self.strip = tk.Canvas(main, height=px(44), background=p.bg, highlightthickness=0, borderwidth=0)
        self.strip.pack(fill="x")
        self.strip.bind("<Configure>", lambda _event: self._draw_tabs())
        self.strip.bind("<ButtonPress-1>", self._strip_press)
        self.strip.bind("<B1-Motion>", self._strip_motion)
        self.strip.bind("<ButtonRelease-1>", self._strip_release)

        self.content = ttk.Frame(main)
        self.content.pack(fill="both", expand=True, pady=(px(10), 0))
        self.placeholder = ttk.Label(self.content, text="", anchor="center", justify="center")

        for index, title in enumerate(TAB_TITLES):
            frame = tk.Frame(self.content, background=self.palette.bg, padx=px(10), pady=px(10),
                             highlightthickness=0, borderwidth=0)
            # Обычный tk.Frame, не ttk.Frame: wm manage гарантированно принимает класс Frame.
            header = ttk.Frame(frame)
            header.pack(fill="x")
            handle = ttk.Label(header, text=f"⋮⋮  {title}", cursor="fleur")
            handle.pack(side="left")
            ttk.Label(header, text="Потяните за эту полосу на полосу главного окна, чтобы вернуть",
                      style="Muted.TLabel" if self.theme is not None else "").pack(side="left", padx=px(10))
            ttk.Button(header, text="Вернуть", command=lambda i=index: self.return_tab(i)).pack(side="right")

            ttk.Label(frame, text=f"Поле ввода вкладки «{title}»,").pack(anchor="w", pady=(px(10), px(3)))
            entry = ttk.Entry(frame)
            entry.insert(0, f"{title}: текст в Entry, вкладка {index + 1}")
            entry.pack(fill="x")

            ttk.Label(frame, text="Многострочный текст:").pack(anchor="w", pady=(px(8), px(3)))
            text_box = ttk.Frame(frame)
            text_box.pack(fill="both", expand=True)
            text = tk.Text(text_box, width=54, height=7, wrap="word", relief="flat", borderwidth=1,
                           background=p.surface, foreground=p.text, insertbackground=p.text,
                           selectbackground=p.accent_soft, highlightthickness=1, highlightbackground=p.border,
                           padx=px(8), pady=px(6))
            text.insert("1.0", f"{title}: черновик в Text.\n"
                               f"Строка 2 вкладки {index + 1}: проверка wm manage.\n"
                               "Кириллица и знаки: Ё ё, 123, <готово>.")
            scroll = ttk.Scrollbar(text_box, orient="vertical", command=text.yview)
            text.configure(yscrollcommand=scroll.set)
            text.pack(side="left", fill="both", expand=True)
            scroll.pack(side="right", fill="y")

            tab = ProbeTab(title=title, frame=frame, entry=entry, text=text)
            self.tabs.append(tab)
            handle.bind("<ButtonPress-1>", lambda event, i=index: self._return_press(i, event))
            handle.bind("<B1-Motion>", lambda event, i=index: self._return_motion(i, event))
            handle.bind("<ButtonRelease-1>", lambda event, i=index: self._return_release(i, event))

        self.status = tk.StringVar()
        ttk.Label(main, textvariable=self.status, style="Muted.TLabel" if self.theme is not None else "",
                  wraplength=px(900), justify="left").pack(fill="x", pady=(px(8), 0))
        self._say("Потяните вкладку за полосу вниз или в сторону: отрыв при выходе за полосу больше 30 px. "
                  "Возврат: кнопка «Вернуть» или перетаскивание полосы вкладки на полосу главного окна.")
        self.activate(0)

    # --- содержимое и проверки ----------------------------------------------------------
    def _say(self, text: str) -> None:
        self.status.set(text)

    def snapshot(self, tab: ProbeTab) -> dict:
        """Состояние, которое wm manage не имеет права потерять."""
        return {"entry": tab.entry.get(), "text": tab.text.get("1.0", "end-1c")}

    def focus_info(self) -> dict:
        """Кто сейчас владеет фокусом внутри этого Tk-приложения."""
        try:
            widget = self.root.focus_get()
        except Exception as exc:  # noqa: BLE001 - окно могло уже закрыться
            return {"path": "", "class": "", "tab": "", "error": str(exc)}
        if widget is None:
            return {"path": "", "class": "", "tab": ""}
        tab_title = ""
        parent = widget
        while parent is not None:
            for tab in self.tabs:
                if parent is tab.frame:
                    tab_title = tab.title
                    break
            if tab_title:
                break
            parent = getattr(parent, "master", None)
        try:
            cls = widget.winfo_class()
        except Exception:  # noqa: BLE001
            cls = ""
        return {"path": str(widget), "class": cls, "tab": tab_title}

    def _icon_photos(self) -> list:
        """Значки 16/32/48/64 из mkga.ui.icon; если он недоступен, простой цветной квадрат."""
        photos = []
        try:
            from mkga.ui.icon import png_bytes
            for size in (16, 32, 48, 64):
                data = base64.b64encode(png_bytes(size)).decode("ascii")
                photos.append(tk.PhotoImage(master=self.root, data=data))
        except Exception as exc:  # noqa: BLE001 - значок вторичен, отрыв проверяем и без него
            print(f"Значок MKGA не создан, будет простой квадрат: {exc}")
            photos = []
            image = tk.PhotoImage(master=self.root, width=32, height=32)
            image.put(self.palette.accent, to=(0, 0, 32, 32))
            photos.append(image)
        return photos

    def _set_iconphoto(self, window) -> dict:
        """Поставить значок именно новому окну через wm iconphoto и вернуть результат для отчёта."""
        if not hasattr(self, "icon_photos"):
            self.icon_photos = self._icon_photos()
        names = [str(photo) for photo in self.icon_photos]
        try:
            self.root.tk.call("wm", "iconphoto", str(window), *names)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc), "images": names}
        return {"ok": True, "call": f"wm iconphoto {window} {' '.join(names)}", "images": names}

    def _window_info(self, window) -> dict:
        self.root.update_idletasks()
        try:
            title = self.root.tk.call("wm", "title", str(window))
        except Exception as exc:  # noqa: BLE001
            title = f"<ошибка wm title: {exc}>"
        return {
            "title": title,
            "geometry": window.winfo_geometry(),
            "wm_geometry": self.root.tk.call("wm", "geometry", str(window)),
            "x": window.winfo_rootx(),
            "y": window.winfo_rooty(),
            "width": window.winfo_width(),
            "height": window.winfo_height(),
            "viewable": bool(window.winfo_viewable()),
            "manager": window.winfo_manager(),
        }

    def _wait_mapped(self, widget, timeout: float = 1.0) -> bool:
        """Дождаться показа окна оконным менеджером: иначе значок и геометрия могут быть неверными."""
        deadline = time.perf_counter() + timeout
        while time.perf_counter() < deadline:
            self.root.update()
            if widget.winfo_viewable():
                return True
            time.sleep(0.01)
        return False

    @staticmethod
    def _survived(before: dict, after: dict) -> tuple[bool, bool]:
        return before["entry"] == after["entry"], before["text"] == after["text"]

    @staticmethod
    def _print_focus(prefix: str, focus: dict) -> None:
        where = focus.get("path") or "нет"
        if focus.get("tab"):
            where += f" (вкладка «{focus['tab']}», {focus.get('class', '')})"
        print(f"{prefix}: {where}")

    # --- полоса вкладок -----------------------------------------------------------------
    def _draw_tabs(self) -> None:
        canvas = self.strip
        canvas.delete("all")
        p, px = self.palette, self.px
        width = max(canvas.winfo_width(), px(360))
        height = max(canvas.winfo_height(), px(36))
        gap, margin = px(4), px(2)
        count = len(self.tabs)
        tab_w = max(px(80), (width - 2 * margin - gap * (count - 1)) // count)
        self.tab_rects = []
        for index, tab in enumerate(self.tabs):
            x0 = margin + index * (tab_w + gap)
            x1 = x0 + tab_w
            y0, y1 = px(3), height - px(2)
            self.tab_rects.append((x0, y0, x1, y1))
            active = index == self.active
            fill = p.surface if active else (p.accent_soft if tab.detached else p.bg)
            canvas.create_rectangle(x0, y0, x1, y1, fill=fill, outline=p.border, width=1)
            if active:
                canvas.create_rectangle(x0, y0, x1, y0 + px(3), fill=p.accent, outline="")
            label = tab.title + ("  [окно]" if tab.detached else "")
            canvas.create_text((x0 + x1) // 2, (y0 + y1) // 2, text=label,
                               fill=p.text if active or tab.detached else p.muted,
                               font=self.theme.font_small if self.theme is not None else "",
                               width=max(px(40), tab_w - px(12)), justify="center")

    def _tab_at(self, x: int, y: int) -> int | None:
        for index, (x0, y0, x1, y1) in enumerate(self.tab_rects):
            if x0 <= x <= x1 and y0 <= y <= y1:
                return index
        return None

    def _strip_screen_box(self) -> tuple[int, int, int, int]:
        self.root.update_idletasks()
        return (self.strip.winfo_rootx(), self.strip.winfo_rooty(),
                self.strip.winfo_rootx() + self.strip.winfo_width(),
                self.strip.winfo_rooty() + self.strip.winfo_height())

    def _strip_press(self, event) -> None:
        index = self._tab_at(event.x, event.y)
        if index is None:
            self.drag = None
            return
        self.activate(index)
        self.drag = {"index": index, "torn": False}

    def _strip_motion(self, event) -> None:
        if not self.drag or self.drag.get("torn"):
            return
        distance = outside_distance(event.x_root, event.y_root, self._strip_screen_box())
        if distance > TEAR_THRESHOLD_PX:
            self.drag["torn"] = True
            self.tear_off(self.drag["index"])
        else:
            self._say(f"Отрыв при выходе за полосу больше {TEAR_THRESHOLD_PX} px; сейчас {distance:.0f} px")

    def _strip_release(self, _event) -> None:
        self.drag = None
        self._say("Потяните вкладку за полосу: отрыв при выходе указателя за полосу больше 30 px")

    # --- отрыв и возврат ----------------------------------------------------------------
    def activate(self, index: int) -> None:
        """Показать вкладку: встроенную рамкой в главном окне, оторванную сообщением."""
        self.active = index
        for tab in self.tabs:
            if not tab.detached:
                tab.frame.pack_forget()
        tab = self.tabs[index]
        self.placeholder.pack_forget()
        if tab.detached:
            self.placeholder.configure(text=f"Вкладка «{tab.title}» сейчас в отдельном окне.\n"
                                            "Нажмите «Вернуть» в том окне.")
            self.placeholder.pack(fill="both", expand=True)
        else:
            tab.frame.pack(in_=self.content, fill="both", expand=True)
        self._draw_tabs()

    def tear_off(self, index: int) -> dict:
        """Оторвать вкладку: root.wm_manage(frame) вместо пересоздания, затем проверки."""
        tab = self.tabs[index]
        if tab.detached:
            return {"already": True, "title": tab.title}
        if self.active != index:
            self.activate(index)
        before_content = self.snapshot(tab)
        before_focus = self.focus_info()
        started = time.perf_counter()
        try:
            tab.frame.pack_forget()                        # wm manage требует неуправляемую рамку
            self.root.wm_manage(tab.frame)                 # Tk: wm manage <frame>
        except Exception as exc:  # noqa: BLE001
            self._say(f"wm manage не сработал: {exc}")
            print(f"ОШИБКА wm manage для «{tab.title}»: {exc}")
            self.activate(index)
            raise
        manage_ms = (time.perf_counter() - started) * 1000.0
        tab.detached = True
        self.root.tk.call("wm", "title", str(tab.frame), f"MKGA: вкладка «{tab.title}»")
        self.activate(index)
        self._wait_mapped(tab.frame)                 # на Windows iconphoto до <Map> уходит не тому окну
        icon = self._set_iconphoto(tab.frame)
        self.root.update()
        elapsed_ms = (time.perf_counter() - started) * 1000.0

        after_content = self.snapshot(tab)
        entry_ok, text_ok = self._survived(before_content, after_content)
        after_focus = self.focus_info()
        focus_same = bool(after_focus.get("path")) and after_focus.get("path") == before_focus.get("path")
        check = {
            "action": "tear_off",
            "title": tab.title,
            "entry_before": before_content["entry"],
            "text_before": before_content["text"],
            "entry_after": after_content["entry"],
            "text_after": after_content["text"],
            "entry_survived": entry_ok,
            "text_survived": text_ok,
            "focus_before": before_focus,
            "focus_after": after_focus,
            "focus_preserved": focus_same,
            "iconphoto": icon,
            "window": self._window_info(tab.frame),
            "dpi": dpi_info(self.root),
            "manage_ms": round(manage_ms, 3),
            "visible_ms": round(elapsed_ms, 3),
        }
        tab.last_check = check
        print(f"\nОтрыв «{tab.title}»:")
        print(f"  Entry: {'сохранился' if entry_ok else 'ИЗМЕНИЛСЯ'}; "
              f"Text: {'сохранился' if text_ok else 'ИЗМЕНИЛСЯ'}")
        self._print_focus("  фокус до", before_focus)
        self._print_focus("  фокус после", after_focus)
        print(f"  фокус сохранился: {'да' if focus_same else 'нет'}")
        print(f"  заголовок: {check['window']['title']!r}")
        print(f"  iconphoto: {'задан' if icon['ok'] else 'ОШИБКА: ' + icon.get('error', '')}; "
              f"изображений {len(icon['images'])}")
        w = check["window"]
        print(f"  геометрия: {w['wm_geometry']}, размер {w['width']}x{w['height']}, "
              f"видимость {w['viewable']}, manager {w['manager']}")
        print_dpi(self.root)
        print(f"  время wm manage: {manage_ms:.2f} мс, до отрисовки: {elapsed_ms:.2f} мс")
        self._say(f"Вкладка «{tab.title}» в отдельном окне. Нажмите «Вернуть» или перетащите её полосу назад.")
        return check

    def return_tab(self, index: int) -> dict:
        """Вернуть вкладку: root.wm_forget(frame), затем снова pack в главное окно."""
        tab = self.tabs[index]
        if not tab.detached:
            text = f"Вкладка «{tab.title}» уже в главном окне"
            self._say(text)
            print(text)
            return {"already": True, "title": tab.title}
        before_content = self.snapshot(tab)
        before_focus = self.focus_info()
        started = time.perf_counter()
        try:
            self.root.wm_forget(tab.frame)                   # Tk: wm forget <frame>
        except Exception as exc:  # noqa: BLE001
            self._say(f"wm forget не сработал: {exc}")
            print(f"ОШИБКА wm forget для «{tab.title}»: {exc}")
            raise
        forget_ms = (time.perf_counter() - started) * 1000.0
        manager_after_forget = tab.frame.winfo_manager()
        tab.detached = False
        self.active = index
        self.activate(index)                                   # pack обратно в главное окно
        self.root.update()
        elapsed_ms = (time.perf_counter() - started) * 1000.0

        after_content = self.snapshot(tab)
        entry_ok, text_ok = self._survived(before_content, after_content)
        after_focus = self.focus_info()
        focus_same = bool(after_focus.get("path")) and after_focus.get("path") == before_focus.get("path")
        check = {
            "action": "return",
            "title": tab.title,
            "entry_before": before_content["entry"],
            "text_before": before_content["text"],
            "entry_after": after_content["entry"],
            "text_after": after_content["text"],
            "entry_survived": entry_ok,
            "text_survived": text_ok,
            "focus_before": before_focus,
            "focus_after": after_focus,
            "focus_preserved": focus_same,
            "manager_after_forget": manager_after_forget,
            "manager_after_pack": tab.frame.winfo_manager(),
            "forget_ms": round(forget_ms, 3),
            "visible_ms": round(elapsed_ms, 3),
        }
        tab.last_check = check
        print(f"\nВозврат «{tab.title}»:")
        print(f"  Entry: {'сохранился' if entry_ok else 'ИЗМЕНИЛСЯ'}; "
              f"Text: {'сохранился' if text_ok else 'ИЗМЕНИЛСЯ'}")
        self._print_focus("  фокус до", before_focus)
        self._print_focus("  фокус после", after_focus)
        print(f"  фокус сохранился: {'да' if focus_same else 'нет'}")
        print(f"  wm forget: manager после forget = {manager_after_forget!r}, "
              f"после pack = {check['manager_after_pack']!r}")
        print(f"  время wm forget + pack: {forget_ms:.2f} / {elapsed_ms:.2f} мс")
        self._say(f"Вкладка «{tab.title}» снова в главном окне")
        return check

    # --- перетаскивание из отдельного окна обратно --------------------------------------
    def _return_press(self, index: int, event) -> None:
        if self.tabs[index].detached:
            self.return_drag = {"index": index, "x": event.x_root, "y": event.y_root}

    def _return_motion(self, index: int, event) -> None:
        if self.return_drag is None or self.return_drag["index"] != index:
            return
        box = self._strip_screen_box()
        near = outside_distance(event.x_root, event.y_root, box) <= self.px(16)
        self._say("Отпустите над полосой вкладок главного окна: вкладка вернётся"
                  if near else "Тяните полосу вкладки на полосу вкладок главного окна")

    def _return_release(self, index: int, event) -> None:
        if self.return_drag is None or self.return_drag["index"] != index:
            return
        self.return_drag = None
        if not self.tabs[index].detached:
            return
        box = self._strip_screen_box()
        pad = self.px(16)
        inside = box[0] - pad <= event.x_root <= box[2] + pad and box[1] - pad <= event.y_root <= box[3] + pad
        if inside:
            self.return_tab(index)
        else:
            self._say("Возврат отменён: полоса не над главным окном. Можно нажать «Вернуть».")

    # --- снимки и автоматический прогон -------------------------------------------------
    def _screenshot(self, widget, name: str) -> dict:
        """PNG через PIL.ImageGrab, только если Pillow уже есть. Иначе честно пропускаем."""
        assert self.out_dir is not None
        path = self.out_dir / name
        if self._image_grab is False:
            return {"file": name, "ok": False, "reason": "Pillow не установлен"}
        try:
            from PIL import ImageGrab
            self._image_grab = ImageGrab
        except ImportError:
            self._image_grab = False
            print("Снимки пропущены: Pillow не установлен (это не ошибка)")
            return {"file": name, "ok": False, "reason": "Pillow не установлен"}
        try:
            widget.update_idletasks()
            x, y = widget.winfo_rootx(), widget.winfo_rooty()
            box = (x, y, x + widget.winfo_width(), y + widget.winfo_height())
            if sys.platform == "win32":
                image = self._image_grab.grab(bbox=box, all_screens=True)
            else:
                image = self._image_grab.grab(bbox=box)
            image.save(path)
        except Exception as exc:  # noqa: BLE001 - снимок не должен ронять пробу
            return {"file": name, "ok": False, "reason": str(exc)}
        return {"file": name, "ok": True, "path": str(path)}

    def start_auto(self, out_dir: Path) -> None:
        """Запустить автоматический сценарий; по его окончании root уничтожается."""
        self.out_dir = out_dir
        self.auto = {
            "started": time.perf_counter(),
            "index": 0,
            "tabs": [],
            "screenshots": [],
            "errors": [],
            "done": False,
        }
        print(f"Автоматический прогон: папка {out_dir}")
        self.root.after(AUTO_PAUSE_MS, self._auto_begin_tab)

    def _auto_begin_tab(self) -> None:
        if not self.auto or self.auto["done"]:
            return
        index = self.auto["index"]
        if index >= len(self.tabs):
            self._finish_auto()
            return
        try:
            self.activate(index)
            self._wait_mapped(self.tabs[index].frame)
            # Фокус ставим на Entry: проверяем, переживёт ли его wm manage/wm forget.
            self.tabs[index].entry.focus_set()
            self.root.update()
            shot = self._screenshot(self.root, "01-start.png" if index == 0 else f"start-{index + 1}.png")
            self.auto["screenshots"].append(shot)
            self.auto["current"] = {"index": index, "title": self.tabs[index].title,
                                    "before_auto": self.snapshot(self.tabs[index])}
            self.root.after(AUTO_PAUSE_MS, self._auto_tear)
        except Exception as exc:  # noqa: BLE001
            self._auto_error(exc)

    def _auto_tear(self) -> None:
        if not self.auto or self.auto["done"]:
            return
        index = self.auto["index"]
        try:
            self.auto["current"]["tear"] = self.tear_off(index)
            self.auto["screenshots"].append(self._screenshot(self.root, f"tear-{index + 1}-main.png"))
            self.auto["screenshots"].append(self._screenshot(self.tabs[index].frame, f"tear-{index + 1}-window.png"))
            self.root.after(AUTO_PAUSE_MS, self._auto_return)
        except Exception as exc:  # noqa: BLE001
            self._auto_error(exc)

    def _auto_return(self) -> None:
        if not self.auto or self.auto["done"]:
            return
        index = self.auto["index"]
        try:
            self.auto["current"]["return"] = self.return_tab(index)
            self.auto["screenshots"].append(self._screenshot(self.root, f"return-{index + 1}-main.png"))
            self.auto["tabs"].append(self.auto.pop("current"))
            self.auto["index"] += 1
            self.root.after(AUTO_PAUSE_MS, self._auto_begin_tab)
        except Exception as exc:  # noqa: BLE001
            self._auto_error(exc)

    def _auto_error(self, exc: BaseException) -> None:
        traceback.print_exc()
        if self.auto is not None:
            self.auto["errors"].append(f"{type(exc).__name__}: {exc}")
        self.exit_code = 2
        self._finish_auto()

    def _finish_auto(self) -> None:
        """Записать JSON-отчёт, напечатать итог и выйти из mainloop."""
        if not self.auto or self.auto.get("done"):
            return
        self.auto["done"] = True
        current = self.auto.pop("current", None)
        if current is not None:
            self.auto["tabs"].append(current)
        report = {
            "tool": "probe_tabs",
            "task": "T10, шаг 1",
            "created": datetime.now().isoformat(timespec="seconds"),
            "platform": sys.platform,
            "python": sys.version,
            "out_dir": str(self.out_dir),
            "dpi": dpi_info(self.root),
            "main_geometry": self._window_info(self.root),
            "timings_ms": {"auto_total": round((time.perf_counter() - self.auto["started"]) * 1000.0, 3)},
            "tabs": self.auto["tabs"],
            "screenshots": self.auto["screenshots"],
            "errors": self.auto["errors"],
        }
        content_ok = bool(self.auto["tabs"]) and all(
            tab.get("tear", {}).get("entry_survived") and tab.get("tear", {}).get("text_survived")
            and tab.get("return", {}).get("entry_survived") and tab.get("return", {}).get("text_survived")
            for tab in self.auto["tabs"]
        )
        report["content_survived"] = content_ok
        if not self.auto["errors"]:
            self.exit_code = 0 if content_ok else 1
        assert self.out_dir is not None
        try:
            path = self.out_dir / "report.json"
            path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"\nJSON-отчёт: {path}")
        except OSError as exc:
            print(f"Не удалось записать отчёт: {exc}")
            self.exit_code = 2
        print(f"Итог: содержимое Entry/Text {'сохранилось' if content_ok else 'НЕ СОХРАНИЛОСЬ'}; "
              f"код выхода {self.exit_code}")
        self.root.destroy()


def run_probe(auto: bool = False, out_dir: Path | None = None) -> int:
    """Создать окно и запустить цикл событий. В режиме auto вернуть код после отчёта."""
    started = time.perf_counter()
    try:
        root, theme = _create_root()
    except Exception as exc:  # noqa: BLE001 - обычно это отсутствие дисплея
        print(f"Не удалось открыть окно Tk: {exc}")
        print("Нужен Windows с рабочим столом. Для проверки только аргументов используйте --help.")
        return 2
    app = TabProbe(root, theme, out_dir=_resolve_out_dir(out_dir) if auto else out_dir)
    root.update()
    startup_ms = (time.perf_counter() - started) * 1000.0
    print(f"Проба T10: 3 вкладки, порог отрыва {TEAR_THRESHOLD_PX} px; запуск {startup_ms:.1f} мс")
    print_dpi(root)
    print(f"Главное окно: {root.wm_geometry()}")
    if auto:
        assert app.out_dir is not None
        app.start_auto(app.out_dir)
    root.mainloop()
    return app.exit_code


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    from mkga.console import ensure_utf8_output
    ensure_utf8_output()
    return run_probe(auto=args.auto, out_dir=args.out)


if __name__ == "__main__":
    sys.exit(main())