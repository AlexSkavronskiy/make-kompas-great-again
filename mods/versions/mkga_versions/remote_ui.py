"""Окна сервера для мода «GitCAD» (задача A11): подключение к GitHub / GitLab, получение проекта с сайта,
учётные записи, новый запрос на слияние и выбор версий при конфликте.

Все окна это `Dialog` поверх главного окна мода (`VersionsWindow`): тема та же, размеры через `theme.px`, сеть и git
только в рабочем потоке главного окна (`win._run`), результаты приходят в главный поток через `win.post`. Сеть только
по нажатию кнопки. Токен вводится в поле со звёздочками, проверяется на сайте и сразу уходит в Диспетчер учётных данных
Windows; в журнал окна, настройки и файлы он не пишется.
"""

from __future__ import annotations

import base64
import tkinter as tk
from pathlib import Path, PurePosixPath
from tkinter import filedialog, messagebox, ttk

from mkga.core.kompas import KompasError
from mkga.runner import ModContext
from mkga.ui.theme import screen_size
from mkga.vcs import view
from mkga.vcs.credentials import GITHUB, GITLAB, Account, CredentialError, Secret
from mkga.vcs.git import VcsError
from mkga.vcs.remote import RemoteError, normalize_web_url, parse_remote_url, repo_slug
from mkga.vcs.sync import BOTH, CHOICE_WORDS, MINE, THEIRS, Sync

#: Сервисы мастера: ключ, подпись, адрес сайта ("" — адрес вводит человек).
SERVICES = (("github", "GitHub", "https://github.com"), ("gitlab", "GitLab.com", "https://gitlab.com"),
            ("server", "Свой GitLab-сервер", ""))
_seq = [0]


def _uid(prefix: str) -> str:
    _seq[0] += 1
    return f"{prefix}{_seq[0]}"


class Dialog:
    """Окно поверх главного: тема, размер по содержимому (не больше экрана), закрытие освобождает картинки."""

    def __init__(self, win, title: str, size: tuple[int, int]):
        self.win = win
        t = self.theme = win.theme
        self.top = tk.Toplevel(win.root)
        self.top.title(f"{title}: MKGA")
        self.top.configure(background=t.palette.bg)
        self.top.transient(win.root)
        try:
            from mkga.ui.theme import style_titlebar
            style_titlebar(self.top, t.palette)
        except (tk.TclError, OSError, AttributeError):
            pass
        sw, sh = screen_size(win.root)
        w, h = min(t.px(size[0]), int(sw * 0.9)), min(t.px(size[1]), int(sh * 0.82))
        x = win.root.winfo_rootx() + max(0, (win.root.winfo_width() - w) // 2)
        y = win.root.winfo_rooty() + max(0, (win.root.winfo_height() - h) // 3)
        self.top.geometry(f"{w}x{h}+{max(0, x)}+{max(0, y)}")
        self.top.columnconfigure(0, weight=1)
        self.top.rowconfigure(0, weight=1)
        self.page = ttk.Frame(self.top, padding=t.pad)
        self.page.grid(row=0, column=0, sticky="nsew")
        self.buttons: list[ttk.Button] = []
        self.photos: list[tk.PhotoImage] = []
        self.closed = False
        self.top.protocol("WM_DELETE_WINDOW", self.close)
        win._dialogs.append(self)

    def handler(self, name: str, fn) -> str:
        """Свой вид сообщения рабочего потока (`win.post(kind, ...)`), уникальный для этого окна."""
        kind = _uid(f"dlg-{name}-")
        self.win.register(kind, lambda *a: None if self.closed else fn(*a))
        return kind

    def fit(self) -> None:
        """Минимальный размер окна по содержимому (не больше 92% экрана)."""
        self.top.update_idletasks()
        sw, sh = screen_size(self.win.root)
        need_w = min(self.page.winfo_reqwidth(), int(sw * 0.95))
        need_h = min(self.page.winfo_reqheight(), int(sh * 0.92))
        self.top.minsize(need_w, need_h)
        if self.top.winfo_width() < need_w or self.top.winfo_height() < need_h:
            self.top.geometry(f"{max(self.top.winfo_width(), need_w)}x{max(self.top.winfo_height(), need_h)}")

    def set_busy(self, busy: bool) -> None:
        for b in self.buttons:
            b.state(["disabled"] if busy else ["!disabled"])
        if not busy:
            self.update()

    def update(self) -> None:
        """Переопределяется: включить кнопки по состоянию окна."""

    def bar(self, parent) -> ttk.Frame:
        frame = ttk.Frame(parent, padding=(0, self.theme.pad, 0, 0))
        frame.columnconfigure(0, weight=1)
        return frame

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        if self in self.win._dialogs:
            self.win._dialogs.remove(self)
        self.photos.clear()
        try:
            self.top.destroy()
        except tk.TclError:
            pass


def _enable(widget, on: bool) -> None:
    widget.state(["!disabled"] if on else ["disabled"])


# =========================== вход и подключение ======================================================================
class ConnectDialog(Dialog):
    """Мастер «Подключить к GitHub / GitLab»: сервис → вход (браузер по коду или токен) → репозиторий.

    `login_only=True`: только вход (для «Получить проект с сайта» и «Учётные записи»), затем `on_login(account)`.
    """

    def __init__(self, win, *, login_only: bool = False, on_login=None, force_login: bool = False,
                 web_url: str | None = None):
        super().__init__(win, "Подключить к GitHub / GitLab" if not login_only else "Вход в GitHub / GitLab",
                         (640, 560))
        self.login_only = login_only
        self.on_login = on_login
        self.force_login = force_login
        self.provider = None
        self.account: Account | None = None
        self.repos: list = []
        self.step = 0
        self._code = None
        self._k_code = self.handler("code", self._on_code)
        self._k_login = self.handler("login", self._on_login)
        self._k_repos = self.handler("repos", self._on_repos)
        self._k_done = self.handler("done", self._on_done)
        self._build()
        for var in (self.token_var, self.repo_name_var, self.url_var, self.server_var):
            var.trace_add("write", lambda *_a: self.update())
        if web_url:                                   # «Войти другим аккаунтом» для сайта проекта
            host = web_url.split("://", 1)[-1]
            key = "github" if host == "github.com" else "gitlab" if host == "gitlab.com" else "server"
            self.service_var.set(key)
            if key == "server":
                self.server_var.set(web_url)
        self.show_step(0)
        self.fit()

    # --- построение ---------------------------------------------------------------------------
    def _build(self) -> None:
        t = self.theme
        page = self.page
        page.columnconfigure(0, weight=1)
        page.rowconfigure(1, weight=1)
        self.title_var = tk.StringVar()
        ttk.Label(page, textvariable=self.title_var, style="Title.TLabel").grid(row=0, column=0, sticky="w")
        holder = ttk.Frame(page)
        holder.grid(row=1, column=0, sticky="nsew", pady=(t.pad_small, 0))
        holder.columnconfigure(0, weight=1)
        holder.rowconfigure(0, weight=1)
        self.frames = [self._build_service(holder), self._build_login(holder), self._build_repo(holder)]
        bar = self.bar(page)
        bar.grid(row=2, column=0, sticky="ew")
        self.back_btn = ttk.Button(bar, text="Назад", style="Ghost.TButton", command=self.back)
        self.back_btn.grid(row=0, column=1, padx=(0, t.pad_small))
        ttk.Button(bar, text="Закрыть", style="Ghost.TButton", command=self.close).grid(row=0, column=2,
                                                                                       padx=(0, t.pad_small))
        self.next_btn = ttk.Button(bar, text="Далее", style="Primary.TButton", command=self.next)
        self.next_btn.grid(row=0, column=3)
        self.buttons += [self.back_btn, self.next_btn]

    def _card(self, parent) -> ttk.Frame:
        card = self.theme.card(parent, padding=self.theme.pad)
        card.columnconfigure(0, weight=1)
        return card

    def _build_service(self, parent) -> ttk.Frame:
        t = self.theme
        card = self._card(parent)
        ttk.Label(card, text="Где будет храниться проект?", style="Card.Heading.TLabel").grid(row=0, column=0,
                                                                                          sticky="w")
        self.service_var = tk.StringVar(value="github")
        for i, (key, title, _url) in enumerate(SERVICES):
            ttk.Radiobutton(card, text=title, value=key, variable=self.service_var, style="Card.TRadiobutton",
                            command=self.update).grid(row=1 + i, column=0, sticky="w", pady=(t.pad_small, 0))
        self.server_var = tk.StringVar()
        self.server_entry = ttk.Entry(card, textvariable=self.server_var, style="Card.TEntry")
        self.server_entry.grid(row=4, column=0, sticky="ew", padx=(t.px(28), 0), pady=(t.pad_small, 0))
        ttk.Label(card, text="Адрес своего сервера, например https://gitlab.company.ru (на нём только вход токеном).",
                  style="Card.Small.Muted.TLabel", wraplength=t.px(520), justify="left").grid(
            row=5, column=0, sticky="w", padx=(t.px(28), 0))
        self.known_var = tk.StringVar()
        ttk.Label(card, textvariable=self.known_var, style="Card.Muted.TLabel", wraplength=t.px(540),
                  justify="left").grid(row=6, column=0, sticky="w", pady=(t.pad, 0))
        # Вход на этот сайт уже есть: продолжить им («Далее»), войти другим аккаунтом или выйти.
        self.known_box = ttk.Frame(card, style="CardInner.TFrame")
        self.known_box.grid(row=7, column=0, sticky="w", pady=(t.pad_small, 0))
        self.other_btn = ttk.Button(self.known_box, text="Войти другим аккаунтом", style="Card.TButton",
                                    command=self.login_other)
        self.other_btn.grid(row=0, column=0)
        self.logout_btn = ttk.Button(self.known_box, text="Выйти", style="Card.Ghost.TButton", command=self.logout_known)
        self.logout_btn.grid(row=0, column=1, padx=(t.pad_small, 0))
        self.buttons += [self.other_btn, self.logout_btn]
        return card

    def _build_login(self, parent) -> ttk.Frame:
        t = self.theme
        card = self._card(parent)
        self.device_box = ttk.Frame(card, style="CardInner.TFrame")
        self.device_box.grid(row=0, column=0, sticky="ew")
        self.device_box.columnconfigure(0, weight=1)
        ttk.Label(self.device_box, text="Войти через браузер (проще всего)", style="Card.Heading.TLabel").grid(
            row=0, column=0, sticky="w")
        ttk.Label(self.device_box, text="MKGA покажет короткий код. Откройте страницу сайта, введите код и подтвердите "
                                        "вход: пароль в MKGA вводить не нужно. Код подтверждается тем аккаунтом, под "
                                        "которым вы вошли на сайте в браузере: для другого аккаунта сначала смените "
                                        "его на сайте.", style="Card.Muted.TLabel",
                  wraplength=t.px(540), justify="left").grid(row=1, column=0, sticky="w")
        row = ttk.Frame(self.device_box, style="CardInner.TFrame")
        row.grid(row=2, column=0, sticky="w", pady=(t.pad_small, 0))
        self.device_btn = ttk.Button(row, text="Войти через браузер", style="Card.Primary.TButton",
                                     command=self.device_login)
        self.device_btn.grid(row=0, column=0)
        self.code_var = tk.StringVar()
        ttk.Label(row, textvariable=self.code_var, style="Card.Heading.TLabel", font=t.font_title).grid(
            row=0, column=1, padx=(t.pad, 0))
        self.open_code_btn = ttk.Button(row, text="Открыть страницу", style="Card.TButton", command=self.open_code_page)
        self.copy_code_btn = ttk.Button(row, text="Скопировать код", style="Card.Ghost.TButton", command=self.copy_code)
        self.wait_var = tk.StringVar()
        ttk.Label(self.device_box, textvariable=self.wait_var, style="Card.Small.Muted.TLabel").grid(
            row=3, column=0, sticky="w")
        ttk.Separator(card).grid(row=1, column=0, sticky="ew", pady=t.pad)
        ttk.Label(card, text="Войти токеном доступа", style="Card.Heading.TLabel").grid(row=2, column=0, sticky="w")
        self.token_hint = ttk.Label(card, style="Card.Muted.TLabel", wraplength=t.px(540), justify="left")
        self.token_hint.grid(row=3, column=0, sticky="w")
        self.token_page_btn = ttk.Button(card, text="Открыть страницу создания токена", style="Card.TButton",
                                         command=self.open_token_page)
        self.token_page_btn.grid(row=4, column=0, sticky="w", pady=(t.pad_small, 0))
        line = ttk.Frame(card, style="CardInner.TFrame")
        line.grid(row=5, column=0, sticky="ew", pady=(t.pad_small, 0))
        line.columnconfigure(0, weight=1)
        self.token_var = tk.StringVar()
        self.token_entry = ttk.Entry(line, textvariable=self.token_var, show="•", style="Card.TEntry")
        self.token_entry.grid(row=0, column=0, sticky="ew")
        self.token_entry.bind("<Return>", lambda _e: self.token_login())
        self.token_btn = ttk.Button(line, text="Проверить и войти", style="Card.Primary.TButton",
                                    command=self.token_login)
        self.token_btn.grid(row=0, column=1, padx=(t.pad_small, 0))
        ttk.Label(card, text="Токен хранится только в Диспетчере учётных данных Windows: не в файлах и не в журнале.",
                  style="Card.Small.Muted.TLabel", wraplength=t.px(540), justify="left").grid(
            row=6, column=0, sticky="w", pady=(t.pad_small, 0))
        self.buttons += [self.device_btn, self.token_btn, self.token_page_btn]
        return card

    def _build_repo(self, parent) -> ttk.Frame:
        t = self.theme
        card = self._card(parent)
        card.rowconfigure(3, weight=1)
        self.mode_var = tk.StringVar(value="new")
        self.repo_name_var = tk.StringVar()
        self.private_var = tk.BooleanVar(value=True)
        self.desc_var = tk.StringVar()
        self.url_var = tk.StringVar()
        ttk.Radiobutton(card, text="Создать новый репозиторий на сайте", value="new", variable=self.mode_var,
                        style="Card.TRadiobutton", command=self._mode_changed).grid(row=0, column=0, sticky="w")
        new = ttk.Frame(card, style="CardInner.TFrame")
        new.grid(row=1, column=0, sticky="ew", padx=(t.px(28), 0), pady=(t.pad_small // 2, 0))
        new.columnconfigure(1, weight=1)
        ttk.Label(new, text="Имя", style="Card.TLabel").grid(row=0, column=0, sticky="w")
        self.name_entry = ttk.Entry(new, textvariable=self.repo_name_var, style="Card.TEntry")
        self.name_entry.grid(row=0, column=1, sticky="ew", padx=(t.pad_small, 0))
        ttk.Label(new, text="Описание", style="Card.TLabel").grid(row=1, column=0, sticky="w", pady=(t.pad_small, 0))
        self.desc_entry = ttk.Entry(new, textvariable=self.desc_var, style="Card.TEntry")
        self.desc_entry.grid(row=1, column=1, sticky="ew", padx=(t.pad_small, 0), pady=(t.pad_small, 0))
        self.private_check = ttk.Checkbutton(new, text="Приватный: виден только вам и тем, кого вы пригласите",
                                             variable=self.private_var, style="Card.TCheckbutton")
        self.private_check.grid(row=2, column=0, columnspan=2, sticky="w", pady=(t.pad_small, 0))
        ttk.Radiobutton(card, text="Выбрать существующий", value="existing", variable=self.mode_var,
                        style="Card.TRadiobutton", command=self._mode_changed).grid(row=2, column=0, sticky="w",
                                                                                   pady=(t.pad_small, 0))
        box = self.repo_box = ttk.Frame(card, style="CardInner.TFrame")
        box.grid(row=3, column=0, sticky="nsew", padx=(t.px(28), 0), pady=(t.pad_small // 2, 0))
        ttk.Radiobutton(card, text="Вставить адрес репозитория", value="url", variable=self.mode_var,
                        style="Card.TRadiobutton", command=self._mode_changed).grid(row=4, column=0, sticky="w",
                                                                                   pady=(t.pad_small, 0))
        self.url_entry = ttk.Entry(card, textvariable=self.url_var, style="Card.TEntry")
        self.url_entry.grid(row=5, column=0, sticky="ew", padx=(t.px(28), 0), pady=(t.pad_small // 2, 0))
        box.columnconfigure(0, weight=1)
        box.rowconfigure(0, weight=1)
        self.repo_tree = ttk.Treeview(box, columns=("kind",), show="tree", selectmode="browse", height=4)
        self.repo_tree.column("#0", width=t.px(360), stretch=True)
        self.repo_tree.column("kind", width=t.px(100), stretch=False)
        self.repo_tree.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(box, orient="vertical", command=self.repo_tree.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self.repo_tree.configure(yscrollcommand=sb.set)
        self.repo_tree.bind("<<TreeviewSelect>>", lambda _e: self.update())
        self.account_var = tk.StringVar()
        ttk.Label(card, textvariable=self.account_var, style="Card.Small.Muted.TLabel").grid(
            row=6, column=0, sticky="w", pady=(t.pad_small, 0))
        return card

    # --- шаги -----------------------------------------------------------------------------------
    def show_step(self, step: int) -> None:
        self.step = step
        for i, frame in enumerate(self.frames):
            if i == step:
                frame.grid(row=0, column=0, sticky="nsew")
            else:
                frame.grid_remove()
        titles = ("Шаг 1. Сервис", "Шаг 2. Вход", "Шаг 3. Репозиторий на сайте")
        self.title_var.set(titles[step])
        if step == 1:
            self._prepare_login()
        if step == 2:
            self._prepare_repo()
        self.update()

    def update(self) -> None:
        busy = bool(self.win._busy)
        server = self.service_var.get() == "server"
        self.server_entry.state(["!disabled"] if server else ["disabled"])
        known = None
        if self.step == 0:
            known = None if self.force_login else self._known_account()
            self.known_var.set(f"Вы уже вошли как {known.login}: продолжите этим аккаунтом, войдите другим или выйдите."
                               if known else "")
            if known is not None:
                self.known_box.grid()
            else:
                self.known_box.grid_remove()
        _enable(self.back_btn, self.step > 0 and not busy)
        if self.step != 1:
            self.next_btn.grid()
        if self.step == 0:
            self.next_btn.configure(text=f"Продолжить как {known.login}" if known else "Далее")
            _enable(self.next_btn, not busy and (not server or bool(self.server_var.get().strip())))
        elif self.step == 1:
            self.next_btn.grid_remove()             # вход сам ведёт дальше
            _enable(self.next_btn, False)
            _enable(self.token_btn, not busy and bool(self.token_var.get().strip()))
            _enable(self.device_btn, not busy)
        else:
            self.next_btn.configure(text="Подключить и отправить")
            mode = self.mode_var.get()
            ok = {"new": bool(self.repo_name_var.get().strip()), "existing": bool(self.repo_tree.selection()),
                  "url": bool(self.url_var.get().strip())}[mode]
            _enable(self.next_btn, ok and not busy)
            for w in (self.name_entry, self.desc_entry, self.private_check):
                w.state(["!disabled"] if mode == "new" else ["disabled"])
            self.url_entry.state(["!disabled"] if mode == "url" else ["disabled"])
            if mode == "existing":
                self.repo_box.grid()
            else:
                self.repo_box.grid_remove()

    def web_url(self) -> str:
        key = self.service_var.get()
        if key == "server":
            return normalize_web_url(self.server_var.get())
        return dict((k, u) for k, _t, u in SERVICES)[key]

    def kind(self) -> str:
        return GITHUB if self.service_var.get() == "github" else GITLAB

    def _known_account(self) -> Account | None:
        try:
            host = self.web_url().split("://", 1)[1]
            found = self.win.credentials.load(host)
        except (RemoteError, CredentialError, IndexError):
            return None
        return found[0] if found else None

    def login_other(self) -> None:
        """«Войти другим аккаунтом»: шаг входа заново, прежний вход остаётся в «Учётных записях»."""
        self.force_login = True
        self.next()

    def logout_known(self) -> None:
        """«Выйти» из аккаунта, под которым уже вошли на этот сайт."""
        known = self._known_account()
        if known is not None and self.win.logout_account(known, parent=self.top):
            self.update()

    def back(self) -> None:
        self.win.cancel()
        if self.step == 2 and self._known_account() is not None:
            self.show_step(0)                    # вход уже был: шаг входа пропускался
        else:
            self.show_step(max(0, self.step - 1))

    def next(self) -> None:
        if self.step == 0:
            try:
                self.provider = self.win.make_provider(self.kind(), self.web_url(), None)
            except RemoteError as e:
                self.win.log(str(e), tag="error")
                return
            known = None if self.force_login else self._known_account()
            if known is not None and not self.login_only:
                self.account = known
                self.show_step(2)
            elif known is not None and self.login_only:
                self.account = known
                self._finish_login(known)
            else:
                self.show_step(1)
        elif self.step == 2:
            self.connect()

    # --- вход -----------------------------------------------------------------------------------
    def _prepare_login(self) -> None:
        p = self.provider
        if p.device_flow_available:
            self.device_box.grid()
        else:
            self.device_box.grid_remove()
        need = "repo" if p.kind == GITHUB else "api, read_user, write_repository"
        self.token_hint.configure(text=f"Создайте токен на сайте {p.host} с правами «{need}» (кнопка ниже откроет "
                                       "страницу с уже отмеченными правами) под тем аккаунтом, которым хотите "
                                       "работать, скопируйте его и вставьте сюда.")
        self.code_var.set("")
        self.wait_var.set("")
        self.open_code_btn.grid_remove()
        self.copy_code_btn.grid_remove()

    def open_token_page(self) -> None:
        self.win.open_url(self.provider.token_page_url())

    def device_login(self) -> None:
        provider = self.provider
        self._code = None

        def work(ctx: ModContext) -> None:
            code = provider.start_device_login()
            self.win.post(self._k_code, code)
            secret = provider.wait_device_login(code, cancel=self.win.cancelled)
            self._save_login(provider, secret, "device")

        self.win.run_network(work, "Вход через браузер")

    def _on_code(self, code) -> None:
        self._code = code
        self.code_var.set(code.user_code)
        self.wait_var.set(f"Откройте {code.verification_uri}, введите код и подтвердите. Ждём подтверждения…")
        self.open_code_btn.grid(row=0, column=2, padx=(self.theme.pad, 0))
        self.copy_code_btn.grid(row=0, column=3, padx=(self.theme.pad_small, 0))
        self.win.open_url(code.verification_uri_complete or code.verification_uri)

    def open_code_page(self) -> None:
        if self._code is not None:
            self.win.open_url(self._code.verification_uri_complete or self._code.verification_uri)

    def copy_code(self) -> None:
        if self._code is not None:
            self.top.clipboard_clear()
            self.top.clipboard_append(self._code.user_code)

    def token_login(self) -> None:
        token = self.token_var.get().strip()
        if not token or self.win._busy:
            return
        provider = self.provider

        def work(ctx: ModContext) -> None:
            secret = Secret(token=token)
            self._save_login(provider, secret, "token")

        self.win.run_network(work, "Проверка токена")

    def _save_login(self, provider, secret: Secret, method: str) -> None:
        """Рабочий поток: логин по токену, запись в Диспетчер учётных данных."""
        provider.token = secret.token
        login = provider.whoami()
        account = provider.account(login, method)
        self.win.credentials.save(account, secret)
        self.win.log(f"Вход выполнен: {account.title}. Токен сохранён в Диспетчере учётных данных Windows.", tag="ok")
        self.win.post(self._k_login, account)

    def _on_login(self, account: Account) -> None:
        self.token_var.set("")
        self.account = account
        self._finish_login(account)

    def _finish_login(self, account: Account) -> None:
        if self.login_only:
            if self.on_login is not None:
                self.on_login(account)
            self.close()
        else:
            self.show_step(2)

    # --- репозиторий ------------------------------------------------------------------------------
    def _prepare_repo(self) -> None:
        folder = self.win.folder
        if not self.repo_name_var.get() and folder is not None:
            self.repo_name_var.set(repo_slug(folder.name))
        if self.account is not None:
            self.account_var.set(f"Вход: {self.account.title}")

    def _mode_changed(self) -> None:
        if self.mode_var.get() == "existing" and not self.repos:
            self.load_repos()
        self.update()

    def _provider_with_token(self):
        found = self.win.credentials.load(self.provider.host, self.account.login if self.account else None)
        if found is None:
            raise RemoteError("Вход не выполнен: вернитесь на шаг входа")
        return self.win.provider_for_account(*found)

    def load_repos(self) -> None:
        def work(ctx: ModContext) -> None:
            self.win.post(self._k_repos, self._provider_with_token().list_repos())

        self.win.run_network(work, "Список репозиториев")

    def _on_repos(self, repos: list) -> None:
        self.repos = repos
        tree = self.repo_tree
        tree.delete(*tree.get_children())
        for i, info in enumerate(repos):
            tree.insert("", "end", iid=f"r{i}", text=info.path, values=("приватный" if info.private else "открытый",))
        if not repos:
            tree.insert("", "end", iid="none", text="Репозиториев нет", tags=("muted",))
        self.update()

    def connect(self) -> None:
        mode = self.mode_var.get()
        name, private, desc = self.repo_name_var.get().strip(), self.private_var.get(), self.desc_var.get().strip()
        chosen = None
        if mode == "existing":
            sel = self.repo_tree.selection()
            if not sel or not sel[0].startswith("r"):
                return
            chosen = self.repos[int(sel[0][1:])]
        url_text = self.url_var.get().strip()
        win = self.win

        def work(ctx: ModContext) -> None:
            repo = win.repo()
            sync = Sync(repo)
            if mode == "new":
                info = self._provider_with_token().create_repo(name, private=private, description=desc)
                ctx.log(f"Создан репозиторий {info.path} ({'приватный' if info.private else 'открытый'}): "
                        f"{info.web_url}", tag="ok")
                url = info.clone_url
            elif mode == "existing":
                url = chosen.clone_url
            else:
                url = url_text
            clean = sync.set_remote(url)
            ctx.log(f"Сервер подключён: {clean}", tag="ok")
            if mode != "new":
                sync.fetch(on_line=win.progress_line, cancel=win.cancelled)
                if sync._try("rev-parse", "--verify", f"refs/remotes/origin/{sync.branch()}") is not None:
                    ctx.log("На сервере уже есть версии этой ветки: нажмите «Получить», затем «Отправить».")
                    win.post(self._k_done)
                    return
            if sync.head() is None:
                ctx.log("Фиксаций ещё нет: зафиксируйте первую версию и нажмите «Отправить».")
            else:
                win.push_work(ctx, sync)
            win.post(self._k_done)

        win.run_network(work, "Подключение сервера")

    def _on_done(self) -> None:
        self.close()
        self.win.refresh()


# =========================== получить проект с сайта =================================================================
class CloneDialog(Dialog):
    """«Получить проект с сайта»: адрес или список своих репозиториев, новая или пустая папка назначения."""

    def __init__(self, win, ask_folder=None):
        super().__init__(win, "Получить проект с сайта", (640, 540))
        self._ask_folder = ask_folder or filedialog.askdirectory
        self.repos: list = []
        self._k_repos = self.handler("repos", self._on_repos)
        self._k_done = self.handler("cloned", self._on_cloned)
        self._build()
        self.update()
        self.fit()

    def _build(self) -> None:
        t = self.theme
        page = self.page
        page.columnconfigure(0, weight=1)
        page.rowconfigure(1, weight=1)
        ttk.Label(page, text="Получить проект с сайта", style="Title.TLabel").grid(row=0, column=0, sticky="w")
        card = t.card(page, padding=t.pad)
        card.grid(row=1, column=0, sticky="nsew", pady=(t.pad_small, 0))
        card.columnconfigure(0, weight=1)
        card.rowconfigure(3, weight=1)
        ttk.Label(card, text="Адрес проекта", style="Card.Heading.TLabel").grid(row=0, column=0, sticky="w")
        self.url_var = tk.StringVar()
        self.url_var.trace_add("write", lambda *_a: self._url_changed())
        ttk.Entry(card, textvariable=self.url_var, style="Card.TEntry").grid(row=1, column=0, sticky="ew")
        line = ttk.Frame(card, style="CardInner.TFrame")
        line.grid(row=2, column=0, sticky="ew", pady=(t.pad_small, 0))
        line.columnconfigure(0, weight=1)
        self.account_var = tk.StringVar()
        self.account_box = ttk.Combobox(line, textvariable=self.account_var, state="readonly", style="Card.TCombobox")
        self.account_box.grid(row=0, column=0, sticky="ew")
        self.list_btn = ttk.Button(line, text="Мои репозитории", style="Card.TButton", command=self.load_repos)
        self.list_btn.grid(row=0, column=1, padx=(t.pad_small, 0))
        self.login_btn = ttk.Button(line, text="Войти…", style="Card.Ghost.TButton", command=self.login)
        self.login_btn.grid(row=0, column=2, padx=(t.pad_small, 0))
        box = ttk.Frame(card, style="CardInner.TFrame")
        box.grid(row=3, column=0, sticky="nsew", pady=(t.pad_small, 0))
        box.columnconfigure(0, weight=1)
        box.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(box, columns=("kind",), show="tree", selectmode="browse", height=4)
        self.tree.column("#0", width=t.px(380), stretch=True)
        self.tree.column("kind", width=t.px(100), stretch=False)
        self.tree.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(box, orient="vertical", command=self.tree.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._picked())
        ttk.Label(card, text="Куда положить", style="Card.Heading.TLabel").grid(row=4, column=0, sticky="w",
                                                                              pady=(t.pad, 0))
        dest = ttk.Frame(card, style="CardInner.TFrame")
        dest.grid(row=5, column=0, sticky="ew")
        dest.columnconfigure(0, weight=1)
        self.parent_var = tk.StringVar(value=str(self.win.folder.parent if self.win.folder else Path.home()))
        ttk.Entry(dest, textvariable=self.parent_var, style="Card.TEntry").grid(row=0, column=0, sticky="ew")
        self.browse_btn = ttk.Button(dest, text="Обзор…", style="Card.TButton", command=self.browse)
        self.browse_btn.grid(row=0, column=1, padx=(t.pad_small, 0))
        name_row = ttk.Frame(card, style="CardInner.TFrame")
        name_row.grid(row=6, column=0, sticky="ew", pady=(t.pad_small, 0))
        name_row.columnconfigure(1, weight=1)
        ttk.Label(name_row, text="Новая папка", style="Card.TLabel").grid(row=0, column=0, sticky="w")
        self.name_var = tk.StringVar()
        self.name_var.trace_add("write", lambda *_a: self.update())
        ttk.Entry(name_row, textvariable=self.name_var, style="Card.TEntry").grid(row=0, column=1, sticky="ew",
                                                                                 padx=(t.pad_small, 0))
        ttk.Label(card, text="Папка должна быть новой или пустой: существующие файлы не трогаются.",
                  style="Card.Small.Muted.TLabel").grid(row=7, column=0, sticky="w", pady=(t.pad_small, 0))
        bar = self.bar(page)
        bar.grid(row=2, column=0, sticky="ew")
        ttk.Button(bar, text="Закрыть", style="Ghost.TButton", command=self.close).grid(row=0, column=1,
                                                                                       padx=(0, t.pad_small))
        self.clone_btn = ttk.Button(bar, text="Получить проект", style="Primary.TButton", command=self.clone)
        self.clone_btn.grid(row=0, column=2)
        self.buttons += [self.list_btn, self.login_btn, self.browse_btn, self.clone_btn]
        self._fill_accounts()

    def _fill_accounts(self, select: Account | None = None) -> None:
        try:
            self.accounts = self.win.credentials.accounts()
        except CredentialError as e:
            self.accounts = []
            self.win.log(str(e), tag="error")
        titles = [a.title for a in self.accounts]
        self.account_box.configure(values=titles)
        if select is not None and select.title in titles:
            self.account_var.set(select.title)
        elif titles and not self.account_var.get():
            self.account_var.set(titles[0])
        elif not titles:
            self.account_var.set("Войдите, чтобы выбрать из своих репозиториев")
        self.update()

    def update(self) -> None:
        busy = bool(self.win._busy)
        _enable(self.list_btn, not busy and bool(self.accounts))
        _enable(self.clone_btn, not busy and bool(self.url_var.get().strip()) and bool(self.name_var.get().strip()))

    def _url_changed(self) -> None:
        try:
            ref = parse_remote_url(self.url_var.get())
            self.name_var.set(PurePosixPath(ref.path).name)
        except RemoteError:
            pass
        self.update()

    def login(self) -> None:
        ConnectDialog(self.win, login_only=True, force_login=True, on_login=lambda account: self._fill_accounts(account))

    def _account(self) -> Account | None:
        return next((a for a in self.accounts if a.title == self.account_var.get()), None)

    def load_repos(self) -> None:
        account = self._account()
        if account is None:
            return

        def work(ctx: ModContext) -> None:
            found = self.win.credentials.load(account.host, account.login)
            if found is None:
                raise RemoteError("Вход не найден: войдите заново")
            self.win.post(self._k_repos, self.win.provider_for_account(*found).list_repos())

        self.win.run_network(work, "Список репозиториев")

    def _on_repos(self, repos: list) -> None:
        self.repos = repos
        self.tree.delete(*self.tree.get_children())
        for i, info in enumerate(repos):
            self.tree.insert("", "end", iid=f"r{i}", text=info.path, values=("приватный" if info.private else "открытый",))

    def _picked(self) -> None:
        sel = self.tree.selection()
        if sel and sel[0].startswith("r"):
            self.url_var.set(self.repos[int(sel[0][1:])].clone_url)

    def browse(self) -> None:
        chosen = self._ask_folder(parent=self.top, title="Куда положить проект", initialdir=self.parent_var.get(),
                                  mustexist=True)
        if chosen:
            self.parent_var.set(chosen)

    def clone(self) -> None:
        url = self.url_var.get().strip()
        target = Path(self.parent_var.get().strip()) / self.name_var.get().strip()
        win = self.win

        def work(ctx: ModContext) -> None:
            git = win.ensure_git_path()
            repo = Sync.clone(url, target, git=git, on_line=win.progress_line, cancel=win.cancelled)
            repo.init(store=ctx.store())
            ctx.log(f"Проект получен: {target}", tag="ok")
            win.post(self._k_done, target)

        win.run_network(work, "Получение проекта")

    def _on_cloned(self, target: Path) -> None:
        self.close()
        self.win.set_folder(target)


# =========================== учётные записи ==========================================================================
class AccountsDialog(Dialog):
    """Учётные записи: список входов и «Выйти» (токен удаляется из Диспетчера учётных данных)."""

    def __init__(self, win):
        super().__init__(win, "Учётные записи", (560, 360))
        t = self.theme
        page = self.page
        page.columnconfigure(0, weight=1)
        page.rowconfigure(1, weight=1)
        ttk.Label(page, text="Учётные записи GitHub и GitLab", style="Title.TLabel").grid(row=0, column=0, sticky="w")
        card = t.card(page, padding=t.pad_small)
        card.grid(row=1, column=0, sticky="nsew", pady=(t.pad_small, 0))
        card.columnconfigure(0, weight=1)
        card.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(card, columns=("method",), show="tree", selectmode="browse", height=4)
        self.tree.column("#0", width=t.px(340), stretch=True)
        self.tree.column("method", width=t.px(150), stretch=False)
        self.tree.grid(row=0, column=0, sticky="nsew")
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self.update())
        bar = self.bar(page)
        bar.grid(row=2, column=0, sticky="ew")
        self.login_btn = ttk.Button(bar, text="Войти…", style="Ghost.TButton", command=self.login)
        self.login_btn.grid(row=0, column=1, padx=(0, t.pad_small))
        self.logout_btn = ttk.Button(bar, text="Выйти", style="TButton", command=self.logout)
        self.logout_btn.grid(row=0, column=2, padx=(0, t.pad_small))
        ttk.Button(bar, text="Закрыть", style="Primary.TButton", command=self.close).grid(row=0, column=3)
        self.buttons += [self.login_btn, self.logout_btn]
        self.reload()
        self.fit()

    def reload(self) -> None:
        self.tree.delete(*self.tree.get_children())
        try:
            self.accounts = self.win.credentials.accounts()
        except CredentialError as e:
            self.accounts = []
            self.win.log(str(e), tag="error")
        for i, a in enumerate(self.accounts):
            self.tree.insert("", "end", iid=f"a{i}", text=a.title,
                             values=("вход через браузер" if a.method == "device" else "токен",))
        if not self.accounts:
            self.tree.insert("", "end", iid="none", text="Входов нет")
        self.update()

    def update(self) -> None:
        sel = self.tree.selection()
        _enable(self.logout_btn, bool(sel) and sel[0].startswith("a") and not self.win._busy)

    def login(self) -> None:
        ConnectDialog(self.win, login_only=True, force_login=True, on_login=lambda _a: self.reload())

    def logout(self) -> None:
        sel = self.tree.selection()
        if not sel or not sel[0].startswith("a"):
            return
        if self.win.logout_account(self.accounts[int(sel[0][1:])], parent=self.top):
            self.reload()


# =========================== новый запрос на слияние =================================================================
class PullRequestDialog(Dialog):
    """Новый запрос на слияние из текущей ветки (ветка сначала отправляется на сервер)."""

    def __init__(self, win, branch: str, targets: list[str], default_title: str = ""):
        super().__init__(win, "Новый запрос на слияние", (600, 440))
        t = self.theme
        self.branch = branch
        self._k_done = self.handler("pr", self._on_done)
        page = self.page
        page.columnconfigure(0, weight=1)
        page.rowconfigure(1, weight=1)
        ttk.Label(page, text="Новый запрос на слияние", style="Title.TLabel").grid(row=0, column=0, sticky="w")
        card = t.card(page, padding=t.pad)
        card.grid(row=1, column=0, sticky="nsew", pady=(t.pad_small, 0))
        card.columnconfigure(1, weight=1)
        card.rowconfigure(3, weight=1)
        ttk.Label(card, text="Из ветки", style="Card.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(card, text=branch, style="Card.Heading.TLabel").grid(row=0, column=1, sticky="w",
                                                                       padx=(t.pad_small, 0))
        ttk.Label(card, text="В ветку", style="Card.TLabel").grid(row=1, column=0, sticky="w", pady=(t.pad_small, 0))
        self.target_var = tk.StringVar(value=targets[0] if targets else "main")
        ttk.Combobox(card, textvariable=self.target_var, values=targets, style="Card.TCombobox").grid(
            row=1, column=1, sticky="ew", padx=(t.pad_small, 0), pady=(t.pad_small, 0))
        ttk.Label(card, text="Название", style="Card.TLabel").grid(row=2, column=0, sticky="w", pady=(t.pad_small, 0))
        self.title_var = tk.StringVar(value=default_title)
        self.title_var.trace_add("write", lambda *_a: self.update())
        ttk.Entry(card, textvariable=self.title_var, style="Card.TEntry").grid(
            row=2, column=1, sticky="ew", padx=(t.pad_small, 0), pady=(t.pad_small, 0))
        ttk.Label(card, text="Описание", style="Card.TLabel").grid(row=3, column=0, sticky="nw", pady=(t.pad_small, 0))
        p = t.palette
        self.body = tk.Text(card, height=4, width=40, wrap="word", font=t.font_small, relief="flat", borderwidth=1,
                            background=p.surface, foreground=p.text, insertbackground=p.text,
                            highlightthickness=1, highlightbackground=p.border_strong, highlightcolor=p.accent)
        self.body.grid(row=3, column=1, sticky="nsew", padx=(t.pad_small, 0), pady=(t.pad_small, 0))
        ttk.Label(card, text="Перед созданием ветка отправляется на сервер (как кнопкой «Отправить»).",
                  style="Card.Small.Muted.TLabel").grid(row=4, column=0, columnspan=2, sticky="w",
                                                        pady=(t.pad_small, 0))
        bar = self.bar(page)
        bar.grid(row=2, column=0, sticky="ew")
        ttk.Button(bar, text="Закрыть", style="Ghost.TButton", command=self.close).grid(row=0, column=1,
                                                                                       padx=(0, t.pad_small))
        self.create_btn = ttk.Button(bar, text="Создать запрос", style="Primary.TButton", command=self.create)
        self.create_btn.grid(row=0, column=2)
        self.buttons.append(self.create_btn)
        self.update()
        self.fit()

    def update(self) -> None:
        _enable(self.create_btn, bool(self.title_var.get().strip()) and not self.win._busy)

    def create(self) -> None:
        title, body, target = self.title_var.get().strip(), self.body.get("1.0", "end").strip(), self.target_var.get()
        win, branch = self.win, self.branch

        def work(ctx: ModContext) -> None:
            sync = Sync(win.repo())
            provider, ref = win.server_provider(sync)
            win.push_work(ctx, sync)
            pr = provider.create_pull_request(ref.path, branch, target, title, body)
            ctx.log(f"Создан запрос на слияние №{pr.number}: {pr.web_url}", tag="ok")
            win.post(self._k_done, pr)

        win.run_network(work, "Новый запрос на слияние")

    def _on_done(self, pr) -> None:
        self.close()
        self.win.load_requests()


# =========================== конфликты ===============================================================================
TABS = (("summary", "Сводка"), ("recipe", "Рецепт"), ("images", "Картинки"))
IMAGE_BOX = 260


class ConflictsDialog(Dialog):
    """Выбор версий при конфликте: у каждой детали сводки, рецепт и картинки обеих версий; «Готово» пишет выбранное
    одной сессией отката и фиксирует слияние; «Отменить слияние» возвращает файлы, как были до получения."""

    def __init__(self, win, items: list, label: str):
        super().__init__(win, "Выбор версий", (1040, 640))
        self.items = items
        self.label = label
        self.choices: dict[str, str] = {}
        self.selected = None
        self.tab = "summary"
        self.cache: dict[tuple[str, str], tuple] = {}
        self._k_diff = self.handler("diff", self._on_diff)
        self._k_done = self.handler("resolved", self._on_resolved)
        self._build()
        self._fill()
        self.fit()

    def _build(self) -> None:
        t, p = self.theme, self.theme.palette
        page = self.page
        page.columnconfigure(0, weight=1)
        page.rowconfigure(2, weight=1)
        ttk.Label(page, text="Изменено и у вас, и в пришедшей версии", style="Title.TLabel").grid(row=0, column=0,
                                                                                                sticky="w")
        ttk.Label(page, text=f"Для каждого файла выберите, что оставить: вашу версию, пришедшую ({self.label}) или "
                             "обе (пришедшая ляжет рядом с пометкой в имени). Заменённое попадает в журнал отката.",
                  style="Muted.TLabel", wraplength=t.px(980), justify="left").grid(row=1, column=0, sticky="w")
        body = ttk.Frame(page)
        body.grid(row=2, column=0, sticky="nsew", pady=(t.pad_small, 0))
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)
        left = t.card(body, padding=t.pad_small)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, t.pad))
        left.columnconfigure(0, weight=1)
        left.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(left, columns=("choice",), show="tree", selectmode="browse", height=6)
        self.tree.column("#0", width=t.px(220), stretch=True)
        self.tree.column("choice", width=t.px(120), stretch=False)
        self.tree.grid(row=0, column=0, sticky="nsew")
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._on_select())
        right = ttk.Frame(body)
        right.grid(row=0, column=1, sticky="nsew")
        right.columnconfigure(0, weight=1)
        right.rowconfigure(2, weight=1)
        tabs = ttk.Frame(right)
        tabs.grid(row=0, column=0, sticky="w")
        self.tab_btns = {}
        for i, (key, text) in enumerate(TABS):
            b = ttk.Button(tabs, text=text, style="Nav.TButton", command=lambda k=key: self.show_tab(k))
            b.grid(row=0, column=i, padx=(0, t.pad_small))
            self.tab_btns[key] = b
        self.choice_var = tk.StringVar()
        choice_row = ttk.Frame(right)
        choice_row.grid(row=1, column=0, sticky="w", pady=(t.pad_small, t.pad_small))
        self.radios = {}
        for i, key in enumerate((MINE, THEIRS, BOTH)):
            text = {MINE: "Оставить мою", THEIRS: f"Взять пришедшую ({self.label})", BOTH: "Сохранить обе"}[key]
            r = ttk.Radiobutton(choice_row, text=text, value=key, variable=self.choice_var,
                                command=self._choose)
            r.grid(row=0, column=i, padx=(0, t.pad))
            self.radios[key] = r
        card = t.card(right, padding=t.pad_small)
        card.grid(row=2, column=0, sticky="nsew")
        card.columnconfigure(0, weight=1)
        card.rowconfigure(0, weight=1)
        self.text = tk.Text(card, wrap="none", state="disabled", height=8, width=50, font=t.font_mono, relief="flat",
                            borderwidth=0, background=p.surface, foreground=p.text, highlightthickness=0,
                            padx=t.px(8), pady=t.px(6))
        self.text.grid(row=0, column=0, sticky="nsew")
        self.text.tag_configure("add", foreground=p.ok)
        self.text.tag_configure("del", foreground=p.error)
        self.images = ttk.Frame(card, style="CardInner.TFrame")
        self.images.columnconfigure((0, 1), weight=1, uniform="img")
        self.images.rowconfigure(1, weight=1)
        self.captions, self.pictures = [], []
        for col in (0, 1):
            cap = ttk.Label(self.images, style="Card.Heading.TLabel")
            cap.grid(row=0, column=col, sticky="w", padx=t.pad_small)
            img = ttk.Label(self.images, style="Card.Muted.TLabel", anchor="center", wraplength=t.px(IMAGE_BOX))
            img.grid(row=1, column=col, sticky="nsew", padx=t.pad_small)
            self.captions.append(cap)
            self.pictures.append(img)
        bar = self.bar(page)
        bar.grid(row=3, column=0, sticky="ew")
        self.count_var = tk.StringVar()
        ttk.Label(bar, textvariable=self.count_var, style="Muted.TLabel").grid(row=0, column=0, sticky="w")
        self.abort_btn = ttk.Button(bar, text="Отменить слияние", style="Ghost.TButton", command=self.abort)
        self.abort_btn.grid(row=0, column=1, padx=(0, t.pad_small))
        self.done_btn = ttk.Button(bar, text="Готово", style="Primary.TButton", command=self.done)
        self.done_btn.grid(row=0, column=2)
        self.buttons += [self.abort_btn, self.done_btn]
        self.top.protocol("WM_DELETE_WINDOW", self._on_close_request)

    def _fill(self) -> None:
        for i, item in enumerate(self.items):
            mark = self.win.lock_suffix(item.path) if hasattr(self.win, "lock_suffix") else ""
            self.tree.insert("", "end", iid=f"c{i}", text=item.path + mark, values=("выберите",))
        if self.items:
            self.tree.selection_set("c0")
        self._highlight()
        self.update()

    def update(self) -> None:
        busy = bool(self.win._busy)
        chosen = sum(1 for i in self.items if i.path in self.choices)
        self.count_var.set(f"Выбрано: {chosen} из {len(self.items)}")
        _enable(self.done_btn, chosen == len(self.items) and not busy)
        _enable(self.abort_btn, not busy)
        item = self.selected
        for key, r in self.radios.items():
            r.state(["!disabled"] if item is not None and key in item.choices and not busy else ["disabled"])

    def _on_select(self) -> None:
        sel = self.tree.selection()
        self.selected = self.items[int(sel[0][1:])] if sel else None
        self.choice_var.set(self.choices.get(self.selected.path, "") if self.selected else "")
        self.update()
        self._request()

    def choose(self, path: str, choice: str) -> None:
        """Выбор для файла (кнопкой или из теста)."""
        self.choices[path] = choice
        idx = next(i for i, it in enumerate(self.items) if it.path == path)
        self.tree.set(f"c{idx}", "choice", CHOICE_WORDS[choice])
        if self.selected is not None and self.selected.path == path:
            self.choice_var.set(choice)
        self.update()

    def _choose(self) -> None:
        if self.selected is not None and self.choice_var.get():
            self.choose(self.selected.path, self.choice_var.get())

    def show_tab(self, key: str) -> None:
        self.tab = key
        self._highlight()
        self._request()

    def _highlight(self) -> None:
        for key, b in self.tab_btns.items():
            b.configure(style="NavActive.TButton" if key == self.tab else "Nav.TButton")

    def _request(self) -> None:
        item, tab = self.selected, self.tab
        if item is None:
            return
        cached = self.cache.get((item.path, tab))
        if cached is not None:
            self._show(cached)
            return
        self._show(("text", "Считаю…"))
        win = self.win
        file_item = view.conflict_item(item.path)

        def work(ctx: ModContext) -> None:
            repo = win.repo()
            try:
                if tab == "recipe":
                    payload = ("text", view.recipe_text(repo, file_item))
                elif tab == "summary":
                    kompas = win.kompas_or_none(ctx) if file_item.is_part else None
                    payload = ("text", view.summary_text(repo, file_item, kompas, win.work_dir()))
                elif not file_item.is_part:
                    payload = ("text", "Картинки есть только у деталей (.m3d).")
                else:
                    kompas = win.kompas_or_none(ctx)
                    payload = (("text", "КОМПАС не подключён: картинки версий снимает КОМПАС.") if kompas is None
                               else ("images", *view.version_images(repo, file_item, kompas, win.work_dir())))
            except (VcsError, KompasError, OSError, ValueError) as e:
                payload = ("text", f"Не получено: {e}")
            win.post(self._k_diff, item.path, tab, payload)

        win._run(work, "Сравнение версий")

    def _on_diff(self, path: str, tab: str, payload: tuple) -> None:
        self.cache[(path, tab)] = payload
        if self.selected is not None and self.selected.path == path and self.tab == tab:
            self._show(payload)

    def _show(self, payload: tuple) -> None:
        if payload[0] == "text":
            self.images.grid_remove()
            self.text.grid()
            self.text.configure(state="normal")
            self.text.delete("1.0", "end")
            for line in self._sides(payload[1]).splitlines():
                tag = "add" if line.lstrip().startswith("+") else "del" if line.lstrip().startswith(("−", "-")) else ""
                self.text.insert("end", line + "\n", tag or ())
            self.text.configure(state="disabled")
            return
        self.text.grid_remove()
        self.photos.clear()
        for col, (data, title) in enumerate(((payload[1], "Моя версия"), (payload[2], f"Пришедшая ({self.label})"))):
            self.captions[col].configure(text=title)
            label = self.pictures[col]
            if data is None:
                label.configure(image="", text="Файла на этой стороне нет")
                continue
            photo = self._photo(data)
            if photo is None:
                label.configure(image="", text="Картинку не удалось показать")
                continue
            self.photos.append(photo)
            label.configure(image=photo, text="")
        self.images.grid(row=0, column=0, sticky="nsew")

    def _sides(self, text: str) -> str:
        """Подписи сторон сводки: «было» здесь это моя версия, «стало» пришедшая."""
        out = []
        for line in text.splitlines():
            if line.startswith("Было:"):
                line = "Моя:       " + line[len("Было:"):].lstrip()
            elif line.startswith("Стало:"):
                line = "Пришедшая: " + line[len("Стало:"):].lstrip()
            out.append(line)
        return "\n".join(out)

    def _photo(self, data: bytes):
        from mkga.ui.confirm_window import subsample_factor
        try:
            photo = tk.PhotoImage(master=self.top, data=base64.b64encode(data).decode("ascii"))
        except tk.TclError:
            return None
        factor = subsample_factor(photo.width(), photo.height(), self.theme.px(IMAGE_BOX))
        return photo.subsample(factor) if factor > 1 else photo

    def done(self) -> None:
        choices = dict(self.choices)
        win = self.win

        def work(ctx: ModContext) -> None:
            sync = Sync(win.repo())
            commit = sync.resolve_conflicts(choices, ctx.store(), is_open=win.is_open_fn(ctx), label=self.label)
            words = ", ".join(f"{p}: {CHOICE_WORDS[c]}" for p, c in sorted(choices.items()))
            ctx.log(f"Слияние зафиксировано ({commit[:7]}): {words}. Заменённые файлы в журнале отката (хаб, "
                    "«История изменений»).", tag="ok")
            win.post(self._k_done)

        win._run(win.guard(work), "Запись выбранных версий")

    def abort(self) -> None:
        if not messagebox.askyesno("Отменить слияние", "Отменить слияние? Файлы вернутся к виду до получения, "
                                   "пришедшие изменения останутся только на сервере (их можно получить позже).",
                                   parent=self.top):
            return
        win = self.win

        def work(ctx: ModContext) -> None:
            Sync(win.repo()).abort_merge(ctx.store())
            ctx.log("Слияние отменено: файлы как до получения.", tag="ok")
            win.post(self._k_done)

        win._run(win.guard(work), "Отмена слияния")

    def _on_resolved(self) -> None:
        self.close()
        self.win.refresh()

    def _on_close_request(self) -> None:
        self.win.log("Слияние не закончено: выберите версии («Выбрать версии…» в шапке) или отмените слияние.",
                      tag="muted")
        self.close()


def ask_text(win, title: str, prompt: str, initial: str = "", on_ok=None) -> "TextDialog":
    """Маленькое окно с одним полем (имя ветки)."""
    return TextDialog(win, title, prompt, initial, on_ok)


class TextDialog(Dialog):
    def __init__(self, win, title: str, prompt: str, initial: str, on_ok):
        super().__init__(win, title, (460, 200))
        t = self.theme
        self.on_ok = on_ok
        self.page.columnconfigure(0, weight=1)
        ttk.Label(self.page, text=prompt, style="Heading.TLabel", wraplength=t.px(420), justify="left").grid(
            row=0, column=0, sticky="w")
        self.var = tk.StringVar(value=initial)
        self.var.trace_add("write", lambda *_a: self.update())
        entry = ttk.Entry(self.page, textvariable=self.var)
        entry.grid(row=1, column=0, sticky="ew", pady=(t.pad_small, 0))
        entry.bind("<Return>", lambda _e: self.ok())
        entry.focus_set()
        bar = self.bar(self.page)
        bar.grid(row=2, column=0, sticky="ew")
        ttk.Button(bar, text="Отмена", style="Ghost.TButton", command=self.close).grid(row=0, column=1,
                                                                                      padx=(0, t.pad_small))
        self.ok_btn = ttk.Button(bar, text="Создать", style="Primary.TButton", command=self.ok)
        self.ok_btn.grid(row=0, column=2)
        self.update()
        self.fit()

    def update(self) -> None:
        _enable(self.ok_btn, bool(self.var.get().strip()))

    def ok(self) -> None:
        value = self.var.get().strip()
        if not value:
            return
        self.close()
        if self.on_ok is not None:
            self.on_ok(value)


__all__ = ["AccountsDialog", "CloneDialog", "ConflictsDialog", "ConnectDialog", "Dialog", "PullRequestDialog",
           "TextDialog", "ask_text"]
