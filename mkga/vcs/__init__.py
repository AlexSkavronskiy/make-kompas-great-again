"""Контроль версий папки проекта на git (задача A06, `docs/AI_AND_VERSIONS.md`, разделы 2 и 5).

Папка с деталями это обычный git-репозиторий: фиксация это коммит, история это `git log`, возврат файла идёт
байтами через сессию отката (прежнее содержимое остаётся в журнале, `python -m mkga undo`
возвращает). Сервер и ветки (A11): `sync.py` (отправить, получить, получить проект с сайта, ветки, конфликты; всё, что меняет
файлы, через сессию отката), `remote.py` (GitHub и GitLab: вход, репозитории, запросы на слияние), `credentials.py`
(токены только в Диспетчере учётных данных Windows).

    from mkga.vcs import Repo, VcsError, ensure_git

    repo = Repo("Мои детали").init()          # .mkga/config.json, .gitattributes, .git/info/exclude
    repo.status()                             # Status(new=[...], modified=[...], deleted=[...])
    repo.commit("Втулка: диаметр 20", summarizer)   # id коммита; summarizer это A03 (необязательно)
    repo.log(), repo.show(id), repo.diff(a, b), repo.file_bytes(id, "Втулка.m3d")
    repo.restore("Втулка.m3d", id, session=session) # запись только через сессию BackupStore
    repo.snapshot_before("Создать деталь ИИ")       # автоснимок перед действием ИИ/мода

Git ищется в известных местах (`find_git`), а если его нет, `ensure_git(confirm)` скачивает MinGit с
официального сайта после согласия пользователя и сверяет SHA-256 (`git_pin.json`).
"""

from .git import (
    VcsError, download_prompt, ensure_git, find_git, git_candidates, git_install_dir, git_version, load_pin,
    run_git,
)
from .repo import (
    CONFIG_PATH, DEFAULT_EXCLUDE, DEFAULT_INCLUDE, GITATTRIBUTES_LINES, SUMMARIES_DIR, InitReport, LogEntry,
    Repo, Status,
)

__all__ = [
    "CONFIG_PATH", "DEFAULT_EXCLUDE", "DEFAULT_INCLUDE", "GITATTRIBUTES_LINES", "InitReport", "LogEntry", "Repo",
    "Status", "SUMMARIES_DIR", "VcsError", "download_prompt", "ensure_git", "find_git", "git_candidates",
    "git_install_dir", "git_version", "load_pin", "run_git",
]
