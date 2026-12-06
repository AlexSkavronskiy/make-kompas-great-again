"""Модель хаба без интерфейса: объединение каталога и установленных модов, поиск, история изменений,
тексты планов (что будет сделано до подтверждения).

Отдельно от окна, чтобы логику можно было проверять обычными тестами.
"""

from __future__ import annotations

import dataclasses
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

from .core.safe_io import COMMITTED, CREATE, DELETE, MODIFY, OPEN, ROLLED_BACK, UNDONE, BackupStore, Operation
from .installer import INSTALL, KEEP, REMOVE, REPLACE, PlannedChange
from .manifest import Manifest
from .release_stage import label as stage_label
from .registry import RegistryEntry

AVAILABLE, INSTALLED, UPDATE, LOCAL = "available", "installed", "update", "local"

STATE_LABEL = {
    AVAILABLE: "Не установлен",
    INSTALLED: "Установлен",
    UPDATE: "Есть обновление",
    LOCAL: "Свой (не из каталога)",
}


# Что есть в собранной версии (exe): стандартная библиотека и эти пакеты. Остальное из `requires` манифеста недоступно.
BUNDLED_PACKAGES = {"pywin32"}


def missing_requirements(manifest: Manifest, frozen: bool | None = None) -> list[str]:
    """Пакеты из `requires` мода, которых нет в этой сборке. В исходниках (не exe) пакеты ставит сам пользователь: пусто."""
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    if not frozen:
        return []
    out = []
    for requirement in manifest.requires:
        name = re.split(r"[<>=!~;\[ ]", requirement.strip(), maxsplit=1)[0].lower().replace("_", "-")
        if name and name not in BUNDLED_PACKAGES:
            out.append(requirement)
    return out


def parse_version(text: str) -> tuple[int, ...] | None:
    """«v1.2.3» или «1.2.3» -> (1, 2, 3); для непонятной строки None."""
    parts = text.strip().lstrip("vV").split(".")
    try:
        return tuple(int(p) for p in parts)
    except ValueError:
        return None


@dataclass(frozen=True)
class ModRow:
    id: str
    name: str
    description: str
    tags: tuple[str, ...]
    state: str
    installed_version: str | None = None    # версия установленного мода
    latest_tag: str | None = None           # тег в каталоге (например «v0.2.0»)
    manifest: Manifest | None = None        # есть, если мод установлен
    entry: RegistryEntry | None = None      # есть, если мод есть в каталоге

    @property
    def state_label(self) -> str:
        return STATE_LABEL[self.state]

    @property
    def is_installed(self) -> bool:
        return self.manifest is not None

    @property
    def can_install(self) -> bool:
        """Установить или обновить можно только то, что есть в каталоге и ещё не актуально."""
        return self.entry is not None and self.state in (AVAILABLE, UPDATE)

    @property
    def version_text(self) -> str:
        if self.installed_version:
            return self.installed_version
        return (self.latest_tag or "").lstrip("vV")


def _state(entry: RegistryEntry | None, manifest: Manifest | None) -> str:
    if manifest is None:
        return AVAILABLE
    if entry is None:
        return LOCAL
    latest, have = parse_version(entry.tag), parse_version(manifest.version)
    if latest is not None and have is not None:
        return UPDATE if latest > have else INSTALLED
    return INSTALLED if entry.tag.lstrip("vV") == manifest.version else UPDATE


def build_rows(entries: Iterable[RegistryEntry], installed: Iterable[Manifest]) -> list[ModRow]:
    """Одна строка на мод: из каталога, установленный или то и другое. Сортировка по названию."""
    catalog = {e.id: e for e in entries}
    local = {m.id: m for m in installed}
    rows = []
    for mod_id in sorted(set(catalog) | set(local)):
        entry, manifest = catalog.get(mod_id), local.get(mod_id)
        rows.append(ModRow(
            id=mod_id,
            name=(manifest.name if manifest else entry.name),
            description=(manifest.description if manifest else entry.description),
            tags=tuple(manifest.tags if manifest and manifest.tags else (entry.tags if entry else ())),
            state=_state(entry, manifest),
            installed_version=manifest.version if manifest else None,
            latest_tag=entry.tag if entry else None,
            manifest=manifest,
            entry=entry,
        ))
    return sorted(rows, key=lambda r: r.name.lower())


def filter_rows(rows: Iterable[ModRow], query: str = "", only_installed: bool = False) -> list[ModRow]:
    """Поиск без учёта регистра по id, названию, описанию и тегам; все слова должны найтись."""
    words = query.lower().split()
    out = []
    for r in rows:
        if only_installed and not r.is_installed:
            continue
        haystack = " ".join((r.id, r.name, r.description, *r.tags)).lower()
        if all(w in haystack for w in words):
            out.append(r)
    return out


# --- история изменений файлов (откат) ------------------------------------------------------------

HISTORY_STATUS = {
    COMMITTED: "Применено",
    UNDONE: "Откачено",
    ROLLED_BACK: "Отменено из-за ошибки",
    OPEN: "Прервано",
}


ACTION_LABEL = {CREATE: "Создан", MODIFY: "Изменён", DELETE: "Удалён"}


def format_size(size: int | None) -> str:
    """Размер для людей: «512 Б», «12,3 КБ», «1,5 МБ»; None: «—»."""
    if size is None:
        return "—"
    if size < 1024:
        return f"{size} Б"
    for unit in ("КБ", "МБ", "ГБ"):
        size /= 1024
        if size < 1024 or unit == "ГБ":
            return f"{size:.1f} {unit}".replace(".", ",")
    return ""  # недостижимо


def fit_middle(name: str, fits, ellipsis: str = "…") -> str:
    """Сократить имя файла серединой так, чтобы `fits(text)` было истинно, сохранив расширение целиком.

    «Фрактальный литой кронштейн.m3d» → «Фрактальный…штейн.m3d»: у двух файлов с одинаковым началом остаются видны
    расширения (`.m3d` и `.mkga.json`), иначе таблица обрезает конец и файлы не различить. `fits` меряет текст
    (в окне это ширина шрифта в столбце), без окна можно передать проверку длины.
    """
    if fits(name):
        return name
    suffix = "".join(Path(name).suffixes)
    if len(suffix) > 12 or len(suffix) >= len(name):     # «точки» в середине имени, а не расширение
        suffix = ""
    stem = name[:len(name) - len(suffix)]
    head_tail = len(stem)
    best = ellipsis + suffix
    lo, hi = 0, head_tail
    while lo <= hi:                                       # сколько символов имени оставить (поровну с краёв)
        keep = (lo + hi) // 2
        head = (keep + 1) // 2
        tail = keep // 2
        text = stem[:head] + ellipsis + (stem[len(stem) - tail:] if tail else "") + suffix
        if fits(text):
            best, lo = text, keep + 1
        else:
            hi = keep - 1
    return best


@dataclass(frozen=True)
class FileChange:
    """Один файл сессии: что с ним сделал мод и (после проверки) менялся ли он потом.

    Содержимое файлов не показывается, только путь и размеры. Размер «до» берётся по снимку в хранилище отката;
    размер «после» и признак правки после операции появляются только после проверки (`check_history_row`, она
    считает хеш файла и поэтому выполняется в рабочем потоке).
    """
    path: str
    kind: str                       # create | modify | delete
    size_before: int | None         # None: файла до операции не было
    size_after: int | None = None   # None: файла после операции нет или размер неизвестен
    changed_after: bool = False     # файл изменили после операции: откат затрёт эти правки
    checked: bool = False

    @property
    def name(self) -> str:
        return Path(self.path).name

    @property
    def folder(self) -> str:
        return str(Path(self.path).parent)

    @property
    def action_label(self) -> str:
        return ACTION_LABEL.get(self.kind, self.kind)

    @property
    def size_text(self) -> str:
        """«12,0 КБ → 14,1 КБ»; для созданного «— → 14,1 КБ», для удалённого «12,0 КБ → в корзине»,
        для изменённого после операции «12,0 КБ → изменён» (размер «после» тогда неизвестен)."""
        before = format_size(self.size_before) if self.size_before is not None else "—"
        if self.kind == DELETE:
            return f"{before} → в корзине"
        if not self.checked:
            return before if self.kind == MODIFY else "—"
        if self.changed_after:
            return f"{before} → изменён"
        return f"{before} → {format_size(self.size_after)}"

    @property
    def undo_text(self) -> str:
        """Что сделает откат с этим файлом (как `BackupStore._undo_info`)."""
        if self.size_before is not None and self.kind != CREATE:
            verb = "будет восстановлен" if self.kind == DELETE else "вернётся прежний"
            return f"{self.name}: {verb} ({format_size(self.size_before)})"
        return f"{self.name}: созданный файл уйдёт в корзину"


@dataclass(frozen=True)
class HistoryRow:
    id: str
    when: str
    mod_id: str
    title: str
    status: str
    status_label: str
    files: int
    changes: tuple[FileChange, ...] = ()

    @property
    def can_undo(self) -> bool:
        """Откатить можно применённую и прерванную сессии."""
        return self.status in (COMMITTED, OPEN)

    @property
    def conflicts(self) -> list[FileChange]:
        """Файлы, изменённые после операции (известно только после `check_history_row`)."""
        return [c for c in self.changes if c.changed_after]


def _file_change(store: BackupStore, session_id: str, op: Operation) -> FileChange:
    return FileChange(path=op.path, kind=op.kind, size_before=store.snapshot_size(session_id, op))


def history_rows(store: BackupStore) -> list[HistoryRow]:
    """Журнал изменений файлов модами, новые первыми. Файлы пользователя не читаются (только снимки MKGA)."""
    return [
        HistoryRow(
            id=s.id,
            when=time.strftime("%d.%m.%Y %H:%M", time.localtime(s.created)),
            mod_id=s.mod_id,
            title=s.title,
            status=s.status,
            status_label=HISTORY_STATUS.get(s.status, s.status),
            files=len(s.operations),
            changes=tuple(_file_change(store, s.id, op) for op in s.operations),
        )
        for s in store.sessions()
    ]


def check_history_row(store: BackupStore, row: HistoryRow) -> HistoryRow:
    """Дополнить строку размерами «после» и признаком «изменён после операции» (считает хеши: в рабочем потоке).

    Для откаченных сессий проверять нечего: они только перечисляются.
    """
    if not row.can_undo:
        return row
    info = next((s for s in store.sessions() if s.id == row.id), None)
    if info is None:
        return row
    checked = []
    for op in info.operations:
        change = _file_change(store, info.id, op)
        changed = store.changed_after(op)
        after = None
        if not changed and op.kind != DELETE:
            try:
                after = Path(op.path).stat().st_size
            except OSError:
                after = None
        checked.append(dataclasses.replace(change, size_after=after, changed_after=changed, checked=True))
    return dataclasses.replace(row, changes=tuple(checked), files=len(checked))


def _limited(lines: Sequence[str], limit: int) -> list[str]:
    lines = list(lines)
    if len(lines) <= limit:
        return lines
    return lines[:limit] + [f"…и ещё {len(lines) - limit}"]


def undo_plan_text(row: HistoryRow, limit: int = 15) -> str:
    """Текст подтверждения отката: что вернётся и что уйдёт в корзину, и предупреждение о правках после операции."""
    lines = [f"Отменить операцию «{row.title}» ({row.mod_id}, {row.when})?", "", "Будет сделано:"]
    lines += [f"  • {text}" for text in _limited([c.undo_text for c in row.changes], limit)]
    if not row.changes:
        lines.append("  • файлов в записи нет, менять нечего")
    conflicts = row.conflicts
    if conflicts:
        names = ", ".join(c.name for c in conflicts[:limit]) + (f" и ещё {len(conflicts) - limit}" if len(conflicts) > limit else "")
        lines += ["", f"Внимание: после операции изменены файлы: {names}. Откат не начнётся, пока вы отдельно "
                      "не согласитесь затереть эти правки."]
    return "\n".join(lines)


# --- план установки и удаления мода -------------------------------------------------------------

def _plan_line(c: PlannedChange) -> str:
    version = stage_label(c.version) if c.version else ""
    if c.kind == INSTALL:
        what = (f"файлов {c.files}, {format_size(c.size)}" if c.files is not None
                else "состав станет известен после скачивания и проверки хеша")
        return f"Будет создана папка {c.path}: «{c.name}» {version} ({what})."
    if c.kind == REPLACE:
        old = stage_label(c.old_version) if c.old_version else "прежняя версия"
        what = f"; новых файлов {c.files}, {format_size(c.size)}" if c.files is not None else ""
        return f"Будет заменена папка {c.path}: {old} → {version}, старая версия удаляется целиком{what}."
    if c.kind == REMOVE:
        return (f"Будет удалена папка {c.path}: «{c.name}» {version}".rstrip()
                + f" (файлов {c.files}, {format_size(c.size)}).")
    if c.kind == KEEP:
        return f"Не затрагивается: {c.path} (настройки и данные мода)."
    return f"{c.kind}: {c.path}"


def plan_text(changes: Sequence[PlannedChange]) -> str:
    """Текст плана установки или удаления для диалога подтверждения (по строке на изменение)."""
    if not changes:
        return "Менять нечего."
    return "\n".join(f"• {_plan_line(c)}" for c in changes)
