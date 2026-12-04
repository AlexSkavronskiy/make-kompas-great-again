"""Окно «Работать по подписке»: подключить MKGA к Claude Desktop, Claude Code, Codex и поставить их окно рядом с КОМПАС.

Два пути. Прямо в окне MKGA: Claude Code или Codex человека запускается через адаптер ACP (вход по подписке
выполняет сам агент, MKGA токенов не видит; `acp_ui.py`). Или в окне их приложения: приложение запускает MCP-сервер
MKGA и получает его инструменты. Окно объясняет это тремя шагами, даёт примеры запросов (щелчок копирует) и по
каждому приложению показывает, что делать дальше.
Кнопки «Подключить» / «Отключить» пишут настройку в файл приложения через сессию отката
(`mkga.mcp.client_install`), «… рядом с КОМПАС» делит экран (`mkga.ui.dock`). Всё в главном потоке.
"""

from __future__ import annotations

import os
import tkinter as tk
from tkinter import ttk

from mkga.ai import acp
from mkga.core.safe_io import SafeIOError
from mkga.mcp import client_install
from mkga.mcp.client_config import ClientConfigError
from mkga.ui import dock
from mkga.ui.tooltip import help_icon

__all__ = ["ClientsDialog", "EXAMPLES", "STEPS"]

SUBTITLE = ("Есть подписка Claude или ChatGPT? Ключ API не нужен. Два пути: Claude Code или Codex прямо в этом окне "
            "(сверху справа) или MKGA в окне их приложения (ниже).")

IN_WINDOW = ("Агент работает в чате этого окна: выберите его в списке моделей сверху. Нужен адаптер ACP (ставится "
             "один раз командой npm, нужен Node.js) и вход в сам агент по вашей подписке. MKGA ключей и токенов не "
             "видит, каждое действие агента показывает с кнопками «Разрешить» и «Отклонить».")

STEPS = (
    ("Подключите приложение", "Кнопка «Подключить» справа. Один раз, потом подключение остаётся."),
    ("Откройте новый чат в нём", "Claude Desktop перезапустите. В Claude Code и Codex достаточно нового чата."),
    ("Пишите, что нужно", "Обычными словами. КОМПАС должен быть запущен. Перед записью файла MKGA покажет "
                          "своё окно, файл создаётся только после «Разрешить»."),
)

EXAMPLES = (
    "Что сейчас открыто в КОМПАС?",
    "Покажи сводку и картинку открытой детали",
    "Найди в каталоге винт DIN 912 M6 и какие есть длины",
    "Создай винт DIN 912 M6×20 в папке D:\\Детали",
    "Сделай втулку: наружный диаметр 20, внутренний 12, длина 30. Сначала покажи превью",
)

CAN = ("Умеет: читать открытые детали (сводка, картинка), искать в каталоге комплектующих, создавать стандартные "
       "детали и простые детали по описанию, работать с версиями. Пока не умеет: вставлять детали в сборку, "
       "менять уже готовую деталь.")

# Что это за приложение (до подключения) и что делать после.
ABOUT = {
    "claude-desktop": "Чат Claude по подписке Pro или Max.",
    "claude-code": "Claude для работы с файлами: вкладка Code в Claude Desktop, VS Code или терминал.",
    "codex": "Агент OpenAI по подписке ChatGPT: терминал или расширение VS Code.",
}
NEXT = {
    "claude-desktop": "Готово. Закройте Claude Desktop полностью (и значок в трее), откройте снова, начните новый чат и "
                      "пишите, что нужно.",
    "claude-code": "Готово. Откройте новый чат Claude Code (вкладка Code в Claude Desktop, VS Code или терминал) и "
                   "пишите, что нужно.",
    "codex": "Готово. Начните новый сеанс Codex и пишите, что нужно.",
}

READ_ONLY_HELP = (
    "ИИ сможет искать в каталоге и читать открытую деталь, но не сможет ничего создавать и записывать. "
    "Подходит, чтобы сначала посмотреть, как это работает. Чтобы сменить режим у подключённого приложения, "
    "нажмите «Обновить»."
)

# Где искать окно для «Рядом с КОМПАС» и как назвать его на кнопке.
_BESIDE = {
    "claude-desktop": (("claude.exe",), "Claude Desktop"),
    "claude-code": (("code.exe",), "VS Code"),
    "codex": (("code.exe",), "VS Code"),
}


class ClientsDialog(tk.Toplevel):
    """Слева «как это работает» и примеры, справа приложения с кнопками."""

    def __init__(self, window, parent=None):
        self.window = window
        self.theme = window.theme
        t = self.theme
        owner = parent if parent is not None else window.root
        super().__init__(owner)
        self.title("Работать по подписке: Claude, Codex")
        self.transient(owner)
        self.configure(background=t.palette.bg)
        height = min(t.px(860), max(t.px(560), self.winfo_screenheight() - t.px(80)))
        self.geometry(f"{t.px(1040)}x{height}")
        self.minsize(t.px(860), t.px(520))
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self.rows: dict[str, dict] = {}
        self._build()
        self.refresh()
        self.protocol("WM_DELETE_WINDOW", self.destroy)

    # ------------------------------------------------------------------ построение

    def _build(self) -> None:
        t = self.theme
        frame = ttk.Frame(self, padding=t.pad)
        frame.grid(row=0, column=0, sticky="nsew")
        frame.columnconfigure(0, weight=5, uniform="col")
        frame.columnconfigure(1, weight=6, uniform="col")
        frame.rowconfigure(2, weight=1)
        ttk.Label(frame, text="Работать по подписке", style="Title.TLabel").grid(
            row=0, column=0, columnspan=2, sticky="w")
        ttk.Label(frame, text=SUBTITLE, style="Muted.TLabel", wraplength=t.px(980), justify="left").grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(t.px(2), t.pad))

        self._build_left(frame)
        self._build_right(frame)

        self.message = ttk.Label(frame, text="", style="TLabel", wraplength=t.px(980), justify="left")
        self.message.grid(row=3, column=0, columnspan=2, sticky="w", pady=(t.pad_small, 0))
        bottom = ttk.Frame(frame)
        bottom.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(t.pad_small, 0))
        bottom.columnconfigure(0, weight=1)
        ttk.Button(bottom, text="Закрыть", command=self.destroy).grid(row=0, column=1, sticky="e")
        problem = client_install.server_ready()
        if problem:
            self.say(problem, error=True)

    def _build_left(self, frame) -> None:
        t, p = self.theme, self.theme.palette
        left = ttk.Frame(frame)
        left.grid(row=2, column=0, sticky="nsew", padx=(0, t.pad))
        left.columnconfigure(0, weight=1)

        steps = ttk.Frame(left, style="Card.TFrame", padding=t.pad)
        steps.grid(row=0, column=0, sticky="ew")
        steps.columnconfigure(1, weight=1)
        ttk.Label(steps, text="Как это работает", style="Card.Heading.TLabel").grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, t.pad_small))
        heading = getattr(t, "font_heading", None)
        for index, (title, text) in enumerate(STEPS, 1):
            badge = tk.Label(steps, text=str(index), background=p.accent, foreground=p.on_accent,
                             font=heading, width=2)
            badge.grid(row=index, column=0, sticky="nw", pady=(0, t.pad_small), padx=(0, t.pad_small))
            body = ttk.Frame(steps, style="CardInner.TFrame")
            body.grid(row=index, column=1, sticky="ew", pady=(0, t.pad_small))
            ttk.Label(body, text=title, style="Card.TLabel").grid(row=0, column=0, sticky="w")
            ttk.Label(body, text=text, style="Card.Small.Muted.TLabel", wraplength=t.px(370),
                      justify="left").grid(row=1, column=0, sticky="w")

        examples = ttk.Frame(left, style="Card.TFrame", padding=t.pad)
        examples.grid(row=1, column=0, sticky="ew", pady=(t.pad_small, 0))
        examples.columnconfigure(0, weight=1)
        ttk.Label(examples, text="Что можно написать", style="Card.Heading.TLabel").grid(
            row=0, column=0, sticky="w")
        ttk.Label(examples, text="Щёлкните пример, чтобы скопировать, и вставьте в чат (Ctrl+V)",
                  style="Card.Small.Muted.TLabel").grid(row=1, column=0, sticky="w", pady=(0, t.px(4)))
        self.example_labels = []
        for index, text in enumerate(EXAMPLES, 2):
            label = tk.Label(examples, text=f"⧉  {text}", background=p.surface, foreground=p.accent,
                             anchor="w", justify="left", wraplength=t.px(400), cursor="hand2",
                             padx=t.px(4), pady=t.px(3))
            label.grid(row=index, column=0, sticky="ew")
            label.bind("<Button-1>", lambda _e, value=text: self.copy(value))
            label.bind("<Enter>", lambda _e, w=label: w.configure(background=p.accent_soft))
            label.bind("<Leave>", lambda _e, w=label: w.configure(background=p.surface))
            self.example_labels.append(label)

    def _build_right(self, frame) -> None:
        t = self.theme
        right = ttk.Frame(frame)
        right.grid(row=2, column=1, sticky="nsew")
        right.columnconfigure(0, weight=1)
        self._build_in_window(right)
        for index, item in enumerate(client_install.CLIENTS, 1):
            card = ttk.Frame(right, style="Card.TFrame", padding=t.pad_small + t.px(4))
            card.grid(row=index, column=0, sticky="ew", pady=(0, t.pad_small))
            card.columnconfigure(0, weight=1)
            head = ttk.Frame(card, style="CardInner.TFrame")
            head.grid(row=0, column=0, sticky="w")
            ttk.Label(head, text=item.title, style="Card.Heading.TLabel").grid(row=0, column=0, sticky="w")
            status = ttk.Label(head, text="", style="Card.TLabel")
            status.grid(row=0, column=1, sticky="w", padx=(t.pad_small, 0))
            note = ttk.Label(card, text=ABOUT.get(item.id, ""), style="Card.Small.Muted.TLabel",
                             wraplength=t.px(500), justify="left")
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
            self.rows[item.id] = {"status": status, "note": note, "connect": connect,
                                  "disconnect": disconnect, "beside": beside}

        options = ttk.Frame(right)
        options.grid(row=len(client_install.CLIENTS) + 1, column=0, sticky="w")
        self.read_only_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(options, text="Подключать в режиме «только чтение»",
                        variable=self.read_only_var).grid(row=0, column=0)
        help_icon(options, READ_ONLY_HELP, card=False).grid(row=0, column=1, padx=(t.px(4), 0))
        ttk.Label(right, text=CAN, style="Small.Muted.TLabel", wraplength=t.px(540), justify="left").grid(
            row=len(client_install.CLIENTS) + 2, column=0, sticky="w", pady=(t.pad_small, 0))

    def _build_in_window(self, right) -> None:
        """Карточка «Прямо в окне MKGA»: Claude Code и Codex по ACP."""
        t = self.theme
        card = ttk.Frame(right, style="Card.TFrame", padding=t.pad_small + t.px(4))
        card.grid(row=0, column=0, sticky="ew", pady=(0, t.pad_small))
        card.columnconfigure(1, weight=1)
        ttk.Label(card, text="Прямо в окне MKGA", style="Card.Heading.TLabel").grid(
            row=0, column=0, columnspan=3, sticky="w")
        ttk.Label(card, text=IN_WINDOW, style="Card.Small.Muted.TLabel", wraplength=t.px(500),
                  justify="left").grid(row=1, column=0, columnspan=3, sticky="w", pady=(0, t.px(4)))
        self.acp_rows: dict[str, dict] = {}
        for index, spec in enumerate(acp.AGENTS, 2):
            ttk.Label(card, text=spec.title, style="Card.TLabel").grid(row=index, column=0, sticky="w",
                                                                        pady=(t.px(2), 0))
            status = ttk.Label(card, text="", style="Card.Small.Muted.TLabel")
            status.grid(row=index, column=1, sticky="w", padx=(t.pad_small, 0))
            buttons = ttk.Frame(card, style="CardInner.TFrame")
            buttons.grid(row=index, column=2, sticky="e")
            use = ttk.Button(buttons, text="Выбрать в чате", style="Card.Primary.TButton",
                             command=lambda s=spec: self.use_acp(s))
            use.grid(row=0, column=0)
            install = ttk.Button(buttons, text="Команда установки", style="Card.TButton",
                                 command=lambda s=spec: self.copy_install(s))
            install.grid(row=0, column=1, padx=(t.px(6), 0))
            self.acp_rows[spec.id] = {"status": status, "use": use, "install": install}

    # ------------------------------------------------------------------ состояние

    def refresh(self) -> None:
        p = self.theme.palette
        for spec in acp.AGENTS:
            row = self.acp_rows.get(spec.id)
            if row is None:
                continue
            ready = acp.resolve_command(spec) is not None
            try:
                row["status"].configure(text="✓ адаптер установлен" if ready else "адаптер не установлен",
                                        foreground=p.ok if ready else p.muted)
                row["use"].configure(style="Card.Primary.TButton" if ready else "Card.TButton")
            except tk.TclError:
                return
        for item in client_install.CLIENTS:
            row = self.rows[item.id]
            current = client_install.state(item.id)
            note, note_color = ABOUT.get(item.id, ""), p.muted
            if current.error:
                text, color = f"ошибка: {current.error}", p.error
            elif current.connected:
                text, color = "✓ подключено", p.ok
                note, note_color = NEXT.get(item.id, ""), p.text
            elif current.installed:
                text, color = "не подключено", p.muted
            else:
                text, color = "не найдено на компьютере", p.muted
            try:
                row["status"].configure(text=text, foreground=color)
                row["note"].configure(text=note, foreground=note_color)
                row["connect"].configure(text="Обновить" if current.connected else "Подключить",
                                         style="Card.TButton" if current.connected else "Card.Primary.TButton")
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

    def copy(self, text: str) -> None:
        try:
            self.clipboard_clear()
            self.clipboard_append(text)
        except tk.TclError:
            return
        self.say(f"Скопировано: «{text}». Вставьте в чат приложения (Ctrl+V).")

    def copy_install(self, spec: acp.AgentSpec) -> None:
        try:
            self.clipboard_clear()
            self.clipboard_append(spec.install)
        except tk.TclError:
            return
        self.say(f"Скопировано: {spec.install}\nВставьте в терминал (PowerShell), выполните, затем войдите в "
                 f"{spec.title} ({spec.account}) и нажмите «Выбрать в чате».")

    def use_acp(self, spec: acp.AgentSpec) -> None:
        """Выбрать агента в списке моделей окна чата и закрыть это окно."""
        select = getattr(self.window, "select_acp", None)
        if select is None:
            return
        select(spec)
        self.destroy()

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
            self.say(f"{item.title}: уже подключено. {NEXT.get(client_id, '')}")
            return
        self.say(f"{item.title}: {NEXT.get(client_id, '')} Отменить подключение: «Отключить» или «История» в хабе.")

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
            self.say(f"{item.title}: MKGA отключён. В новых чатах инструментов MKGA не будет.")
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
