"""Репозиторий проекта: фиксация, история и возврат файлов (задача A06).

Нормативно: `docs/AI_AND_VERSIONS.md`, разделы 2 (решение 1) и 5. Папка с деталями это **обычный git-репозиторий**:
MKGA ничего не изобретает, а делает коммиты в текущей ветке. Этот модуль в сеть не ходит; сервер, ветки и слияния
(A11) в `mkga/vcs/sync.py`, они тоже меняют файлы только через сессию отката. `git gc` MKGA не вызывает.

Что создаёт `init` (существующий репозиторий не переинициализируется, ветка и настройки не меняются):

- `git init -b main`, если `.git` нет;
- строки `*.m3d binary`, ... в `.gitattributes` (уже имеющиеся не дублируются) — через сессию отката;
- `.mkga/config.json` со шаблонами `include`/`exclude` (что именно фиксирует MKGA) и папку `.mkga/summaries/`
  со сводками деталей; это служебные файлы самого репозитория, пишутся напрямую явными командами `init`/`commit`;
- `~$*` и `*.bak` в `.git/info/exclude` (не в `.gitignore` пользователя);
- локальные `user.name`/`user.email` (`MKGA`/`mkga@localhost`) только если глобальных нет: автора фиксаций
  пользователя MKGA не подменяет.

Фиксация ограничена явными путями (`git add -- ...` и `git commit -m ... -- ...`), поэтому чужие изменения индекса
(то, что пользователь сам подготовил к коммиту) в неё не попадают. Возврат файла идёт ТОЛЬКО через сессию отката
(`session.write_bytes`): прежний файл остаётся в журнале и откатывается `python -m mkga undo`. Команды
`git checkout`/`git restore` для файлов пользователя не используются.

Двоичные `.m3d` git хранит как есть (в `.gitattributes` они помечены `binary`); различия видны по сводкам и
рецептам (A07), а не по содержимому модели.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterable

from . import undone
from .git import VcsError, find_git, run_git

#: Настройки проекта: что MKGA фиксирует (`.mkga/` это часть репозитория, а не мусор).
CONFIG_PATH = ".mkga/config.json"
#: Сводки деталей: `.mkga/summaries/<путь>.json` (A03/A07).
SUMMARIES_DIR = ".mkga/summaries"
#: Папка служебных файлов MKGA внутри проекта.
SERVICE_DIR = ".mkga"
ATTRIBUTES_FILE = ".gitattributes"     # создаётся `init`, фиксируется вместе с файлами проекта

#: Строки `.gitattributes`: двоичные форматы КОМПАСа без слияния и без преобразования строк.
GITATTRIBUTES_LINES = ("*.m3d binary", "*.a3d binary", "*.cdw binary", "*.frw binary", "*.spw binary")
#: Что MKGA фиксирует по умолчанию (нормативно, раздел 5.1).
DEFAULT_INCLUDE = ("*.m3d", "*.a3d", "*.cdw", "*.frw", "*.spw", "*.mkga.json")
#: Что не фиксируется: файлы-замки КОМПАСа и копии `.bak`.
DEFAULT_EXCLUDE = ("~$*", "*.bak")

#: Формат `git log`: поля через \x1f, запись через \x1e, дальше имена файлов через \0.
LOG_FORMAT = "%H%x1f%h%x1f%an%x1f%aI%x1f%s%x1e"
#: Формат `git show -s` для одного коммита (тело сообщения `%B` может быть многострочным).
SHOW_FORMAT = "%H%x1f%h%x1f%an%x1f%aI%x1f%B"

#: Слова для видов изменения (как в `Status`: new/modified/deleted).
_NEW, _MODIFIED, _DELETED = "new", "modified", "deleted"
_STATUS_WORDS = {"A": _NEW, "M": _MODIFIED, "D": _DELETED, "T": _MODIFIED,
                 "R": _MODIFIED, "C": _NEW, "U": _MODIFIED}


@dataclass
class Status:
    """Что изменилось в папке проекта (пути POSIX относительно папки, отсортированные)."""
    new: list[str] = field(default_factory=list)
    modified: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)

    @property
    def paths(self) -> list[str]:
        """Все изменённые пути одним списком (для `git add`/`git commit`)."""
        return sorted(self.new + self.modified + self.deleted)

    def __bool__(self) -> bool:
        return bool(self.new or self.modified or self.deleted)


@dataclass
class LogEntry:
    """Запись истории: коммит и файлы, которые он затронул."""
    id: str
    short: str
    author: str
    date: str
    message: str
    files: list[str] = field(default_factory=list)


@dataclass
class InitReport:
    """Что сделала команда `init` (показывается пользователю)."""
    folder: Path
    created: bool = False               # репозиторий создан этой командой
    branch: str = ""
    gitattributes_added: list[str] = field(default_factory=list)
    config_created: bool = False
    summaries_created: bool = False
    exclude_added: list[str] = field(default_factory=list)
    local_author: bool = False          # записаны локальные user.name/user.email


# --- разбор вывода git -------------------------------------------------------------------------------
def _parse_status(data: bytes) -> list[tuple[str, str]]:
    """Разбор `git status --porcelain=v1 -z`: (вид изменения, путь POSIX)."""
    out: list[tuple[str, str]] = []
    tokens = data.split(b"\0")
    i = 0
    while i < len(tokens):
        token = tokens[i]
        i += 1
        if len(token) < 4:
            continue
        code = token[:2].decode("ascii", "replace")
        path = token[3:].decode("utf-8", "replace")
        if code[0] in "RC" or code[1] in "RC":
            i += 1  # исходный путь переименования: для нас это изменённый файл, старое имя не нужно
        if code == "??":
            kind = _NEW
        elif "D" in code:
            kind = _DELETED
        elif "A" in code:
            kind = _NEW
        else:
            kind = _MODIFIED
        out.append((kind, path))
    return out


def _parse_name_status(data: bytes) -> list[tuple[str, str]]:
    """Разбор `git diff --name-status -z` (в том числе переименований `R100`)."""
    tokens = [t for t in data.split(b"\0") if t]
    out: list[tuple[str, str]] = []
    i = 0
    while i < len(tokens):
        letter = tokens[i].decode("ascii", "replace").strip()[:1].upper()
        i += 1
        kind = _STATUS_WORDS.get(letter, _MODIFIED)
        if letter in ("R", "C"):        # R100\0старый\0новый: показываем новый путь
            i += 1
        if i >= len(tokens):
            break
        out.append((kind, tokens[i].decode("utf-8", "replace")))
        i += 1
    return out


def _parse_log(data: bytes) -> list[LogEntry]:
    """Разбор `git log -z --name-only --format=LOG_FORMAT` (новые коммиты первыми).

    Запись `-z` выглядит так: поля через \\x1f, конец строки формата `\\x1e` и NUL, дальше имена файлов
    через NUL. Поэтому запись определяется по `\\x1e` в токене, а имена собираются до следующей записи.
    """
    out: list[LogEntry] = []
    current: LogEntry | None = None
    for token in data.split(b"\0"):
        if b"\x1e" in token:
            head, _sep, tail = token.partition(b"\x1e")
            fields = head.decode("utf-8", "replace").split("\x1f")
            current = None
            if len(fields) >= 5:
                current = LogEntry(id=fields[0].strip(), short=fields[1].strip(), author=fields[2].strip(),
                                   date=fields[3].strip(), message=fields[4].strip())
                out.append(current)
            token = tail
        if current is None:
            continue
        name = token.lstrip(b"\r\n").decode("utf-8", "replace")
        if name:
            current.files.append(name)
    return out


def _matches(path: str, patterns: Iterable[str]) -> bool:
    """Шаблон как в `.mkga/config.json`: сравниваем и весь путь, и имя файла (вложенные папки тоже)."""
    name = PurePosixPath(path).name
    return any(fnmatch.fnmatch(path, p) or fnmatch.fnmatch(name, p) for p in patterns)


def _wanted(path: str, include: Iterable[str], exclude: Iterable[str]) -> bool:
    return _matches(path, include) and not _matches(path, exclude)


#: Ключ сводки: SHA-256 файла детали, по которому она снята.
SOURCE_HASH = "source_sha256"


class Repo:
    """Папка проекта как git-репозиторий. Все операции работают с папкой, ничего не отправляют в сеть."""

    def __init__(self, folder: str | Path, git: str | Path | None = None):
        self.folder = Path(folder).expanduser()
        self.git = Path(git) if git is not None else None
        #: Заполняется `init()`: что именно было сделано (для отчёта пользователю).
        self.init_report: InitReport | None = None

    def __repr__(self) -> str:
        return f"Repo({str(self.folder)!r})"

    # --- служебное -------------------------------------------------------------------
    def _exe(self) -> Path:
        if self.git is None:
            self.git = find_git()
        if self.git is None:
            raise VcsError("Git не найден: установите Git for Windows или выполните python -m mkga vcs git-status")
        return self.git

    def _run(self, *args, **kwargs) -> bytes:
        return run_git(self.folder, *args, git=self._exe(), **kwargs)

    def is_repo(self) -> bool:
        """Папка сама является корнем репозитория (родительский репозиторий не считается)."""
        return (self.folder / ".git").exists()

    def _require_repo(self) -> None:
        if not self.is_repo():
            raise VcsError(f"папка «{self.folder}» не является репозиторием проекта: выполните "
                           f'python -m mkga vcs init "{self.folder}"')

    def _head(self) -> str | None:
        try:
            text = self._run("rev-parse", "--verify", "HEAD", read_only=True).decode("ascii", "replace")
        except VcsError:
            return None
        return text.strip() or None

    def _config_get(self, key: str) -> str | None:
        try:
            text = self._run("config", "--get", key, read_only=True).decode("utf-8", "replace").strip()
        except VcsError:
            return None
        return text or None

    def checked_path(self, path: str | Path) -> str:
        """Путь внутри папки проекта в виде POSIX. Абсолютные пути вне папки и «..» запрещены."""
        raw = str(path).strip().replace("\\", "/")
        if not raw:
            raise VcsError("пустой путь")
        if raw.startswith("-"):
            raise VcsError(f"путь не может начинаться с минуса: {path!r}")
        if Path(raw).is_absolute() or raw.startswith("/"):
            try:
                rel = Path(raw).resolve().relative_to(self.folder.resolve())
            except ValueError:
                raise VcsError(f"путь вне папки проекта: {path!r}") from None
            if not rel.parts:
                raise VcsError(f"путь указывает на саму папку проекта: {path!r}")
            return PurePosixPath(*rel.parts).as_posix()
        parts = [part for part in raw.split("/") if part not in ("", ".")]
        if not parts:
            raise VcsError("пустой путь")
        if any(part == ".." for part in parts):
            raise VcsError(f"путь с «..» запрещён (файлы проекта только внутри папки): {path!r}")
        if ":" in parts[0]:
            raise VcsError(f"путь с именем диска запрещён: {path!r}")
        return "/".join(parts)

    def _ref(self, commit: Any) -> str:
        """Ссылка на версию: id, HEAD, HEAD~1, тег или ветка. Ключи-опции git запрещены."""
        ref = str(commit).strip()
        if not ref or ref.startswith("-"):
            raise VcsError(f"неверная ссылка на версию: {commit!r}")
        if any(ch in ref for ch in "\0\r\n"):
            raise VcsError(f"неверная ссылка на версию: {commit!r}")
        return ref

    # --- настройки проекта -------------------------------------------------------------
    def config(self) -> dict:
        """`.mkga/config.json` (или шаблоны по умолчанию, если файла ещё нет)."""
        path = self.folder / CONFIG_PATH
        if not path.is_file():
            return {"schema": 1, "include": list(DEFAULT_INCLUDE), "exclude": list(DEFAULT_EXCLUDE)}
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as e:
            raise VcsError(f"не удалось прочитать {CONFIG_PATH}: {e}") from None
        if not isinstance(data, dict):
            raise VcsError(f"{CONFIG_PATH}: ожидался объект JSON")
        if data.get("schema") != 1:
            raise VcsError(f"{CONFIG_PATH}: неизвестная версия схемы {data.get('schema')!r} (поддерживается 1)")
        include = data.get("include") or []
        exclude = data.get("exclude") or []
        for items, title in ((include, "include"), (exclude, "exclude")):
            if not isinstance(items, list) or not all(isinstance(x, str) and x and not x.startswith("-")
                                                      for x in items):
                raise VcsError(f"{CONFIG_PATH}: поле {title} должно быть списком шаблонов без «-» в начале")
        return {"schema": 1, "include": list(include), "exclude": list(exclude)}

    # --- init -------------------------------------------------------------------------
    def init(self, store=None) -> "Repo":
        """Привести папку к репозиторию проекта (существующий репозиторий используется как есть)."""
        from ..core.safe_io import BackupStore      # локальный импорт: repo нужен и без сессий

        folder = self.folder.expanduser()
        folder.mkdir(parents=True, exist_ok=True)
        self.folder = folder
        report = InitReport(folder=folder, created=not self.is_repo())
        if report.created:
            try:
                self._run("init", "-b", "main")
            except VcsError:                       # git старше 2.28 не знает «-b»
                self._run("init")
                self._run("symbolic-ref", "HEAD", "refs/heads/main")
        report.branch = self._branch()

        attr = folder / ".gitattributes"
        lines = attr.read_text(encoding="utf-8", errors="replace").splitlines() if attr.is_file() else []
        known = {line.strip() for line in lines}
        added = [line for line in GITATTRIBUTES_LINES if line not in known]
        if added:
            text = "\n".join([*lines, *added]) + "\n"
            with (store or BackupStore()).begin("vcs", "Репозиторий проекта: .gitattributes") as session:
                session.write_text(attr, text)
            report.gitattributes_added = added

        cfg = folder / CONFIG_PATH
        if not cfg.is_file():
            cfg.parent.mkdir(parents=True, exist_ok=True)
            body = json.dumps({"schema": 1, "include": list(DEFAULT_INCLUDE), "exclude": list(DEFAULT_EXCLUDE)},
                              ensure_ascii=False, indent=2)
            cfg.write_bytes(body.encode("utf-8") + b"\n")
            report.config_created = True

        summaries = folder / SUMMARIES_DIR
        summaries.mkdir(parents=True, exist_ok=True)
        keep = summaries / ".gitkeep"              # git не хранит пустые папки
        if not keep.exists():
            keep.write_bytes(b"")
            report.summaries_created = True

        exclude = self._exclude_file()
        text = exclude.read_text(encoding="utf-8", errors="replace") if exclude.is_file() else ""
        known_lines = {line.strip() for line in text.splitlines()}
        new_lines = [line for line in DEFAULT_EXCLUDE if line not in known_lines]
        if new_lines:
            exclude.parent.mkdir(parents=True, exist_ok=True)
            body = text if (not text or text.endswith("\n")) else text + "\n"
            exclude.write_bytes((body + "\n".join(new_lines) + "\n").encode("utf-8"))
            report.exclude_added = new_lines

        if self._config_get("user.name") is None and self._config_get("user.email") is None:
            self._run("config", "user.name", "MKGA")
            self._run("config", "user.email", "mkga@localhost")
            report.local_author = True
        self.init_report = report
        return self

    def _branch(self) -> str:
        try:
            text = self._run("symbolic-ref", "--short", "-q", "HEAD", read_only=True)
        except VcsError:
            return ""
        return text.decode("utf-8", "replace").strip()

    def _exclude_file(self) -> Path:
        """`.git/info/exclude` (через git: репозиторий может быть рабочим деревом или подмодулем)."""
        gitdir = self.folder / ".git"
        if not gitdir.is_dir():
            text = self._run("rev-parse", "--git-dir", read_only=True).decode("utf-8", "replace").strip()
            gitdir = Path(text)
            if not gitdir.is_absolute():
                gitdir = self.folder / gitdir
        return gitdir / "info" / "exclude"

    # --- status -----------------------------------------------------------------------
    def _entries(self, service: bool = False) -> list[tuple[str, str]]:
        """Изменённые файлы по шаблонам проекта; `service=True` добавляет служебные `.mkga/`."""
        cfg = self.config()
        specs = [*cfg["include"]] + ([SERVICE_DIR, ATTRIBUTES_FILE] if service else [])
        data = self._run("status", "--porcelain=v1", "-z", "--", *specs, read_only=True)
        out: list[tuple[str, str]] = []
        for kind, path in _parse_status(data):
            if path.startswith(SERVICE_DIR + "/") or path == ATTRIBUTES_FILE:   # служебное: фиксируется вместе
                if service:
                    out.append((kind, path))
                continue
            if _wanted(path, cfg["include"], cfg["exclude"]):
                out.append((kind, path))
        return out

    def status(self) -> Status:
        """Новые, изменённые и удалённые файлы проекта (служебные `.mkga/` не показываются)."""
        self._require_repo()
        undone.reconcile(self)                  # отменили получение из хаба: сначала поправить историю
        result = Status()
        for kind, path in self._entries():
            getattr(result, kind).append(path)
        for items in (result.new, result.modified, result.deleted):
            items.sort()
        return result

    # --- commit -----------------------------------------------------------------------
    def summary_path(self, path: str | Path) -> Path:
        """Куда ложится сводка детали: `.mkga/summaries/<путь>.json`."""
        return self.folder / SUMMARIES_DIR / (self.checked_path(path) + ".json")

    def commit(self, message: str, summarizer: Callable[[Path], dict] | None = None) -> str:
        """Зафиксировать изменения файлов проекта и вернуть id коммита.

        Пустое сообщение запрещено. `summarizer` (A03) вызывается для каждого изменённого `.m3d`: сводка
        ложится в `.mkga/summaries/` и попадает в тот же коммит (`None` вместо сводки: эта деталь без сводки).
        Без сводок фиксация работает так же.
        """
        text = str(message).strip()
        if not text:
            raise VcsError("сообщение фиксации обязательно: пустое сообщение не принимается")
        self._require_repo()
        warnings = undone.reconcile(self)
        if warnings:
            files = ", ".join(undone.paths_of(self, warnings))
            undone.confirm_warned(self, warnings)
            raise VcsError("Вы отменили получение или слияние, а после него уже были ваши фиксации. Эта фиксация "
                           f"удалит из проекта полученное от других: {files}. Чтобы вернуть полученное, нажмите «Вернуть "
                           "этот файл» у этих файлов. Если удалить нужно намеренно, зафиксируйте ещё раз.")
        if not self._entries():
            raise VcsError("нечего фиксировать: изменений нет")
        fresh = {path for _kind, path in self._entries(service=True) if path.startswith(SUMMARIES_DIR)}
        for kind, rel in self._entries():
            if not rel.lower().endswith(".m3d"):
                continue
            src = self.folder / rel
            summary = None
            if summarizer is not None and kind != _DELETED and src.is_file():
                summary = summarizer(src)           # None: сводку прочитать не удалось, фиксация идёт без неё
            if summary is not None:
                self._write_summary(rel, summary)
            elif kind == _DELETED or f"{SUMMARIES_DIR}/{rel}.json" not in fresh:
                self.summary_path(rel).unlink(missing_ok=True)      # она описывает прежний файл
        paths = [rel for _kind, rel in self._entries(service=True)]
        if not paths:
            raise VcsError("нечего фиксировать: изменений нет")
        self._run("add", "--", *paths)
        self._run("commit", "-m", text, "--", *paths)
        return self._run("rev-parse", "HEAD", read_only=True).decode("ascii", "replace").strip()

    def _write_summary(self, rel: str, summary: dict) -> None:
        if not isinstance(summary, dict):
            raise VcsError(f"сводка детали {rel} должна быть объектом JSON")
        target = self.summary_path(rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        source = self.folder / rel
        if source.is_file():            # по отпечатку видно, что сводка относится именно к этим байтам детали
            summary = {**summary, SOURCE_HASH: hashlib.sha256(source.read_bytes()).hexdigest()}
        body = json.dumps(summary, ensure_ascii=False, indent=2)
        target.write_bytes(body.encode("utf-8") + b"\n")

    def snapshot_before(self, label: str) -> str | None:
        """Автоснимок «до: <действие>» перед действием ИИ или мода. None, если это не проект MKGA."""
        if not (self.folder / CONFIG_PATH).is_file():
            return None
        if not self._entries():
            return None
        text = " ".join(str(label).split())
        return self.commit(f"до: {text}" if text else "до: действие MKGA")

    # --- история ----------------------------------------------------------------------
    def log(self, path: str | None = None, limit: int = 50) -> list[LogEntry]:
        """История коммитов (новые первыми); `path` ограничивает историю одним файлом проекта."""
        self._require_repo()
        if self._head() is None:
            return []
        args = ["log", "-z", "--name-only", f"--format={LOG_FORMAT}"]
        if limit and int(limit) > 0:
            args += ["-n", str(int(limit))]
        if path is not None:
            args += ["--", self.checked_path(path)]
        return _parse_log(self._run(*args, read_only=True))

    def show(self, commit: Any) -> dict:
        """Один коммит: id, автор, дата, сообщение, файлы и сводки деталей."""
        self._require_repo()
        ref = self._ref(commit)
        meta = self._run("show", "-s", f"--format={SHOW_FORMAT}", ref, read_only=True)
        fields = meta.decode("utf-8", "replace").split("\x1f")
        if len(fields) < 5:
            raise VcsError(f"не удалось прочитать коммит {ref}: неожиданный ответ git")
        files = [path for _kind, path in self.changes(ref)]
        return {"id": fields[0].strip(), "short": fields[1].strip(), "author": fields[2].strip(),
                "date": fields[3].strip(), "message": "\x1f".join(fields[4:]).strip(),
                "files": files,
                "summaries": [p for p in files
                              if p.startswith(SUMMARIES_DIR + "/") and p.endswith(".json")]}

    def changes(self, commit: Any) -> list[tuple[str, str]]:
        """Что изменил один коммит: `[(вид, путь)]`, вид `new`/`modified`/`deleted` (первый коммит: всё `new`)."""
        self._require_repo()
        return _parse_name_status(self._run("diff-tree", "--no-commit-id", "--name-status", "-r", "-z",
                                            "--root", self._ref(commit), read_only=True))

    def diff(self, id1: Any, id2: Any) -> list[dict]:
        """Файлы, которые отличаются между двумя версиями: `[{"path": ..., "status": "new"|...}]`."""
        self._require_repo()
        data = self._run("diff", "--name-status", "-z", "--find-renames",
                         self._ref(id1), self._ref(id2), read_only=True)
        return [{"path": path, "status": kind} for kind, path in _parse_name_status(data)]

    def file_bytes(self, commit: Any, path: str | Path) -> bytes:
        """Содержимое файла в указанной версии (`git show <версия>:<путь>`)."""
        rel = self.checked_path(path)
        self._require_repo()
        return self._run("show", f"{self._ref(commit)}:{rel}", read_only=True)

    def restore(self, path: str | Path, commit: Any = "HEAD", session=None) -> None:
        """Вернуть файл из версии `commit` байтами через сессию отката (без `git checkout`/`git restore`)."""
        if session is None:
            raise VcsError("файл проекта возвращается только через сессию отката: передайте session")
        rel = self.checked_path(path)
        data = self.file_bytes(commit, rel)
        session.write_bytes(self.folder / rel, data)
