"""Страница «Занятость» окна GitCAD (задача A12): кто какой файл взял в работу.

Логика без интерфейса в ядре: `mkga/vcs/locks.py`. Здесь только страница: список занятых файлов по последней проверке
сервера (кто, с какого времени, ветка), время проверки, «Проверить сервер», «Взять в работу…» (выбор файлов проекта)
и «Освободить» (своё сразу, чужое только после отдельного вопроса). Сеть только по нажатию, в рабочем потоке окна,
с кнопкой «Отмена» (`win.run_network`). Файлы проекта страница не меняет: записи живут на сервере в служебных ссылках
git вне веток.
"""

from __future__ import annotations

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from mkga.runner import ModContext
from mkga.vcs.git import VcsError
from mkga.vcs.locks import Locks
from mkga.vcs.sync import Sync

LIMITS = ("«Взять в работу» ставит на сервере отметку, которую видят коллеги после «Проверить сервер» или «Получить». "
          "Это предупреждение, а не запрет: файл на диске всё равно может изменить любая программа. Без связи с "
          "сервером чужие отметки не видны или устарели.")


def load(sync: Sync) -> tuple[list, str]:
    """Рабочий поток: занятые файлы и подпись о последней проверке (без сети)."""
    if sync.remote_url() is None:
        return [], "сервер не подключён: занятость хранится на сервере"
    try:
        locks = Locks(sync)
        return locks.all(), locks.checked_text()
    except VcsError as e:
        return [], f"занятость не прочитана: {e}"


class LocksPage:
    """Страница «Занятость». `win` это `VersionsWindow` (рабочий поток, журнал, вопросы, «Отмена»)."""

    def __init__(self, win, parent: tk.Misc):
        self.win = win
        t = win.theme
        self.frame = page = ttk.Frame(parent, padding=(t.pad, t.pad_small, t.pad, 0))
        page.columnconfigure(0, weight=1)
        page.rowconfigure(2, weight=1)
        self.checked_var = tk.StringVar(value="Занятость: сервер ещё не проверялся: чужие отметки не видны.")
        ttk.Label(page, textvariable=self.checked_var, style="Muted.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(page, text=LIMITS, style="Small.Muted.TLabel", wraplength=t.px(860), justify="left").grid(
            row=1, column=0, sticky="ew", pady=(0, t.pad_small))
        card = t.card(page, padding=t.pad_small)
        card.grid(row=2, column=0, sticky="nsew")
        card.columnconfigure(0, weight=1)
        card.rowconfigure(0, weight=1)
        columns = (("who", "Кто", 170), ("since", "С какого времени", 140), ("branch", "Ветка", 110))
        self.tree = ttk.Treeview(card, columns=[c for c, _t, _w in columns], show="tree headings",
                                 selectmode="extended", height=5)
        self.tree.heading("#0", text="Файл", anchor="w")
        self.tree.column("#0", width=t.px(320), stretch=True)
        for key, title, width in columns:
            self.tree.heading(key, text=title, anchor="w")
            self.tree.column(key, width=t.px(width), stretch=False)
        self.tree.tag_configure("muted", foreground=t.palette.muted)
        self.tree.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(card, orient="vertical", command=self.tree.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self.update())
        bar = ttk.Frame(page, padding=(0, t.pad_small, 0, 0))
        bar.grid(row=3, column=0, sticky="ew")
        self.check_btn = ttk.Button(bar, text=win.label("Проверить сервер", "refresh"), style="Ghost.TButton",
                                    command=win.fetch_server)
        self.check_btn.pack(side="left")
        self.take_btn = ttk.Button(bar, text="Взять в работу…", style="Primary.TButton", command=self.take)
        self.take_btn.pack(side="left", padx=(t.pad_small, 0))
        self.release_btn = ttk.Button(bar, text="Освободить", style="TButton", command=self.release)
        self.release_btn.pack(side="left", padx=(t.pad_small, 0))
        self.rows: dict[str, object] = {}
        win._buttons += [self.check_btn, self.take_btn, self.release_btn]

    # --- показ ---------------------------------------------------------------------------------
    def fill(self, locks: list, checked: str) -> None:
        keep = {self.rows[i].path for i in self.tree.selection() if i in self.rows}
        self.tree.delete(*self.tree.get_children())
        self.rows.clear()
        self.checked_var.set(f"Занятость: {checked}.")
        if not locks:
            self.tree.insert("", "end", text="Занятых файлов нет", tags=("muted",))
        for i, lock in enumerate(locks):
            iid = f"l{i}"
            self.tree.insert("", "end", iid=iid, text=lock.path,
                             values=("вы" if lock.mine else lock.who, lock.since_text, lock.branch or "—"))
            self.rows[iid] = lock
            if lock.path in keep:
                self.tree.selection_add(iid)
        self.update()

    def selected(self) -> list:
        return [self.rows[i] for i in self.tree.selection() if i in self.rows]

    def update(self) -> None:
        win = self.win
        busy = bool(win._busy)
        connected = win.state == "ready" and win.sync_state is not None and win.sync_state.connected
        win._enable(self.check_btn, connected and not busy)
        win._enable(self.take_btn, connected and not busy)
        win._enable(self.release_btn, connected and not busy and bool(self.selected()))
        others = [lock for lock in self.selected() if not lock.mine]
        self.release_btn.configure(text="Снять чужую занятость…" if others else "Освободить")

    # --- действия ------------------------------------------------------------------------------
    def take(self) -> None:
        """«Взять в работу…»: выбрать файлы проекта и занять их на сервере (все или ни одного)."""
        win = self.win
        if win._busy or win.folder is None:
            return
        chosen = filedialog.askopenfilenames(parent=win.root, title="Взять в работу: файлы проекта",
                                             initialdir=str(win.folder))
        if chosen:
            self.take_paths([str(p) for p in chosen])

    def take_paths(self, paths: list[str]) -> None:
        win = self.win

        def work(ctx: ModContext) -> None:
            taken = Locks(Sync(win.repo())).lock(paths, on_line=win.progress_line, cancel=win.cancelled)
            ctx.log("Взято в работу (коллеги увидят после «Проверить сервер»): "
                    + ", ".join(lock.path for lock in taken), tag="ok")

        win.run_network(work, "Взять в работу")

    def release(self) -> None:
        """«Освободить» выбранные. Чужая занятость снимается только после отдельного вопроса."""
        win = self.win
        chosen = self.selected()
        if win._busy or not chosen:
            return
        others = [lock for lock in chosen if not lock.mine]
        if others:
            names = "\n".join(f"  {lock.path}: {lock.text()}" for lock in others)
            if not messagebox.askyesno(
                    "Снять чужую занятость",
                    f"Эти файлы взяли в работу другие люди:\n{names}\n\nСнимать чужую отметку стоит, только если "
                    "человек не может сделать это сам (например, в отпуске) и вы с ним или руководителем договорились. "
                    "Его изменения в файлах это не трогает. Снять?", parent=win.root):
                win.log("Чужая занятость не снята.", tag="muted")
                return
        paths = [lock.path for lock in chosen]

        def work(ctx: ModContext) -> None:
            free = Locks(Sync(win.repo())).unlock(paths, others=bool(others), on_line=win.progress_line,
                                                  cancel=win.cancelled)
            ctx.log("Освобождены: " + ", ".join(free), tag="ok")

        win.run_network(work, "Освободить")


def release_after_push(win, ctx: ModContext, sync: Sync, own: list) -> None:
    """Рабочий поток после отправки: предложить освободить свои файлы, изменения которых ушли на сервер."""
    if not own:
        return
    names = "\n".join(f"  {lock.path}" for lock in own)
    if not win.ask(f"Изменения этих файлов отправлены, а файлы всё ещё в работе у вас:\n{names}\n\nОсвободить их, "
                   "чтобы коллеги могли взять их в работу?", "Освободить?"):
        ctx.log("Файлы остаются в работе у вас: освободить можно на странице «Занятость».", tag="muted")
        return
    free = Locks(sync).unlock([lock.path for lock in own], on_line=win.progress_line, cancel=win.cancelled)
    ctx.log("Освобождены: " + ", ".join(free), tag="ok")


__all__ = ["LIMITS", "LocksPage", "load", "release_after_push"]
