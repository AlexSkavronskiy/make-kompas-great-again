"""Команды `python -m mkga vcs ...`: контроль версий папки проекта (задача A06).

Подключение в `mkga/__main__.py` (одна строка в `build_parser`):

    from .vcs import cli as vcs_cli
    ...
    vcs_cli.register(sub)

`register(subparsers)` добавляет команду `vcs` с подкомандами `init`, `status`, `check` (A13), `commit`, `log`, `show`,
`restore`, `diff`, `git-status`, (A11) `remote`, `push`, `pull`, `clone`, `branch`, `login`, `logout`, `accounts`,
`credential` и (A12) `lock`, `unlock`, `locks` и ставит каждой `func(args) -> int` (код выхода 0/1); в `main()` достаточно вызвать `args.func(args)`.

`vcs credential get` это помощник учётных данных для git (протокол git-credential): git передаёт в stdin
`protocol=https` и `host=...`, помощник отвечает `username=...` и `password=<токен>` только для хоста, в который
человек вошёл (запись в Диспетчере учётных данных Windows). `store` и `erase` ничего не делают: токен сохраняет и
удаляет только сам человек («Войти» и «Выйти»). Токен в командную строку не передаётся никогда: `vcs login` читает его
из stdin.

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
        if not _locks_allow(args, _repo(args).status().paths, "зафиксировать их"):
            return 1
        commit_id = _repo(args).commit(args.message)
    except VcsError as e:
        return _fail(str(e))
    print(f"Зафиксировано: {commit_id[:12]} {args.message.strip()}")
    return 0


def _cmd_check(args) -> int:
    """`vcs check`: ссылки сборок (A13). Код 0: всё в проекте; 3: есть находки (предупреждение); 1: ошибка."""
    from . import refs

    try:
        report = refs.check_project(args.folder)
    except VcsError as e:
        return _fail(str(e))
    print(report.text())
    if report:
        print("Файлы не изменены. Скопируйте нужные детали в папку проекта и поправьте ссылку в КОМПАС, либо "
              f"добавьте общую папку в «{refs.ALLOWED_KEY}» в {CONFIG_PATH}.")
        return 3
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
        if not _locks_allow(args, [repo.checked_path(args.path)], "вернуть файл"):
            return 1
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


# --- A11: сервер, ветки, учётные записи --------------------------------------------------------------------
def _read_credential_request(stream) -> dict[str, str]:
    fields: dict[str, str] = {}
    for line in stream:
        line = line.rstrip("\r\n")
        if not line:
            break
        key, sep, value = line.partition("=")
        if sep:
            fields[key] = value
    return fields


def _cmd_credential(args) -> int:
    """Помощник git: ответ на `get` из Диспетчера учётных данных; `store`/`erase` игнорируются."""
    from .credentials import GITHUB, CredentialError, default_store
    from .remote import RemoteError, _local_host, provider_for
    fields = _read_credential_request(sys.stdin)
    if args.action != "get":
        return 0
    protocol, host = fields.get("protocol", ""), fields.get("host", "").lower()
    if not host or protocol not in ("https", "http") or (protocol == "http" and not _local_host(host)):
        return 0
    try:
        store = default_store()
        found = store.load(host)
        if found is None:
            return 0
        account, secret = found
        if secret.expired() and secret.refresh_token:
            try:
                secret = type(secret)(token=provider_for(account, secret, store).token or secret.token)
            except RemoteError:
                pass
    except CredentialError:
        return 0
    username = account.login if account.kind == GITHUB else "oauth2"
    sys.stdout.write(f"username={username}\npassword={secret.token}\n\n")
    sys.stdout.flush()
    return 0


def _progress(line: str) -> None:
    print(line, file=sys.stderr)


def _is_open_stub(_path) -> bool:
    return False          # командная строка не подключается к КОМПАС: закройте документы сами


def _sync(args):
    from .sync import Sync
    return Sync(_repo(args), mod_id="vcs")


def _cmd_remote(args) -> int:
    try:
        sync = _sync(args)
        if args.url:
            url = sync.set_remote(args.url)
            print(f"Сервер подключён: {url}")
            return 0
        st = sync.state()
    except VcsError as e:
        return _fail(str(e))
    print(f"Ветка: {st.branch or '(нет)'}")
    print(f"Сервер: {st.remote_url or 'не подключён'}")
    print(f"Состояние: {st.text()} (по последней проверке; обновить: vcs pull или vcs fetch)")
    return 0


def _cmd_fetch(args) -> int:
    try:
        sync = _sync(args)
        sync.fetch(on_line=_progress)
        print(f"Состояние: {sync.state().text()}")
    except VcsError as e:
        return _fail(str(e))
    return 0


def _cmd_push(args) -> int:
    try:
        from .locks import Locks
        sync = _sync(args)
        for warning in sync.push_warnings():
            print(f"Внимание: {warning}", file=sys.stderr)
        outgoing = Locks(sync).outgoing_paths()
        if not _locks_allow(args, outgoing, "отправить изменения"):
            return 1
        branch = sync.push(on_line=_progress)
        own = Locks(sync).own(outgoing)
    except VcsError as e:
        return _fail(str(e))
    print(f"Отправлено: ветка {branch}")
    if own:
        names = " ".join(f'"{lock.path}"' for lock in own)
        print(f"Эти файлы всё ещё в работе у вас: освободить, если закончили: vcs unlock {names}")
    return 0


def _cmd_pull(args) -> int:
    from .sync import CONFLICTS
    try:
        result = _sync(args).pull(BackupStore(), is_open=_is_open_stub, on_line=_progress)
    except (VcsError, SafeIOError) as e:
        return _fail(str(e))
    print(result.text())
    if result.session_id:
        print(f"Прежние файлы в журнале отката: python -m mkga undo {result.session_id}")
    if result.kind == CONFLICTS:
        for path in result.conflicts:
            print(f"  конфликт: {path}")
        print("Выберите версии в моде «GitCAD» (окно конфликтов) или отмените: git merge --abort")
        return 1
    return 0


def _cmd_clone(args) -> int:
    from .sync import Sync
    try:
        repo = Sync.clone(args.url, args.folder, on_line=_progress)
        repo.init()
    except VcsError as e:
        return _fail(str(e))
    print(f"Проект получен: {repo.folder}")
    return 0


def _cmd_branch(args) -> int:
    from .sync import CONFLICTS
    try:
        sync = _sync(args)
        if args.branch_action == "list":
            for b in sync.branches():
                mark = "*" if b.current else " "
                extra = " (только на сервере)" if b.remote_only else (" (слита)" if b.merged and not b.current else "")
                print(f"{mark} {b.name}{extra}")
        elif args.branch_action == "create":
            print(f"Создана и выбрана ветка: {sync.create_branch(args.name)}")
        elif args.branch_action == "switch":
            result = sync.switch_branch(args.name, BackupStore(), is_open=_is_open_stub)
            print(f"Ветка: {args.name}" + (f" (журнал отката: {result.session_id})" if result.session_id else ""))
        elif args.branch_action == "merge":
            result = sync.merge_branch(args.name, BackupStore(), is_open=_is_open_stub)
            print(result.text())
            if result.kind == CONFLICTS:
                return 1
        elif args.branch_action == "delete":
            sync.delete_branch(args.name)
            print(f"Ветка удалена: {args.name}")
    except (VcsError, SafeIOError) as e:
        return _fail(str(e))
    return 0


def _cmd_login(args) -> int:
    """Вход токеном: токен читается из stdin (не из аргументов), проверяется на сайте и сохраняется."""
    from .credentials import CredentialError, Secret, default_store
    from .remote import RemoteError, make_provider
    web = {"github": "https://github.com", "gitlab": "https://gitlab.com"}.get(args.service) or args.url
    if args.service == "gitlab-server" and not args.url:
        return _fail("для своего GitLab-сервера укажите --url https://адрес-сервера")
    kind = "github" if args.service == "github" else "gitlab"
    try:
        provider = make_provider(kind, web)
        if sys.stdin and sys.stdin.isatty():
            import getpass
            print(f"Страница создания токена: {provider.token_page_url()}")
            token = getpass.getpass("Токен (не отображается): ").strip()
        else:
            token = sys.stdin.readline().strip()
        if not token:
            return _fail("токен пустой")
        provider.token = token
        login = provider.whoami()
        default_store().save(provider.account(login, "token"), Secret(token=token))
    except (RemoteError, CredentialError) as e:
        return _fail(str(e))
    print(f"Вход выполнен: {provider.name} ({provider.host}), {login}. Токен в Диспетчере учётных данных Windows.")
    return 0


def _cmd_accounts(args) -> int:
    from .credentials import CredentialError, default_store
    try:
        accounts = default_store().accounts()
    except CredentialError as e:
        return _fail(str(e))
    if not accounts:
        print("Входов нет.")
    for a in accounts:
        print(a.title)
    return 0


def _cmd_logout(args) -> int:
    from .credentials import CredentialError, default_store
    try:
        store = default_store()
        targets = [a for a in store.accounts() if a.host == args.host.lower() and (not args.login or a.login == args.login)]
        for a in targets:
            store.delete(a.host, a.login)
    except CredentialError as e:
        return _fail(str(e))
    print(f"Удалено записей: {len(targets)}")
    return 0 if targets else 1


# --- A12: «Взять в работу» (кто занят каким файлом) ---------------------------------------------------------
def _locks_allow(args, paths, action: str) -> bool:
    """Файлы, взятые в работу другими: предупреждение и вопрос; без терминала нужен ключ --ignore-locks."""
    if getattr(args, "ignore_locks", False) or not paths:
        return True
    from .locks import Locks, foreign_text
    try:
        sync = _sync(args)
        busy = Locks(sync).foreign(paths) if sync.remote_url() is not None else []
    except VcsError:
        return True                       # занятость не прочитана: она лишь предупреждение
    if not busy:
        return True
    print(foreign_text(busy, action), file=sys.stderr)
    try:
        if sys.stdin and sys.stdin.isatty():
            return input("Всё равно продолжить? [y/N] ").strip().lower() in ("y", "yes", "д", "да")
    except (EOFError, OSError):
        return False
    print("Нет терминала для вопроса: ничего не сделано. Если вы договорились, повторите с ключом --ignore-locks.",
          file=sys.stderr)
    return False


def _print_lock(lock) -> None:
    branch = f", ветка {lock.branch}" if lock.branch else ""
    print(f"  {lock.path}: {lock.text()}{branch}")


def _cmd_locks(args) -> int:
    from .locks import Locks
    try:
        locks = Locks(_sync(args))
        if args.fetch:
            locks.refresh(on_line=_progress)
        items = locks.all()
        checked = locks.checked_text()
    except VcsError as e:
        return _fail(str(e))
    print(f"Занятые файлы ({checked}; обновить: vcs locks --fetch, vcs fetch или vcs pull):")
    if not items:
        print("  нет")
    for lock in items:
        _print_lock(lock)
    return 0


def _cmd_lock(args) -> int:
    from .locks import Locks
    try:
        taken = Locks(_sync(args)).lock(args.paths, on_line=_progress)
    except VcsError as e:
        return _fail(str(e))
    print("В работе у вас (видно всем после «Проверить сервер»):")
    for lock in taken:
        _print_lock(lock)
    print("Это предупреждение для коллег, а не запрет: файл на диске может изменить любая программа.")
    return 0


def _cmd_unlock(args) -> int:
    from .locks import Locks
    try:
        free = Locks(_sync(args)).unlock(args.paths, others=args.others, on_line=_progress)
    except VcsError as e:
        return _fail(str(e))
    print("Свободны: " + (", ".join(free) if free else "—"))
    return 0


def run(args) -> int:
    """Точка входа для `vcs` без подкоманды: подсказка и код 2."""
    print("Укажите действие: vcs init | status | check | commit | log | show | restore | diff | git-status | remote | fetch | "
          "push | pull | clone | branch | lock | unlock | locks | login | accounts | logout | credential", file=sys.stderr)
    return 2


def register(subparsers) -> argparse.ArgumentParser:
    """Добавить в argparse команду `vcs` (контроль версий папки проекта на git)."""
    parser = subparsers.add_parser(
        "vcs",
        help="контроль версий папки проекта на git: зафиксировать, посмотреть историю, вернуть файл",
        description="Папка с деталями как обычный git-репозиторий: фиксация это коммит, возврат файла идёт через "
                    "сессию отката (python -m mkga undo). В сеть MKGA обращается только по явной команде "
                    "(fetch, push, pull, clone, login).",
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
    p.add_argument("--ignore-locks", action="store_true", help="не спрашивать о файлах, занятых другими")
    p.set_defaults(func=_cmd_commit)

    p = actions.add_parser("check", help="ссылки сборок: детали вне проекта, вне версий и отсутствующие "
                                         "(только чтение; код 3, если есть находки)")
    p.add_argument("folder", nargs="?", default=Path("."), type=Path, help="папка проекта (по умолчанию текущая)")
    p.set_defaults(func=_cmd_check)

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
    p.add_argument("--ignore-locks", action="store_true", help="не спрашивать о файлах, занятых другими")
    p.set_defaults(func=_cmd_restore)

    p = actions.add_parser("diff", help="какие файлы отличаются между двумя версиями")
    p.add_argument("id1", help="первая версия (id, HEAD~1, тег)")
    p.add_argument("id2", help="вторая версия (id, HEAD, тег)")
    p.add_argument("folder", nargs="?", default=Path("."), type=Path, help="папка проекта (по умолчанию текущая)")
    p.set_defaults(func=_cmd_diff)

    p = actions.add_parser("git-status", help="какой git найден и как его получить")
    p.set_defaults(func=_cmd_git_status)

    folder = dict(nargs="?", default=Path("."), type=Path, help="папка проекта (по умолчанию текущая)")
    p = actions.add_parser("remote", help="сервер проекта: показать или подключить (адрес https без логина и пароля)")
    p.add_argument("folder", **folder)
    p.add_argument("--url", help="подключить этот адрес как origin")
    p.set_defaults(func=_cmd_remote)
    p = actions.add_parser("fetch", help="проверить сервер: что нового (файлы не меняются)")
    p.add_argument("folder", **folder)
    p.set_defaults(func=_cmd_fetch)
    p = actions.add_parser("push", help="отправить текущую ветку на сервер (без --force)")
    p.add_argument("folder", **folder)
    p.add_argument("--ignore-locks", action="store_true", help="не спрашивать о файлах, занятых другими")
    p.set_defaults(func=_cmd_push)
    p = actions.add_parser("pull", help="получить изменения с сервера (через журнал отката)")
    p.add_argument("folder", **folder)
    p.set_defaults(func=_cmd_pull)
    p = actions.add_parser("clone", help="получить проект с сайта в новую или пустую папку")
    p.add_argument("url", help="адрес репозитория https://...")
    p.add_argument("folder", type=Path, help="новая или пустая папка")
    p.set_defaults(func=_cmd_clone)
    p = actions.add_parser("branch", help="ветки: list | create | switch | merge | delete")
    p.add_argument("branch_action", choices=["list", "create", "switch", "merge", "delete"])
    p.add_argument("name", nargs="?", default="", help="имя ветки")
    p.add_argument("--folder", default=Path("."), type=Path, help="папка проекта (по умолчанию текущая)")
    p.set_defaults(func=_cmd_branch)
    p = actions.add_parser("lock", help="взять файлы в работу: отметка на сервере видна коллегам (все или ни одного)")
    p.add_argument("paths", nargs="+", help="файлы внутри папки проекта")
    p.add_argument("--folder", default=Path("."), type=Path, help="папка проекта (по умолчанию текущая)")
    p.set_defaults(func=_cmd_lock)
    p = actions.add_parser("unlock", help="освободить файлы (свои; чужие только с --others)")
    p.add_argument("paths", nargs="+", help="файлы внутри папки проекта")
    p.add_argument("--folder", default=Path("."), type=Path, help="папка проекта (по умолчанию текущая)")
    p.add_argument("--others", action="store_true",
                   help="снять и чужую занятость (например, человек в отпуске); снимается только та запись, что "
                        "видна по последней проверке")
    p.set_defaults(func=_cmd_unlock)
    p = actions.add_parser("locks", help="кто какой файл взял в работу (по последней проверке сервера)")
    p.add_argument("folder", **folder)
    p.add_argument("--fetch", action="store_true", help="сначала спросить сервер (сеть)")
    p.set_defaults(func=_cmd_locks)
    p = actions.add_parser("login", help="войти токеном (токен читается из stdin, не из аргументов)")
    p.add_argument("service", choices=["github", "gitlab", "gitlab-server"])
    p.add_argument("--url", help="адрес своего GitLab-сервера")
    p.set_defaults(func=_cmd_login)
    p = actions.add_parser("accounts", help="в какие сайты выполнен вход")
    p.set_defaults(func=_cmd_accounts)
    p = actions.add_parser("logout", help="выйти: удалить токен из Диспетчера учётных данных")
    p.add_argument("host", help="github.com, gitlab.com или адрес своего сервера")
    p.add_argument("--login", help="только этот логин")
    p.set_defaults(func=_cmd_logout)
    p = actions.add_parser("credential", help="помощник учётных данных для git (вызывает сам git)")
    p.add_argument("action", choices=["get", "store", "erase"])
    p.set_defaults(func=_cmd_credential)
    return parser
