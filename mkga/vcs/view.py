"""Логика окна «Версии» без интерфейса (задача A07, шаг 2): что показать и как сравнить выбранный файл.

Окно мода «GitCAD» (`mods/versions/mkga_versions/ui.py`) только рисует то, что даёт этот модуль, поэтому всё проверяется тестами без дисплея.

Выбранный файл описывает `FileItem`: путь, вид изменения и две стороны сравнения («было» и «стало»). Сторона это
ссылка git (`HEAD`, `<id>`, `<id>^`), `WORKTREE` (файл на диске сейчас) или `None` (файла на этой стороне нет):

    изменение на диске      было = HEAD          стало = WORKTREE
    новый файл на диске     было = None          стало = WORKTREE
    коммит C изменил файл   было = C^            стало = C
    коммит C добавил файл   было = None          стало = C

Сравнение по уровням (`docs/AI_AND_VERSIONS.md`, п. 5.3):

- сводка детали (`summary_text`): сохранённая при фиксации сводка `.mkga/summaries/<путь>.json`, а если её нет или
  сторона это файл на диске, сводка читается КОМПАСом: версия из git по ВРЕМЕННОЙ КОПИИ байтов, файл на диске
  скрыто и только для чтения (открытый пользователем в КОМПАС файл тоже по копии, его документ не трогается);
- рецепт (`recipe_text`): сам `.mkga.json` или рецепт рядом с деталью (`Втулка.m3d` и `Втулка.mkga.json`);
- картинки (`version_images`): `mkga.vcs.diff.render_versions` по байтам каждой стороны во временной папке.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath

from ..core.kompas import KompasError
from .diff import diff_recipes, diff_summaries, format_changes, render_versions
from .git import VcsError
from .repo import ATTRIBUTES_FILE, SERVICE_DIR, SOURCE_HASH, SUMMARIES_DIR, LogEntry, Repo, Status

#: Сторона сравнения «файл на диске сейчас» (не ссылка git).
WORKTREE = ":worktree:"
HEAD = "HEAD"
#: Пришедшая версия во время слияния (с сервера или из другой ветки): окно конфликтов сравнивает HEAD и её.
MERGE_HEAD = "MERGE_HEAD"


def conflict_item(path: str) -> "FileItem":
    """Файл с конфликтом слияния: «было» это моя версия (HEAD), «стало» пришедшая (MERGE_HEAD)."""
    return FileItem(path=path, kind=MODIFIED, before=HEAD, after=MERGE_HEAD, commit="merge")

NEW, MODIFIED, DELETED = "new", "modified", "deleted"
MARKS = {NEW: "+", MODIFIED: "~", DELETED: "−"}
KIND_WORDS = {NEW: "новый", MODIFIED: "изменён", DELETED: "удалён"}
GROUPS = ((NEW, "Новые"), (MODIFIED, "Изменённые"), (DELETED, "Удалённые"))

RECIPE_SUFFIX = ".mkga.json"


@dataclass(frozen=True)
class FileItem:
    """Файл, выбранный в окне: путь (POSIX внутри папки проекта), вид изменения и две стороны сравнения."""

    path: str
    kind: str
    before: str | None
    after: str | None
    commit: str | None = None      # id коммита для файлов из «Истории», None для изменений на диске

    @property
    def key(self) -> str:
        return f"{self.commit or 'work'}:{self.path}"

    @property
    def is_part(self) -> bool:
        return self.path.lower().endswith(".m3d")

    @property
    def is_recipe(self) -> bool:
        return self.path.lower().endswith(RECIPE_SUFFIX)

    @property
    def title(self) -> str:
        return f"{MARKS.get(self.kind, '?')} {self.path}"


def is_service(path: str) -> bool:
    """Служебные файлы MKGA (`.mkga/`, `.gitattributes`) в списках окна не показываются."""
    return path == ATTRIBUTES_FILE or path == SERVICE_DIR or path.startswith(SERVICE_DIR + "/")


def working_items(status: Status) -> list[FileItem]:
    """Изменения на диске: новые, изменённые, удалённые (порядок групп как в окне)."""
    items: list[FileItem] = []
    for kind, _title in GROUPS:
        for path in getattr(status, kind):
            items.append(FileItem(path=path, kind=kind, before=None if kind == NEW else HEAD,
                                  after=None if kind == DELETED else WORKTREE))
    return items


def commit_items(repo: Repo, commit: str) -> list[FileItem]:
    """Файлы, которые изменил коммит (без служебных), со сторонами «до коммита» и «в коммите»."""
    items = []
    for kind, path in repo.changes(commit):
        if is_service(path):
            continue
        items.append(FileItem(path=path, kind=kind, before=None if kind == NEW else f"{commit}^",
                              after=None if kind == DELETED else commit, commit=commit))
    return items


def restore_ref(item: FileItem) -> str | None:
    """Из какой версии «Вернуть этот файл» (None: возвращать нечего).

    Изменение на диске возвращается к последней фиксации (новый файл вернуть некуда: его в истории нет).
    Файл из коммита возвращается к состоянию в этом коммите (удалённый коммитом вернуть нечем).
    """
    if item.commit is None:
        return HEAD if item.kind in (MODIFIED, DELETED) else None
    return item.commit if item.kind != DELETED else None


def side_label(ref: str | None) -> str:
    """Подпись стороны сравнения для окна."""
    if ref is None:
        return "файла нет"
    if ref == WORKTREE:
        return "сейчас на диске"
    if ref == HEAD:
        return "последняя фиксация"
    if ref == MERGE_HEAD:
        return "пришедшая версия"
    if ref.endswith("^"):
        return f"до {ref[:-1][:7]}"
    return f"версия {ref[:7]}"


def format_date(iso: str) -> str:
    """`2026-12-01T10:00:00+03:00` -> `01.12.2026 10:00` (время автора, как в git)."""
    try:
        return datetime.fromisoformat(iso.strip()).strftime("%d.%m.%Y %H:%M")
    except ValueError:
        return iso


def log_title(entry: LogEntry) -> str:
    """Строка коммита в «Истории»: дата и сообщение (id в соседней колонке)."""
    return f"{format_date(entry.date)}  {entry.message}"


# --- чтение сторон ---------------------------------------------------------------------------------------
def read_side(repo: Repo, ref: str | None, path: str) -> bytes | None:
    """Байты файла на стороне сравнения (None: на этой стороне файла нет)."""
    if ref is None:
        return None
    if ref == WORKTREE:
        target = repo.folder / repo.checked_path(path)
        return target.read_bytes() if target.is_file() else None
    try:
        return repo.file_bytes(ref, path)
    except VcsError:
        return None


def stored_summary(repo: Repo, ref: str | None, path: str) -> dict | None:
    """Сводка, сохранённая при фиксации (`.mkga/summaries/<путь>.json`) в версии `ref`.

    Сводка, снятая с других байтов детали (фиксация чужим git, выбор версии в конфликте), не возвращается."""
    if ref is None or ref == WORKTREE:
        return None
    raw = read_side(repo, ref, f"{SUMMARIES_DIR}/{path}.json")
    if raw is None:
        return None
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    expected = data.get(SOURCE_HASH)
    if expected is not None:
        source = read_side(repo, ref, path)
        if source is None or hashlib.sha256(source).hexdigest() != expected:
            return None
    return data


def summarize_bytes(kompas, name: str, data: bytes, work_dir: str | Path) -> dict:
    """Сводка детали по байтам: копия во временной папке, скрытое чтение, папка удаляется всегда."""
    from ..core import inspect3d

    root = Path(work_dir)
    root.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="mkga-summary-", dir=root))
    try:
        src = folder / PurePosixPath(name).name
        src.write_bytes(data)
        return inspect3d.summarize(kompas, src)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def summarize_file(kompas, path: str | Path, work_dir: str | Path) -> dict:
    """Сводка файла на диске. Открытый пользователем в КОМПАС файл читается по временной копии (повторно скрыто
    КОМПАС его не откроет, а закрывать чужой документ нельзя); иначе сам файл, скрыто и только для чтения."""
    from ..core import api5, inspect3d

    src = Path(path)
    if api5.is_open(kompas, src):
        return summarize_bytes(kompas, src.name, src.read_bytes(), work_dir)
    return inspect3d.summarize(kompas, src)


def side_summary(repo: Repo, item: FileItem, ref: str | None, kompas, work_dir) -> tuple[dict | None, str]:
    """Сводка одной стороны и пояснение, если её нет. Пустое пояснение и None: файла на этой стороне нет."""
    if ref is None:
        return None, ""
    stored = stored_summary(repo, ref, item.path)
    if stored is not None:
        return stored, ""
    data = read_side(repo, ref, item.path)
    if data is None:
        return None, f"«{side_label(ref)}»: файл не прочитан"
    if kompas is None:
        return None, f"«{side_label(ref)}»: сводки нет, для чтения детали подключите КОМПАС"
    try:
        if ref == WORKTREE:
            return summarize_file(kompas, repo.folder / repo.checked_path(item.path), work_dir), ""
        return summarize_bytes(kompas, item.path, data, work_dir), ""
    except (KompasError, OSError) as e:
        return None, f"«{side_label(ref)}»: сводка не прочитана ({e})"


def _facts(summary: dict) -> str:
    parts = []
    if isinstance(summary.get("mass_g"), (int, float)):
        parts.append(f"масса {summary['mass_g']:.4g} г")
    if isinstance(summary.get("volume_mm3"), (int, float)):
        parts.append(f"объём {summary['volume_mm3']:.6g} мм³")
    return ", ".join(parts)


def summary_text(repo: Repo, item: FileItem, kompas=None, work_dir: str | Path | None = None) -> str:
    """Различия сводок детали по-русски (строки начинаются с «+», «−», «~»)."""
    if item.is_recipe:
        return "Это рецепт детали: построчные различия на вкладке «Рецепт»."
    if not item.is_part:
        return "Сводка есть только у деталей (.m3d). Для этого файла видно лишь, что он " \
               f"{KIND_WORDS.get(item.kind, 'изменён')}."
    work = Path(work_dir) if work_dir is not None else Path(tempfile.gettempdir()) / "mkga" / "versions"
    before, note_before = side_summary(repo, item, item.before, kompas, work)
    after, note_after = side_summary(repo, item, item.after, kompas, work)
    notes = [n for n in (note_before, note_after) if n]
    if notes:
        lines = ["Сравнить сводки нельзя:", *(f"  {n}" for n in notes)]
        known = after or before
        if known is not None and _facts(known):
            which = "стало" if after is not None else "было"
            lines.append(f"Известно ({which}): {_facts(known)}.")
        return "\n".join(lines)
    lines = []
    if before is not None and _facts(before):
        lines.append(f"Было:  {_facts(before)}")
    if after is not None and _facts(after):
        lines.append(f"Стало: {_facts(after)}")
    if lines:
        lines.append("")
    lines.append(format_changes(diff_summaries(before, after)))
    return "\n".join(lines)


def recipe_path(item: FileItem) -> str | None:
    """Рецепт файла: он сам (`*.mkga.json`) или рецепт рядом с деталью (`Втулка.m3d` -> `Втулка.mkga.json`)."""
    if item.is_recipe:
        return item.path
    if item.is_part:
        return item.path[:-4] + RECIPE_SUFFIX
    return None


def _text(data: bytes | None) -> str | None:
    return None if data is None else data.decode("utf-8-sig", "replace")


def recipe_text(repo: Repo, item: FileItem) -> str:
    """Построчные различия рецептов (unified diff) или пояснение, почему их нет."""
    rel = recipe_path(item)
    if rel is None:
        return "Рецепт бывает только у деталей (.m3d) и сам по себе (.mkga.json)."
    before = _text(read_side(repo, item.before, rel)) if item.before else None
    after = _text(read_side(repo, item.after, rel)) if item.after else None
    if before is None and after is None:
        return (f"Рецепта нет: рядом с деталью нет файла {PurePosixPath(rel).name} (деталь сделана не по рецепту).\n"
                "Различия такой детали видны по сводке и картинкам.")
    return diff_recipes(before, after, name_a=f"было ({side_label(item.before)})",
                        name_b=f"стало ({side_label(item.after)})")


def version_images(repo: Repo, item: FileItem, kompas, work_dir: str | Path) -> tuple[bytes | None, bytes | None]:
    """Картинки «было» и «стало» (PNG) по байтам версий; None: на этой стороне файла нет."""
    if not item.is_part:
        raise ValueError("картинки есть только у деталей (.m3d)")
    out: list[bytes | None] = []
    for ref in (item.before, item.after):
        data = read_side(repo, ref, item.path)
        if data is None:
            out.append(None)
            continue
        name = PurePosixPath(item.path).name
        out.append(render_versions(kompas, [(name, data)], work_dir)[0])
    return out[0], out[1]
