"""Окно мода «GitCAD» (id `versions`, задачи A07, A11): папка проекта как панель Source Control в VS Code.

Слева дерево «Изменения» (новые, изменённые, удалённые файлы на диске) и «История» (фиксации, раскрываются в файлы),
под ним поле сообщения и «Зафиксировать». Справа различия выбранного файла: вкладки «Сводка», «Рецепт», «Картинки»
(«было/стало») и кнопка «Вернуть этот файл».

Сервер (A11): в шапке текущая ветка (меню: переключить, создать, слить, удалить), состояние сервера («↑2 ↓1»),
«Получить», «Отправить» и меню «Сервер…» (подключить к GitHub / GitLab, проверить сервер, получить проект с сайта,
учётные записи). Страница «Запросы на слияние»: список, создать, открыть в браузере, слить. Окна мастера, конфликтов и
входа в `remote_ui.py`.

Ссылки сборок (A13, `mkga/vcs/refs.py`): кнопка «Проверить ссылки» и предупреждение перед «Зафиксировать» и «Отправить»
со списком «сборка → файл → где лежит» (предупреждение, а не запрет; файлы не меняются).

Правила (`docs/AI_AND_VERSIONS.md`, п. 5; `docs/PRINCIPLES.md`):

- окно не меняет файлы без явного нажатия («Зафиксировать», «Вернуть этот файл», «Создать репозиторий», «Получить»,
  переключение и слияние веток, «Готово» в окне конфликтов);
- возврат, получение, переключение ветки, слияние и выбор версии идут только через сессию отката (`ctx.backups`):
  прежние файлы в журнале, отмена в хабе («История изменений»); файлы, открытые в КОМПАС, не трогаются;
- сеть только по нажатию кнопки, в рабочем потоке, с кнопкой «Отмена»; токен только в Диспетчере учётных данных;
- сводки и картинки читаются из временных копий версий, рабочий файл пользователя в КОМПАС не открывается;
- git, КОМПАС и картинки работают в рабочем потоке, окно не зависает; без git окно предлагает скачать MinGit
  (только по согласию, `mkga.vcs.git.ensure_git`), без КОМПАСа работает всё, кроме чтения деталей.

Логика без интерфейса в ядре: `mkga/vcs/view.py`, `mkga/vcs/sync.py`, `mkga/vcs/remote.py`. Здесь только окно.
Проект выбирается в меню «Проект ▾» (недавние, открыть папку, получить с сайта, закрыть) и запоминается в настройках мода.

Занятость (A12): страница «Занятость» (`locks_ui.py`), пометки «занят: …» у файлов, вопросы перед фиксацией, возвратом и
отправкой чужих занятых файлов, после отправки предложение освободить свои.
"""

from __future__ import annotations

import base64
import threading
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from mkga.core.kompas import KompasError
from mkga.runner import ModContext
from mkga.ui.base import WindowBase
from mkga.ui.theme import LIGHT, Palette
from mkga.vcs import refs, view
from mkga.vcs.credentials import CredentialError, default_store
from mkga.vcs.git import Cancelled, VcsError, ensure_git, find_git
from mkga.vcs.locks import Locks, foreign_text, lock_key
from mkga.vcs.remote import CHECK_WORDS, RemoteError, make_provider, parse_remote_url
from mkga.vcs.repo import Repo
from mkga.vcs.sync import CONFLICTS, KOMPAS_SUFFIXES, NO_REMOTE_BRANCH, DirtyError, Sync, SyncState

from . import locks_ui, remote_ui

TABS = (("summary", "Сводка"), ("recipe", "Рецепт"), ("images", "Картинки"))
PAGES = (("changes", "Изменения"), ("requests", "Запросы на слияние"), ("locks", "Занятость"))
IMAGE_BOX = 300          # картинка версии вписывается в квадрат этого размера (логические px)
HISTORY_LIMIT = 100
RECENT_LIMIT = 8         # сколько недавних проектов помнит меню «Проект»
MOD_TITLE = "GitCAD"


class VersionsWindow(WindowBase):
    def __init__(self, ctx: ModContext, folder: str | Path | None = None, *, palette: Palette = LIGHT,
                 git: str | Path | None = None, folder_label: str | None = None, auto_kompas: bool = True,
                 ask_folder=None, credentials=None, provider_factory=None, open_url=None, parent=None):
        self.folder = Path(folder).expanduser() if folder else None
        self._git = Path(git) if git is not None else None
        self._fixed_label = folder_label                # подпись папки вместо пути (снимки окна)
        self._auto_kompas = auto_kompas
        self._ask_folder = ask_folder or filedialog.askdirectory
        self.credentials = credentials if credentials is not None else default_store()
        self._provider_factory = provider_factory or make_provider
        self._open_url = open_url or webbrowser.open
        self._dialogs: list = []                     # открытые окна сервера (remote_ui.Dialog)
        self._cancel = threading.Event()             # «Отмена» сетевого действия
        self.sync_state: SyncState | None = None
        self.branch_list: list = []
        self.requests: list = []
        self.lock_list: list = []                    # A12: занятые файлы по последней проверке сервера
        self.page_name = "changes"
        self.last_refs = None                        # итог последней «Проверить ссылки» (A13)
        super().__init__(ctx, self._title_text(), size=(1180, 720), min_size=(940, 560), palette=palette,
                         parent=parent)
        self.state = "loading"                       # loading | nofolder | nogit | norepo | ready | error
        self.items: dict[str, view.FileItem] = {}    # iid дерева -> файл
        self._commit_iids: dict[str, str] = {}       # iid дерева -> id коммита (ещё не раскрытые)
        self._loaded_commits: dict[str, str] = {}    # iid дерева -> id коммита (файлы уже загружены)
        self._diff_wanted = False                    # различия запрошены, пока окно было занято
        self.status: view.Status | None = None
        self.history: list = []
        self.selected: view.FileItem | None = None
        self.tab = "summary"
        self._cache: dict[tuple[str, str], object] = {}
        self._queued: list = []                      # действия, ждущие окончания текущего
        self._photos: list[tk.PhotoImage] = []
        self._seq = 0
        for kind, handler in (("loaded", self._on_loaded), ("commit_files", self._on_commit_files),
                              ("diff", self._on_diff), ("committed", self._on_committed),
                              ("reload", self.refresh), ("sync", self._on_sync), ("reload_sync", self._reload_sync),
                              ("conflicts", self.open_conflicts), ("conflict_items", self._on_conflict_items),
                              ("requests", self._on_requests), ("requests_reload", self.load_requests),
                              ("locks", self._on_locks),
                              ("refs", self._on_refs)):
            self.register(kind, handler)
        self._build()
        if self.folder is not None and not folder_label:
            self._remember(self.folder)
        self.refresh()
        if auto_kompas:
            self._queued.append(self.check_kompas)
        if self.ctx.settings.get("auto_check_server", False) and self.folder is not None:
            self._queued.append(lambda: self.fetch_server(quiet=True))

    # =========================== построение ===========================================================
    def _build(self) -> None:
        t, root = self.theme, self.page
        root.columnconfigure(0, weight=1)
        root.rowconfigure(2, weight=1)

        head = ttk.Frame(root, padding=(t.pad, t.pad, t.pad, 0))
        head.grid(row=0, column=0, sticky="ew")
        head.columnconfigure(0, weight=1)
        ttk.Label(head, text=MOD_TITLE, style="Title.TLabel").grid(row=0, column=0, sticky="w")
        self.folder_var = tk.StringVar(value=self._folder_text())
        ttk.Label(head, textvariable=self.folder_var, style="Small.Muted.TLabel").grid(row=1, column=0, sticky="w")
        pill, check = self.build_kompas_pill(head)
        pill.grid(row=0, column=1, rowspan=2, padx=(t.pad, t.pad_small))
        check.grid(row=0, column=2, rowspan=2)
        self.folder_btn = ttk.Button(head, text="Проект  ▾", style="Ghost.TButton", command=self.show_project_menu)
        self.folder_btn.grid(row=0, column=3, rowspan=2, padx=(t.pad_small, 0))
        self.refresh_btn = ttk.Button(head, text=self.label("Обновить", "refresh"), style="Ghost.TButton",
                                      command=self.refresh)
        self.refresh_btn.grid(row=0, column=4, rowspan=2, padx=(t.pad_small, 0))
        self._buttons += [self.folder_btn, self.refresh_btn]

        self._build_toolbar(root).grid(row=1, column=0, sticky="ew", padx=t.pad, pady=(t.pad_small, 0))

        body = self.changes_page = ttk.Frame(root, padding=(t.pad, t.pad_small, t.pad, 0))
        body.grid(row=2, column=0, sticky="nsew")
        body.columnconfigure(0, weight=0, minsize=t.px(330))
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)
        self._build_left(body).grid(row=0, column=0, sticky="nsew", padx=(0, t.pad))
        self._build_right(body).grid(row=0, column=1, sticky="nsew")
        self.requests_page = self._build_requests(root)
        self.locks_view = locks_ui.LocksPage(self, root)
        self.locks_page = self.locks_view.frame

        self.build_log_card(root, height=3).grid(row=3, column=0, sticky="ew", padx=t.pad, pady=(t.pad, 0))
        self.build_footer(root).grid(row=4, column=0, sticky="ew")
        self.cancel_btn = ttk.Button(self._actions, text="Отмена", style="Ghost.TButton", command=self.cancel)
        self._update_buttons()

    def _build_toolbar(self, parent: tk.Misc) -> ttk.Frame:
        """Ветка, состояние сервера, страницы, «Получить», «Отправить», «Сервер…».

        Кнопки страниц и сервера шириной по тексту (`width=0`): иначе три страницы (с «Занятостью», A12) и кнопки
        сервера не умещаются в окно на экране 1366x768."""
        t = self.theme
        bar = ttk.Frame(parent)
        bar.columnconfigure(4, weight=1)
        self.branch_btn = ttk.Button(bar, text="Ветка", style="TButton", command=self.show_branch_menu)
        self.branch_btn.grid(row=0, column=0)
        self.server_var = tk.StringVar(value="сервер не подключён")
        self.server_pill = ttk.Label(bar, textvariable=self.server_var, style="PillMuted.TLabel")
        self.server_pill.grid(row=0, column=1, padx=(t.pad_small, t.pad))
        self._page_btns: dict[str, ttk.Button] = {}
        for i, (key, text) in enumerate(PAGES):
            b = ttk.Button(bar, text=text, style="Nav.TButton", width=0, command=lambda k=key: self.show_page(k))
            b.grid(row=0, column=2 + i, padx=(0, t.pad_small))
            self._page_btns[key] = b
        self.pull_btn = ttk.Button(bar, text="Получить", style="TButton", width=0, command=self.pull)
        self.pull_btn.grid(row=0, column=5, padx=(t.pad_small, 0))
        self.push_btn = ttk.Button(bar, text="Отправить", style="TButton", width=0, command=self.push)
        self.push_btn.grid(row=0, column=6, padx=(t.pad_small, 0))
        self.server_btn = ttk.Button(bar, text="Сервер…", style="Ghost.TButton", width=0,
                                     command=self.show_server_menu)
        self.server_btn.grid(row=0, column=7, padx=(t.pad_small, 0))
        self._buttons += [self.branch_btn, self.pull_btn, self.push_btn, self.server_btn]
        self._highlight_page()
        return bar

    def _build_left(self, parent: tk.Misc) -> ttk.Frame:
        t = self.theme
        left = ttk.Frame(parent)
        left.columnconfigure(0, weight=1)
        left.rowconfigure(0, weight=1)
        card = t.card(left, padding=t.pad_small)
        card.grid(row=0, column=0, sticky="nsew")
        card.columnconfigure(0, weight=1)
        card.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(card, columns=("id",), show="tree", selectmode="browse", height=6)
        self.tree.column("#0", width=t.px(250), stretch=True)
        self.tree.column("id", width=t.px(64), stretch=False, anchor="e")
        self.tree.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(card, orient="vertical", command=self.tree.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.tag_configure("group", font=t.font_heading)
        self.tree.tag_configure("muted", foreground=t.palette.muted)
        self.tree.tag_configure("locked", foreground=t.palette.error)      # A12: файл в работе у другого
        self.tree.tag_configure("mine", foreground=t.palette.ok)           # A12: файл в работе у вас
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._on_select())
        self.tree.bind("<<TreeviewOpen>>", lambda _e: self._on_open())

        # Заглушка поверх дерева: нет git, папка не репозиторий, ошибка (с кнопкой действия).
        self.notice = ttk.Frame(card, style="CardInner.TFrame", padding=t.pad)
        self.notice.columnconfigure(0, weight=1)
        self.notice_text = ttk.Label(self.notice, style="Card.TLabel", wraplength=t.px(280), justify="left")
        self.notice_text.grid(row=0, column=0, sticky="ew")
        self.notice_btn = ttk.Button(self.notice, style="Card.Primary.TButton")
        self.notice_btn.grid(row=1, column=0, sticky="w", pady=(t.pad, 0))
        self.clone_btn = ttk.Button(self.notice, text="Получить проект с сайта…", style="Card.TButton",
                                    command=self.open_clone)
        self.clone_btn.grid(row=2, column=0, sticky="w", pady=(t.pad_small, 0))
        self._buttons += [self.notice_btn, self.clone_btn]

        bar = ttk.Frame(left, padding=(0, t.pad_small, 0, 0))
        bar.grid(row=1, column=0, sticky="ew")
        bar.columnconfigure(0, weight=1)
        ttk.Label(bar, text="Сообщение фиксации", style="Small.Muted.TLabel").grid(row=0, column=0, sticky="w")
        self.refs_btn = ttk.Button(bar, text="Проверить ссылки", style="Ghost.TButton", command=self.check_refs)
        self.refs_btn.grid(row=0, column=1, sticky="e", pady=(0, t.pad_small))
        self.message_var = tk.StringVar()
        self.message_entry = ttk.Entry(bar, textvariable=self.message_var)
        self.message_entry.grid(row=1, column=0, sticky="ew")
        self.message_entry.bind("<Return>", lambda _e: self.commit())
        self.commit_btn = ttk.Button(bar, text=self.label("Зафиксировать", "check"), style="Primary.TButton",
                                     command=self.commit)
        self.commit_btn.grid(row=1, column=1, padx=(t.pad_small, 0))
        self._buttons += [self.commit_btn, self.refs_btn]
        return left

    def _build_right(self, parent: tk.Misc) -> ttk.Frame:
        t, p = self.theme, self.theme.palette
        right = ttk.Frame(parent)
        right.columnconfigure(0, weight=1)
        right.rowconfigure(2, weight=1)

        tabs = ttk.Frame(right)
        tabs.grid(row=0, column=0, sticky="w")
        self._tab_btns: dict[str, ttk.Button] = {}
        for i, (key, text) in enumerate(TABS):
            b = ttk.Button(tabs, text=text, style="Nav.TButton", command=lambda k=key: self.show_tab(k))
            b.grid(row=0, column=i, padx=(0, t.pad_small))
            self._tab_btns[key] = b
        self.file_var = tk.StringVar(value="Выберите файл слева")
        ttk.Label(right, textvariable=self.file_var, style="Muted.TLabel").grid(row=1, column=0, sticky="w",
                                                                                pady=(t.pad_small, t.pad_small))

        card = t.card(right, padding=t.pad_small)
        card.grid(row=2, column=0, sticky="nsew")
        card.columnconfigure(0, weight=1)
        card.rowconfigure(0, weight=1)
        self.text_box = ttk.Frame(card, style="CardInner.TFrame")
        self.text_box.grid(row=0, column=0, sticky="nsew")
        self.text_box.columnconfigure(0, weight=1)
        self.text_box.rowconfigure(0, weight=1)
        # height/width задают только запрошенный размер (окно растягивает поле): иначе Text просит 24x80 знаков
        self.text = tk.Text(self.text_box, wrap="none", state="disabled", height=8, width=60, font=t.font_mono,
                            relief="flat", borderwidth=0, background=p.surface, foreground=p.text,
                            insertbackground=p.text, selectbackground=p.accent_soft, highlightthickness=0,
                            padx=t.px(8), pady=t.px(6))
        self.text.grid(row=0, column=0, sticky="nsew")
        ysb = ttk.Scrollbar(self.text_box, orient="vertical", command=self.text.yview)
        ysb.grid(row=0, column=1, sticky="ns")
        xsb = ttk.Scrollbar(self.text_box, orient="horizontal", command=self.text.xview)
        xsb.grid(row=1, column=0, sticky="ew")
        self.text.configure(yscrollcommand=ysb.set, xscrollcommand=xsb.set)
        self.text.tag_configure("add", foreground=p.ok)
        self.text.tag_configure("del", foreground=p.error)
        self.text.tag_configure("muted", foreground=p.muted)

        self.images = ttk.Frame(card, style="CardInner.TFrame")
        self.images.columnconfigure((0, 1), weight=1, uniform="img")
        self.images.rowconfigure(1, weight=1)
        self._img_caption: list[ttk.Label] = []
        self._img_label: list[ttk.Label] = []
        for col in (0, 1):
            cap = ttk.Label(self.images, style="Card.Heading.TLabel")
            cap.grid(row=0, column=col, sticky="w", padx=t.pad_small, pady=(0, t.pad_small))
            img = ttk.Label(self.images, style="Card.Muted.TLabel", anchor="center", justify="center",
                            wraplength=t.px(IMAGE_BOX))
            img.grid(row=1, column=col, sticky="nsew", padx=t.pad_small)
            self._img_caption.append(cap)
            self._img_label.append(img)

        bar = ttk.Frame(right, padding=(0, t.pad_small, 0, 0))
        bar.grid(row=3, column=0, sticky="ew")
        self.restore_btn = ttk.Button(bar, text=self.label("Вернуть этот файл", "undo"), style="Ghost.TButton",
                                      command=self.restore_selected)
        self.restore_btn.pack(side="left")
        self.restore_note = ttk.Label(bar, style="Small.Muted.TLabel")
        self.restore_note.pack(side="left", padx=(t.pad_small, 0))
        self._highlight_tab()
        self._set_text("")
        return right

    def _build_requests(self, parent: tk.Misc) -> ttk.Frame:
        """Страница «Запросы на слияние»: список открытых, создать, открыть в браузере, слить."""
        t = self.theme
        page = ttk.Frame(parent, padding=(t.pad, t.pad_small, t.pad, 0))
        page.columnconfigure(0, weight=1)
        page.rowconfigure(1, weight=1)
        self.requests_var = tk.StringVar(value="Нажмите «Обновить список»: MKGA спросит сайт об открытых запросах.")
        ttk.Label(page, textvariable=self.requests_var, style="Muted.TLabel").grid(row=0, column=0, sticky="w",
                                                                                pady=(0, t.pad_small))
        card = t.card(page, padding=t.pad_small)
        card.grid(row=1, column=0, sticky="nsew")
        card.columnconfigure(0, weight=1)
        card.rowconfigure(0, weight=1)
        columns = (("branches", "Ветки", 230), ("author", "Автор", 130), ("checks", "Проверки", 120))
        self.req_tree = ttk.Treeview(card, columns=[c for c, _t, _w in columns], show="tree headings",
                                     selectmode="browse", height=5)
        self.req_tree.heading("#0", text="Запрос", anchor="w")
        self.req_tree.column("#0", width=t.px(340), stretch=True)
        for key, title, width in columns:
            self.req_tree.heading(key, text=title, anchor="w")
            self.req_tree.column(key, width=t.px(width), stretch=False)
        self.req_tree.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(card, orient="vertical", command=self.req_tree.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self.req_tree.configure(yscrollcommand=sb.set)
        self.req_tree.bind("<<TreeviewSelect>>", lambda _e: self._update_buttons())
        self.req_tree.bind("<Double-1>", lambda _e: self.open_request())
        bar = ttk.Frame(page, padding=(0, t.pad_small, 0, 0))
        bar.grid(row=2, column=0, sticky="ew")
        self.req_reload_btn = ttk.Button(bar, text=self.label("Обновить список", "refresh"), style="Ghost.TButton",
                                         command=self.load_requests)
        self.req_reload_btn.pack(side="left")
        self.req_new_btn = ttk.Button(bar, text=self.label("Создать запрос…", "add"), style="TButton",
                                      command=self.create_request)
        self.req_new_btn.pack(side="left", padx=(t.pad_small, 0))
        self.req_open_btn = ttk.Button(bar, text="Открыть в браузере", style="Ghost.TButton", command=self.open_request)
        self.req_open_btn.pack(side="left", padx=(t.pad_small, 0))
        self.req_merge_btn = ttk.Button(bar, text="Слить…", style="Primary.TButton", command=self.merge_request)
        self.req_merge_btn.pack(side="right")
        self._buttons += [self.req_reload_btn, self.req_new_btn, self.req_open_btn, self.req_merge_btn]
        return page

    def _menu(self) -> tk.Menu:
        p = self.theme.palette
        return tk.Menu(self.root, tearoff=False, background=p.surface, foreground=p.text,
                       activebackground=p.accent_soft, activeforeground=p.text, disabledforeground=p.disabled_text,
                       relief="flat", borderwidth=1)

    # =========================== фоновые действия по очереди ==========================================
    def _run(self, fn, title: str) -> None:
        """Выполнить в рабочем потоке; если занято, после текущего действия (а не потерять нажатие)."""
        if self._busy:
            self._queued.append(lambda: self.run_in_background(fn, title))
        else:
            self.run_in_background(fn, title)

    def on_busy_changed(self, busy: bool) -> None:
        self._update_buttons()
        for dialog in list(self._dialogs):
            dialog.set_busy(busy)
        if not busy:
            self.cancel_btn.pack_forget()
        if busy or self._closing:
            return
        if self._queued:
            self.root.after_idle(self._queued.pop(0))
        elif self._diff_wanted:
            self._diff_wanted = False
            self.root.after_idle(self._request_diff)

    def _repo(self) -> Repo:
        return Repo(self.folder, git=self._git)

    def repo(self) -> Repo:
        return self._repo()

    # =========================== общие службы для окон сервера =========================================
    def open_url(self, url: str) -> None:
        """Открыть страницу сайта в браузере (вход, токен, запрос на слияние); адрес остаётся в журнале."""
        self.log(f"Открываю в браузере: {url}", tag="muted")
        try:
            self._open_url(url)
        except Exception as e:                       # браузер не открылся: адрес в журнале, его можно скопировать
            self.log(f"Браузер не открылся ({e}): скопируйте адрес из журнала.", tag="error")

    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def cancel(self) -> None:
        """«Отмена» сетевого действия: git останавливается, ожидание входа прерывается."""
        if self._busy:
            self._cancel.set()
            self.log("Отменяю…", tag="muted")

    def progress_line(self, line: str) -> None:
        self.set_status(line[:120])

    def guard(self, fn):
        """Ошибки git, сайта и Диспетчера учётных данных: понятный текст в журнале, состояние сервера перечитывается."""
        def run(ctx: ModContext) -> None:
            try:
                fn(ctx)
            except Cancelled as e:
                self.log(str(e), tag="muted")
            except (VcsError, RemoteError, CredentialError) as e:
                self.log(str(e), tag="error")
            finally:
                self.post("reload_sync")
        return run

    def run_network(self, fn, title: str) -> None:
        """Сетевое действие: рабочий поток, кнопка «Отмена» в нижней полосе, ошибки в журнал."""
        if self._busy:
            return
        self._cancel.clear()
        self.cancel_btn.pack(side="right")
        self.run_in_background(self.guard(fn), title)

    def make_provider(self, kind: str, web_url: str, token: str | None):
        return self._provider_factory(kind, web_url, token)

    def provider_for_account(self, account, secret):
        """Провайдер с токеном; истёкший токен входа через браузер обновляется и сохраняется."""
        provider = self.make_provider(account.kind, account.web_url, secret.token)
        if secret.expired() and secret.refresh_token:
            fresh = provider.refresh(secret)
            provider.token = fresh.token
            if fresh is not secret:
                self.credentials.save(account, fresh)
        return provider

    def server_provider(self, sync: Sync):
        """Провайдер сайта, на котором лежит репозиторий проекта (по адресу origin), и разобранный адрес."""
        url = sync.remote_url()
        if url is None:
            raise VcsError("Сервер не подключён: «Сервер…» → «Подключить к GitHub / GitLab»")
        try:
            ref = parse_remote_url(url)
        except RemoteError:
            raise VcsError("Запросы на слияние есть только у GitHub и GitLab (сервер проекта это папка)") from None
        found = self.credentials.load(ref.host)
        if found is None:
            raise VcsError(f"Войдите в {ref.host}: «Сервер…» → «Учётные записи» → «Войти…»")
        return self.provider_for_account(*found), ref

    def ensure_git_path(self) -> Path:
        if self._git is None:
            self._git = find_git()
        if self._git is None:
            raise VcsError("Git не найден: выберите любую папку, окно предложит «Скачать MinGit…»")
        return self._git

    def work_dir(self) -> Path:
        return self._work_dir()

    def kompas_or_none(self, ctx: ModContext):
        return self._kompas_or_none(ctx)

    def is_open_fn(self, ctx: ModContext):
        """Проверка «файл открыт в КОМПАС»; без КОМПАСа ничего не открыто. Не смогли проверить: считаем открытым."""
        kompas = self._kompas_or_none(ctx)
        if kompas is None:
            return None
        from mkga.core import api5

        in_use = api5.in_use_checker(kompas)

        def check(path: Path) -> bool:
            try:
                return bool(in_use(path))
            except KompasError:
                return True
        return check

    # =========================== папка проекта ========================================================
    def _title_text(self) -> str:
        return f"{MOD_TITLE}: MKGA — {self.folder.name or self.folder}" if self.folder else f"{MOD_TITLE}: MKGA"

    def _folder_text(self) -> str:
        text = self._fixed_label or (str(self.folder) if self.folder else "Проект не открыт")
        account = self._account_text()
        return f"{text}   ·   {account}" if account else text

    def _account_text(self) -> str:
        """«GitHub: ivan» для сайта, где лежит проект (основной вход для этого сайта)."""
        st = self.sync_state
        if st is None or not st.remote_url:
            return ""
        try:
            ref = parse_remote_url(st.remote_url)
            found = self.credentials.load(ref.host)
        except (RemoteError, CredentialError):
            return ""
        if found is None:
            return f"{ref.host}: вход не выполнен"
        account = found[0]
        return f"{'GitHub' if account.kind == 'github' else 'GitLab'}: {account.login}"

    def recent_projects(self) -> list[Path]:
        """Недавние проекты (из настроек мода), существующие папки, новые первыми."""
        items = self.ctx.settings.get("recent", []) or []
        out = []
        for item in items:
            path = Path(str(item))
            if path.is_dir() and path not in out:
                out.append(path)
        return out[:RECENT_LIMIT]

    def _remember(self, folder: Path) -> None:
        items = [str(folder)] + [str(p) for p in self.recent_projects() if p != folder]
        self.ctx.settings.set("recent", items[:RECENT_LIMIT])

    def project_menu(self) -> tk.Menu:
        """Меню «Проект»: недавние, открыть папку, получить с сайта, закрыть проект."""
        menu = self._menu()
        recent = [p for p in self.recent_projects() if p != self.folder]
        for path in recent:
            menu.add_command(label=f"{path.name}   ({path.parent})", command=lambda f=path: self.set_folder(f))
        if recent:
            menu.add_separator()
        menu.add_command(label="Открыть папку проекта…", command=self.choose_folder)
        menu.add_command(label="Получить проект с сайта…", command=self.open_clone)
        menu.add_separator()
        menu.add_command(label="Закрыть проект", command=self.close_project,
                         state="normal" if self.folder is not None else "disabled")
        return menu

    def show_project_menu(self) -> None:
        if not self._busy:
            self._post_menu(self.project_menu(), self.folder_btn)

    def close_project(self) -> None:
        """Закрыть проект: окно возвращается к выбору (файлы и репозиторий не трогаются)."""
        if self._busy or self.folder is None:
            return
        self.folder = None
        self._fixed_label = None
        self.ctx.settings.set("folder", "")
        self.sync_state, self.branch_list = None, []
        self.folder_var.set(self._folder_text())
        if not self.embedded:
            self.root.title(self._title_text())
        self._cache.clear()
        self.selected = None
        self.message_var.set("")
        self._on_requests([], "")
        self.show_page("changes")
        self.refresh()

    def choose_folder(self) -> None:
        """Выбрать папку проекта (запоминается в настройках мода)."""
        if self._busy:
            return
        initial = str(self.folder) if self.folder and self.folder.is_dir() else str(Path.home())
        chosen = self._ask_folder(parent=self.root, title="Папка проекта с деталями", initialdir=initial,
                                  mustexist=True)
        if chosen:
            self.set_folder(chosen)

    def set_folder(self, folder: str | Path) -> None:
        self.folder = Path(folder).expanduser()
        self._fixed_label = None
        self.ctx.settings.set("folder", str(self.folder))
        self._remember(self.folder)
        self.sync_state, self.branch_list = None, []
        self.folder_var.set(self._folder_text())
        if not self.embedded:
            self.root.title(self._title_text())
        self._cache.clear()
        self.selected = None
        self.message_var.set("")
        self.requests = []
        self._on_requests([], "")
        self.refresh()

    def _work_dir(self) -> Path:
        return Path(self.ctx.data_dir) / "tmp"

    @staticmethod
    def _kompas_or_none(ctx: ModContext):
        """КОМПАС необязателен: без него нет только сводок и картинок."""
        try:
            return ctx.kompas()
        except KompasError:
            return None

    # =========================== загрузка ============================================================
    def refresh(self) -> None:
        """Перечитать изменения, историю, ветку и состояние сервера (git в рабочем потоке, без сети)."""
        def load(_ctx: ModContext) -> None:
            if self.folder is None:
                self.post("loaded", "nofolder", None, [])
                return
            if not self.folder.is_dir():
                self.post("loaded", "error", f"папки нет: {self.folder}", [])
                return
            if self._git is None:
                self._git = find_git()
            if self._git is None:
                self.post("loaded", "nogit", None, [])
                return
            repo = self._repo()
            if not repo.is_repo():
                self.post("loaded", "norepo", None, [])
                return
            self.post("loaded", "ready", repo.status(), repo.log(limit=HISTORY_LIMIT))
            sync = Sync(repo)
            self.post("sync", sync.state(), sync.branches())
            self.post("locks", *locks_ui.load(sync))

        self._run(self._guard(load), "Чтение версий")

    def _guard(self, fn):
        """Ошибка git показывается в окне и журнале, а не трассировкой."""
        def run(ctx: ModContext) -> None:
            try:
                fn(ctx)
            except VcsError as e:
                self.log(f"Ошибка git: {e}", tag="error")
                self.post("loaded", "error", str(e), [])
        return run

    def _on_loaded(self, state: str, status, history: list) -> None:
        self.state = state
        self._cache = {k: v for k, v in self._cache.items() if not k[0].startswith("work:")}
        if state != "ready":
            self.sync_state, self.branch_list = None, []
            texts = {
                "nofolder": ("Выберите папку проекта с деталями. Её содержимое не меняется, пока вы сами не нажмёте "
                             "«Создать репозиторий», «Зафиксировать» или «Вернуть этот файл». Проект, который уже "
                             "лежит на GitHub или GitLab, можно получить с сайта.",
                             "Выбрать папку…", self.choose_folder),
                "nogit": ("Git не найден. Он нужен, чтобы хранить версии деталей. Поставьте Git for Windows или "
                          "разрешите MKGA скачать MinGit (адрес и размер будут показаны до скачивания).",
                          "Скачать MinGit…", self.install_git),
                "norepo": (f"Папка ещё не репозиторий проекта. MKGA создаст в ней обычный git-репозиторий: "
                           f"файлы деталей не меняются, добавятся .gitattributes и служебная папка .mkga.",
                           "Создать репозиторий проекта", self.init_repo),
                "error": (f"Не удалось прочитать версии: {status}", "Повторить", self.refresh),
            }
            text, button, command = texts[state]
            self.notice_text.configure(text=text)
            self.notice_btn.configure(text=button, command=command)
            if state in ("nofolder", "norepo"):
                self.clone_btn.grid()
            else:
                self.clone_btn.grid_remove()
            self.notice.grid(row=0, column=0, columnspan=2, sticky="nsew")
            self.notice.lift()
            self.tree.delete(*self.tree.get_children())
            self.items.clear()
            self._select(None)
            return
        self.notice.grid_remove()
        self.status, self.history = status, history
        self._fill_tree()

    def _fill_tree(self) -> None:
        tree = self.tree
        keep = self.selected.key if self.selected else None
        opened = {self._commit_of(iid) for iid in self._all_iids() if tree.item(iid, "open")}
        tree.delete(*tree.get_children())
        self.items.clear()
        self._commit_iids.clear()
        self._loaded_commits.clear()
        work = view.working_items(self.status)
        changes = tree.insert("", "end", iid="changes", text=f"Изменения ({len(work)})", open=True, tags=("group",))
        if not work:
            tree.insert(changes, "end", text="Изменений нет", tags=("muted",))
        for kind, title in view.GROUPS:
            group = [item for item in work if item.kind == kind]
            if not group:
                continue
            node = tree.insert(changes, "end", text=f"{title} ({len(group)})", open=True, tags=("muted",))
            for item in group:
                self._insert_file(node, item)
        hist = tree.insert("", "end", iid="history", text=f"История ({len(self.history)})", open=True,
                           tags=("group",))
        if not self.history:
            tree.insert(hist, "end", text="Фиксаций пока нет", tags=("muted",))
        for entry in self.history:
            iid = self._new_iid()
            tree.insert(hist, "end", iid=iid, text=view.log_title(entry), values=(entry.short,))
            self._commit_iids[iid] = entry.id
            tree.insert(iid, "end", text="…", tags=("muted",))     # раскрывается при открытии
            if entry.id in opened:
                tree.item(iid, open=True)
                self._load_commit(iid)
        self._update_buttons()
        target = next((iid for iid, item in self.items.items() if item.key == keep), None)
        if target:
            tree.selection_set(target)
            tree.see(target)
        else:
            self._select(None)

    def _all_iids(self, parent: str = "") -> list[str]:
        out = []
        for iid in self.tree.get_children(parent):
            out.append(iid)
            out.extend(self._all_iids(iid))
        return out

    def _commit_of(self, iid: str) -> str | None:
        return self._commit_iids.get(iid) or self._loaded_commits.get(iid)

    def _new_iid(self) -> str:
        self._seq += 1
        return f"n{self._seq}"

    def _file_text(self, item: view.FileItem) -> str:
        mark = self.lock_suffix(item.path) if item.commit is None else ""
        return f"{view.MARKS.get(item.kind, '?')}  {item.path}{mark}"

    def _file_tags(self, item: view.FileItem) -> tuple:
        lock = self._lock_of(item.path) if item.commit is None else None
        return () if lock is None else ("mine",) if lock.mine else ("locked",)

    def _insert_file(self, parent: str, item: view.FileItem) -> str:
        iid = self._new_iid()
        self.tree.insert(parent, "end", iid=iid, text=self._file_text(item), tags=self._file_tags(item))
        self.items[iid] = item
        return iid

    def _on_open(self) -> None:
        iid = self.tree.focus()
        if iid in self._commit_iids:
            self._load_commit(iid)

    def _load_commit(self, iid: str) -> None:
        commit = self._commit_iids.pop(iid, None)
        if commit is None:
            return
        self._loaded_commits[iid] = commit

        def work(_ctx: ModContext) -> None:
            self.post("commit_files", iid, view.commit_items(self._repo(), commit))

        self._run(self._guard(work), "Файлы фиксации")

    def _on_commit_files(self, iid: str, items: list) -> None:
        if not self.tree.exists(iid):
            return
        self.tree.delete(*self.tree.get_children(iid))
        if not items:
            self.tree.insert(iid, "end", text="Файлов проекта нет (только служебные)", tags=("muted",))
        for item in items:
            self._insert_file(iid, item)

    # =========================== выбор и различия =====================================================
    def _on_select(self) -> None:
        sel = self.tree.selection()
        self._select(self.items.get(sel[0]) if sel else None)

    def _select(self, item: view.FileItem | None) -> None:
        self.selected = item
        self._update_buttons()
        if item is None:
            self.file_var.set("Выберите файл слева")
            self._show_payload(None)
            return
        lock = self._lock_of(item.path) if item.commit is None else None
        self.file_var.set(f"{item.path}:  {view.side_label(item.before)}  →  {view.side_label(item.after)}"
                          + (f"   ·   {lock.text()}" if lock is not None else ""))
        self._request_diff()

    def show_tab(self, key: str) -> None:
        self.tab = key
        self._highlight_tab()
        self._request_diff()

    def _highlight_tab(self) -> None:
        for key, b in self._tab_btns.items():
            b.configure(style="NavActive.TButton" if key == self.tab else "Nav.TButton")

    def _request_diff(self) -> None:
        item, tab = self.selected, self.tab
        if item is None:
            self._show_payload(None)
            return
        cached = self._cache.get((item.key, tab))
        if cached is not None:
            self._show_payload(cached)
            return
        self._show_payload(("text", "Считаю…" if tab != "images" else "Снимаю картинки версий…"))
        if self._busy:                               # после текущего действия, для того файла, что выбран тогда
            self._diff_wanted = True
            return

        def work(ctx: ModContext) -> None:
            repo = self._repo()
            if tab == "recipe":
                payload = ("text", view.recipe_text(repo, item))
            elif tab == "summary":
                kompas = self._kompas_or_none(ctx) if item.is_part else None
                payload = ("text", view.summary_text(repo, item, kompas, self._work_dir()))
            elif not item.is_part:
                payload = ("text", "Картинки есть только у деталей (.m3d).")
            else:
                kompas = self._kompas_or_none(ctx)
                if kompas is None:
                    payload = ("text", "КОМПАС не подключён: картинки версий снимает КОМПАС. Запустите его и "
                                       "нажмите «Проверить».")
                else:
                    payload = ("images", *view.version_images(repo, item, kompas, self._work_dir()))
            self.post("diff", item.key, tab, payload)

        def guarded(ctx: ModContext) -> None:
            try:
                work(ctx)
            except (VcsError, KompasError, OSError, ValueError) as e:
                self.post("diff", item.key, tab, ("text", f"Различия не получены: {e}"), False)

        self.run_in_background(guarded, "Различия")

    def _on_diff(self, key: str, tab: str, payload: tuple, cache: bool = True) -> None:
        if cache:
            self._cache[(key, tab)] = payload
        if self.selected is not None and self.selected.key == key and self.tab == tab:
            self._show_payload(payload)

    def _show_payload(self, payload: tuple | None) -> None:
        if payload is None or payload[0] == "text":
            self.images.grid_remove()
            self.text_box.grid()
            self._set_text("" if payload is None else payload[1])
            return
        _kind, before, after = payload
        self._set_text("")
        self._photos.clear()
        sides = ((before, self.selected.before if self.selected else None),
                 (after, self.selected.after if self.selected else None))
        for col, (data, ref) in enumerate(sides):
            self._img_caption[col].configure(text=("Было: " if col == 0 else "Стало: ") + view.side_label(ref))
            label = self._img_label[col]
            if data is None:
                label.configure(image="", text="Файла на этой стороне нет")
                continue
            photo = self._photo(data)
            if photo is None:
                label.configure(image="", text="Картинку не удалось показать")
                continue
            self._photos.append(photo)
            label.configure(image=photo, text="")
        self.text_box.grid_remove()
        self.images.grid(row=0, column=0, sticky="nsew")

    def _photo(self, data: bytes) -> tk.PhotoImage | None:
        from mkga.ui.confirm_window import subsample_factor
        try:
            photo = tk.PhotoImage(master=self.root, data=base64.b64encode(data).decode("ascii"))
        except tk.TclError:
            return None
        factor = subsample_factor(photo.width(), photo.height(), self.theme.px(IMAGE_BOX))
        return photo.subsample(factor) if factor > 1 else photo

    def _set_text(self, text: str) -> None:
        w = self.text
        w.configure(state="normal")
        w.delete("1.0", "end")
        for line in text.splitlines():
            tag = ""
            stripped = line.lstrip()
            if line.startswith(("+++", "---", "@@")):
                tag = "muted"
            elif line.startswith("+") or stripped.startswith("+ "):
                tag = "add"
            elif line.startswith("-") or stripped.startswith("− "):
                tag = "del"
            w.insert("end", line + "\n", tag or ())
        w.configure(state="disabled")

    # =========================== действия ============================================================
    def _update_buttons(self) -> None:
        busy = bool(self._busy)
        ready = self.state == "ready"
        has_changes = bool(self.status) if ready else False
        self._enable(self.commit_btn, ready and has_changes and not busy)
        self._enable(self.refs_btn, self.folder is not None and self.state in ("ready", "norepo") and not busy)
        self.message_entry.state(["!disabled"] if ready else ["disabled"])
        ref = view.restore_ref(self.selected) if self.selected else None
        self._enable(self.restore_btn, ready and ref is not None and not busy)
        if self.selected is None:
            note = ""
        elif ref is None:
            note = "новый файл: возвращать не к чему" if self.selected.kind == view.NEW else "файл удалён в этой версии"
        else:
            note = f"к версии: {view.side_label(ref)}"
        self.restore_note.configure(text=note)
        self._update_sync()
        connected = ready and self.sync_state is not None and self.sync_state.connected
        sel = self.req_tree.selection()
        for b in (self.req_reload_btn, self.req_new_btn):
            self._enable(b, connected and not busy)
        for b in (self.req_open_btn, self.req_merge_btn):
            self._enable(b, connected and bool(sel) and not busy)
        if hasattr(self, "locks_view"):
            self.locks_view.update()

    @staticmethod
    def _enable(button: ttk.Button, on: bool) -> None:
        button.state(["!disabled"] if on else ["disabled"])

    def commit(self) -> None:
        message = self.message_var.get().strip()
        if self.state != "ready" or self._busy:
            return
        if not message:
            self.log("Напишите сообщение фиксации: что изменилось и зачем.", tag="error")
            self.message_entry.focus_set()
            return
        if not self.status:
            self.log("Нечего фиксировать: изменений нет.", tag="muted")
            return
        busy_files = self.foreign_locks(self.status.paths)
        if busy_files and not messagebox.askyesno(
                "Файлы в работе у других", foreign_text(busy_files, "зафиксировать их") + "\n\nЗафиксировать всё "
                "равно?", parent=self.root):
            self.log("Фиксация отменена: файлы в работе у других людей.", tag="muted")
            return

        def work(ctx: ModContext) -> None:
            if not self.refs_ok(ctx, "Всё равно зафиксировать?"):
                ctx.log("Фиксация отменена: сначала разберитесь со ссылками сборок.", tag="muted")
                return
            kompas = self._kompas_or_none(ctx)
            skipped: list[str] = []
            parts = [p for p in self.status.new + self.status.modified if p.lower().endswith(".m3d")]
            done = [0]
            if kompas is not None and parts:
                ctx.log(f"Читаю сводки деталей: {len(parts)} шт. (КОМПАС открывает каждую скрыто, только для "
                        "чтения; на большом проекте это займёт время).", tag="muted")

            def summarizer(path: Path):
                done[0] += 1
                self.set_status(f"Сводка детали {done[0]} из {len(parts)}: {path.name}")
                try:
                    return view.summarize_file(kompas, path, self._work_dir())
                except (KompasError, OSError) as e:
                    skipped.append(f"{path.name}: {e}")
                    return None

            commit_id = self._repo().commit(message, summarizer=summarizer if kompas is not None else None)
            if kompas is None:
                ctx.log("КОМПАС не подключён: фиксация без сводок деталей (различия будут по рецептам).", tag="muted")
            for line in skipped:
                ctx.log(f"Сводка не записана: {line}", tag="muted")
            ctx.log(f"Зафиксировано: {commit_id[:7]} {message}", tag="ok")
            self.post("committed")

        self._run(self._guard(work), "Фиксация")

    # --- ссылки сборок (A13) ---------------------------------------------------------------------------
    def refs_report(self, ctx: ModContext) -> "refs.RefReport | None":
        """Рабочий поток: проверка ссылок сборок проекта (только чтение). Ошибка проверки не мешает действию."""
        if self.folder is None:
            return None
        try:
            return refs.check_project(self.folder, self._git)
        except (VcsError, OSError) as e:
            ctx.log(f"Ссылки сборок не проверены: {e}", tag="muted")
            return None

    def refs_ok(self, ctx: ModContext, question: str) -> bool:
        """Предупреждение (не запрет) перед действием: находки показываются, человек решает."""
        report = self.refs_report(ctx)
        if not report:
            return True
        for line in report.lines():
            ctx.log(line, tag="muted")
        return self.ask(report.warning(), question)

    def check_refs(self) -> None:
        """«Проверить ссылки»: детали сборок вне проекта, вне версий и отсутствующие. Файлы не меняются."""
        if self.folder is None or self._busy:
            return

        def work(ctx: ModContext) -> None:
            report = refs.check_project(self.folder, self._git)
            for line in report.lines():
                ctx.log(line, tag="error" if report and line.startswith("  ") else "muted")
            if not report:
                ctx.log("Ссылки сборок в порядке.", tag="ok")
            self.post("refs", report)

        self._run(self._guard_refs(work), "Проверка ссылок сборок")

    def _guard_refs(self, fn):
        def run(ctx: ModContext) -> None:
            try:
                fn(ctx)
            except VcsError as e:
                self.log(f"Ссылки не проверены: {e}", tag="error")
        return run

    def _on_refs(self, report) -> None:
        self.last_refs = report
        if report:
            messagebox.showwarning("Ссылки сборок", report.warning(limit=20), parent=self.root)

    def _on_committed(self) -> None:
        self.message_var.set("")
        self.refresh()

    def restore_selected(self) -> None:
        item = self.selected
        ref = view.restore_ref(item) if item else None
        if item is None or ref is None or self._busy:
            return
        label = view.side_label(ref)
        busy_files = self.foreign_locks([item.path])
        warning = ("\n\n" + foreign_text(busy_files, "вернуть файл")) if busy_files else ""
        if not messagebox.askyesno(
                "Вернуть файл",
                f"Вернуть «{item.path}» к версии «{label}»?\n\nТекущий файл не удаляется: он сохраняется в журнале "
                f"отката, и возврат можно отменить в хабе (страница «История изменений»).{warning}", parent=self.root):
            return

        def work(ctx: ModContext) -> None:
            repo = self._repo()
            target = repo.folder / repo.checked_path(item.path)
            kompas = self._kompas_or_none(ctx) if item.path.lower().endswith(KOMPAS_SUFFIXES) else None
            if kompas is not None:
                from mkga.core import api5
                try:
                    is_open = api5.is_in_use(kompas, target)
                except KompasError:
                    is_open = True                 # не смогли проверить: безопаснее не трогать файл
                if is_open:
                    ctx.log(f"Файл {target.name} открыт в КОМПАС (сам или в составе открытой сборки): закройте "
                            "документ и повторите. Файл не изменён.", tag="error")
                    return
            with ctx.store().begin("versions", f"Вернуть {item.path} ({label})") as session:
                repo.restore(item.path, ref, session=session)
                session_id = session.info.id
            ctx.log(f"Файл {item.path} возвращён к версии «{label}». Отмена: хаб, «История изменений» "
                    f"(или python -m mkga undo {session_id}).", tag="ok")
            self.post("reload")

        self._run(self._guard(work), "Возврат файла")

    def install_git(self) -> None:
        def work(ctx: ModContext) -> None:
            git = ensure_git(lambda text: self.ask(text, "Скачать MinGit?"))
            if git is None:
                ctx.log("Git не установлен: скачивание отклонено.", tag="muted")
                return
            self._git = Path(git)
            ctx.log(f"Git готов: {git}", tag="ok")
            self.post("reload")

        self._run(self._guard(work), "Установка Git")

    def init_repo(self) -> None:
        if not messagebox.askyesno(
                "Репозиторий проекта",
                f"Создать репозиторий проекта в папке\n{self.folder}?\n\nФайлы деталей не меняются: добавятся "
                ".gitattributes (через журнал отката), служебная папка .mkga и папка .git.", parent=self.root):
            return

        def work(ctx: ModContext) -> None:
            repo = self._repo().init(store=ctx.store())
            ctx.log(f"Репозиторий проекта готов (ветка {repo.init_report.branch or 'main'}). "
                    "Напишите сообщение и нажмите «Зафиксировать», чтобы сохранить первую версию.", tag="ok")
            self.post("reload")

        self._run(self._guard(work), "Создание репозитория")

    # =========================== занятость файлов (A12) ==================================================
    def _on_locks(self, locks: list, checked: str) -> None:
        self.lock_list = list(locks)
        self.locks_view.fill(self.lock_list, checked)
        for iid, item in self.items.items():
            if self.tree.exists(iid):
                self.tree.item(iid, text=self._file_text(item), tags=self._file_tags(item))

    def _lock_of(self, path: str):
        key = lock_key(path)
        return next((lock for lock in self.lock_list if lock.key == key), None)

    def lock_suffix(self, path: str) -> str:
        """Пометка «занят: …» у файла в списках окна (и в окне конфликтов)."""
        lock = self._lock_of(path)
        return f"   · {lock.mark()}" if lock is not None else ""

    def foreign_locks(self, paths) -> list:
        """Какие из файлов взяли в работу другие люди (по последней проверке сервера)."""
        keys = {lock_key(p) for p in paths}
        return [lock for lock in self.lock_list if not lock.mine and lock.key in keys]

    # =========================== сервер: шапка =========================================================
    def _on_sync(self, state: SyncState, branches: list) -> None:
        was_merging = self.sync_state is not None and self.sync_state.merging
        self.sync_state, self.branch_list = state, branches
        self.folder_var.set(self._folder_text())
        self._update_buttons()
        self.root.after_idle(self.fit_min_size)    # длинная плашка сервера: окно не должно обрезать кнопки
        if state.merging and not was_merging and not self._dialogs:
            self.log("Слияние не закончено: нажмите «Выбрать версии…», чтобы решить, какие файлы оставить.",
                     tag="error")

    def _update_sync(self) -> None:
        st = self.sync_state
        busy = bool(self._busy)
        if self.state != "ready" or st is None:
            self.branch_btn.configure(text="Ветка")
            self.server_var.set("сервер не подключён")
            self.server_pill.configure(style="PillMuted.TLabel")
            self.pull_btn.configure(text="Получить")
            self.push_btn.configure(text="Отправить")
            for b in (self.branch_btn, self.pull_btn, self.push_btn):
                self._enable(b, False)
            self._enable(self.server_btn, not busy)
            return
        self.branch_btn.configure(text=f"Ветка: {st.branch or '—'}  ▾")
        if st.merging:
            self.server_var.set("нужен выбор версий")
            self.server_pill.configure(style="PillError.TLabel")
        else:
            self.server_var.set(f"{self._server_name(st.remote_url)}  {st.text()}" if st.connected else st.text())
            self.server_pill.configure(style="PillOk.TLabel" if st.connected and st.upstream and not st.ahead
                                       and not st.behind else "PillMuted.TLabel")
        self.pull_btn.configure(text="Выбрать версии…" if st.merging else
                                (f"Получить  ↓{st.behind}" if st.behind else "Получить"))
        self.push_btn.configure(text=f"Отправить  ↑{st.ahead}" if st.ahead else "Отправить")
        self._enable(self.branch_btn, not busy and st.has_commits and not st.merging)
        self._enable(self.pull_btn, not busy and (st.connected or st.merging))
        self._enable(self.push_btn, not busy and st.connected and st.has_commits and not st.merging)
        self._enable(self.server_btn, not busy)

    @staticmethod
    def _server_name(url: str | None) -> str:
        """Короткое имя сервера для плашки: `ivan/proekt` (сайт и вход в строке под заголовком) или имя папки."""
        if not url:
            return ""
        try:
            name = parse_remote_url(url).path
        except RemoteError:
            name = Path(url).name or url
        return name if len(name) <= 26 else "…" + name[-25:]

    def _reload_sync(self) -> None:
        if self.state != "ready" or self._closing or self.folder is None:
            return

        def work(_ctx: ModContext) -> None:
            repo = self._repo()
            if repo.is_repo():
                sync = Sync(repo)
                self.post("sync", sync.state(), sync.branches())
                self.post("locks", *locks_ui.load(sync))

        self._run(self._guard(work), "Состояние сервера")

    def show_page(self, key: str) -> None:
        """«Изменения», «Запросы на слияние» (список по кнопке «Обновить список») или «Занятость»."""
        self.page_name = key
        self._highlight_page()
        pages = {"changes": self.changes_page, "requests": self.requests_page, "locks": self.locks_page}
        for name, frame in pages.items():
            if name != key:
                frame.grid_remove()
        pages[key].grid(row=2, column=0, sticky="nsew")
        self._update_buttons()

    def _highlight_page(self) -> None:
        for key, b in self._page_btns.items():
            b.configure(style="NavActive.TButton" if key == self.page_name else "Nav.TButton")

    def server_menu(self) -> tk.Menu:
        """Меню «Сервер…» (отдельно от показа: его проверяют тесты)."""
        menu = self._menu()
        st = self.sync_state
        ready = self.state == "ready"
        connected = bool(st and st.connected)
        menu.add_command(label="Сменить сервер…" if connected else "Подключить к GitHub / GitLab…",
                         command=self.open_connect, state="normal" if ready else "disabled")
        menu.add_command(label="Проверить сервер (что нового)", command=self.fetch_server,
                         state="normal" if connected else "disabled")
        menu.add_command(label="Открыть проект на сайте", command=self.open_site,
                         state="normal" if connected else "disabled")
        menu.add_separator()
        menu.add_command(label="Получить проект с сайта…", command=self.open_clone)
        self._add_account_menu(menu, st)
        menu.add_command(label="Учётные записи…", command=self.open_accounts)
        menu.add_separator()
        self._auto_var = tk.BooleanVar(master=self.root, value=bool(self.ctx.settings.get("auto_check_server", False)))
        menu.add_checkbutton(label="Проверять сервер при открытии окна", variable=self._auto_var,
                             command=lambda: self.ctx.settings.set("auto_check_server", bool(self._auto_var.get())))
        return menu

    def _add_account_menu(self, menu: tk.Menu, st) -> None:
        """Быстрая смена аккаунта для сайта проекта: «✓ ivan», «petr», «Войти другим аккаунтом…»."""
        try:
            ref = parse_remote_url(st.remote_url) if st is not None and st.remote_url else None
            accounts = [a for a in self.credentials.accounts() if ref is not None and a.host == ref.host]
        except (RemoteError, CredentialError):
            ref, accounts = None, []
        if ref is None:
            menu.add_command(label="Войти в GitHub / GitLab…", command=self.login_any)
            return
        sub = self._menu()
        active = self.credentials.load(ref.host)
        current = active[0] if active else None
        for account in accounts:
            sub.add_command(label=("✓  " if current and account.login == current.login else "     ") + account.login,
                            command=lambda a=account: self.switch_account(a))
        if accounts:
            sub.add_separator()
        sub.add_command(label="Войти другим аккаунтом…", command=lambda: self.login_other(ref))
        if current is not None:
            sub.add_command(label=f"Выйти из {current.login}", command=lambda: self.logout_account(current))
        menu.add_cascade(label=f"Аккаунт на {ref.host}" + (f": {current.login}" if current else ""), menu=sub)

    def logout_account(self, account, parent=None) -> bool:
        """«Выйти»: после вопроса удалить токен аккаунта из Диспетчера учётных данных. True, если вышли."""
        if not messagebox.askyesno("Выйти", f"Выйти из {account.title}?\n\nТокен будет удалён из Диспетчера учётных "
                                   "данных Windows. На сайте он останется действующим: отзовите его там, если он "
                                   "больше не нужен.", parent=parent or self.root):
            return False
        try:
            self.credentials.delete(account.host, account.login)
        except CredentialError as e:
            self.log(str(e), tag="error")
            return False
        self.log(f"Выход выполнен: {account.title}.", tag="ok")
        self.folder_var.set(self._folder_text())
        return True

    def login_any(self):
        """Новый вход в любой сайт (проект ещё не подключён к серверу)."""
        return remote_ui.ConnectDialog(self, login_only=True, force_login=True,
                                       on_login=lambda _a: self.folder_var.set(self._folder_text()))

    def switch_account(self, account) -> None:
        """Сделать аккаунт основным для сайта: им пойдут «Отправить», «Получить» и запросы на слияние."""
        try:
            self.credentials.set_active(account.host, account.login)
        except CredentialError as e:
            self.log(str(e), tag="error")
            return
        self.log(f"Аккаунт для {account.host}: {account.login}.", tag="ok")
        self.folder_var.set(self._folder_text())

    def login_other(self, ref) -> None:
        def done(account) -> None:
            self.folder_var.set(self._folder_text())

        return remote_ui.ConnectDialog(self, login_only=True, on_login=done, force_login=True,
                                       web_url=f"{ref.scheme}://{ref.host}")

    def show_server_menu(self) -> None:
        self._post_menu(self.server_menu(), self.server_btn)

    def _post_menu(self, menu: tk.Menu, button: ttk.Button) -> None:
        x, y = button.winfo_rootx(), button.winfo_rooty() + button.winfo_height()
        try:
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()

    def branch_menu(self) -> tk.Menu | None:
        """Меню ветки: переключить (свои и с сервера), новая, слить в текущую, удалить, удалить на сервере."""
        st = self.sync_state
        if st is None:
            return None
        menu = self._menu()
        local = [b for b in self.branch_list if not b.remote_only]
        remote = [b for b in self.branch_list if b.remote_only]
        for b in local:
            menu.add_command(label=("✓  " if b.current else "     ") + b.name,
                             command=lambda n=b.name: self.switch_branch(n), state="disabled" if b.current else "normal")
        for b in remote:
            menu.add_command(label=f"     {b.name}  (с сервера)", command=lambda n=b.name: self.switch_branch(n))
        menu.add_separator()
        menu.add_command(label="Новая ветка…", command=self.new_branch)
        others = [b for b in local if not b.current]
        merge = self._menu()
        for b in others:
            merge.add_command(label=b.name, command=lambda n=b.name: self.merge_branch(n))
        menu.add_cascade(label=f"Слить в «{st.branch}»", menu=merge, state="normal" if others else "disabled")
        delete = self._menu()
        for b in others:
            delete.add_command(label=b.name + ("" if b.merged else "  (не слита)"),
                               command=lambda n=b.name: self.delete_branch(n),
                               state="normal" if b.merged else "disabled")
        menu.add_cascade(label="Удалить ветку", menu=delete, state="normal" if others else "disabled")
        on_server = [b for b in self.branch_list if not b.current and (b.remote_only or b.upstream)]
        server = self._menu()
        for b in on_server:
            server.add_command(label=b.name, command=lambda n=b.name: self.delete_remote_branch(n))
        menu.add_cascade(label="Удалить ветку на сервере", menu=server, state="normal" if on_server else "disabled")
        return menu

    def show_branch_menu(self) -> None:
        menu = self.branch_menu()
        if menu is not None:
            self._post_menu(menu, self.branch_btn)

    # =========================== сервер: действия ======================================================
    def _after_change(self, ctx: ModContext, result) -> None:
        """Итог получения или слияния: журнал; конфликты открывают окно выбора версий."""
        ctx.log(result.text(), tag="ok" if result.kind != CONFLICTS else "error")
        if result.session_id:
            ctx.log(f"Прежние файлы в журнале отката: хаб, «История изменений» (или python -m mkga undo "
                    f"{result.session_id}).", tag="muted")
        self.post("reload")
        if result.kind == CONFLICTS:
            self.post("conflicts")

    def _with_clean(self, ctx: ModContext, sync: Sync, label: str, action):
        """Выполнить действие; если есть незафиксированные изменения проекта, предложить автоснимок."""
        try:
            return action()
        except DirtyError as e:
            if not e.project:
                raise VcsError(f"{e} Среди них файлы не из проекта MKGA: зафиксируйте их своим git-инструментом.") \
                    from None
            shown = "\n".join(f"  {p}" for p in e.files[:10]) + ("\n  …" if len(e.files) > 10 else "")
            if not self.ask(f"Есть незафиксированные изменения:\n{shown}\n\nMKGA зафиксирует их автоснимком "
                            f"«до: {label}», чтобы ничего не потерять, и продолжит.", "Зафиксировать и продолжить?"):
                ctx.log("Ничего не изменено: сначала зафиксируйте изменения.", tag="muted")
                return None
            commit = sync.repo.snapshot_before(label)
            ctx.log(f"Автоснимок {commit[:7] if commit else '—'}: «до: {label}».", tag="muted")
            return action()

    def pull(self) -> None:
        """«Получить»: fetch, затем перемотка или слияние через сессию отката. Во время слияния: окно конфликтов."""
        if self.sync_state is not None and self.sync_state.merging:
            self.open_conflicts()
            return

        def work(ctx: ModContext) -> None:
            sync = Sync(self._repo())
            is_open = self.is_open_fn(ctx)
            result = self._with_clean(ctx, sync, "получить с сервера", lambda: sync.pull(
                ctx.store(), is_open=is_open, on_line=self.progress_line, cancel=self.cancelled))
            if result is None:
                return
            if result.kind == NO_REMOTE_BRANCH:
                ctx.log(result.text(), tag="muted")
                return
            self._after_change(ctx, result)

        self.run_network(work, "Получение с сервера")

    def push_work(self, ctx: ModContext, sync: Sync) -> bool:
        """Рабочий поток: предупреждения о размере (вопрос), затем отправка. False: человек отказался."""
        warnings = sync.push_warnings()
        report = self.refs_report(ctx)
        if report:
            warnings.append(report.warning())
        if warnings and not self.ask("\n\n".join(warnings), "Всё равно отправить?"):
            ctx.log("Отправка отменена.", tag="muted")
            return False
        locks = Locks(sync)
        outgoing = locks.outgoing_paths()
        busy_files = locks.foreign(outgoing)
        if busy_files and not self.ask(foreign_text(busy_files, "отправить изменения"), "Всё равно отправить?"):
            ctx.log("Отправка отменена: файлы в работе у других людей.", tag="muted")
            return False
        branch = sync.push(on_line=self.progress_line, cancel=self.cancelled)
        ctx.log(f"Отправлено на сервер: ветка {branch}.", tag="ok")
        locks_ui.release_after_push(self, ctx, sync, locks.own(outgoing))
        return True

    def push(self) -> None:
        def work(ctx: ModContext) -> None:
            self.push_work(ctx, Sync(self._repo()))

        self.run_network(work, "Отправка на сервер")

    def fetch_server(self, quiet: bool = False) -> None:
        """«Проверить сервер»: что нового (файлы не меняются)."""
        if self.folder is None:
            return

        def work(ctx: ModContext) -> None:
            repo = self._repo()
            if not repo.is_repo():
                return
            sync = Sync(repo)
            if sync.remote_url() is None:
                if not quiet:
                    ctx.log("Сервер не подключён.", tag="muted")
                return
            sync.fetch(on_line=self.progress_line, cancel=self.cancelled)
            ctx.log(f"Сервер проверен: {sync.state().text()}.", tag="ok")

        self.run_network(work, "Проверка сервера")

    def open_site(self) -> None:
        st = self.sync_state
        if st and st.remote_url:
            try:
                self.open_url(parse_remote_url(st.remote_url).web_url)
            except RemoteError as e:
                self.log(str(e), tag="error")

    def open_connect(self):
        return remote_ui.ConnectDialog(self)

    def open_clone(self):
        return remote_ui.CloneDialog(self, ask_folder=self._ask_folder)

    def open_accounts(self):
        return remote_ui.AccountsDialog(self)

    def open_conflicts(self) -> None:
        """Окно выбора версий (список файлов читается в рабочем потоке)."""
        if any(isinstance(d, remote_ui.ConflictsDialog) for d in self._dialogs):
            return

        def work(_ctx: ModContext) -> None:
            sync = Sync(self._repo())
            if sync.merging():
                self.post("conflict_items", sync.conflict_items(), sync.theirs_label())

        self._run(self.guard(work), "Конфликты")

    def _on_conflict_items(self, items: list, label: str) -> None:
        if any(isinstance(d, remote_ui.ConflictsDialog) for d in self._dialogs):
            return
        if items:
            remote_ui.ConflictsDialog(self, items, label)
        else:
            self.log("Конфликтов в файлах проекта нет: закончите слияние своим git-инструментом или отмените его.",
                     tag="muted")

    def new_branch(self):
        def create(name: str) -> None:
            def work(ctx: ModContext) -> None:
                ctx.log(f"Создана ветка «{Sync(self._repo()).create_branch(name)}», вы в ней.", tag="ok")
                self.post("reload")

            self._run(self.guard(work), "Новая ветка")

        return remote_ui.ask_text(self, "Новая ветка", "Имя новой ветки (от текущей версии, файлы не меняются):",
                                  on_ok=create)

    def switch_branch(self, name: str) -> None:
        def work(ctx: ModContext) -> None:
            sync = Sync(self._repo())
            is_open = self.is_open_fn(ctx)
            result = self._with_clean(ctx, sync, f"перейти в ветку {name}",
                                      lambda: sync.switch_branch(name, ctx.store(), is_open=is_open))
            if result is None:
                return
            ctx.log(f"Вы в ветке «{name}»: файлов изменено {len(result.files)}.", tag="ok")
            if result.session_id:
                ctx.log(f"Прежние файлы в журнале отката (python -m mkga undo {result.session_id}).", tag="muted")
            self.post("reload")

        self._run(self.guard(work), "Переключение ветки")

    def merge_branch(self, name: str) -> None:
        current = self.sync_state.branch if self.sync_state else ""
        if not messagebox.askyesno("Слить ветку", f"Слить ветку «{name}» в «{current}»?\n\nЗатронутые файлы "
                                   "попадут в журнал отката; если файл изменён в обеих ветках, MKGA спросит, какую "
                                   "версию оставить.", parent=self.root):
            return

        def work(ctx: ModContext) -> None:
            sync = Sync(self._repo())
            is_open = self.is_open_fn(ctx)
            result = self._with_clean(ctx, sync, f"слить ветку {name}",
                                      lambda: sync.merge_branch(name, ctx.store(), is_open=is_open))
            if result is not None:
                self._after_change(ctx, result)

        self._run(self.guard(work), "Слияние ветки")

    def delete_branch(self, name: str) -> None:
        if not messagebox.askyesno("Удалить ветку", f"Удалить ветку «{name}»? Она уже слита, её фиксации остаются в "
                                   "истории. Ветка на сервере не удаляется.", parent=self.root):
            return

        def work(ctx: ModContext) -> None:
            Sync(self._repo()).delete_branch(name)
            ctx.log(f"Ветка «{name}» удалена.", tag="ok")
            self.post("reload")

        self._run(self.guard(work), "Удаление ветки")

    def delete_remote_branch(self, name: str) -> None:
        if not messagebox.askyesno("Удалить ветку на сервере", f"Удалить ветку «{name}» на сервере? Её увидят "
                                   "удалённой все, кто работает с проектом. Ветка на этом компьютере остаётся.",
                                   parent=self.root):
            return

        def work(ctx: ModContext) -> None:
            Sync(self._repo()).delete_remote_branch(name, on_line=self.progress_line, cancel=self.cancelled)
            ctx.log(f"Ветка «{name}» удалена на сервере.", tag="ok")

        self.run_network(work, "Удаление ветки на сервере")

    # =========================== запросы на слияние ====================================================
    def load_requests(self) -> None:
        def work(ctx: ModContext) -> None:
            provider, ref = self.server_provider(Sync(self._repo()))
            self.post("requests", provider.list_pull_requests(ref.path), f"{provider.name}, {ref.path}")

        self.run_network(work, "Запросы на слияние")

    def _on_requests(self, items: list, where: str) -> None:
        self.requests = items
        tree = self.req_tree
        tree.delete(*tree.get_children())
        for i, pr in enumerate(items):
            title = f"№{pr.number}  {pr.title}" + ("  (черновик)" if pr.draft else "")
            tree.insert("", "end", iid=f"pr{i}", text=title,
                        values=(f"{pr.source} → {pr.target}", pr.author, CHECK_WORDS.get(pr.checks, pr.checks)))
        if where:
            self.requests_var.set(f"{where}: открытых запросов {len(items)}." if items else
                                  f"{where}: открытых запросов нет.")
        else:
            self.requests_var.set("Нажмите «Обновить список»: MKGA спросит сайт об открытых запросах.")
        self._update_buttons()

    def _selected_request(self):
        sel = self.req_tree.selection()
        return self.requests[int(sel[0][2:])] if sel and sel[0].startswith("pr") else None

    def create_request(self):
        st = self.sync_state
        if st is None or not st.branch:
            return None
        targets = [b.name for b in self.branch_list if b.name != st.branch and (b.upstream or b.remote_only)]
        for main in ("master", "main"):
            if main in targets:
                targets.remove(main)
                targets.insert(0, main)
        title = self.history[0].message if self.history else ""
        return remote_ui.PullRequestDialog(self, st.branch, targets or ["main"], title)

    def open_request(self) -> None:
        pr = self._selected_request()
        if pr is not None:
            self.open_url(pr.web_url)

    def merge_request(self) -> None:
        pr = self._selected_request()
        if pr is None:
            return
        checks = CHECK_WORDS.get(pr.checks, pr.checks)
        if not messagebox.askyesno("Слить запрос", f"Слить запрос №{pr.number} «{pr.title}» ({pr.source} → "
                                   f"{pr.target}) на сайте?\n\nПроверки: {checks}. Файлы на этом компьютере не "
                                   "меняются: чтобы забрать результат, потом нажмите «Получить».", parent=self.root):
            return

        def work(ctx: ModContext) -> None:
            provider, ref = self.server_provider(Sync(self._repo()))
            provider.merge_pull_request(ref.path, pr.number)
            ctx.log(f"Запрос №{pr.number} слит на сайте. Нажмите «Получить», чтобы забрать результат.", tag="ok")
            self.post("requests_reload")

        self.run_network(work, "Слияние запроса")

    # =========================== закрытие ========================================================
    def close(self) -> None:
        for dialog in list(self._dialogs):
            dialog.close()
        self._photos.clear()
        super().close()


def run_app(ctx: ModContext) -> None:
    """Открыть окно мода: последняя папка проекта из настроек мода (если она ещё есть), иначе выбор папки."""
    last = ctx.settings.get("folder")
    folder = Path(last) if last and Path(last).is_dir() else None
    VersionsWindow(ctx, folder).mainloop()
