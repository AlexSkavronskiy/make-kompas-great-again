"""Отмена получения, слияния и перехода в ветку: привести историю git в соответствие с откатом файлов.

Сессия отката (`mkga.core.safe_io`) возвращает только байты файлов. Если оставить историю git как есть, она
считает, что пришедшее уже получено, а следующая фиксация и отправка молча удалили бы работу коллеги с
сервера. Поэтому после каждой такой операции в `.git/mkga-history.json` записывается, где была ветка; как
только сессия оказывается отменённой (из хаба или `python -m mkga undo`), `reconcile` возвращает ветку на
прежнее место (`reset --mixed`, файлы не трогаются): полученное снова числится на сервере, и «Получить»
принесёт его ещё раз, а «Отправить» без этого сервер не примет.

Если после получения уже были свои фиксации, отматывать их нельзя. Тогда первая фиксация отменяется с
объяснением (`warnings`), вторая выполняется: это уже осознанное решение человека.
"""

from __future__ import annotations

import json
from pathlib import Path

from ..core.safe_io import UNDONE
from .git import VcsError

JOURNAL = "mkga-history.json"
LIMIT = 50


def _journal(repo) -> Path:
    gitdir = repo.folder / ".git"
    if not gitdir.is_dir():                     # рабочее дерево или подмодуль: .git это файл
        text = repo._run("rev-parse", "--absolute-git-dir", read_only=True).decode("utf-8", "replace").strip()
        gitdir = Path(text)
    return gitdir / JOURNAL


def _load(path: Path) -> list[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []


def _save(path: Path, records: list[dict]) -> None:
    path.write_bytes(json.dumps(records[-LIMIT:], ensure_ascii=False, indent=1).encode("utf-8"))


def _ref(repo, *args) -> str | None:
    try:
        return repo._run(*args, read_only=True).decode("utf-8", "replace").strip() or None
    except VcsError:
        return None


def remember(repo, store, session_id: str, *, old: str | None, branch_before: str, paths) -> None:
    """Записать, откуда пришла история после операции под сессией `session_id`."""
    new = repo._head()
    branch = repo._branch()
    merge_head = _ref(repo, "rev-parse", "-q", "--verify", "MERGE_HEAD")
    if old is None or new is None or (old == new and branch == branch_before and merge_head is None):
        return
    path = _journal(repo)
    records = _load(path)
    records.append({"session": str(Path(store.root).resolve() / session_id / "session.json"), "old": old,
                    "new": new, "branch_before": branch_before, "branch": branch, "merge_head": merge_head,
                    "paths": list(paths), "warned": False})
    _save(path, records)


def _undone(record: dict) -> bool | None:
    """Отменена ли сессия; None: записи сессии больше нет (журнал отката очищен)."""
    try:
        data = json.loads(Path(record["session"]).read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError):
        return None
    return data.get("status") == UNDONE


def _rewind(repo, record: dict) -> bool:
    """Вернуть ветку туда, где она была до отменённой операции. False: сейчас этого сделать нельзя."""
    if repo._branch() != record["branch"] or repo._head() != record["new"]:
        return False
    merge_head = _ref(repo, "rev-parse", "-q", "--verify", "MERGE_HEAD")
    if merge_head is not None:
        if merge_head != record.get("merge_head"):
            return False
        repo._run("merge", "--quit")
    if record["branch_before"] and record["branch_before"] != record["branch"]:     # отменён переход в ветку
        repo._run("symbolic-ref", "HEAD", f"refs/heads/{record['branch_before']}")
    repo._run("reset", "-q", "--mixed", record["old"])
    return True


def _differs_from_head(repo, paths) -> bool:
    if not paths:
        return False
    data = repo._run("status", "--porcelain=v1", "-z", "--", *[f":(literal){p}" for p in paths], read_only=True)
    return bool(data.strip(b"\0"))


def reconcile(repo) -> list[str]:
    """Учесть отменённые сессии. Возвращает предупреждения, о которых человеку ещё не говорили."""
    if not (repo.folder / ".git").exists():
        return []
    path = _journal(repo)
    if not path.is_file():
        return []
    records = _load(path)
    changed = False
    index = len(records) - 1
    while index >= 0:                                      # новые операции отменяются раньше старых
        record = records[index]
        state = _undone(record)
        if state is None or (state and _rewind(repo, record)):
            del records[index]
            changed = True
        index -= 1
    warnings: list[str] = []
    for record in list(records):
        if not _undone(record) or repo._branch() != record["branch"]:
            continue
        if not _is_ancestor(repo, record["new"]):
            continue
        if not _differs_from_head(repo, record["paths"]):   # файлы снова как в истории: предупреждать не о чем
            records.remove(record)
            changed = True
        elif not record.get("warned"):
            warnings.append(record["session"])
    if changed:
        _save(path, records)
    return warnings


def _is_ancestor(repo, commit: str) -> bool:
    try:
        repo._run("merge-base", "--is-ancestor", commit, "HEAD", read_only=True)
    except VcsError:
        return False
    return True


def confirm_warned(repo, sessions) -> None:
    path = _journal(repo)
    records = _load(path)
    for record in records:
        if record.get("session") in sessions:
            record["warned"] = True
    _save(path, records)


def paths_of(repo, sessions) -> list[str]:
    return sorted({p for r in _load(_journal(repo)) if r.get("session") in sessions for p in r["paths"]
                   if not p.startswith(".")})
