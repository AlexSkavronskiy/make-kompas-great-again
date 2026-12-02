"""Команды `python -m mkga vcs ...`: контроль версий папки проекта (задача A06).

Подключение в `mkga/__main__.py` (одна строка в `build_parser`):

    from .vcs import cli as vcs_cli
    ...
    vcs_cli.register(sub)

`register(subparsers)` добавляет команду `vcs` с подкомандами `init`, `status`, `commit`, `log`, `show`,
`restore`, `diff`, `git-status`, `gui` и ставит каждой `func(args) -> int` (код выхода 0/1); в `main()` достаточно
вызвать `args.func(args)`.

Записи, которые трогают файлы пользователя:

- `init` пишет `.gitattributes` через сессию отката, а служебные `.mkga/config.json` и `.mkga/summaries/`
  создаёт напрямую (это часть репозитория, команда вызвана пользователем);
- `restore` возвращает файл только через сессию отката (`BackupStore().begin`): прежний файл остаётся в журнале,
  откат это `python -m mkga undo <id сессии>`.

Сводки деталей командная строка не пишет: для них нужен КОМПАС (A03), это делает окно версий (A07) и MCP-сервер.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ..core.safe_io import BackupStore, SafeIOError
from .git import VcsError, ensure_git, find_git, git_version
from .repo import CONFIG_PATH, Repo

#: Русские слова для видов изменения (порядок совпадает с `Status`/`Repo.diff`).
_WORDS = {"new": "новый", "modified": "изменён", "deleted": "удалён"}


def _confirm(message: str) -> bool:
    """Согласие на скачивание MinGit: адрес и размер показаны, без терминала ответ «нет»."""
    print(message)
    try:
        if not sys.stdin or not sys.stdin.isatty():
            print("Нет терминала для вопроса: скачивание не начато. Установите Git for Windows вручную.",
                  file=sys.stderr)
            return False
        return input("Скачать? [y/N] ").strip().lower() in ("y", "yes", "д", "да")
    except (EOFError, OSError):
        return False


def _fail(text: str) -> int:
    print(f"Ошибка: {text}", file=sys.stderr)
    return 1


def _repo(args, git: Path | None = None) -> Repo:
    return Repo(args.folder, git=git)


# --- подкоманды --------------------------------------------------------------------------------------
def _cmd_init(args) -> int:
    try:
        git = ensure_git(_confirm)
        repo = Repo(args.folder, git=git).init()
    except VcsError as e:
        return _fail(str(e))
    report = repo.init_report
    state = "создан" if report.created else "уже был (не переинициализирован)"
    print(f"Репозиторий проекта: {report.folder} — {state}")
    if report.branch:
        print(f"Ветка: {report.branch}")
    if report.gitattributes_added:
        print("Добавлено в .gitattributes: " + ", ".join(report.gitattributes_added))
    if report.config_created:
        print(f"Создан {CONFIG_PATH}: что именно фиксирует MKGA")
    if report.exclude_added:
        print("Добавлено в .git/info/exclude: " + ", ".join(report.exclude_added))
    if report.local_author:
        print("Глобальный автор git не настроен: для этого репозитория задан MKGA <mkga@localhost>")
    print(f'Дальше: python -m mkga vcs commit "Первая версия" "{report.folder}"')
    return 0


def _cmd_status(args) -> int:
    try:
        status = _repo(args).status()
    except VcsError as e:
        return _fail(str(e))
    if not status:
        print("Изменений нет.")
        return 0
    for title, items in (("Новые", status.new), ("Изменённые", status.modified), ("Удалённые", status.deleted)):
        if items:
            print(f"{title}:")
            for path in items:
                print(f"  {path}")
    return 0


def _cmd_commit(args) -> int:
    try:
        commit_id = _repo(args).commit(args.message)
    except VcsError as e:
        return _fail(str(e))
    print(f"Зафиксировано: {commit_id[:12]} {args.message.strip()}")
    return 0


def _cmd_log(args) -> int:
    try:
        entries = _repo(args).log(args.path, args.limit)
    except VcsError as e:
        return _fail(str(e))
    if not entries:
        print("Истории нет.")
        return 0
    for entry in entries:
        print(f"{entry.short}  {entry.date}  {entry.author}: {entry.message}")
        for path in entry.files:
            print(f"    {path}")
    return 0


def _cmd_show(args) -> int:
    try:
        data = _repo(args).show(args.commit)
    except VcsError as e:
        return _fail(str(e))
    print(f"Коммит: {data['id']}")
    print(f"Автор:  {data['author']}, {data['date']}")
    print(f"Текст:  {data['message']}")
    if not data["files"]:
        print("Файлов в коммите нет.")
    for path in data["files"]:
        print(f"  {path}")
    if data["summaries"]:
        print(f"Сводки деталей: {len(data['summaries'])}")
    return 0


def _cmd_restore(args) -> int:
    store = BackupStore()
    try:
        repo = _repo(args)
        with store.begin("vcs", f"Вернуть {args.path} из {args.commit}") as session:
            repo.restore(args.path, args.commit, session=session)
            session_id = session.info.id
    except (VcsError, SafeIOError) as e:
        return _fail(str(e))
    print(f"Вернули: {args.path} (версия {args.commit})")
    print(f"Прежнее содержимое в журнале отката; откат: python -m mkga undo {session_id}")
    return 0


def _cmd_diff(args) -> int:
    try:
        changes = _repo(args).diff(args.id1, args.id2)
    except VcsError as e:
        return _fail(str(e))
    if not changes:
        print("Различий нет.")
        return 0
    width = max(len(_WORDS.get(c["status"], c["status"])) for c in changes)
    for change in changes:
        word = _WORDS.get(change["status"], change["status"])
        print(f"{word:<{width}}  {change['path']}")
    return 0


def _cmd_git_status(args) -> int:
    git = find_git()
    if git is None:
        print("Git не найден.")
        print("Поставьте Git for Windows (https://git-scm.com/download/win) или разрешите MKGA скачать MinGit:")
        print("  python -m mkga vcs init <папка>")
        print("MKGA покажет адрес и размер архива и по согласию скачает его с проверкой SHA-256.")
        return 1
    print(f"Git: {git}")
    try:
        print(f"Версия: {git_version(git)}")
    except VcsError as e:
        print(f"Версия не прочитана: {e}", file=sys.stderr)
        return 1
    return 0


def _cmd_gui(args) -> int:
    """Окно «Версии» (A07). Данные окна рядом с данными хаба: `<папка модов>/../data/versions`."""
    from ..installer import default_mods_dir
    from ..ui.versions import run_versions
    folder = args.folder.expanduser().resolve()
    if not folder.is_dir():
        return _fail(f"папки нет: {folder}")
    mods_dir = getattr(args, "mods_dir", None) or default_mods_dir()
    run_versions(folder, Path(mods_dir).parent / "data" / "versions", theme_name=args.theme,
                 fake_kompas=args.fake_kompas)
    return 0


def run(args) -> int:
    """Точка входа для `vcs` без подкоманды: подсказка и код 2."""
    print("Укажите действие: vcs init | status | commit | log | show | restore | diff | git-status | gui",
          file=sys.stderr)
    return 2


def register(subparsers) -> argparse.ArgumentParser:
    """Добавить в argparse команду `vcs` (контроль версий папки проекта на git)."""
    parser = subparsers.add_parser(
        "vcs",
        help="контроль версий папки проекта на git: зафиксировать, посмотреть историю, вернуть файл",
        description="Папка с деталями как обычный git-репозиторий: фиксация это коммит, возврат файла идёт через "
                    "сессию отката (python -m mkga undo). В сеть MKGA ничего не отправляет.",
    )
    parser.set_defaults(func=run, vcs_action=None)
    actions = parser.add_subparsers(dest="vcs_action", metavar="ДЕЙСТВИЕ")

    p = actions.add_parser("init", help="создать репозиторий проекта в папке (существующий не трогается)")
    p.add_argument("folder", nargs="?", default=Path("."), type=Path, help="папка проекта (по умолчанию текущая)")
    p.set_defaults(func=_cmd_init)

    p = actions.add_parser("status", help="что изменилось: новые, изменённые, удалённые файлы")
    p.add_argument("folder", nargs="?", default=Path("."), type=Path, help="папка проекта (по умолчанию текущая)")
    p.set_defaults(func=_cmd_status)

    p = actions.add_parser("commit", help="зафиксировать изменения (сообщение обязательно)")
    p.add_argument("message", help="сообщение фиксации")
    p.add_argument("folder", nargs="?", default=Path("."), type=Path, help="папка проекта (по умолчанию текущая)")
    p.set_defaults(func=_cmd_commit)

    p = actions.add_parser("log", help="история фиксаций")
    p.add_argument("folder", nargs="?", default=Path("."), type=Path, help="папка проекта (по умолчанию текущая)")
    p.add_argument("--path", help="только история этого файла")
    p.add_argument("-n", "--limit", type=int, default=50, help="сколько коммитов показать (по умолчанию 50)")
    p.set_defaults(func=_cmd_log)

    p = actions.add_parser("show", help="файлы и сводки одного коммита")
    p.add_argument("commit", help="id коммита, HEAD, HEAD~1, тег или ветка")
    p.add_argument("folder", nargs="?", default=Path("."), type=Path, help="папка проекта (по умолчанию текущая)")
    p.set_defaults(func=_cmd_show)

    p = actions.add_parser("restore", help="вернуть файл из версии (через сессию отката)")
    p.add_argument("path", help="файл внутри папки проекта")
    p.add_argument("folder", nargs="?", default=Path("."), type=Path, help="папка проекта (по умолчанию текущая)")
    p.add_argument("--commit", default="HEAD", help="версия: id, HEAD, HEAD~1, тег (по умолчанию HEAD)")
    p.set_defaults(func=_cmd_restore)

    p = actions.add_parser("diff", help="какие файлы отличаются между двумя версиями")
    p.add_argument("id1", help="первая версия (id, HEAD~1, тег)")
    p.add_argument("id2", help="вторая версия (id, HEAD, тег)")
    p.add_argument("folder", nargs="?", default=Path("."), type=Path, help="папка проекта (по умолчанию текущая)")
    p.set_defaults(func=_cmd_diff)

    p = actions.add_parser("git-status", help="какой git найден и как его получить")
    p.set_defaults(func=_cmd_git_status)

    p = actions.add_parser("gui", help="окно «Версии»: изменения, история, различия, фиксация и возврат файла")
    p.add_argument("folder", nargs="?", default=Path("."), type=Path, help="папка проекта (по умолчанию текущая)")
    p.add_argument("--theme", choices=["system", "light", "dark"], default="system", help="тема окна")
    p.add_argument("--fake-kompas", action="store_true", help="не подключаться к настоящему КОМПАСу (проверка окна)")
    p.set_defaults(func=_cmd_gui)
    return parser
