"""Окно «Подключить ИИ»: одна точка входа для всех способов подключения.

Первая страница задаёт один вопрос: как вы хотите пользоваться ИИ? Большие варианты:
подписка Claude (Claude Code прямо в окне), подписка ChatGPT (Codex прямо в окне), аккаунт Google
(Antigravity прямо в окне), ключ API или своя модель (окно провайдеров). Ниже: что уже подключено, и ссылка
для тех, кто работает в окне Claude Desktop, VS Code, Codex или Antigravity.

Страница подписки это три шага с галочками, окно само проверяет каждый шаг раз в пару секунд:
1) Node.js (кнопка открывает страницу загрузки) для npm-адаптеров; нативному Antigravity CLI он не нужен;
2) агент для MKGA (кнопка «Установить» открывает окно консоли с командой установки, человек видит установку);
3) вход в свою подписку (кнопка проверяет и, если нужно, открывает вход самого агента). «Начать работу»
выбирает агента в чате. Там же пояснение о разрешениях агента и кнопка
«Всегда разрешать чтение КОМПАС» (A14), если у агента известен файл правил.

«Уже подключено» (A15): у каждого подключения «Отключить…». Ключ API или своя модель: «Удалить ключ» (запись в
Диспетчере учётных данных и подключение в providers.json через сессию отката). Подписка: «Выйти из подписки» делает
сам агент (MKGA вход не хранит), «Убрать из MKGA» прячет агента из списка над чатом, команда удаления адаптера
или нативной программы.
"""

from __future__ import annotations

import os
import queue
import shutil
import subprocess
import threading
import tkinter as tk
import webbrowser
from tkinter import messagebox, ttk

from mkga.ai import accounts, acp
from mkga.ai.credentials import KeyStoreError
from mkga.ui.theme import geometry_over

from . import account_ui
from .acp_ui import label_of, work_dir
from .providers_ui import _Tile

__all__ = ["ADAPTER_NOTE", "ConnectDialog", "NATIVE_ADAPTER_NOTE", "NODE_URL", "SUBSCRIPTIONS",
           "adapter_note", "connected_items"]

NODE_URL = "https://nodejs.org/ru/download"

#: вариант подписки: (id агента, заголовок плитки, подпись плитки, название подписки)
SUBSCRIPTIONS = (
    ("claude-code", "У меня подписка Claude", "Pro или Max. ИИ работает прямо в этом окне, ключ API не нужен.",
     "Claude"),
    ("codex", "У меня подписка ChatGPT", "Plus или Pro. ИИ работает прямо в этом окне, ключ API не нужен.",
     "ChatGPT"),
    ("antigravity", "У меня аккаунт Google",
     "Antigravity от Google: бесплатно или Google AI Pro. ИИ работает прямо в этом окне.", "Google"),
)

KEY_TILE = ("Ключ API или своя модель", "Claude, OpenAI, Gemini, DeepSeek, Qwen, OpenRouter по ключу; "
                                       "Ollama и LM Studio на компьютере")

ADAPTER_NOTE = ("Это небольшая программа-переходник (адаптер ACP с открытым кодом от разработчиков редактора Zed): "
                "через неё MKGA показывает агента в своём окне.")
NATIVE_ADAPTER_NOTE = ("Это сам Antigravity CLI от Google: MKGA запускает его командой agy acp. "
                       "Node.js и отдельный адаптер не нужны.")
NODE_NOT_NEEDED = "Node.js не нужен: Antigravity CLI это отдельная программа."


def adapter_note(spec: acp.AgentSpec) -> str:
    """Пояснение к шагу установки: npm-адаптер или нативная программа."""
    return NATIVE_ADAPTER_NOTE if not spec.package else ADAPTER_NOTE


def _subscription(agent_id: str) -> tuple:
    for item in SUBSCRIPTIONS:
        if item[0] == agent_id:
            return item
    raise KeyError(agent_id)


class ConnectDialog(tk.Toplevel):
    """«Подключить ИИ»: выбор способа, затем шаги подключения."""

    POLL_MS = 2000

    def __init__(self, window, start: str | None = None, *, which=shutil.which, launcher=subprocess.Popen,
                 opener=webbrowser.open, session_factory=acp.AcpSession):
        self.window = window
        self.theme = window.theme
        self.which = which
        self.launcher = launcher
        self.opener = opener
        self.session_factory = session_factory
        t = self.theme
        super().__init__(window.root)
        self.title("Подключить ИИ")
        self.transient(window.root)
        self.configure(background=t.palette.bg)
        height = min(t.px(640), max(t.px(520), self.winfo_screenheight() - t.px(80)))
        self.geometry(geometry_over(window.root, t.px(680), height))     # над окном агента, не в углу экрана
        self.minsize(t.px(560), t.px(480))
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self.spec: acp.AgentSpec | None = None
        self._queue: "queue.Queue" = queue.Queue()
        self._poll_after = None
        self._login_state = ""          # "", "checking", "ok", "need", "error"
        self._methods: list[dict] = []
        self.frame = ttk.Frame(self, padding=t.pad)
        self.frame.grid(row=0, column=0, sticky="nsew")
        self.frame.columnconfigure(0, weight=1)
        self.protocol("WM_DELETE_WINDOW", self.close)
        if start:
            self.show_subscription(start)
        else:
            self.show_choice()
        self.after(100, self._drain)

    # ------------------------------------------------------------------ общее

    def _clear(self) -> None:
        if self._poll_after is not None:
            try:
                self.after_cancel(self._poll_after)
            except tk.TclError:
                pass
            self._poll_after = None
        for child in self.frame.winfo_children():
            child.destroy()
        for row in range(12):
            self.frame.rowconfigure(row, weight=0)

    def _title(self, text: str, sub: str) -> None:
        t = self.theme
        ttk.Label(self.frame, text=text, style="Title.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(self.frame, text=sub, style="Muted.TLabel", wraplength=t.px(620), justify="left").grid(
            row=1, column=0, sticky="w", pady=(t.px(2), t.pad))

    def close(self) -> None:
        self._clear()
        try:
            self.window.on_providers_changed()
        except Exception:  # noqa: BLE001 - окно агента могли закрыть
            pass
        self.destroy()

    def _drain(self) -> None:
        """Результаты фоновой проверки входа приходят сюда, в главный поток."""
        try:
            while True:
                fn, args = self._queue.get_nowait()
                fn(*args)
        except queue.Empty:
            pass
        except tk.TclError:
            return
        try:
            self.after(100, self._drain)
        except tk.TclError:
            pass

    # ------------------------------------------------------------------ страница выбора

    def show_choice(self) -> None:
        self._clear()
        t = self.theme
        self.spec = None
        self._title("Подключить ИИ", "Как вы хотите пользоваться ИИ? Выберите один вариант. Потом можно "
                                     "подключить и другие и переключаться в списке над чатом.")
        tiles = ttk.Frame(self.frame)
        tiles.grid(row=2, column=0, sticky="ew")
        tiles.columnconfigure(0, weight=1)
        self.tiles: dict[str, _Tile] = {}
        for index, (agent_id, title, hint, _name) in enumerate(SUBSCRIPTIONS):
            tile = _Tile(tiles, t, title, hint, lambda a=agent_id: self.show_subscription(a))
            tile.grid(row=index, column=0, sticky="ew", pady=(0, t.px(8)))
            self.tiles[agent_id] = tile
        tile = _Tile(tiles, t, KEY_TILE[0], KEY_TILE[1], self.open_keys)
        tile.grid(row=len(SUBSCRIPTIONS), column=0, sticky="ew", pady=(0, t.px(8)))
        self.tiles["keys"] = tile

        ready = connected_items(self.window, self.which)
        self.disconnect_btns: dict[tuple[str, str], ttk.Button] = {}
        if ready:
            box = ttk.Frame(self.frame)
            box.grid(row=3, column=0, sticky="ew", pady=(t.pad_small, 0))
            box.columnconfigure(0, weight=1)
            ttk.Label(box, text="Уже подключено:", style="TLabel").grid(row=0, column=0, columnspan=2, sticky="w")
            for index, (kind, ident, label) in enumerate(ready, start=1):
                ttk.Label(box, text="• " + label, style="TLabel").grid(row=index, column=0, sticky="w")
                button = ttk.Button(box, text="Отключить…", style="Ghost.TButton",
                                    command=lambda k=kind, i=ident: self.show_disconnect(k, i))
                button.grid(row=index, column=1, sticky="e")
                self.disconnect_btns[(kind, ident)] = button
        other = ttk.Frame(self.frame)
        other.grid(row=4, column=0, sticky="w", pady=(t.pad, 0))
        ttk.Label(other, text="Работаете в Claude Desktop, VS Code, Codex или Antigravity? MKGA можно подключить и к их окну.",
                  style="Small.Muted.TLabel").grid(row=0, column=0, sticky="w")
        self.apps_btn = ttk.Button(other, text="Подключить к их окну…", style="Ghost.TButton", command=self.open_apps)
        self.apps_btn.grid(row=1, column=0, sticky="w")
        self.frame.rowconfigure(5, weight=1)
        ttk.Button(self.frame, text="Закрыть", command=self.close).grid(row=6, column=0, sticky="e")

    def open_keys(self) -> None:
        """Ключ API или своя модель: окно провайдеров сразу на выборе провайдера."""
        from .providers_ui import ProvidersDialog

        self.close()
        dialog = ProvidersDialog(self.window)
        dialog._show_choose()

    def open_apps(self) -> None:
        from .clients_ui import ClientsDialog

        self.close()
        ClientsDialog(self.window)

    # ------------------------------------------------------------------ страница подписки

    def show_subscription(self, agent_id: str) -> None:
        self._clear()
        t = self.theme
        spec = acp.agent_spec(agent_id)
        self.spec = spec
        native = not spec.package
        _id, _title, _hint, plan = _subscription(agent_id)
        self._login_state = ""
        self._methods = []
        self._title(f"{spec.title} по подписке {plan}",
                    "Три шага, один раз. Окно само отмечает готовые шаги галочкой.")
        steps = ttk.Frame(self.frame, style="Card.TFrame", padding=t.pad)
        steps.grid(row=2, column=0, sticky="ew")
        steps.columnconfigure(1, weight=1)
        self.rows: dict[str, dict] = {}
        defs = (
            ("node", "Node.js", NODE_NOT_NEEDED if native else "Нужен, чтобы установить агента. Ставится как обычная программа."),
            ("adapter", spec.title if native else f"{spec.title} для MKGA", adapter_note(spec)),
            ("login", f"Вход в {plan}", f"По вашей подписке. Если вы уже пользуетесь {spec.title} на этом "
                                        "компьютере, вход уже есть."),
        )
        for index, (key, title, note) in enumerate(defs):
            mark = ttk.Label(steps, text="", style="Card.Heading.TLabel", width=2)
            mark.grid(row=index, column=0, sticky="nw", pady=(0, t.pad_small))
            body = ttk.Frame(steps, style="CardInner.TFrame")
            body.grid(row=index, column=1, sticky="ew", pady=(0, t.pad_small))
            body.columnconfigure(0, weight=1)
            ttk.Label(body, text=title, style="Card.TLabel").grid(row=0, column=0, sticky="w")
            info = ttk.Label(body, text=note, style="Card.Small.Muted.TLabel", wraplength=t.px(400), justify="left")
            info.grid(row=1, column=0, sticky="w")
            button = ttk.Button(steps, text="", style="Card.TButton")
            button.grid(row=index, column=2, sticky="ne", padx=(t.pad_small, 0))
            self.rows[key] = {"mark": mark, "info": info, "button": button, "note": note}

        perms = ttk.Frame(self.frame)
        perms.grid(row=3, column=0, sticky="ew", pady=(t.pad_small, 0))
        perms.columnconfigure(0, weight=1)
        self.permission_note = ttk.Label(perms, text=account_ui.PERMISSION_NOTE, style="Small.Muted.TLabel",
                                         wraplength=t.px(620), justify="left")
        self.permission_note.grid(row=0, column=0, sticky="w")
        self.read_only_btn = None
        path = account_ui.permissions_file(spec)
        if path is not None and not accounts.has_read_only_preset(path, work_dir(spec)):
            self.read_only_btn = ttk.Button(perms, text=account_ui.READ_ONLY_LABEL + "…", style="Ghost.TButton",
                                            command=self.allow_read_only)
            self.read_only_btn.grid(row=1, column=0, sticky="w")
        self.message = ttk.Label(self.frame, text="", style="TLabel", wraplength=t.px(620), justify="left")
        self.message.grid(row=4, column=0, sticky="w", pady=(t.pad_small, 0))
        self.frame.rowconfigure(5, weight=1)
        bottom = ttk.Frame(self.frame)
        bottom.grid(row=6, column=0, sticky="ew")
        bottom.columnconfigure(1, weight=1)
        ttk.Button(bottom, text="← Назад", command=self.show_choice).grid(row=0, column=0, sticky="w")
        self.start_btn = ttk.Button(bottom, text="Начать работу", style="Primary.TButton", command=self.start)
        self.start_btn.grid(row=0, column=2, sticky="e")
        self.refresh()

    def _set_row(self, key: str, done: bool, button_text: str = "", command=None, note: str | None = None,
                 busy: bool = False, checking: bool = False) -> None:
        """busy: кнопка пока недоступна; checking: идёт проверка (значок «…»)."""
        p = self.theme.palette
        row = self.rows[key]
        row["mark"].configure(text="✓" if done else ("…" if checking else "○"), foreground=p.ok if done else p.muted)
        row["info"].configure(text=row["note"] if note is None else note)
        button = row["button"]
        if button_text and not done:
            button.configure(text=button_text, command=command,
                             style="Card.Primary.TButton" if not busy else "Card.TButton")
            button.state(["disabled"] if busy else ["!disabled"])
            button.grid()
        else:
            button.grid_remove()

    def refresh(self) -> None:
        """Проверить шаги заново (вызывается сама раз в 2 секунды, пока открыта страница)."""
        spec = self.spec
        if spec is None:
            return
        try:
            native = not spec.package
            node = native or bool(self.which("node"))
            adapter = acp.resolve_command(spec, which=self.which) is not None
            self._set_row("node", node, "Скачать Node.js", self.download_node,
                          NODE_NOT_NEEDED if native else
                          (None if node else "Нужен, чтобы установить агента. Скачайте версию LTS, установите как "
                                             "обычную программу, затем вернитесь сюда."))
            if native:
                self._set_row("adapter", adapter, "Установить", self.install)
            elif not node:
                self._set_row("adapter", False, "Установить", None,
                              "Станет доступно после Node.js. " + ADAPTER_NOTE, busy=True)
            else:
                self._set_row("adapter", adapter, "Установить", self.install)
            self._show_login(adapter)
            self.start_btn.state(["!disabled"] if adapter else ["disabled"])
        except tk.TclError:
            return
        self._poll_after = self.after(self.POLL_MS, self.refresh)

    def _show_login(self, adapter: bool) -> None:
        state = self._login_state
        if not adapter:
            self._set_row("login", False, "Проверить вход", None, None, busy=True)
        elif state == "ok":
            self._set_row("login", True, note="Агент запускается, всё готово. Если вход в подписку не выполнен, агент скажет "
                                                 "об этом в первом ответе.")
        elif state == "checking":
            self._set_row("login", False, "Проверяю…", None, "Запускаю агента и проверяю вход…", busy=True,
                          checking=True)
        elif state == "need":
            self._set_row("login", False, "Войти", self.login,
                          "Нужен вход. Нажмите «Войти»: откроется вход агента (окно или страница в браузере). "
                          "Войдите своим аккаунтом подписки, затем нажмите «Проверить вход».")
        elif state == "error":
            self._set_row("login", False, "Проверить вход", self.check_login, self._login_error)
        else:
            self._set_row("login", False, "Проверить вход", self.check_login)

    def say(self, text: str, error: bool = False) -> None:
        p = self.theme.palette
        try:
            self.message.configure(text=text, foreground=p.error if error else p.text)
        except tk.TclError:
            pass

    # ------------------------------------------------------------------ действия шагов

    def download_node(self) -> None:
        self.opener(NODE_URL)
        self.say("Открыта страница Node.js. Скачайте версию LTS, установите, затем вернитесь: окно само увидит "
                 "Node.js (иногда нужно закрыть и снова открыть MKGA).")

    def install(self) -> None:
        """Открыть окно консоли с командой установки: человек видит, что ставится."""
        spec = self.spec
        if spec is None:
            return
        if os.name != "nt":
            self.window.copy_text(spec.install)
            self.say(f"Команда скопирована, выполните её в терминале: {spec.install}")
            return
        try:
            self.launcher(["cmd", "/k", spec.install], creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
        except OSError as exc:
            self.say(f"Не удалось открыть окно установки: {exc}. Выполните в PowerShell: {spec.install}", error=True)
            return
        if spec.package:
            self.say("Открылось чёрное окно установки, это 1–2 минуты. Когда в нём появится строка «added … packages», "
                     "закройте его: здесь появится галочка.")
        else:
            self.say("Открылось окно установки Antigravity. Дождитесь окончания установки и закройте его: "
                     "здесь появится галочка.")

    def _command_kw(self, spec: acp.AgentSpec) -> dict:
        """Запускать агента той же командой, что нашла проверка шагов (а не искать заново)."""
        if self.session_factory is not acp.AcpSession:  # своя фабрика сама знает команду (тесты)
            return {}
        command = acp.resolve_command(spec, which=self.which)
        return {"command": command} if command else {}

    def check_login(self) -> None:
        """Запустить агента в фоне и узнать, есть ли вход (без сообщений модели и без расхода подписки)."""
        spec = self.spec
        if spec is None or self._login_state == "checking":
            return
        self._login_state = "checking"
        self.refresh_now()
        factory = self.session_factory

        def work() -> None:
            session = None
            try:
                cwd = work_dir(spec)
                cwd.mkdir(parents=True, exist_ok=True)      # служебная папка MKGA
                session = factory(spec, cwd=cwd, mcp_servers=[], timeout=40.0, **self._command_kw(spec))
                session.start()
                self._queue.put((self._login_result, ("ok", "", [])))
            except acp.AcpError as exc:
                methods = list(getattr(session, "auth_methods", None) or [])
                state = "need" if exc.kind == "auth" else "error"
                self._queue.put((self._login_result, (state, str(exc), methods)))
            except OSError as exc:
                self._queue.put((self._login_result, ("error", str(exc), [])))
            finally:
                if session is not None:
                    session.close()

        threading.Thread(target=work, daemon=True, name="mkga-acp-check").start()

    _login_error = ""

    def _login_result(self, state: str, text: str, methods: list) -> None:
        self._login_state = state
        self._methods = methods
        self._login_error = f"Агент не запустился: {text}" if state == "error" else ""
        if state == "ok":
            self.say("Готово. Нажмите «Начать работу».")
        self.refresh_now()

    def refresh_now(self) -> None:
        if self._poll_after is not None:
            try:
                self.after_cancel(self._poll_after)
            except tk.TclError:
                pass
            self._poll_after = None
        self.refresh()

    def login(self) -> None:
        """Вход агента: способ «в терминале» открывает окно консоли агента, остальные агент выполняет сам."""
        spec = self.spec
        if spec is None:
            return
        methods = self._methods
        if not methods:
            self.say(spec.login)
            return
        method = methods[0]
        session = self.session_factory(spec, cwd=work_dir(spec), mcp_servers=[], **self._command_kw(spec))
        command = session.login_command(method)
        if command is not None:
            env = dict(os.environ)
            env.update({str(k): str(v) for k, v in (method.get("env") or {}).items()})
            try:
                self.launcher(command, env=env, creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
            except OSError as exc:
                self.say(f"Окно входа не открылось: {exc}. {spec.login}", error=True)
                return
            self._login_state = ""
            self.say("Открылось окно входа агента. Войдите там, затем нажмите «Проверить вход».")
            self.refresh_now()
            return

        self._login_state = "checking"
        self.refresh_now()

        def work() -> None:
            try:
                session.start()
                self._queue.put((self._login_result, ("ok", "", [])))
            except acp.AcpError as exc:
                if exc.kind != "auth":
                    self._queue.put((self._login_result, ("error", str(exc), [])))
                    return
                try:
                    session.authenticate(str(method.get("id")))
                    session.new_session()
                    self._queue.put((self._login_result, ("ok", "", [])))
                except acp.AcpError as exc2:
                    self._queue.put((self._login_result, ("error", str(exc2), methods)))
            finally:
                session.close()

        threading.Thread(target=work, daemon=True, name="mkga-acp-login").start()

    def allow_read_only(self, confirm=None) -> None:
        """Набор «чтение КОМПАС всегда» (A14): только инструменты чтения MKGA, через сессию отката."""
        spec = self.spec
        if spec is None:
            return
        question = (f"{account_ui.READ_ONLY_NOTE} Правила запишутся в настройки {spec.title} в папке MKGA, "
                    "отменить можно в «Истории изменений» хаба или кнопкой «Сбросить разрешения агента». Разрешить?")
        if confirm is None:
            def confirm(text: str) -> bool:
                return messagebox.askyesno(account_ui.READ_ONLY_LABEL, text, parent=self)
        if not confirm(question):
            return
        ok, text = account_ui.allow_read_only(self.window, spec, project_dir=work_dir(spec))
        self.say(text, error=not ok)
        if ok and self.read_only_btn is not None:
            self.read_only_btn.grid_remove()

    def start(self) -> None:
        spec = self.spec
        if spec is None:
            return
        self.window.select_acp(spec)
        self.close()

    # ------------------------------------------------------------------ «Отключить…» (A15)

    def show_disconnect(self, kind: str, ident: str) -> None:
        """Страница отключения: ключ API / своя модель (kind "provider") или агент по подписке (kind "acp")."""
        self._clear()
        t = self.theme
        self.spec = None
        self.disconnect_target = (kind, ident)
        self.action_btns: dict[str, ttk.Button] = {}
        body = ttk.Frame(self.frame, style="Card.TFrame", padding=t.pad)
        body.grid(row=2, column=0, sticky="ew")
        body.columnconfigure(0, weight=1)

        def text(row: int, value: str, style: str = "Card.TLabel") -> None:
            ttk.Label(body, text=value, style=style, wraplength=t.px(600), justify="left").grid(
                row=row, column=0, columnspan=2, sticky="w", pady=(0, t.pad_small))

        def button(row: int, key: str, caption: str, command, primary: bool = False) -> None:
            widget = ttk.Button(body, text=caption, command=command,
                                style="Card.Primary.TButton" if primary else "Card.TButton")
            widget.grid(row=row, column=0, sticky="w", pady=(0, t.pad))
            self.action_btns[key] = widget

        if kind == "provider":
            provider = self.window.config.get(ident)
            has_key = self._has_key(ident)
            self._title(f"Отключить «{ident}»", "Что произойдёт:")
            if has_key:
                text(0, f"Ключ API хранится в Диспетчере учётных данных Windows (запись MKGA/{ident}). «Удалить ключ» "
                        f"удалит эту запись и уберёт «{ident}» из списка моделей над чатом.")
            else:
                text(0, f"«{ident}» пропадёт из списка моделей над чатом. Ключа у этого подключения нет"
                        + (" (модель на компьютере)." if provider is not None and not self.window._needs_key(provider)
                           else "."))
            text(1, "Открытые и сохранённые диалоги останутся в истории. Файл подключений можно вернуть в «Истории "
                    "изменений» хаба, но ключ после удаления придётся ввести заново.", "Card.Small.Muted.TLabel")
            button(2, "remove", "Удалить ключ" if has_key else "Убрать подключение", self.remove_provider, True)
        else:
            spec = acp.agent_spec(ident)
            item = accounts.account(ident)
            plan = _subscription(ident)[3]
            self._title(f"Отключить {spec.title}", f"Подписка {plan}. Что можно сделать:")
            text(0, f"Вход в подписку хранит сам {spec.title}, MKGA его не видит и не хранит. Поэтому выйти может "
                    f"только сам агент: MKGA попросит его об этом. Выход действует для {spec.title} на всём компьютере "
                    "(и в терминале, и в других программах), текущий разговор с ним закроется.")
            button(1, "logout", "Выйти из подписки", self.logout, True)
            text(2, "Или только убрать из MKGA: агент останется установленным и с входом, но пропадёт из списка над "
                    "чатом. Вернуть: «Подключить ИИ» → подписка.")
            button(3, "forget", "Убрать из MKGA", self.forget_agent)
            text(4, f"Удалить сам {spec.title} (MKGA ничего не удаляет сам): {item.uninstall}"
                 if not spec.package else
                 f"Удалить сам адаптер (MKGA ничего не удаляет сам), команда в терминале: {item.uninstall}",
                 "Card.Small.Muted.TLabel")
            button(5, "copy", "Копировать" if not spec.package else "Копировать команду",
                   lambda: self._copy(item.uninstall))

        self.message = ttk.Label(self.frame, text="", style="TLabel", wraplength=t.px(620), justify="left")
        self.message.grid(row=3, column=0, sticky="w", pady=(t.pad_small, 0))
        self.frame.rowconfigure(4, weight=1)
        bottom = ttk.Frame(self.frame)
        bottom.grid(row=5, column=0, sticky="ew")
        ttk.Button(bottom, text="← Назад", command=self.show_choice).grid(row=0, column=0, sticky="w")

    def _has_key(self, name: str) -> bool:
        try:
            return bool(self.window.keys.has(name))
        except (KeyStoreError, ValueError):
            return False

    def _copy(self, value: str) -> None:
        self.window.copy_text(value)
        self.say(f"Скопировано: {value}")

    def _done(self, key: str) -> None:
        widget = getattr(self, "action_btns", {}).get(key)
        if widget is not None:
            try:
                widget.state(["disabled"])
            except tk.TclError:
                pass

    def remove_provider(self) -> None:
        """«Удалить ключ»: подключение из providers.json (сессия отката) и запись из Диспетчера учётных данных."""
        _kind, name = self.disconnect_target
        window = self.window
        try:
            accounts.remove_provider(window.config, name, window.keys, lambda title: window.ctx.session(title))
        except KeyError:
            self.say(f"Подключения «{name}» уже нет.")
            return
        except (KeyStoreError, OSError, ValueError) as exc:
            self.say(f"Не удалось удалить: {exc}. Ничего не изменено.", error=True)
            return
        self._done("remove")
        window.provider_removed(name)
        self.say(f"«{name}» отключено, ключ удалён из Диспетчера учётных данных. Открытые диалоги остались.")

    def forget_agent(self) -> None:
        """«Убрать из MKGA»: агент пропадает из списка над чатом (установка и вход не трогаются)."""
        _kind, agent_id = self.disconnect_target
        spec = acp.agent_spec(agent_id)
        self.window.forget_acp(spec)
        self._done("forget")
        self.say(f"{spec.title} убран из списка над чатом. Он остался установленным и с входом.")

    def logout(self) -> None:
        """«Выйти из подписки»: агент выходит сам (метод ACP `logout` или его команда), в фоне."""
        _kind, agent_id = self.disconnect_target
        spec = acp.agent_spec(agent_id)
        self._done("logout")
        self.say(f"Прошу {spec.title} выйти из подписки…")
        factory = self.session_factory
        kwargs = self._command_kw(spec)

        def work() -> None:
            try:
                result = accounts.logout(spec, cwd=work_dir(spec), session_factory=factory, **kwargs)
            except OSError as exc:
                result = accounts.LogoutResult("error", f"Агент не запустился: {exc}")
            self._queue.put((self._logout_result, (spec, result)))

        threading.Thread(target=work, daemon=True, name="mkga-acp-logout").start()

    def _logout_result(self, spec: acp.AgentSpec, result: accounts.LogoutResult) -> None:
        self.logout_result = result
        if result.status in ("done", "still", "already"):
            try:
                account_ui.after_logout(self.window, spec, result)
            except Exception:  # noqa: BLE001 - окно агента могли закрыть
                pass
            self.say(result.text + " Подключиться снова: «← Назад» и выберите подписку.",
                     error=result.status == "still")
            return
        widget = getattr(self, "action_btns", {}).get("logout")
        if widget is not None:
            try:
                widget.state(["!disabled"])
            except tk.TclError:
                pass
        self.say(result.text, error=result.status == "error")


def connected_items(window, which=shutil.which) -> list[tuple[str, str, str]]:
    """Что уже подключено: [(вид, id, подпись)]; вид "acp" (агент установлен и не убран из MKGA) или "provider"."""
    hidden = account_ui.hidden_agents(window.ctx)
    items = [("acp", spec.id, label_of(spec)) for spec in acp.AGENTS
             if spec.id not in hidden and acp.resolve_command(spec, which=which)]
    items += [("provider", provider.name, provider.name) for provider in getattr(window.config, "providers", [])]
    return items
