"""Инструменты MCP контроля версий (A07, шаги 3-4): состояние, история, фиксация и возврат файла.

Нормативно: docs/AI_AND_VERSIONS.md, разделы 5.1, 6.1 (таблица `vcs_*`), 6.2 и 6.3;
docs/tasks/A07-versions-window-and-diff.md, шаги 3-4. Контракт реестра: mkga/mcp/tools.py.

`vcs_status` и `vcs_log` только читают: репозиторий проекта не создаётся и git не скачивается. `vcs_status`
показывает и занятость файлов (A12, `mkga/vcs/locks.py`) по последней проверке сервера, сам сервер не спрашивает. Для
изменённых деталей `.m3d` статус сравнивает сохранённую в HEAD сводку (`.mkga/summaries/<путь>.json`)
с текущей (`mkga.core.inspect3d.summarize`), если КОМПАС доступен; без КОМПАСа просто перечисляет
файлы. Открытая пользователем деталь читается по сохранённой копии (`read_tools._readable`).
`vcs_status` также показывает ссылки сборок (A13, `mkga.vcs.refs`): детали вне проекта, вне версий и
отсутствующие; сборки читаются как ZIP без КОМПАСа, ничего не меняется.

`vcs_commit` и `vcs_restore` пишут только после окна подтверждения человека (`env.confirm`, п. 6.3).
Фиксация идёт `Repo.commit` (явные пути, сводки в тот же коммит), возврат файла только через сессию
отката `env.backups()` с автоснимком `Repo.snapshot_before` перед ним. MCP-сервер ничего не скачивает
и не создаёт репозиториев: без git и без `mkga vcs init` инструмент возвращает ошибку с командой.
"""

from __future__ import annotations

import base64
import contextlib
from pathlib import Path
from typing import Any

from ..core import api5, inspect3d
from ..core.kompas import KompasError
from ..core.safe_io import SafeIOError
from ..vcs.diff import diff_summaries, format_changes, render_versions
from ..vcs import refs as vcs_refs
from ..vcs.view import stored_summary
from ..vcs.git import VcsError, find_git
from ..vcs.repo import CONFIG_PATH, Repo
from .read_tools import _readable
from .tools import Tool, ToolEnv, ToolResult, error_result, image_result, text_result

#: Куда смотрит сравнение версий, если версия не задана.
HEAD = "HEAD"
#: Сколько записей истории возвращать по умолчанию.
DEFAULT_LOG_LIMIT = 20

_NO_GIT = (
    "Git не найден, а контроль версий MKGA работает на git. MCP-сервер ничего не скачивает сам: "
    "установите Git for Windows или выполните `mkga vcs git-status` (из исходников "
    "`python -m mkga vcs git-status`) — MKGA предложит скачать MinGit с вашего согласия и с проверкой "
    "SHA-256."
)


class _ToolError(Exception):
    """Понятная ошибка инструмента (возвращается модели текстом, диск не тронут)."""


# --- папка проекта -----------------------------------------------------------------------------------
def _folder(arguments: dict) -> Path:
    """Папка проекта: абсолютный локальный путь без '..', папка должна существовать."""
    text = str(arguments.get("folder") or "").strip()
    if not text:
        raise _ToolError("folder: нужен абсолютный путь к папке проекта")
    if text.startswith(("\\\\", "//")):
        raise _ToolError(f"folder: сетевой путь (UNC) не поддерживается: {text}")
    path = Path(text).expanduser()
    if not path.is_absolute():
        raise _ToolError(f"folder: нужен абсолютный путь, получено {text!r}")
    if ".." in path.parts:
        raise _ToolError(f"folder: путь не должен содержать '..': {text}")
    if not path.exists():
        raise _ToolError(f"folder: папка не найдена: {path}")
    if not path.is_dir():
        raise _ToolError(f"folder: это файл, а не папка: {path}")
    return path


def _project(arguments: dict) -> Repo:
    """Репозиторий проекта или `_ToolError` с командой `mkga vcs init` (автоматически не создаём)."""
    folder = _folder(arguments)
    repo = Repo(folder)
    if not repo.is_repo():
        raise _ToolError(
            f"Папка «{folder}» не является репозиторием проекта. Создайте его в MKGA: "
            f'`mkga vcs init "{folder}"` (из исходников `python -m mkga vcs init "{folder}"`). '
            "MCP-сервер репозиторий сам не создаёт."
        )
    return repo


def _require_git() -> str | None:
    """Текст ошибки, если git не найден (MCP-сервер MinGit не скачивает)."""
    return None if find_git() is not None else _NO_GIT


def _kompas(env: ToolEnv):
    """Подключение к КОМПАСу или None: сравнение сводок и картинки необязательны."""
    try:
        return env.kompas()
    except KompasError:
        return None


# --- сводки деталей ----------------------------------------------------------------------------------
def _summary_text(env: ToolEnv, kompas, path: Path) -> dict:
    """Текущая сводка детали; открытый пользователем файл читается по сохранённой копии."""
    with _readable(env, kompas, path) as (source, _note):
        return inspect3d.summarize(kompas, source)


def _head_summary(repo: Repo, rel: str) -> dict | None:
    """Сводка детали из HEAD (None: в зафиксированной версии сводки нет или она не читается)."""
    return stored_summary(repo, HEAD, rel)


def _summarizer(env: ToolEnv, kompas):
    """Функция для `Repo.commit`: сводка каждой изменённой `.m3d` через КОМПАС."""
    if kompas is None:
        return None

    def summarize_path(path: Path) -> dict:
        return _summary_text(env, kompas, path)

    return summarize_path


# --- чтение -------------------------------------------------------------------------------------------
def _status_lines(status, summaries: list[dict], skipped: list[str], kompas_ok: bool) -> list[str]:
    """Текст состояния: группы изменений, затем различия сводок изменённых деталей."""
    lines: list[str] = []
    if not status:
        lines.append("Изменений нет: все файлы проекта зафиксированы.")
    for title, items in (("Новые", status.new), ("Изменённые", status.modified),
                         ("Удалённые", status.deleted)):
        if items:
            lines.append(f"{title} ({len(items)}):")
            lines.extend(f"- {path}" for path in items)
    if status.modified:
        if not kompas_ok:
            lines.append("Сводки деталей не сравнивались: КОМПАС не запущен, а без него текущую сводку "
                         "не прочитать. Файлы показаны выше.")
        for item in summaries:
            lines.append(f"Сводка «{item['path']}»: различия с зафиксированной версией (HEAD).")
            lines.append(item["changes"])
    if skipped:
        lines.append("Без сводки в зафиксированной версии: " + ", ".join(skipped)
                     + " — сравнить не с чем.")
    return lines


def _locks(repo: Repo):
    """Занятость файлов (A12) по последней проверке сервера: `Locks` или None (сервер не подключён). Без сети."""
    from ..vcs.locks import Locks
    from ..vcs.sync import Sync
    try:
        sync = Sync(repo)
        return Locks(sync) if sync.remote_url() is not None else None
    except VcsError:
        return None


def _lock_lines(locks) -> tuple[list[str], dict]:
    """Строки и данные о занятых файлах для `vcs_status` (только чтение, сервер не спрашивается)."""
    if locks is None:
        return [], {"locks": [], "locks_checked": None}
    try:
        items, checked = locks.all(), locks.checked_at()
    except VcsError:
        return [], {"locks": [], "locks_checked": None}
    lines = [f"Занятость файлов ({locks.checked_text()}; это предупреждение, а не запрет, обновляется только "
             "по «Проверить сервер» или «Получить» в GitCAD):"]
    lines += [f"- {lock.path}: {lock.text()}" for lock in items] or ["- занятых файлов нет"]
    return lines, {"locks": [lock.as_dict() for lock in items], "locks_checked": checked}


def _foreign_note(repo: Repo, rels: list[str]) -> str:
    """Добавка к окну подтверждения: файлы, которые взяли в работу другие люди."""
    locks = _locks(repo)
    if locks is None:
        return ""
    try:
        busy = locks.foreign(rels)
    except VcsError:
        return ""
    if not busy:
        return ""
    return " Внимание: эти файлы взяли в работу другие люди: " + "; ".join(
        f"{lock.path} ({lock.text()})" for lock in busy) + "."


def vcs_status(env: ToolEnv, arguments: dict) -> ToolResult:
    """`vcs_status(folder)`: что изменилось в папке проекта и различия сводок деталей."""
    try:
        repo = _project(arguments)
    except _ToolError as e:
        return error_result(str(e))
    problem = _require_git()
    if problem is not None:
        return error_result(problem)
    try:
        status = repo.status()
    except VcsError as e:
        return error_result(str(e))

    modified_m3d = [rel for rel in status.modified if rel.lower().endswith(".m3d")]
    kompas = _kompas(env) if modified_m3d else None
    summaries: list[dict] = []
    skipped: list[str] = []
    if kompas is not None:
        for rel in modified_m3d:
            old = _head_summary(repo, rel)
            if old is None:
                skipped.append(rel)
                continue
            try:
                new = _summary_text(env, kompas, repo.folder / rel)
                changes = format_changes(diff_summaries(old, new))
            except (KompasError, OSError, TypeError, ValueError) as e:
                skipped.append(f"{rel} (сводка не прочитана: {e})")
                continue
            summaries.append({"path": rel, "changes": changes})

    lock_lines, lock_data = _lock_lines(_locks(repo))
    lines = [f"Папка проекта: {repo.folder}",
             *_status_lines(status, summaries, skipped, kompas is not None), *lock_lines]
    references = _references(repo, lines)
    return text_result("\n".join(lines), {
        **lock_data,
        "folder": str(repo.folder),
        "new": list(status.new),
        "modified": list(status.modified),
        "deleted": list(status.deleted),
        "kompas": kompas is not None,
        "summaries": summaries,
        "summaries_skipped": skipped,
        "references": references,
    })


def _references(repo: Repo, lines: list[str]) -> dict | None:
    """Ссылки сборок (A13, только чтение): находки дописываются в текст; None, если проверка не удалась."""
    try:
        report = vcs_refs.check_project(repo.folder)
    except (VcsError, OSError) as e:
        lines.append(f"Ссылки сборок не проверены: {e}")
        return None
    if report.assemblies:
        lines.append("Ссылки сборок (детали вне проекта, вне версий, отсутствующие):")
        lines.extend(f"  {line}" for line in report.lines(limit=50))
    return report.as_dict()


def vcs_log(env: ToolEnv, arguments: dict) -> ToolResult:
    """`vcs_log(folder, path?, limit?)`: история фиксаций (новые первыми)."""
    try:
        repo = _project(arguments)
    except _ToolError as e:
        return error_result(str(e))
    problem = _require_git()
    if problem is not None:
        return error_result(problem)
    limit = int(arguments.get("limit", DEFAULT_LOG_LIMIT))
    path = arguments.get("path")
    try:
        entries = repo.log(path, limit)
    except VcsError as e:
        return error_result(str(e))
    if not entries:
        return text_result("Истории нет: в папке проекта ещё нет фиксаций.", {
            "folder": str(repo.folder), "entries": []})
    lines = [f"История папки проекта: {repo.folder}"]
    for entry in entries:
        lines.append(f"{entry.short}  {entry.date}  {entry.author}: {entry.message}")
        lines.extend(f"    {name}" for name in entry.files)
    data = [{"id": e.id, "short": e.short, "author": e.author, "date": e.date,
             "message": e.message, "files": list(e.files)} for e in entries]
    return text_result("\n".join(lines), {"folder": str(repo.folder), "entries": data})


# --- фиксация ----------------------------------------------------------------------------------------
def _refused(text: str, files: list[str]) -> ToolResult:
    result = text_result(text)
    result.log.update(decision="refused", files=files)
    return result


def vcs_commit(env: ToolEnv, arguments: dict) -> ToolResult:
    """`vcs_commit(folder, message)`: зафиксировать файлы проекта после подтверждения человеком."""
    try:
        repo = _project(arguments)
    except _ToolError as e:
        return error_result(str(e))
    problem = _require_git()
    if problem is not None:
        return error_result(problem)
    message = str(arguments.get("message") or "").strip()
    if not message:
        return error_result("Сообщение фиксации обязательно: пустое сообщение не принимается")
    try:
        status = repo.status()
    except VcsError as e:
        return error_result(str(e))
    if not status:
        result = text_result("Нечего фиксировать: изменений файлов проекта нет.")
        result.log.update(decision="nothing", files=[])
        return result

    files = [str(repo.folder / rel) for rel in status.paths]
    proposal = {
        "schema": 1,
        "title": f"ИИ просит зафиксировать версию: {len(files)} файлов",
        "tool": "vcs_commit",
        "changes": [{"kind": "create", "path": path} for path in files],
        "note": message + _foreign_note(repo, status.paths),
    }
    if env.confirm is None:
        return error_result("Окно подтверждения недоступно: запись отключена")
    try:
        allowed = bool(env.confirm(proposal))
    except Exception as e:  # noqa: BLE001 - сломанное окно это отказ, фиксировать нельзя
        result = error_result(f"Окно подтверждения не ответило: {e}. Ничего не зафиксировано")
        result.log.update(decision="refused", files=[])
        return result
    if not allowed:
        return _refused("Пользователь отклонил фиксацию версии. Ничего не зафиксировано.", files)

    kompas = _kompas(env)
    try:
        commit_id = repo.commit(message, summarizer=_summarizer(env, kompas))
    except (VcsError, KompasError, OSError) as e:
        result = error_result(f"Зафиксировать не удалось: {e}")
        result.log.update(decision="error", files=files)
        return result

    lines = [f"Версия зафиксирована: {commit_id[:12]} — {message}",
             f"Файлов: {len(files)}.", *[f"  {path}" for path in files]]
    if kompas is None:
        lines.append("Сводки деталей не записаны: КОМПАС не запущен (без него сводку не прочитать).")
    data = {"commit": commit_id, "short": commit_id[:12], "message": message,
            "files": files, "kompas": kompas is not None}
    result = text_result("\n".join(lines), data)
    result.log.update(decision="allowed", files=files)
    return result


# --- возврат файла -----------------------------------------------------------------------------------
def _version_note(info: dict) -> str:
    return f"вернуть версию {info['short']} от {info['date']}: {info['message']}"


_OPEN_TEXT = ("Файл {target} открыт в КОМПАСе: возврат версии заменил бы его на диске под открытым "
              "документом, и сохранение в КОМПАСе потом затёрло бы возврат. Закройте документ и повторите. "
              "Файл не изменён.")


def _open_in_kompas(kompas, path: Path) -> bool:
    """Открыт ли файл в КОМПАСе (на живом v25 КОМПАС не запирает файл, запись прошла бы молча)."""
    if kompas is None:
        return False                          # КОМПАС не запущен: открыть файл в нём некому
    try:
        return api5.is_in_use(kompas, path)
    except KompasError:
        return True                           # не смогли проверить: безопаснее не трогать файл


def vcs_restore(env: ToolEnv, arguments: dict) -> ToolResult:
    """`vcs_restore(folder, path, commit?)`: вернуть файл из версии через сессию отката."""
    try:
        repo = _project(arguments)
    except _ToolError as e:
        return error_result(str(e))
    problem = _require_git()
    if problem is not None:
        return error_result(problem)
    try:
        rel = repo.checked_path(arguments["path"])
    except VcsError as e:
        return error_result(str(e))
    ref = str(arguments.get("commit") or HEAD).strip()
    try:
        info = repo.show(ref)
        data = repo.file_bytes(ref, rel)
    except VcsError as e:
        return error_result(f"Не удалось прочитать версию {ref}: {e}")
    if env.confirm is None:
        return error_result("Окно подтверждения недоступно: запись отключена")

    target = repo.folder / rel
    proposal = {
        "schema": 1,
        "title": f"Вернуть файл из версии {info['short']}",
        "tool": "vcs_restore",
        "changes": [{"kind": "replace", "path": str(target)}],
        "note": _version_note(info) + _foreign_note(repo, [rel]),
    }
    kompas = _kompas(env)
    if _open_in_kompas(kompas, target):
        return error_result(_OPEN_TEXT.format(target=target))
    if kompas is not None and rel.lower().endswith(".m3d"):
        try:
            image = render_versions(kompas, [(Path(rel).name, data)], Path(env.work_dir) / "tmp")[0]
            proposal["image_png_base64"] = base64.b64encode(image).decode("ascii")
        except (KompasError, OSError, ValueError):
            pass  # картинка необязательна: возврат файла от неё не зависит
    try:
        allowed = bool(env.confirm(proposal))
    except Exception as e:  # noqa: BLE001 - сломанное окно это отказ, возвращать нельзя
        result = error_result(f"Окно подтверждения не ответило: {e}. Файл не изменён")
        result.log.update(decision="refused", files=[])
        return result
    if not allowed:
        return _refused(f"Пользователь отклонил возврат файла {target}. Файл не изменён.",
                        [str(target)])

    if _open_in_kompas(kompas, target):        # пока человек решал, файл могли открыть
        return error_result(_OPEN_TEXT.format(target=target))
    try:
        snapshot_id = repo.snapshot_before(f"вернуть {rel}")
    except (VcsError, OSError) as e:
        return error_result(f"Автоснимок проекта не сделан ({e}), поэтому файл не изменён")
    session = None
    try:
        session = env.backups().begin("mcp", f"Вернуть {rel} из {info['short']}")
        repo.restore(rel, ref, session=session)
        session.commit()
    except (VcsError, SafeIOError, OSError) as e:
        if session is not None:
            with contextlib.suppress(SafeIOError, OSError):
                session.rollback()
        result = error_result(f"Вернуть файл не удалось: {e}. Файл не изменён")
        result.log.update(decision="error", files=[str(target)])
        return result
    except BaseException:
        if session is not None:
            with contextlib.suppress(SafeIOError, OSError):
                session.rollback()
        raise
    session_id = session.info.id

    lines = [f"Файл {target} возвращён из версии {info['short']} от {info['date']}: {info['message']}"]
    if snapshot_id:
        lines.append(f"Автоснимок текущего состояния: {snapshot_id[:12]} (сообщение «до: вернуть {rel}»).")
    lines.append(f"Откат: хаб MKGA → «История изменений» или команда `mkga undo {session_id}`.")
    data = {"file": str(target), "commit": info["id"], "short": info["short"],
            "session": session_id, "snapshot": snapshot_id}
    result = text_result("\n".join(lines), data)
    result.log.update(decision="allowed", files=[str(target)], session=session_id)
    return result


# --- схемы и реестр ----------------------------------------------------------------------------------
_FOLDER = {
    "type": "string",
    "maxLength": 500,
    "description": "Абсолютный путь существующей папки проекта (локальный, без '..' и сетевых путей)",
}

TOOLS: list[Tool] = [
    Tool(
        name="vcs_status",
        description="Что изменилось в папке проекта: новые, изменённые и удалённые файлы (.m3d, .mkga.json "
                    "и другие по настройкам проекта), а для изменённых деталей .m3d — различия сводки с "
                    "зафиксированной версией (масса в г, объём в мм³, габарит в мм, свойства, переменные, "
                    "дерево построения), если КОМПАС запущен. Если проект подключён к серверу, показывает и "
                    "занятость файлов («Взять в работу» в GitCAD: кто, с какого времени, ветка) по последней "
                    "проверке сервера; сервер не спрашивает. Также проверяет ссылки сборок .a3d без КОМПАСа: "
                    "детали вне папки проекта, не попадающие в версии и отсутствующие (references). Ничего не "
                    "пишет и не создаёт репозиторий: если папка не проект, вернёт команду `mkga vcs init`.",
        input_schema={"type": "object", "properties": {"folder": _FOLDER},
                      "required": ["folder"], "additionalProperties": False},
        handler=vcs_status,
    ),
    Tool(
        name="vcs_log",
        description="История фиксаций папки проекта (новые первыми): id и короткий id, автор, дата, сообщение "
                    "и файлы коммита. path ограничивает историю одним файлом проекта, limit задаёт число "
                    "записей (1..200, по умолчанию 20). Ничего не меняет.",
        input_schema={
            "type": "object",
            "properties": {
                "folder": _FOLDER,
                "path": {"type": "string", "maxLength": 500,
                         "description": "Путь файла внутри папки проекта (необязательно): история только "
                                        "этого файла"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": DEFAULT_LOG_LIMIT,
                          "description": "Сколько записей вернуть (1..200, по умолчанию 20)"},
            },
            "required": ["folder"],
            "additionalProperties": False,
        },
        handler=vcs_log,
    ),
    Tool(
        name="vcs_commit",
        description="Зафиксировать текущие изменения файлов проекта одним коммитом в текущей ветке. Показывает "
                    "человеку окно подтверждения со списком файлов и сообщением; только после «Разрешить» "
                    "делает коммит. Если КОМПАС запущен, сводки изменённых деталей .m3d попадают в тот же "
                    "коммит. Возвращает id коммита; при отсутствии изменений окна нет.",
        input_schema={
            "type": "object",
            "properties": {
                "folder": _FOLDER,
                "message": {"type": "string", "maxLength": 2000,
                            "description": "Сообщение коммита (обязательно, не пустое)"},
            },
            "required": ["folder", "message"],
            "additionalProperties": False,
        },
        handler=vcs_commit,
        writes=True,
    ),
    Tool(
        name="vcs_restore",
        description="Вернуть файл проекта из указанной версии (по умолчанию HEAD). Показывает человеку окно "
                    "подтверждения с путём, версией и картинкой возвращаемой детали (если КОМПАС запущен); "
                    "только после «Разрешить» пишет файл через сессию отката и перед этим делает автоснимок "
                    "текущих изменений. Возвращает id сессии отката.",
        input_schema={
            "type": "object",
            "properties": {
                "folder": _FOLDER,
                "path": {"type": "string", "maxLength": 500,
                         "description": "Путь файла внутри папки проекта (например «Втулка.m3d»)"},
                "commit": {"type": "string", "maxLength": 200, "default": HEAD,
                           "description": "Версия: id коммита, HEAD, HEAD~1, тег или ветка (по умолчанию HEAD)"},
            },
            "required": ["folder", "path"],
            "additionalProperties": False,
        },
        handler=vcs_restore,
        writes=True,
    ),
]
