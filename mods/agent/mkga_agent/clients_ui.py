"""Окно «Работать по подписке»: подключить MKGA к Claude Desktop, Claude Code, Codex и поставить их окно рядом с КОМПАС.

Подписку (Claude Pro/Max, ChatGPT Plus) сторонняя программа использовать не может, поэтому работа идёт наоборот:
приложение провайдера запускает MCP-сервер MKGA и получает его инструменты. Здесь кнопки «Подключить» /
«Отключить» (запись настройки в файл приложения через сессию отката, `mkga.mcp.client_install`) и «Рядом с
КОМПАС» для окна приложения (`mkga.ui.dock`). Всё в главном потоке: операции короткие (один файл).
"""

from __future__ import annotations

import os
import tkinter as tk
from tkinter import ttk

from mkga.core.safe_io import SafeIOError
from mkga.mcp import client_install
from mkga.mcp.client_config import ClientConfigError
from mkga.ui import dock
from mkga.ui.tooltip import help_icon

__all__ = ["ClientsDialog", "INTRO"]

INTRO = (
    "Подписку Claude или ChatGPT можно использовать только в программах самого провайдера, поэтому "
    "работаем наоборот: подключите MKGA к приложению, и модель из вашей подписки получит инструменты MKGA "
    "(каталог, чтение детали, рецепты, версии). Пишете в окне приложения; файлы MKGA записывает только "
    "после «Разрешить» в своём окне. КОМПАС должен быть запущен."
)

READ_ONLY_HELP = (
    "ИИ сможет искать в каталоге и читать открытую деталь, но не сможет ничего создавать и записывать. "
    "Подходит, чтобы сначала посмотреть, как это работает. Смена режима: нажмите «Обновить»."
)

# Где искать окно для «Рядом с КОМПАС» и как назвать его на кнопке.
_BESIDE = {
    "claude-desktop": (("claude.exe",), "Claude Desktop"),
    "claude-code": (("code.exe",), "VS Code"),
    "codex": (("code.exe",), "VS Code"),
}


class ClientsDialog(tk.Toplevel):
    """Список приложений ИИ с состоянием и кнопками."""

    def __init__(self, window, parent=None):
        self.window = window
        self.theme = window.theme
        t = self.theme
        owner = parent if parent is not None else window.root
        super().__init__(owner)
        self.title("Работать по подписке: Claude, Codex")
        self.transient(owner)
        self.configure(background=t.palette.bg)
        height = min(t.px(720), max(t.px(560), self.winfo_screenheight() - t.px(80)))
        self.geometry(f"{t.px(760)}x{height}")
        self.minsize(t.px(600), t.px(480))
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self.rows: dict[str, dict] = {}
        self._build()
        self.refresh()
        self.protocol("WM_DELETE_WINDOW", self.destroy)

    def _build(self) -> None:
        t = self.theme
        frame = ttk.Frame(self, padding=t.pad)
        frame.grid(row=0, column=0, sticky="nsew")
        frame.columnconfigure(0, weight=1)
        ttk.Label(frame, text="Работать по подписке", style="Heading.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(frame, text=INTRO, style="Muted.TLabel", wraplength=t.px(700), justify="left").grid(
            row=1, column=0, sticky="w", pady=(t.px(2), t.pad_small))

        options = ttk.Frame(frame)
        options.grid(row=2, column=0, sticky="w", pady=(0, t.pad_small))
        self.read_only_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(options, text="Только чтение (ИИ ничего не создаёт)",
                        variable=self.read_only_var).grid(row=0, column=0)
        help_icon(options, READ_ONLY_HELP, card=False).grid(row=0, column=1, padx=(t.px(4), 0))

        for index, item in enumerate(client_install.CLIENTS):
            card = ttk.Frame(frame, style="Card.TFrame", padding=t.pad_small + t.px(4))
            card.grid(row=3 + index, column=0, sticky="ew", pady=(0, t.pad_small))
            card.columnconfigure(0, weight=1)
            head = ttk.Frame(card, style="CardInner.TFrame")
            head.grid(row=0, column=0, sticky="w")
            ttk.Label(head, text=item.title, style="Card.Heading.TLabel").grid(row=0, column=0, sticky="w")
            status = ttk.Label(head, text="", style="Card.TLabel")
            status.grid(row=0, column=1, sticky="w", padx=(t.pad_small, 0))
            note = ttk.Label(card, text=item.note, style="Card.Small.Muted.TLabel",
                             wraplength=t.px(680), justify="left")
            note.grid(row=1, column=0, sticky="w")
            buttons = ttk.Frame(card, style="CardInner.TFrame")
            buttons.grid(row=2, column=0, sticky="w", pady=(t.px(6), 0))
            connect = ttk.Button(buttons, text="Подключить", style="Card.Primary.TButton",
                                 command=lambda cid=item.id: self.connect(cid))
            connect.grid(row=0, column=0)
            disconnect = ttk.Button(buttons, text="Отключить", style="Card.TButton",
                                    command=lambda cid=item.id: self.disconnect(cid))
            disconnect.grid(row=0, column=1, padx=(t.px(6), 0))
            beside = None
            if item.id in _BESIDE:
                beside = ttk.Button(buttons, text=f"{_BESIDE[item.id][1]} рядом с КОМПАС", style="Card.TButton",
                                    command=lambda cid=item.id: self.beside(cid))
                beside.grid(row=0, column=2, padx=(t.px(6), 0))
            self.rows[item.id] = {"status": status, "connect": connect, "disconnect": disconnect,
                                  "beside": beside}

        self.message = ttk.Label(frame, text="", style="TLabel", wraplength=t.px(700), justify="left")
        self.message.grid(row=10, column=0, sticky="w", pady=(t.px(4), 0))
        frame.rowconfigure(11, weight=1)
        bottom = ttk.Frame(frame)
        bottom.grid(row=12, column=0, sticky="ew")
        bottom.columnconfigure(0, weight=1)
        ttk.Button(bottom, text="Закрыть", command=self.destroy).grid(row=0, column=1, sticky="e")
        problem = client_install.server_ready()
        if problem:
            self.say(problem, error=True)

    # ------------------------------------------------------------------ состояние

    def refresh(self) -> None:
        p = self.theme.palette
        for item in client_install.CLIENTS:
            row = self.rows[item.id]
            current = client_install.state(item.id)
            if current.error:
                text, color = f"Ошибка: {current.error}", p.error
            elif current.connected:
                text, color = "✓ подключено", p.ok
            elif current.installed:
                text, color = "не подключено", p.muted
            else:
                text, color = "не найдено на компьютере", p.muted
            try:
                row["status"].configure(text=text, foreground=color)
                row["connect"].configure(text="Обновить" if current.connected else "Подключить")
                row["disconnect"].state(["!disabled"] if current.connected else ["disabled"])
            except tk.TclError:
                return

    def say(self, text: str, error: bool = False) -> None:
        p = self.theme.palette
        try:
            self.message.configure(text=text, foreground=p.error if error else p.text)
        except tk.TclError:
            pass

    # ------------------------------------------------------------------ действия

    def connect(self, client_id: str) -> None:
        item = client_install.client(client_id)
        try:
            session = client_install.connect(client_id, read_only=bool(self.read_only_var.get()))
        except (ClientConfigError, SafeIOError, OSError) as exc:
            self.say(str(exc), error=True)
            self.refresh()
            return
        self.refresh()
        if not session.changes:
            self.say(f"{item.title}: уже подключено, файл не изменён.")
            return
        self.say(f"{item.title}: подключено ({item.path()}). {item.note} "
                 f"Отменить можно в хабе: «История» (сессия {session.info.id}).")

    def disconnect(self, client_id: str) -> None:
        item = client_install.client(client_id)
        try:
            session = client_install.disconnect(client_id)
        except (ClientConfigError, SafeIOError, OSError) as exc:
            self.say(str(exc), error=True)
            self.refresh()
            return
        self.refresh()
        if session.changes:
            self.say(f"{item.title}: MKGA отключён. Перезапустите приложение.")
        else:
            self.say(f"{item.title}: MKGA там не был подключён.")

    def beside(self, client_id: str) -> None:
        if os.name != "nt":
            self.say("Доступно только в Windows", error=True)
            return
        names, title = _BESIDE[client_id]
        try:
            api = dock.Win32()
            hwnd = api.find_app_window(names)
        except OSError as exc:
            self.say(f"Не удалось найти окна: {exc}", error=True)
            return
        if not hwnd:
            self.say(f"Окно {title} не найдено: откройте {title} и нажмите ещё раз.", error=True)
            return
        t = self.theme
        try:
            remembered = int(self.window.ctx.settings.get("dock_width", 460))
        except (TypeError, ValueError, AttributeError):
            remembered = 460
        width = t.px(min(max(remembered, 340), 900))
        error = dock.place_beside_kompas(hwnd, width, "right", api=api)
        if error:
            self.say(error, error=True)
        else:
            self.say(f"{title} справа, КОМПАС слева.")
