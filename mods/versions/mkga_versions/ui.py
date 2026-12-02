"""Окно мода «Версии проекта» (задача A07): папка проекта как панель Source Control в VS Code.

Слева дерево «Изменения» (новые, изменённые, удалённые файлы на диске) и «История» (фиксации, раскрываются в файлы),
под ним поле сообщения и «Зафиксировать». Справа различия выбранного файла: вкладки «Сводка», «Рецепт», «Картинки»
(«было/стало») и кнопка «Вернуть этот файл».

Правила (`docs/AI_AND_VERSIONS.md`, п. 5; `docs/PRINCIPLES.md`):

- окно не меняет файлы без явного нажатия «Зафиксировать», «Вернуть этот файл» или «Создать репозиторий»;
- возврат идёт только через сессию отката (`ctx.backups`): прежний файл в журнале, откат в хабе («История изменений»);
  файл, открытый в КОМПАС, не возвращается (сохранение в КОМПАС потом затёрло бы возврат);
- сводки и картинки читаются из временных копий версий, рабочий файл пользователя в КОМПАС не открывается;
- git, КОМПАС и картинки работают в рабочем потоке, окно не зависает; без git окно предлагает скачать MinGit
  (только по согласию, `mkga.vcs.git.ensure_git`), без КОМПАСа работает всё, кроме чтения деталей.

Логика без интерфейса в ядре: `mkga/vcs/view.py` (git, сводки, рецепты, картинки; ею же пользуется MCP). Здесь только окно.
Папка проекта выбирается в окне («Папка…») и запоминается в настройках мода.
"""

from __future__ import annotations

import base64
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

from tkinter import filedialog

from mkga.core.kompas import KompasError
from mkga.runner import ModContext
from mkga.ui.base import WindowBase
from mkga.ui.theme import LIGHT, Palette
from mkga.vcs import view
from mkga.vcs.git import VcsError, ensure_git, find_git
from mkga.vcs.repo import Repo

TABS = (("summary", "Сводка"), ("recipe", "Рецепт"), ("images", "Картинки"))
IMAGE_BOX = 300          # картинка версии вписывается в квадрат этого размера (логические px)
HISTORY_LIMIT = 100


class VersionsWindow(WindowBase):
    def __init__(self, ctx: ModContext, folder: str | Path | None = None, *, palette: Palette = LIGHT,
                 git: str | Path | None = None, folder_label: str | None = None, auto_kompas: bool = True,
                 ask_folder=None):
        self.folder = Path(folder).expanduser() if folder else None
        self._git = Path(git) if git is not None else None
        self._fixed_label = folder_label                # подпись папки вместо пути (снимки окна)
        self._auto_kompas = auto_kompas
        self._ask_folder = ask_folder or filedialog.askdirectory
        super().__init__(ctx, self._title_text(), size=(1180, 720), min_size=(940, 560), palette=palette)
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
                              ("reload", self.refresh)):
            self.register(kind, handler)
        self._build()
        self.refresh()
        if auto_kompas:
            self._queued.append(self.check_kompas)

    # =========================== построение ===========================================================
    def _build(self) -> None:
        t, root = self.theme, self.page
        root.columnconfigure(0, weight=1)
        root.rowconfigure(1, weight=1)

        head = ttk.Frame(root, padding=(t.pad, t.pad, t.pad, 0))
        head.grid(row=0, column=0, sticky="ew")
        head.columnconfigure(0, weight=1)
        ttk.Label(head, text="Версии проекта", style="Title.TLabel").grid(row=0, column=0, sticky="w")
        self.folder_var = tk.StringVar(value=self._folder_text())
        ttk.Label(head, textvariable=self.folder_var, style="Small.Muted.TLabel").grid(row=1, column=0, sticky="w")
        pill, check = self.build_kompas_pill(head)
        pill.grid(row=0, column=1, rowspan=2, padx=(t.pad, t.pad_small))
        check.grid(row=0, column=2, rowspan=2)
        self.folder_btn = ttk.Button(head, text="Папка…", style="Ghost.TButton", command=self.choose_folder)
        self.folder_btn.grid(row=0, column=3, rowspan=2, padx=(t.pad_small, 0))
        self.refresh_btn = ttk.Button(head, text=self.label("Обновить", "refresh"), style="Ghost.TButton",
                                      command=self.refresh)
        self.refresh_btn.grid(row=0, column=4, rowspan=2, padx=(t.pad_small, 0))
        self._buttons += [self.folder_btn, self.refresh_btn]

        body = ttk.Frame(root, padding=(t.pad, t.pad, t.pad, 0))
        body.grid(row=1, column=0, sticky="nsew")
        body.columnconfigure(0, weight=0, minsize=t.px(330))
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)
        self._build_left(body).grid(row=0, column=0, sticky="nsew", padx=(0, t.pad))
        self._build_right(body).grid(row=0, column=1, sticky="nsew")

        self.build_log_card(root, height=3).grid(row=2, column=0, sticky="ew", padx=t.pad, pady=(t.pad, 0))
        self.build_footer(root).grid(row=3, column=0, sticky="ew")

    def _build_left(self, parent: tk.Misc) -> ttk.Frame:
        t = self.theme
        left = ttk.Frame(parent)
        left.columnconfigure(0, weight=1)
        left.rowconfigure(0, weight=1)
        card = t.card(left, padding=t.pad_small)
        card.grid(row=0, column=0, sticky="nsew")
        card.columnconfigure(0, weight=1)
        card.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(card, columns=("id",), show="tree", selectmode="browse", height=8)
        self.tree.column("#0", width=t.px(250), stretch=True)
        self.tree.column("id", width=t.px(64), stretch=False, anchor="e")
        self.tree.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(card, orient="vertical", command=self.tree.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.tag_configure("group", font=t.font_heading)
        self.tree.tag_configure("muted", foreground=t.palette.muted)
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._on_select())
        self.tree.bind("<<TreeviewOpen>>", lambda _e: self._on_open())

        # Заглушка поверх дерева: нет git, папка не репозиторий, ошибка (с кнопкой действия).
        self.notice = ttk.Frame(card, style="CardInner.TFrame", padding=t.pad)
        self.notice.columnconfigure(0, weight=1)
        self.notice_text = ttk.Label(self.notice, style="Card.TLabel", wraplength=t.px(280), justify="left")
        self.notice_text.grid(row=0, column=0, sticky="ew")
        self.notice_btn = ttk.Button(self.notice, style="Card.Primary.TButton")
        self.notice_btn.grid(row=1, column=0, sticky="w", pady=(t.pad, 0))
        self._buttons.append(self.notice_btn)

        bar = ttk.Frame(left, padding=(0, t.pad_small, 0, 0))
        bar.grid(row=1, column=0, sticky="ew")
        bar.columnconfigure(0, weight=1)
        ttk.Label(bar, text="Сообщение фиксации", style="Small.Muted.TLabel").grid(row=0, column=0, sticky="w")
        self.message_var = tk.StringVar()
        self.message_entry = ttk.Entry(bar, textvariable=self.message_var)
        self.message_entry.grid(row=1, column=0, sticky="ew")
        self.message_entry.bind("<Return>", lambda _e: self.commit())
        self.commit_btn = ttk.Button(bar, text=self.label("Зафиксировать", "check"), style="Primary.TButton",
                                     command=self.commit)
        self.commit_btn.grid(row=1, column=1, padx=(t.pad_small, 0))
        self._buttons.append(self.commit_btn)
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
        self.text = tk.Text(self.text_box, wrap="none", state="disabled", height=10, width=60, font=t.font_mono, relief="flat", borderwidth=0,
                            background=p.surface, foreground=p.text, insertbackground=p.text,
                            selectbackground=p.accent_soft, highlightthickness=0, padx=t.px(8), pady=t.px(6))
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
        self._update_buttons()
        return right

    # =========================== фоновые действия по очереди ==========================================
    def _run(self, fn, title: str) -> None:
        """Выполнить в рабочем потоке; если занято, после текущего действия (а не потерять нажатие)."""
        if self._busy:
            self._queued.append(lambda: self.run_in_background(fn, title))
        else:
            self.run_in_background(fn, title)

    def on_busy_changed(self, busy: bool) -> None:
        self._update_buttons()
        if busy or self._closing:
            return
        if self._queued:
            self.root.after_idle(self._queued.pop(0))
        elif self._diff_wanted:
            self._diff_wanted = False
            self.root.after_idle(self._request_diff)

    def _repo(self) -> Repo:
        return Repo(self.folder, git=self._git)

    # =========================== папка проекта ========================================================
    def _title_text(self) -> str:
        return f"Версии проекта: MKGA — {self.folder.name or self.folder}" if self.folder else "Версии проекта: MKGA"

    def _folder_text(self) -> str:
        if self._fixed_label:
            return self._fixed_label
        return str(self.folder) if self.folder else "Папка проекта не выбрана"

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
        self.folder_var.set(self._folder_text())
        self.root.title(self._title_text())
        self._cache.clear()
        self.selected = None
        self.message_var.set("")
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
        """Перечитать изменения и историю (git в рабочем потоке)."""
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
            texts = {
                "nofolder": ("Выберите папку проекта с деталями. Её содержимое не меняется, пока вы сами не нажмёте "
                             "«Создать репозиторий», «Зафиксировать» или «Вернуть этот файл».",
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

    def _insert_file(self, parent: str, item: view.FileItem) -> str:
        iid = self._new_iid()
        self.tree.insert(parent, "end", iid=iid, text=f"{view.MARKS.get(item.kind, '?')}  {item.path}")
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
        self.file_var.set(f"{item.path}:  {view.side_label(item.before)}  →  {view.side_label(item.after)}")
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

        def work(ctx: ModContext) -> None:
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

    def _on_committed(self) -> None:
        self.message_var.set("")
        self.refresh()

    def restore_selected(self) -> None:
        item = self.selected
        ref = view.restore_ref(item) if item else None
        if item is None or ref is None or self._busy:
            return
        label = view.side_label(ref)
        if not messagebox.askyesno(
                "Вернуть файл",
                f"Вернуть «{item.path}» к версии «{label}»?\n\nТекущий файл не удаляется: он сохраняется в журнале "
                "отката, и возврат можно отменить в хабе (страница «История изменений»).", parent=self.root):
            return

        def work(ctx: ModContext) -> None:
            repo = self._repo()
            target = repo.folder / repo.checked_path(item.path)
            kompas = self._kompas_or_none(ctx) if item.is_part else None
            if kompas is not None:
                from mkga.core import api5
                try:
                    is_open = api5.is_open(kompas, target)
                except KompasError:
                    is_open = True                 # не смогли проверить: безопаснее не трогать файл
                if is_open:
                    ctx.log(f"Файл {target.name} открыт в КОМПАС: закройте документ и повторите. Файл не изменён.",
                            tag="error")
                    return
            with ctx.backups.begin("versions", f"Вернуть {item.path} ({label})") as session:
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
            repo = self._repo().init(store=ctx.backups)
            ctx.log(f"Репозиторий проекта готов (ветка {repo.init_report.branch or 'main'}). "
                    "Напишите сообщение и нажмите «Зафиксировать», чтобы сохранить первую версию.", tag="ok")
            self.post("reload")

        self._run(self._guard(work), "Создание репозитория")

    def close(self) -> None:
        self._photos.clear()
        super().close()


def run_app(ctx: ModContext) -> None:
    """Открыть окно мода: последняя папка проекта из настроек мода (если она ещё есть), иначе выбор папки."""
    last = ctx.settings.get("folder")
    folder = Path(last) if last and Path(last).is_dir() else None
    VersionsWindow(ctx, folder).mainloop()
