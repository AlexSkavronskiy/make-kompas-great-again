"""Общая основа окон MKGA (хаб и окна модов): тема, потоки, журнал, статус КОМПАСа, подтверждения.

Правила потоков (подробно в docs/UI_STYLE.md):
  * действия выполняются в РАБОЧЕМ потоке (run_in_background), с подготовкой COM;
  * из рабочего потока НЕ трогайте виджеты: пользуйтесь log(), set_status(), post() и ask();
  * объекты Tk нельзя удалять из рабочего потока (gc.collect() там запрещён), при закрытии окна они
    освобождаются здесь, в главном потоке.
"""

from __future__ import annotations

import os
import queue
import threading
import tkinter as tk
import traceback
from tkinter import messagebox, ttk
from typing import Callable

from ..core.kompas import KompasError, com_thread
from ..core.safe_io import SafeIOError
from ..runner import ModContext
from . import mod_icon
from .theme import ICONS, LIGHT, Palette, Theme, apply_theme, enable_dpi_awareness, screen_size

_PILL = {"ok": "PillOk.TLabel", "error": "PillError.TLabel", "muted": "PillMuted.TLabel"}


def _set_app_user_model_id(app_id: str) -> str:
    """Отдельный идентификатор приложения (`MKGA.<id мода>`): панель задач Windows группирует окна по нему и берёт
    значок окна, а не значок python.exe или MKGA.exe; окна разных модов не склеиваются в одну кнопку.

    Вызывать ДО создания первого окна процесса. Возвращает текст ошибки ("" если всё в порядке или не Windows).
    """
    if os.name != "nt":
        return ""
    try:
        import ctypes
        result = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id)
    except (AttributeError, OSError) as e:
        return f"идентификатор приложения {app_id} не задан: {e}"
    if result != 0:                                  # HRESULT: 0 это S_OK
        return f"идентификатор приложения {app_id} не задан: HRESULT {result & 0xFFFFFFFF:#010x}"
    return ""


def app_user_model_id(mod_id: str) -> str:
    """`MKGA.<id мода>` (для хаба `MKGA.hub`): у каждого мода своя кнопка в панели задач."""
    return f"MKGA.{mod_id or 'app'}"


def _inherited_theme(parent: tk.Misc, palette: Palette) -> Theme:
    """Тема корневого окна, в которое встроена вкладка. Новую тему не создаём: картинки и стили общие."""
    widget: tk.Misc | None = parent
    while widget is not None:
        theme = getattr(widget, "_mkga_theme", None)
        if theme is not None:
            return theme
        widget = getattr(widget, "master", None)
    root = parent.winfo_toplevel()
    return getattr(root, "_mkga_theme", None) or apply_theme(root, palette)


class WindowBase:
    def __init__(self, ctx: ModContext, title: str, *, size: tuple[int, int], min_size: tuple[int, int],
                 palette: Palette = LIGHT, parent: tk.Misc | None = None):
        # parent: построить окно внутри рамки вкладки хаба. Своего Tk, заголовка,
        # геометрии и mainloop тогда нет: тема и цикл событий принадлежат хабу.
        self.embedded = parent is not None
        self.parent = parent
        self._owned_images: list[tk.PhotoImage] = []
        self._pump_after_id: str | None = None
        self._closing = False
        if not self.embedded:
            enable_dpi_awareness()
        self.app_id = app_user_model_id(getattr(ctx, "mod_id", "") or "")
        aumid_problem = "" if self.embedded else _set_app_user_model_id(self.app_id)
        self.ctx = ctx
        self._queue: "queue.Queue[tuple]" = queue.Queue()   # до значка: его ошибки уже идут в журнал окна
        if self.embedded:
            self.root = parent.winfo_toplevel()
            self.theme = _inherited_theme(parent, palette)
        else:
            self.root = tk.Tk()
            self.theme = apply_theme(self.root, palette)
        t = self.theme
        self._icon_photos: dict[tuple[str, int], tk.PhotoImage] = {}
        if self.embedded:
            self.window_icon = None
            parent.columnconfigure(0, weight=1)
            parent.rowconfigure(0, weight=1)
            self.page = ttk.Frame(parent)
            self.page.grid(row=0, column=0, sticky="nsew")
        else:
            self.root.title(title)
            self.window_icon = self._set_window_icon()
            # Размер задаётся «как при 96 DPI», но не больше 90% ширины и 82% высоты экрана: внизу остаётся место
            # под панель задач и рамку окна, иначе нижняя полоса уходит за экран.
            screen_w, screen_h = screen_size(self.root)
            width = min(t.px(size[0]), int(screen_w * 0.9))
            height = min(t.px(size[1]), int(screen_h * 0.82))
            # по центру экрана, чуть выше середины: окно не должно уходить за нижний край
            x = max(0, (screen_w - width) // 2)
            y = max(0, (screen_h - height) // 2 - t.px(24))
            self.root.geometry(f"{width}x{height}+{x}+{y}")
            self.root.minsize(min(t.px(min_size[0]), width), min(t.px(min_size[1]), height))
            # Всё содержимое окна строится в self.page (не прямо в root): если оно не помещается в экран, страница
            # кладётся в прокручиваемую область (см. fit_min_size), а не обрезается молча.
            self.root.columnconfigure(0, weight=1)
            self.root.rowconfigure(0, weight=1)
            self.page = ttk.Frame(self.root)
            self.page.grid(row=0, column=0, sticky="nsew")
        self._scroll: dict | None = None

        self._busy = 0
        self._buttons: list[ttk.Button] = []
        self._handlers: dict[str, Callable[..., None]] = {}
        self._status_var: tk.StringVar | None = None
        self._kompas_var: tk.StringVar | None = None
        self._kompas_label: ttk.Label | None = None
        self._progress: ttk.Progressbar | None = None

        # Всё, что мод пишет в ctx.log, попадает в журнал окна (потокобезопасно).
        ctx.log = self.log
        # Вопросы пользователю из рабочего потока (например, о непроверенной версии КОМПАСа) задаются
        # диалогом в главном потоке (консольный вопрос из CLI в оконном режиме не подходит).
        ctx.confirm = self.ask

        if not self.embedded:
            self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._arm_pump()
        if aumid_problem:
            self.log(f"Панель задач: {aumid_problem}", tag="muted")

    def _set_window_icon(self) -> mod_icon.WindowIcon:
        """Значок окна, его дочерних окон и кнопки в панели задач: свой у каждого мода (поле `icon` манифеста), без
        него цветная метка с первой буквой id мода, у хаба значок MKGA. Подробно в mkga/ui/mod_icon.py."""
        choice = mod_icon.choose_for_context(self.ctx)
        win_icon = mod_icon.WindowIcon(self.root, choice, log=lambda text: self.log(text, tag="muted"))
        win_icon.install()
        self.theme.images.extend(win_icon.photos)  # освобождаются при закрытии окна вместе с остальными картинками
        return win_icon

    def icon_photo(self, choice: mod_icon.IconChoice, size: int) -> tk.PhotoImage | None:
        """Картинка значка мода size x size для виджетов (карточки хаба); кэшируется в окне. None, если не вышло."""
        key = (choice.key, size)
        photo = self._icon_photos.get(key)
        if photo is None:
            try:
                photo = tk.PhotoImage(master=self.root, data=mod_icon.base64_png(choice, size))
            except (tk.TclError, ValueError, OSError) as e:
                self.log(f"Значок мода {choice.mod_id}: {e}", tag="muted")
                return None
            self._icon_photos[key] = photo
            if self.embedded:
                self._owned_images.append(photo)
            else:
                self.theme.images.append(photo)
        return photo

    # --- строительные блоки интерфейса ---------------------------------------------------------
    def label(self, text: str, icon: str | None = None) -> str:
        """Подпись кнопки со значком (если в системе есть шрифт значков)."""
        glyph = self.theme.icon(ICONS[icon]) if icon else ""
        return f"{glyph}  {text}" if glyph else text

    def build_kompas_pill(self, parent: tk.Misc, *, with_button: bool = True) -> tuple[ttk.Label, ttk.Button | None]:
        """Плашка статуса КОМПАСа и кнопка «Проверить».

        Во вкладке хаба плашки нет (решение владельца 09.12.2026: КОМПАС проверяется только на главной странице хаба):
        виджеты создаются в рамке, которую никто не показывает, поэтому код мода, раскладывающий их, менять не нужно.
        """
        if self.embedded:
            parent = ttk.Frame(parent)          # никогда не размещается: плашка и кнопка не видны
        self._kompas_var = tk.StringVar(value="КОМПАС не проверялся")
        self._kompas_label = ttk.Label(parent, textvariable=self._kompas_var, style=_PILL["muted"])
        button = None
        if with_button:
            button = ttk.Button(parent, text=self.label("Проверить", "refresh"), style="Ghost.TButton",
                                command=self.check_kompas)
            self._buttons.append(button)
        return self._kompas_label, button

    def build_log_card(self, parent: tk.Misc, *, height: int = 6) -> ttk.Frame:
        """Тёмная карточка «Журнал» (консоль)."""
        t, p = self.theme, self.theme.palette
        card = ttk.Frame(parent, style="Log.TFrame", padding=t.pad_small)
        card.columnconfigure(0, weight=1)
        card.rowconfigure(1, weight=1)
        ttk.Label(card, text="  ЖУРНАЛ", style="Log.Muted.TLabel").grid(
            row=0, column=0, sticky="w", padx=t.pad_small, pady=(t.pad_small // 2, 0))
        self.log_text = tk.Text(card, height=height, wrap="word", state="disabled", font=t.font_mono, relief="flat",
                                borderwidth=0, background=p.log_bg, foreground=p.log_text,
                                insertbackground=p.log_text, selectbackground=p.accent, highlightthickness=0,
                                padx=t.px(10), pady=t.px(6))
        self.log_text.grid(row=1, column=0, sticky="nsew")
        sb = ttk.Scrollbar(card, orient="vertical", command=self.log_text.yview)
        sb.grid(row=1, column=1, sticky="ns")
        self.log_text.configure(yscrollcommand=sb.set)
        self.log_text.tag_configure("error", foreground=p.log_error)
        self.log_text.tag_configure("ok", foreground=p.log_ok)
        self.log_text.tag_configure("muted", foreground=p.log_muted)
        return card

    def build_footer(self, parent: tk.Misc) -> ttk.Frame:
        """Нижняя полоса: статус слева, прогресс и контейнер кнопок действий справа (self._actions)."""
        t = self.theme
        footer = ttk.Frame(parent, padding=t.pad)
        footer.columnconfigure(0, weight=1)
        self._status_var = tk.StringVar(value="Готово")
        ttk.Label(footer, textvariable=self._status_var, style="Muted.TLabel").grid(row=0, column=0, sticky="w")
        self._progress = ttk.Progressbar(footer, mode="indeterminate", length=t.px(140))
        self._progress.grid(row=0, column=1, padx=t.pad)
        self._progress.grid_remove()  # показывается только пока выполняется действие
        self._actions = ttk.Frame(footer)
        self._actions.grid(row=0, column=2, sticky="e")
        return footer

    # --- публичный API ----------------------------------------------------------------------
    def register(self, kind: str, handler: Callable[..., None]) -> None:
        """Обработчик своих сообщений из рабочего потока: post(kind, ...) вызовет handler(...) в главном."""
        self._handlers[kind] = handler

    def post(self, kind: str, *args) -> None:
        """Отправить сообщение главному потоку (потокобезопасно)."""
        self._queue.put((kind, *args))

    def log(self, text: str, tag: str = "") -> None:
        """Строка в журнал. Можно вызывать из любого потока."""
        self._queue.put(("log", text, tag))

    def set_status(self, text: str) -> None:
        self._queue.put(("status", text))

    def ask(self, message: str, question: str = "Продолжить?") -> bool:
        """Вопрос пользователю из рабочего потока: диалог показывается в главном потоке."""
        event, box = threading.Event(), {}
        self._queue.put(("ask", message, question, event, box))
        event.wait()
        return bool(box.get("yes"))

    def run_in_background(self, fn: Callable[[ModContext], object], title: str = "") -> None:
        """Выполнить fn(ctx) в рабочем потоке: COM подготовлен, окно не зависает, ошибки в журнале."""
        if self._busy:
            return
        self._set_busy(True)
        self.set_status(f"{title}…" if title else "Выполняется…")

        def work() -> None:
            ok = False
            with com_thread():
                try:
                    fn(self.ctx)
                    ok = True
                except (KompasError, SafeIOError) as e:
                    self.log(f"Ошибка: {e}", tag="error")
                except Exception as e:  # ошибка действия не должна ронять окно
                    self.log(traceback.format_exc(), tag="error")
                    self.log(f"Действие завершилось с ошибкой: {type(e).__name__}: {e}", tag="error")
                finally:
                    # COM-объекты принадлежат этому потоку: отпускаем их здесь, до CoUninitialize.
                    # gc.collect() вызывать НЕЛЬЗЯ: он удалил бы объекты Tk из чужого потока (сбой Tcl).
                    self.ctx.reset_kompas()
            self._queue.put(("done", ok, title))

        threading.Thread(target=work, daemon=True).start()

    def check_kompas(self) -> None:
        """Проверить подключение к КОМПАСу и показать версию и редакцию в плашке."""
        def probe(ctx: ModContext) -> None:
            k = ctx.kompas()
            edition = "учебная" if k.is_study else "домашняя" if k.is_home else "полная"
            doc = k.active_document
            version = ".".join(map(str, k.version))
            self._queue.put(("kompas", f"●  КОМПАС-3D v{version} ({edition})", "ok", k.version))
            ctx.log(f"Активный документ: {doc.Name}" if doc else "Активного документа нет", tag="muted")

        def failed_probe(ctx: ModContext) -> None:
            try:
                probe(ctx)
            except Exception:
                self._queue.put(("kompas", "●  КОМПАС не подключён", "error", None))
                raise

        self.run_in_background(failed_probe, "Проверка КОМПАСа")

    def fit_min_size(self) -> None:
        """Минимальный размер окна не меньше того, что нужно содержимому (иначе карточки обрезаются при уменьшении).

        Только растёт: меняющееся содержимое (например длинная расшифровка чертежа) не должно прыгать размером окна
        туда-сюда. Не больше 95% ширины и 92% высоты экрана. Если окно уже меньше нужного, оно увеличивается.
        Если содержимому не хватает даже всего экрана (1024x768, 1280x720), страница кладётся в прокручиваемую
        область: ничего не обрезается молча, лишнее достаётся прокруткой.

        Во вкладке размером управляет хаб: его окно не меняем.
        """
        if self.embedded:
            return
        root = self.root
        root.update_idletasks()
        screen_w, screen_h = screen_size(root)
        cap_w, cap_h = int(screen_w * 0.95), int(screen_h * 0.92)
        req_w, req_h = self.page.winfo_reqwidth(), self.page.winfo_reqheight()
        self._set_scrolling(req_w > cap_w or req_h > cap_h)
        if self._scroll is not None:
            self._scroll["resize"]()   # содержимое выросло в режиме прокрутки: страница и область по новому размеру
        need_w, need_h = min(req_w, cap_w), min(req_h, cap_h)
        cur_w, cur_h = root.minsize()
        min_w, min_h = max(cur_w, need_w), max(cur_h, need_h)
        if (min_w, min_h) != (cur_w, cur_h):
            root.minsize(min_w, min_h)
        if root.winfo_width() > 1 and (root.winfo_width() < min_w or root.winfo_height() < min_h):
            root.geometry(f"{max(root.winfo_width(), min_w)}x{max(root.winfo_height(), min_h)}")

    @property
    def scrolling(self) -> bool:
        """Страница лежит в прокручиваемой области (содержимое не поместилось в экран)."""
        return self._scroll is not None

    def _set_scrolling(self, on: bool) -> None:
        if self.embedded:
            return
        if on == self.scrolling:
            return
        root, page = self.root, self.page
        if on:
            canvas = tk.Canvas(root, highlightthickness=0, borderwidth=0, background=self.theme.palette.bg)
            vbar = ttk.Scrollbar(root, orient="vertical", command=canvas.yview)
            hbar = ttk.Scrollbar(root, orient="horizontal", command=canvas.xview)
            canvas.configure(yscrollcommand=vbar.set, xscrollcommand=hbar.set)
            page.grid_forget()
            canvas.grid(row=0, column=0, sticky="nsew")
            vbar.grid(row=0, column=1, sticky="ns")
            hbar.grid(row=1, column=0, sticky="ew")
            item = canvas.create_window(0, 0, window=page, anchor="nw")
            page.lift()

            def resize(_event=None) -> None:
                # страница не меньше области (растягивается) и не меньше нужного ей (иначе прокрутка)
                w = max(canvas.winfo_width(), page.winfo_reqwidth())
                h = max(canvas.winfo_height(), page.winfo_reqheight())
                canvas.itemconfigure(item, width=w, height=h)
                canvas.configure(scrollregion=(0, 0, w, h))

            def wheel(event) -> None:
                if event.widget.winfo_class() in ("Treeview", "Text", "Listbox", "TCombobox"):
                    return                              # у них своя прокрутка
                canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")

            canvas.bind("<Configure>", resize)
            page.bind("<Configure>", resize, add="+")
            wheel_id = root.bind("<MouseWheel>", wheel, add="+")
            self._scroll = {"canvas": canvas, "vbar": vbar, "hbar": hbar, "item": item, "wheel": wheel_id, "resize": resize}
            resize()
        else:
            parts, self._scroll = self._scroll, None
            parts["canvas"].delete(parts["item"])
            page.unbind("<Configure>")
            root.unbind("<MouseWheel>", parts["wheel"])
            for name in ("canvas", "vbar", "hbar"):
                parts[name].destroy()
            page.grid(row=0, column=0, sticky="nsew")

    def mainloop(self) -> None:
        """Главный цикл окна. Во вкладке цикл уже идёт у хаба, поэтому вызов ничего не делает."""
        if self.embedded:
            return
        from . import bench
        self.fit_min_size()
        if bench.enabled():                      # служебный режим: замер перерисовки (tools/bench_resize.py)
            bench.run_instead_of_mainloop(self)
            return
        self.root.mainloop()

    def run(self) -> None:
        """Запустить окно мода (вкладке это не нужно: она уже показана в хабе)."""
        self.mainloop()

    def wait_idle(self, timeout: float = 5.0) -> None:
        """Обработать события, пока действия не закончатся (для тестов и демо-скриптов)."""
        import time
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.root.update()
            if not self._busy and self._queue.empty():
                return
            time.sleep(0.01)
        raise TimeoutError("окно не успокоилось за отведённое время")

    # --- внутреннее: всё ниже выполняется в главном потоке -----------------------------------
    def _set_busy(self, busy: bool) -> None:
        self._busy += 1 if busy else -1
        active = self._busy > 0
        for b in list(self._buttons):
            try:
                b.state(["disabled"] if active else ["!disabled"])
            except tk.TclError:             # кнопка уже уничтожена (вкладку мода закрыли, пока шёл отложенный вызов)
                self._buttons.remove(b)
        if self._progress is not None:
            if active:
                self._progress.grid()
                self._progress.start(12)
            else:
                self._progress.stop()
                self._progress.grid_remove()
        self.on_busy_changed(active)

    def on_busy_changed(self, busy: bool) -> None:
        """Переопределяется в окнах: например, отключить свои элементы на время действия."""

    def _arm_pump(self) -> None:
        """Поставить следующий разбор очереди сообщений окна."""
        if not self._closing:
            self._pump_after_id = self.root.after(40, self._pump)

    def _pump(self) -> None:
        self._pump_after_id = None
        if self.embedded:
            try:
                if not self.page.winfo_exists():
                    self._closing = True
                    return
            except tk.TclError:
                self._closing = True
                return
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                break
            try:
                self._handle(item)
            except Exception:  # ошибка в обработчике не должна навсегда остановить окно
                try:
                    self._handle(("log", traceback.format_exc(), "error"))
                except Exception:
                    pass
        self._arm_pump()

    def _handle(self, item: tuple) -> None:
        kind = item[0]
        custom = self._handlers.get(kind)
        if custom is not None:
            custom(*item[1:])
        elif kind == "log":
            _, text, tag = item
            self.log_text.configure(state="normal")
            self.log_text.insert("end", text.rstrip("\n") + "\n", tag or ())
            self.log_text.see("end")
            self.log_text.configure(state="disabled")
        elif kind == "status":
            if self._status_var is not None:
                self._status_var.set(item[1])
        elif kind == "kompas":
            _, text, level, version = item
            if self._kompas_var is not None:
                self._kompas_var.set(text)
                self._kompas_label.configure(style=_PILL[level])
            self.on_kompas(version)
        elif kind == "ask":
            _, message, question, event, box = item
            try:
                box["yes"] = messagebox.askyesno("Подтверждение", f"{message}\n\n{question}", parent=self.root)
            finally:
                event.set()  # рабочий поток не должен зависнуть, даже если диалог не удалось показать
        elif kind == "done":
            _, ok, title = item
            self._set_busy(False)
            self.set_status(("Готово" if ok else "Завершено с ошибкой") if not title else
                            (f"{title}: готово" if ok else f"{title}: ошибка"))

    def on_kompas(self, version: tuple | None) -> None:
        """Переопределяется: версия КОМПАСа определена (или None, если не подключён)."""

    def _on_close(self) -> None:
        if self._busy and not messagebox.askokcancel(
                "Закрыть окно", "Операция ещё выполняется. Закрыть окно всё равно?", parent=self.root):
            return
        self.close()

    def close(self) -> bool:
        """Закрыть окно: отменить отложенные вызовы и уничтожить его.

        Во вкладке уничтожается только страница мода, окно хаба остаётся. Возвращает True:
        контракт TabMod разрешает закрытие.
        """
        if self._closing:
            return True
        self._closing = True
        if self._pump_after_id is not None:
            try:
                self.root.after_cancel(self._pump_after_id)
            except tk.TclError:
                pass
            self._pump_after_id = None
        try:
            if self.embedded:
                self.page.destroy()
            else:
                for after_id in self.root.tk.splitlist(self.root.tk.call("after", "info")):
                    # только средствами Tcl: root.after_cancel удаляет и команду таймера, а если таймер ставил другой
                    # виджет (self.text.after), то его destroy потом падал на «can't delete Tcl command» и окно
                    # не закрывалось. Команды удалит destroy того виджета, который их создал.
                    try:
                        self.root.tk.call("after", "cancel", after_id)
                    except tk.TclError:
                        pass
                self.root.destroy()
        except tk.TclError:  # окно уже закрыто
            pass
        self._release_tk_objects()
        return True

    def _release_tk_objects(self) -> None:
        """Освободить картинки, шрифты и переменные Tk ЗДЕСЬ, в главном потоке.

        Иначе сборщик мусора мог бы удалить их позже из рабочего потока, и Tcl падает
        («main thread is not in main loop», «async handler deleted by the wrong thread»).
        Во вкладке общие шрифты и картинки темы хаба не трогаем.
        """
        t = self.theme
        if not self.embedded:
            t.images.clear()
            t.font_title = t.font_heading = t.font_small = t.font_mono = None  # type: ignore[assignment]
        self._owned_images.clear()
        self._icon_photos.clear()
        if self.window_icon is not None:
            self.window_icon.photos = []
        self._status_var = self._kompas_var = None
        for name, value in list(vars(self).items()):  # переменные Tk, созданные окном и его потомками
            if isinstance(value, tk.Variable):
                setattr(self, name, None)
