"""Сервер и ветки репозитория проекта (задача A11): отправить, получить, получить проект с сайта, ветки, конфликты.

Нормативно: `docs/tasks/A11-remote-repositories.md`, шаги 1-2 и 4; `docs/PRINCIPLES.md`, п. 1. Логика без интерфейса,
её вызывает окно мода «GitCAD» (`mods/versions`) и команды `python -m mkga vcs ...`.

**Файлы пользователя меняются только через сессию отката.** Всё, что переписывает рабочую папку (`pull`,
переключение и слияние веток, выбор версии в конфликте, отмена слияния), идёт по одной схеме:

1. отказ, если есть незафиксированные изменения (`DirtyError`: окно предлагает зафиксировать их автоснимком) и если
   хоть один затрагиваемый файл КОМПАСа открыт в КОМПАС (`OpenFilesError`);
2. список затрагиваемых файлов (`git diff --name-only HEAD <цель>`), `session.track(путь)` для каждого;
3. команда git; 4. `session.commit()`. Ошибка: слияние прерывается, сессия откатывается (файлы как были), индекс
   возвращается к прежней версии. Отмена потом: хаб, «История изменений» (файлы вернутся, история git останется).

Сеть (`fetch`, `push`, `pull`, `clone`, удаление ветки на сервере) только по явному нажатию человека. `--force` нигде
нет: если сервер ушёл вперёд, `push` отказывает со словами «сначала получите изменения». Токен git получает от
помощника `mkga vcs credential get` (`helper_command`): в адрес remote, `.git/config` и аргументы процессов он не
попадает. Адрес remote это https-адрес без логина и пароля или папка (например, общий сетевой диск).

`fetch` заодно копирует записи «Взять в работу» (A12, `mkga/vcs/locks.py`): кто какой файл занял.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Callable

from . import undone
from .git import Cancelled, GitResult, VcsError, run_git_stream
from .repo import ATTRIBUTES_FILE, SERVICE_DIR, SUMMARIES_DIR, Repo

REMOTE = "origin"
#: Предел ожидания сетевой команды git, секунды (большие детали по медленной сети).
NETWORK_TIMEOUT = 1800
#: Лимит GitHub на один файл.
FILE_LIMIT = 100 * 1024 * 1024
#: Рекомендуемый предел размера репозитория (GitHub советует до 1-5 ГБ).
REPO_WARN = 1024 * 1024 * 1024
#: Файлы КОМПАСа: их нельзя менять, пока они открыты в КОМПАС.
KOMPAS_SUFFIXES = (".m3d", ".a3d", ".cdw", ".frw", ".spw")

MINE, THEIRS, BOTH = "mine", "theirs", "both"
CHOICE_WORDS = {MINE: "оставить мою", THEIRS: "взять пришедшую", BOTH: "сохранить обе"}

UP_TO_DATE, FAST_FORWARD, MERGED, CONFLICTS, NO_REMOTE_BRANCH = (
    "up_to_date", "fast_forward", "merged", "conflicts", "no_remote_branch")


class DirtyError(VcsError):
    """Есть незафиксированные изменения: операция не начата."""

    def __init__(self, files: list[str], project: bool):
        self.files = files
        self.project = project        # все изменения в файлах проекта (их можно зафиксировать автоснимком)
        shown = ", ".join(files[:5]) + (f" и ещё {len(files) - 5}" if len(files) > 5 else "")
        super().__init__(f"Есть незафиксированные изменения ({shown}): сначала зафиксируйте их. Ничего не изменено.")


class OpenFilesError(VcsError):
    """Затрагиваемые файлы открыты в КОМПАС: операция не начата."""

    def __init__(self, files: list[str]):
        self.files = files
        super().__init__("Эти файлы открыты в КОМПАС (сами или в составе открытой сборки), а операция их "
                         "заменит: " + ", ".join(files) +
                         ". Закройте документы (сохранив их) и повторите. Ничего не изменено.")


class RejectedError(VcsError):
    """Сервер не принял отправку: на нём есть изменения, которых нет у вас."""


@dataclass
class SyncState:
    """Ветка и состояние сервера для шапки окна."""
    branch: str = ""
    remote_url: str | None = None
    upstream: str | None = None
    ahead: int = 0
    behind: int = 0
    merging: bool = False
    has_commits: bool = False

    @property
    def connected(self) -> bool:
        return self.remote_url is not None

    def text(self) -> str:
        """«не подключён», «не отправлялась», «↑2 ↓1», «синхронно»."""
        if not self.connected:
            return "сервер не подключён"
        if self.upstream is None:
            return "ветка ещё не на сервере"
        if not self.ahead and not self.behind:
            return "синхронно"
        parts = []
        if self.ahead:
            parts.append(f"↑{self.ahead}")
        if self.behind:
            parts.append(f"↓{self.behind}")
        return " ".join(parts)


@dataclass
class Branch:
    name: str
    current: bool = False
    upstream: str | None = None
    merged: bool = False         # слита в текущую ветку (удалять можно)
    remote_only: bool = False    # есть только на сервере (origin/<имя>)


@dataclass
class MergeResult:
    """Итог получения с сервера или слияния ветки."""
    kind: str
    files: list[str] = field(default_factory=list)       # затронутые файлы (под защитой сессии)
    conflicts: list[str] = field(default_factory=list)   # файлы, где нужен выбор человека
    session_id: str | None = None

    def text(self) -> str:
        if self.kind == UP_TO_DATE:
            return "Новых изменений нет."
        if self.kind == NO_REMOTE_BRANCH:
            return "На сервере ещё нет этой ветки: получать нечего."
        if self.kind == FAST_FORWARD:
            return f"Получено: файлов изменено {len(self.files)}."
        if self.kind == MERGED:
            return f"Изменения слиты: файлов затронуто {len(self.files)}."
        return f"Нужен ваш выбор: файлы изменены и у вас, и в пришедшей версии ({len(self.conflicts)})."


@dataclass
class ConflictItem:
    """Файл, изменённый с обеих сторон: что есть у каждой стороны."""
    path: str
    mine: bool              # есть в моей версии (HEAD)
    theirs: bool            # есть в пришедшей (MERGE_HEAD)

    @property
    def is_part(self) -> bool:
        return self.path.lower().endswith(".m3d")

    @property
    def choices(self) -> tuple[str, ...]:
        return (MINE, THEIRS, BOTH) if self.mine and self.theirs else (MINE, THEIRS)


# --- помощник учётных данных ------------------------------------------------------------------------------
def _exe_directory(executable: str) -> str:
    cut = max(executable.rfind("\\"), executable.rfind("/"))
    return executable[:cut + 1] if cut >= 0 else ""


def helper_command() -> str:
    """Значение `credential.helper`: собранная версия `mkga-cli.exe vcs credential`, из исходников `python -m mkga`.

    git запускает помощника через свою оболочку и дописывает действие (`get`/`store`/`erase`). Путь в кавычках и с
    прямыми косыми чертами: так его понимает sh из Git for Windows (и пробелы в пути не мешают).
    """
    if getattr(sys, "frozen", False):
        exe = _exe_directory(sys.executable) + "mkga-cli.exe"
        return f'!"{exe.replace(chr(92), "/")}" vcs credential'
    return f'!"{sys.executable.replace(chr(92), "/")}" -m mkga vcs credential'


def helper_env() -> dict[str, str]:
    """Окружение сетевых команд: git ничего не спрашивает сам, помощник из исходников находит пакет mkga."""
    env = {"GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never", "GIT_ASKPASS": "", "SSH_ASKPASS": ""}
    if not getattr(sys, "frozen", False):
        root = str(Path(__file__).resolve().parents[2])
        old = os.environ.get("PYTHONPATH")
        env["PYTHONPATH"] = root + (os.pathsep + old if old else "")
    return env


def network_args() -> list[str]:
    """`-c credential.helper=` (отключить системные помощники, например GCM) и наш помощник."""
    return ["-c", "credential.helper=", "-c", f"credential.helper={helper_command()}"]


def check_remote_url(url: str) -> str:
    """Адрес remote: https без логина и пароля или существующая папка. Возвращает адрес как его запишет git."""
    from .remote import RemoteError, parse_remote_url
    text = str(url).strip()
    if not text:
        raise VcsError("Адрес сервера пустой")
    if text.startswith("-") or any(ch in text for ch in "\0\r\n"):
        raise VcsError(f"Неверный адрес: {url!r}")
    if "://" not in text and Path(text).is_absolute():
        if not Path(text).is_dir():
            raise VcsError(f"Папки-хранилища нет: {text}")
        return text
    try:
        return parse_remote_url(text).clone_url
    except RemoteError as e:
        raise VcsError(str(e)) from None


def _friendly(result: GitResult, action: str) -> VcsError:
    """Понятный текст отказа сетевой команды git (без токена: его в выводе git нет)."""
    text = result.text
    low = text.lower()
    if ("authentication failed" in low or "could not read username" in low or "terminal prompts disabled" in low
            or "403" in low and "denied" in low or "invalid username or password" in low or "http basic" in low):
        return VcsError(f"{action}: сервер не принял вход. Войдите в GitHub или GitLab («Сервер…» → «Подключить» или "
                        "«Учётные записи»); у токена должны быть права на запись в репозиторий.")
    if "repository not found" in low or ("not found" in low and "repository" in low) or "does not appear to be a git" \
            in low:
        return VcsError(f"{action}: репозиторий не найден по адресу или у вашей учётной записи нет к нему доступа.")
    if ("could not resolve host" in low or "failed to connect" in low or "timed out" in low
            or "unable to access" in low and "connect" in low):
        return VcsError(f"{action}: нет связи с сервером. Проверьте интернет и адрес. Ничего не изменено.")
    if "rejected" in low or "non-fast-forward" in low or "fetch first" in low:
        return RejectedError(f"{action}: на сервере есть изменения, которых у вас ещё нет. Сначала нажмите "
                             "«Получить», затем отправьте снова. Ничего не отправлено.")
    if "exceeds github's file size limit" in low or "large files detected" in low or "gh001" in low:
        return VcsError(f"{action}: сервер отклонил файл больше 100 МБ. Уменьшите файл или уберите его из фиксации.")
    first = next((line for line in text.splitlines() if line.strip()), f"код выхода {result.returncode}")
    return VcsError(f"{action}: git не выполнил команду ({first.strip()}).")


# --- синхронизация ----------------------------------------------------------------------------------------
class Sync:
    """Сервер и ветки одной папки проекта. `store` это `BackupStore` (журнал отката), `is_open(path)` проверка
    «файл открыт в КОМПАС» (без КОМПАСа: всегда False)."""

    def __init__(self, repo: Repo, *, mod_id: str = "versions"):
        self.repo = repo
        self.mod_id = mod_id

    # --- служебное -------------------------------------------------------------------
    def _run(self, *args, **kw) -> bytes:
        return self.repo._run(*args, **kw)

    def _try(self, *args) -> str | None:
        try:
            return self._run(*args, read_only=True).decode("utf-8", "replace").strip()
        except VcsError:
            return None

    def _net(self, *args, on_line=None, cancel=None, folder: Path | None = None, check: bool = False) -> GitResult:
        return run_git_stream(folder or self.repo.folder, *network_args(), *args, git=self.repo._exe(),
                              env=helper_env(), timeout=NETWORK_TIMEOUT, on_line=on_line, cancel=cancel, check=check)

    def _gitdir(self) -> Path:
        text = self._try("rev-parse", "--absolute-git-dir")
        return Path(text) if text else self.repo.folder / ".git"

    @staticmethod
    def _names(data: bytes) -> list[str]:
        return [t.decode("utf-8", "replace") for t in data.split(b"\0") if t]

    def branch(self) -> str:
        return self.repo._branch()

    def head(self) -> str | None:
        return self.repo._head()

    # --- remote -----------------------------------------------------------------------
    def remotes(self) -> dict[str, str]:
        """Имена и адреса remote (`git remote -v`, адрес получения)."""
        out: dict[str, str] = {}
        text = self._try("remote", "-v") or ""
        for line in text.splitlines():
            name, _sep, rest = line.partition("\t")          # «имя<TAB>адрес (fetch)»: в адресе-папке бывают пробелы
            url = rest.rsplit(" (", 1)[0] if rest.endswith(")") else rest
            if name and url and name not in out:
                out[name] = url
        return out

    def remote_url(self) -> str | None:
        return self.remotes().get(REMOTE)

    def set_remote(self, url: str) -> str:
        """Подключить сервер (`origin`): адрес проверяется, логин и токен в нём запрещены."""
        self.repo._require_repo()
        clean = check_remote_url(url)
        if REMOTE in self.remotes():
            self._run("remote", "set-url", REMOTE, clean)
        else:
            self._run("remote", "add", REMOTE, clean)
        return clean

    def upstream(self) -> str | None:
        return self._try("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")

    def merging(self) -> bool:
        return (self._gitdir() / "MERGE_HEAD").is_file()

    def ahead_behind(self) -> tuple[int, int] | None:
        """(сколько моих фиксаций нет на сервере, сколько серверных нет у меня) или None без upstream."""
        if self.upstream() is None:
            return None
        text = self._try("rev-list", "--left-right", "--count", "HEAD...@{u}")
        if not text:
            return None
        a, b = (int(x) for x in text.split()[:2])
        return a, b

    def state(self) -> SyncState:
        """Состояние для шапки окна (без сети: по последнему `fetch`)."""
        undone.reconcile(self.repo)
        st = SyncState(branch=self.branch(), remote_url=self.remote_url(), upstream=self.upstream(),
                       merging=self.merging(), has_commits=self.head() is not None)
        counts = self.ahead_behind()
        if counts:
            st.ahead, st.behind = counts
        return st

    # --- сеть --------------------------------------------------------------------------
    def _require_remote(self) -> str:
        url = self.remote_url()
        if url is None:
            raise VcsError("Сервер не подключён: нажмите «Подключить к GitHub / GitLab»")
        return url

    def fetch(self, on_line=None, cancel=None) -> None:
        """Узнать, что нового на сервере (файлы проекта не меняются) и кто какой файл занял (A12, `locks.py`)."""
        from . import locks
        self.repo._require_repo()
        self._require_remote()
        specs = (self._try("config", "--get-all", f"remote.{REMOTE}.fetch") or "").split()
        specs = specs or [f"+refs/heads/*:refs/remotes/{REMOTE}/*"]
        result = self._net("fetch", "--progress", "--prune", REMOTE, *specs, locks.fetch_refspec(), on_line=on_line,
                           cancel=cancel)
        if result.returncode != 0:
            raise _friendly(result, "Проверка сервера")
        locks.Locks(self).mark_checked()

    def push_warnings(self) -> list[str]:
        """Предупреждения перед отправкой: файлы больше 100 МБ (лимит GitHub) и большой размер репозитория."""
        out: list[str] = []
        if self.head() is None:
            return out
        rng = ["@{u}..HEAD"] if self.upstream() else ["HEAD", "--not", f"--remotes={REMOTE}"]
        try:
            objects = self._run("rev-list", "--objects", *rng, read_only=True).decode("utf-8", "replace")
        except VcsError:
            objects = ""
        names = {}
        for line in objects.splitlines():
            sha, _sep, name = line.partition(" ")
            if name:
                names[sha] = name
        if names:
            data = self._run("cat-file", "--batch-check=%(objectname) %(objecttype) %(objectsize)",
                             input="\n".join(names) + "\n", read_only=True).decode("ascii", "replace")
            big = {}
            for line in data.splitlines():
                parts = line.split()
                if len(parts) == 3 and parts[1] == "blob" and int(parts[2]) > FILE_LIMIT:
                    big[names[parts[0]]] = max(big.get(names[parts[0]], 0), int(parts[2]))
            for name, size in sorted(big.items()):
                out.append(f"Файл {name} весит {size / 1048576:.0f} МБ: GitHub не принимает файлы больше 100 МБ "
                           "(Git LFS в MKGA пока нет).")
        info = self._try("count-objects", "-v") or ""
        kib = 0
        for line in info.splitlines():
            key, _sep, value = line.partition(":")
            if key.strip() in ("size", "size-pack") and value.strip().isdigit():
                kib += int(value.strip())
        if kib * 1024 > REPO_WARN:
            out.append(f"Репозиторий занимает {kib / 1048576:.1f} ГБ: GitHub рекомендует до 1-5 ГБ, отправка будет "
                       "долгой.")
        return out

    def push(self, branch: str | None = None, set_upstream: bool | None = None, on_line=None, cancel=None) -> str:
        """Отправить ветку на сервер. Никогда не `--force`: если сервер ушёл вперёд, `RejectedError`."""
        self.repo._require_repo()
        undone.reconcile(self.repo)
        self._require_remote()
        name = branch or self.branch()
        if not name:
            raise VcsError("Сейчас не выбрана ветка (отдельная версия): переключитесь на ветку и повторите")
        if self.head() is None:
            raise VcsError("Отправлять нечего: сначала зафиксируйте первую версию")
        if self.merging():
            raise VcsError("Слияние не закончено: сначала выберите версии в окне конфликтов")
        if set_upstream is None:
            set_upstream = self.upstream() is None
        args = ["push", "--progress", "--porcelain"] + (["-u"] if set_upstream else [])
        args += [REMOTE, f"refs/heads/{name}:refs/heads/{name}"]
        result = self._net(*args, on_line=on_line, cancel=cancel)
        status = result.stdout.decode("utf-8", "replace")
        if result.returncode != 0 or "\t[rejected]" in status or "\n!" in "\n" + status:
            joined = GitResult(result.returncode or 1, result.stdout, result.stderr + b"\n" + result.stdout)
            raise _friendly(joined, "Отправка")
        return name

    def delete_remote_branch(self, name: str, on_line=None, cancel=None) -> None:
        """Удалить ветку на сервере (только по отдельному вопросу в окне)."""
        self._require_remote()
        branch = self._check_branch_name(name)
        if branch == self.branch():
            raise VcsError("Нельзя удалить на сервере ветку, в которой вы сейчас работаете")
        result = self._net("push", "--porcelain", REMOTE, "--delete", f"refs/heads/{branch}", on_line=on_line,
                           cancel=cancel)
        if result.returncode != 0:
            raise _friendly(result, "Удаление ветки на сервере")

    # --- защита файлов ------------------------------------------------------------------
    def dirty_files(self) -> tuple[list[str], bool]:
        """Незафиксированные изменения: (пути, все ли они в файлах проекта)."""
        project = self.repo.status().paths
        data = self._run("status", "--porcelain=v1", "-z", "--untracked-files=no", read_only=True)
        from .repo import _parse_status
        tracked = [p for _k, p in _parse_status(data)]
        other = [p for p in tracked if p not in project and not p.startswith(SERVICE_DIR + "/")]
        service = [p for p in tracked if p.startswith(SERVICE_DIR + "/") or p == ATTRIBUTES_FILE]
        files = sorted(set(project) | set(other) | set(service))
        return files, not other

    def require_clean(self) -> None:
        files, project_only = self.dirty_files()
        if files:
            raise DirtyError(files, project_only)

    def affected(self, target: str) -> list[str]:
        """Файлы, которые может изменить переход на `target`: все различия HEAD и цели (без переименований)."""
        if self.head() is None:
            data = self._run("ls-tree", "-r", "--name-only", "-z", target, read_only=True)
        else:
            data = self._run("diff", "--name-only", "--no-renames", "-z", "HEAD", target, read_only=True)
        return sorted(set(self._names(data)))

    def check_open(self, paths, is_open: Callable[[Path], bool] | None) -> None:
        if is_open is None:
            return
        busy = [p for p in paths if p.lower().endswith(KOMPAS_SUFFIXES)
                and (self.repo.folder / p).is_file() and is_open(self.repo.folder / p)]
        if busy:
            raise OpenFilesError(busy)

    def _guarded(self, store, title: str, paths: list[str], action: Callable[[], object]):
        """Выполнить команду git, которая перепишет `paths`, под сессией отката (схема из описания модуля)."""
        old = self.head()
        branch = self.branch()
        folder = self.repo.folder
        session = store.begin(self.mod_id, title)
        try:
            for rel in paths:
                target = folder / rel
                if not target.is_dir():
                    session.track(target)
            result = action()
        except BaseException:
            if self.merging():
                try:
                    self._run("merge", "--abort")
                except VcsError:
                    pass
            session.rollback()
            if old is not None and self.head() != old:
                try:
                    self._run("reset", "-q", "--mixed", old)
                except VcsError:
                    pass
            raise
        session.commit()
        undone.remember(self.repo, store, session.info.id, old=old, branch_before=branch, paths=paths)
        return result, session.info.id

    # --- получить ------------------------------------------------------------------------
    def _merge(self, store, target: str, title: str, message: str, is_open, *, allow_unrelated: bool = False,
               ff_only: bool = False) -> MergeResult:
        if self.merging():
            raise VcsError("Предыдущее слияние не закончено: выберите версии в окне конфликтов или отмените его")
        self.require_clean()
        head = self.head()
        target_id = self._try("rev-parse", "--verify", f"{target}^{{commit}}")
        if target_id is None:
            raise VcsError(f"Версии «{target}» нет")
        if head is not None and self._try("merge-base", "--is-ancestor", target_id, "HEAD") is not None:
            return MergeResult(UP_TO_DATE)
        paths = self.affected(target_id)
        self.check_open(paths, is_open)
        conflicts: list[str] = []

        def action():
            args = ["merge", "--no-edit", "-m", message]
            if ff_only:
                args.append("--ff-only")
            if allow_unrelated:
                args.append("--allow-unrelated-histories")
            try:
                self._run(*args, target_id)
            except VcsError:
                if not self.merging():
                    raise
                conflicts.extend(self.conflicts())
                if not conflicts:
                    raise
            return None

        ff = head is not None and self._try("merge-base", "--is-ancestor", "HEAD", target_id) is not None
        _r, session_id = self._guarded(store, title, paths, action)
        if conflicts:
            return MergeResult(CONFLICTS, files=paths, conflicts=conflicts, session_id=session_id)
        return MergeResult(FAST_FORWARD if (ff or head is None) else MERGED, files=paths, session_id=session_id)

    def pull(self, store, is_open=None, on_line=None, cancel=None) -> MergeResult:
        """Получить изменения с сервера: `fetch`, затем перемотка вперёд или слияние (конфликты: выбор человека)."""
        self.repo._require_repo()
        if self.merging():
            raise VcsError("Предыдущее слияние не закончено: выберите версии в окне конфликтов или отмените его")
        self.require_clean()                  # до сети: человеку сразу понятно, что делать
        self.fetch(on_line=on_line, cancel=cancel)
        branch = self.branch()
        if not branch:
            raise VcsError("Сейчас не выбрана ветка: переключитесь на ветку и повторите")
        upstream = self.upstream()
        target = upstream
        if target is None:
            remote_branch = f"{REMOTE}/{branch}"
            if self._try("rev-parse", "--verify", f"refs/remotes/{remote_branch}") is None:
                return MergeResult(NO_REMOTE_BRANCH)
            target = remote_branch
        result = self._merge(store, target, f"Получить с сервера ({branch})", f"Слияние с сервера ({branch})",
                             is_open, allow_unrelated=upstream is None)
        if upstream is None and self.head() is not None:
            try:
                self._run("branch", f"--set-upstream-to={REMOTE}/{branch}", branch)
            except VcsError:
                pass
        return result

    # --- получить проект с сайта -------------------------------------------------------------
    @staticmethod
    def clone(url: str, folder: str | Path, git: str | Path | None = None, on_line=None, cancel=None) -> Repo:
        """Скачать проект с сайта в новую или пустую папку (существующие файлы не трогаются)."""
        from .git import find_git
        clean = check_remote_url(url)
        target = Path(folder).expanduser()
        if target.exists() and (not target.is_dir() or any(target.iterdir())):
            raise VcsError(f"Папка «{target}» не пустая: выберите новую или пустую папку (файлы не тронуты)")
        parent = target.parent
        if not parent.is_dir():
            raise VcsError(f"Папки «{parent}» нет")
        exe = Path(git) if git is not None else find_git()
        result = run_git_stream(parent, *network_args(), "clone", "--progress", "--origin", REMOTE, "--", clean,
                                str(target), git=exe, env=helper_env(), timeout=NETWORK_TIMEOUT, on_line=on_line,
                                cancel=cancel, check=False)
        if result.returncode != 0:
            raise _friendly(result, "Получение проекта")
        return Repo(target, git=exe)

    # --- ветки ---------------------------------------------------------------------------------
    def _check_branch_name(self, name: str) -> str:
        text = str(name).strip()
        if not text or text.startswith("-") or any(ch in text for ch in "\0\r\n "):
            raise VcsError(f"Неверное имя ветки: «{name}» (пробелы и «-» в начале нельзя)")
        if self._try("check-ref-format", "--branch", text) is None:
            raise VcsError(f"Неверное имя ветки: «{name}» (нельзя «..», «~», «^», «:», «?», «*», «[», «\\»)")
        return text

    def branches(self) -> list[Branch]:
        """Ветки: свои (текущая, upstream, слита ли) и те, что есть только на сервере."""
        self.repo._require_repo()
        text = self._try("for-each-ref", "--format=%(refname:short)%1f%(upstream:short)%1f%(HEAD)", "refs/heads") or ""
        merged = set((self._try("branch", "--merged", "HEAD", "--format=%(refname:short)") or "").split())
        out: list[Branch] = []
        for line in text.splitlines():
            name, upstream, head = (line.split("\x1f") + ["", "", ""])[:3]
            out.append(Branch(name=name, current=head.strip() == "*", upstream=upstream or None,
                              merged=name in merged))
        current = self.branch()
        if current and not any(b.name == current for b in out):    # пустая ветка без фиксаций
            out.append(Branch(name=current, current=True))
        local = {b.name for b in out}
        remote = self._try("for-each-ref", "--format=%(refname:short)", f"refs/remotes/{REMOTE}") or ""
        for line in remote.splitlines():
            name = line.strip()[len(REMOTE) + 1:]
            if name and name != "HEAD" and name not in local:
                out.append(Branch(name=name, remote_only=True))
        return sorted(out, key=lambda b: (b.remote_only, b.name))

    def create_branch(self, name: str) -> str:
        """Новая ветка от текущей версии и переход в неё (файлы не меняются)."""
        branch = self._check_branch_name(name)
        if self.head() is None:
            raise VcsError("Сначала зафиксируйте первую версию: ветка создаётся от фиксации")
        if any(b.name == branch and not b.remote_only for b in self.branches()):
            raise VcsError(f"Ветка «{branch}» уже есть")
        self._run("switch", "-c", branch)
        return branch

    def switch_branch(self, name: str, store, is_open=None) -> MergeResult:
        """Перейти в ветку (свою или с сервера) через сессию отката: файлы проекта станут как в этой ветке."""
        branch = self._check_branch_name(name)
        if branch == self.branch():
            return MergeResult(UP_TO_DATE)
        if self.merging():
            raise VcsError("Слияние не закончено: сначала выберите версии в окне конфликтов или отмените его")
        self.require_clean()
        local = self._try("rev-parse", "--verify", f"refs/heads/{branch}")
        remote = self._try("rev-parse", "--verify", f"refs/remotes/{REMOTE}/{branch}")
        if local is None and remote is None:
            raise VcsError(f"Ветки «{branch}» нет ни у вас, ни на сервере")
        paths = self.affected(local or remote)
        self.check_open(paths, is_open)
        args = ["switch", branch] if local else ["switch", "-c", branch, "--track", f"{REMOTE}/{branch}"]
        _r, session_id = self._guarded(store, f"Перейти в ветку {branch}", paths, lambda: self._run(*args))
        return MergeResult(FAST_FORWARD, files=paths, session_id=session_id)

    def merge_branch(self, name: str, store, is_open=None) -> MergeResult:
        """Слить ветку в текущую (через сессию отката; конфликты: выбор человека)."""
        branch = self._check_branch_name(name)
        current = self.branch()
        if branch == current:
            raise VcsError("Ветку нельзя слить саму в себя")
        if self._try("rev-parse", "--verify", f"refs/heads/{branch}") is None:
            raise VcsError(f"Ветки «{branch}» нет (ветку с сервера сначала откройте, переключившись в неё)")
        return self._merge(store, branch, f"Слить ветку {branch} в {current}", f"Слияние ветки {branch} в {current}",
                           is_open)

    def delete_branch(self, name: str) -> None:
        """Удалить свою ветку: только слитую в текущую и не текущую (git `-d`, не `-D`)."""
        branch = self._check_branch_name(name)
        if branch == self.branch():
            raise VcsError("Нельзя удалить ветку, в которой вы сейчас работаете: сначала переключитесь")
        found = next((b for b in self.branches() if b.name == branch and not b.remote_only), None)
        if found is None:
            raise VcsError(f"Ветки «{branch}» нет")
        if not found.merged:
            raise VcsError(f"Ветка «{branch}» ещё не слита в текущую: удаление отменено, чтобы не потерять фиксации")
        try:
            self._run("branch", "-d", branch)
        except VcsError as e:
            raise VcsError(f"Ветка «{branch}» не удалена: {e}") from None

    # --- конфликты ------------------------------------------------------------------------------
    def conflicts(self) -> list[str]:
        """Файлы с конфликтом слияния (`git diff --diff-filter=U`)."""
        data = self._run("diff", "--name-only", "--diff-filter=U", "-z", read_only=True)
        return sorted(set(self._names(data)))

    def theirs_label(self) -> str:
        """Как назвать пришедшую версию: «с сервера» (слияние с upstream) или «из другой ветки»."""
        merge = self._try("rev-parse", "MERGE_HEAD")
        upstream = self._try("rev-parse", "@{u}")
        return "с сервера" if merge and merge == upstream else "из другой ветки"

    def _exists(self, ref: str, path: str) -> bool:
        return self._try("cat-file", "-e", f"{ref}:{path}") is not None

    @staticmethod
    def _is_service(path: str) -> bool:
        return path == ATTRIBUTES_FILE or path.startswith(SERVICE_DIR + "/")

    def conflict_items(self) -> list[ConflictItem]:
        """Файлы с конфликтом, которые выбирает человек (служебные `.mkga/` следуют за выбором детали)."""
        return [ConflictItem(path=p, mine=self._exists("HEAD", p), theirs=self._exists("MERGE_HEAD", p))
                for p in self.conflicts() if not self._is_service(p)]

    def _side(self, ref: str, path: str) -> bytes | None:
        try:
            return self._run("show", f"{ref}:{path}", read_only=True)
        except VcsError:
            return None

    def both_name(self, path: str, label: str = "с сервера") -> str:
        """Имя второй копии для «сохранить обе»: `Втулка (с сервера).m3d` (с номером, если занято)."""
        p = PurePosixPath(path)
        name = p.name
        suffix = ".mkga.json" if name.lower().endswith(".mkga.json") else p.suffix
        stem = name[:-len(suffix)] if suffix else name
        for n in range(1, 100):
            extra = f" ({label})" if n == 1 else f" ({label} {n})"
            candidate = str(p.with_name(f"{stem}{extra}{suffix}"))
            if not (self.repo.folder / candidate).exists() and not self._exists("HEAD", candidate) \
                    and not self._exists("MERGE_HEAD", candidate):
                return candidate
        raise VcsError(f"не удалось подобрать имя второй копии для {path}")

    def resolve_conflicts(self, choices: dict[str, str], store, is_open=None, message: str | None = None,
                          label: str | None = None) -> str:
        """Записать выбранные версии через одну сессию отката и зафиксировать слияние. Возвращает id коммита."""
        if not self.merging():
            raise VcsError("Слияния сейчас нет: выбирать нечего")
        items = {i.path: i for i in self.conflict_items()}
        missing = [p for p in items if p not in choices]
        if missing:
            raise VcsError("Выберите версию для каждого файла: " + ", ".join(missing))
        for path, choice in choices.items():
            if path not in items:
                raise VcsError(f"Файла «{path}» нет среди конфликтов")
            if choice not in items[path].choices:
                raise VcsError(f"Для «{path}» нельзя выбрать «{CHOICE_WORDS.get(choice, choice)}»")
        label = label or self.theirs_label()
        before, branch = self.head(), self.branch()
        writes: list[tuple[str, bytes | None]] = []          # (путь, байты или None = удалить)
        all_conflicts = set(self.conflicts())
        handled: set[str] = set()
        counts = {MINE: 0, THEIRS: 0, BOTH: 0}
        for path, choice in sorted(choices.items()):
            counts[choice] += 1
            mine, theirs = self._side("HEAD", path), self._side("MERGE_HEAD", path)
            summary = f"{SUMMARIES_DIR}/{path}.json"
            s_mine, s_theirs = self._side("HEAD", summary), self._side("MERGE_HEAD", summary)
            if choice == MINE:
                writes.append((path, mine))
                if summary in all_conflicts:
                    writes.append((summary, s_mine))
            elif choice == THEIRS:
                writes.append((path, theirs))
                if summary in all_conflicts or (items[path].is_part and s_theirs is not None):
                    writes.append((summary, s_theirs))
            else:
                copy = self.both_name(path, label)
                writes.append((path, mine))
                writes.append((copy, theirs))
                if summary in all_conflicts:
                    writes.append((summary, s_mine))
                if s_theirs is not None:
                    writes.append((f"{SUMMARIES_DIR}/{copy}.json", s_theirs))
            handled.add(path)
            handled.add(summary)
        for path in sorted(all_conflicts - handled):           # служебные без детали: оставить мою версию
            writes.append((path, self._side("HEAD", path)))
        paths = [p for p, _d in writes]
        self.check_open(paths, is_open)
        folder = self.repo.folder
        title = f"Конфликт: выбор версий ({len(choices)} файлов)"
        with store.begin(self.mod_id, title) as session:
            for rel, data in writes:
                target = folder / self.repo.checked_path(rel)
                if data is None:
                    if target.is_file():
                        session.delete(target)
                else:
                    session.write_bytes(target, data)
        self._run("add", "-A", "--", *sorted(set(paths)))
        text = message or (f"Слияние: выбраны версии (моя: {counts[MINE]}, {label}: {counts[THEIRS]}, "
                           f"обе: {counts[BOTH]})")
        self._run("commit", "--no-edit", "-m", text)
        undone.remember(self.repo, store, session.info.id, old=before, branch_before=branch, paths=paths)
        return self.head() or ""

    def abort_merge(self, store) -> str | None:
        """Отменить незаконченное слияние (`git merge --abort`) через сессию отката: файлы как до слияния."""
        if not self.merging():
            return None
        data = self._run("diff", "--name-only", "--no-renames", "-z", "HEAD", read_only=True)
        paths = sorted(set(self._names(data)) | set(self.conflicts()))
        _r, session_id = self._guarded(store, "Отменить слияние", paths, lambda: self._run("merge", "--abort"))
        return session_id


__all__ = [
    "BOTH", "Branch", "CHOICE_WORDS", "CONFLICTS", "Cancelled", "ConflictItem", "DirtyError", "FAST_FORWARD",
    "MERGED", "MINE", "MergeResult", "NO_REMOTE_BRANCH", "OpenFilesError", "REMOTE", "RejectedError", "Sync",
    "SyncState", "THEIRS", "UP_TO_DATE", "check_remote_url", "helper_command", "helper_env", "network_args",
]
