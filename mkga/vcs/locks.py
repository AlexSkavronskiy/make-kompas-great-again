"""«Взять в работу»: кто занят каким файлом проекта (задача A12).

Нормативно: `docs/tasks/A12-file-locks.md`; `docs/VCS.md`, раздел «Взять в работу». Логика без интерфейса: её
вызывают окно мода «GitCAD» (`mods/versions`), команды `python -m mkga vcs lock | unlock | locks` и MCP-инструмент
`vcs_status` (только чтение).

**Где лежит запись.** Занятость файла это служебная ссылка git вне веток: `refs/mkga/locks/<ключ>`, где ключ это
SHA-256 пути (NFC, без учёта регистра, как в Windows; первые 40 знаков). Ссылка указывает на коммит без родителей,
в дереве которого один файл `lock.json`: путь, имя и почта git (`user.name`, `user.email`), ветка и время. Историю
проекта эти коммиты не засоряют: они не входят ни в одну ветку, обычный `git fetch` и `git clone` их не скачивают.

**Почему нет гонки.** Взять файл значит создать ссылку на сервере обычным `git push` (без `--force`). Если ссылка
уже есть (файл занят), сервер отказывает: git обновляет ссылку атомарно с проверкой «её ещё нет», поэтому из двух
одновременных захватов проходит ровно один. Несколько файлов берутся одной отправкой `--atomic`: все или ни одного.

**Освободить.** Удаление ссылки на сервере с условием «там всё ещё та самая запись, которую видел человек»
(`--force-with-lease=<ссылка>:<id записи>`; это сравнение с ожидаемым значением, а не перезапись). Свою запись
снимает владелец; чужую только с `others=True` (окно задаёт отдельный вопрос, командная строка требует `--others`).

**Видно всем.** «Проверить сервер» и «Получить» (`Sync.fetch`) заодно копируют записи с сервера в
`refs/mkga/remote-locks/*` (копия по последней проверке) и запоминают время проверки в `.git/mkga-locks.json`.
Всё чтение (`Locks.all`, `foreign`, `own`) идёт по этой копии, без сети. Сеть только по нажатию: `refresh`, `lock`,
`unlock` и `Sync.fetch`.

Ограничения (они же в документации и в окне): это предупреждение, а не запрет, файл на диске можно изменить любой
программой; без связи с сервером чужие отметки не видны или устарели; блокировки Git LFS не используются.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .git import GitResult, VcsError
from .repo import ATTRIBUTES_FILE, SERVICE_DIR
from .sync import REMOTE, _friendly

#: Записи на сервере.
LOCKS_NS = "refs/mkga/locks/"
#: Копия записей с сервера у себя (по последней проверке).
MIRROR_NS = "refs/mkga/remote-locks/"
#: Файл записи в дереве коммита занятости.
LOCK_FILE = "lock.json"
#: Время последней проверки сервера (в папке .git, не в файлах проекта).
STATE_FILE = "mkga-locks.json"
SCHEMA = 1
#: Автор, которого `Repo.init` задаёт, если в git не настроено имя: у всех таких людей он одинаковый.
PLACEHOLDER_EMAIL = "mkga@localhost"


def lock_key(path: str) -> str:
    """Ключ ссылки для пути: SHA-256 от пути (NFC, без учёта регистра), 40 знаков."""
    norm = unicodedata.normalize("NFC", str(path).replace("\\", "/")).casefold()
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:40]


def lock_ref(path: str) -> str:
    """Ссылка записи на сервере: `refs/mkga/locks/<ключ>`."""
    return LOCKS_NS + lock_key(path)


def fetch_refspec() -> str:
    """Что дописать к `git fetch`: записи сервера в копию `refs/mkga/remote-locks/*` (копия заменяется целиком)."""
    return f"+{LOCKS_NS}*:{MIRROR_NS}*"


def format_time(iso: str | None) -> str:
    """`2026-12-06T10:15:00+03:00` -> `06.12.2026 10:15` (время того, кто записал)."""
    if not iso:
        return "—"
    try:
        return datetime.fromisoformat(str(iso).strip()).strftime("%d.%m.%Y %H:%M")
    except ValueError:
        return str(iso)


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _is_service(path: str) -> bool:
    return path == ATTRIBUTES_FILE or path == SERVICE_DIR or path.startswith(SERVICE_DIR + "/")


@dataclass(frozen=True)
class Lock:
    """Запись «файл занят»: путь, кто (имя и почта git), с какого времени, в какой ветке."""

    path: str
    name: str
    email: str
    since: str
    branch: str
    oid: str            # id записи (коммита): снимается ровно эта запись
    mine: bool

    @property
    def key(self) -> str:
        return lock_key(self.path)

    @property
    def who(self) -> str:
        return self.name or self.email or "неизвестно кто"

    @property
    def since_text(self) -> str:
        return format_time(self.since)

    def text(self) -> str:
        """«занят: Иван, с 06.12.2026 10:15» или «в работе у вас, с …»."""
        if self.mine:
            return f"в работе у вас, с {self.since_text}"
        return f"занят: {self.who}, с {self.since_text}"

    def mark(self) -> str:
        """Короткая пометка для списка файлов."""
        return "в работе у вас" if self.mine else f"занят: {self.who}"

    def as_dict(self) -> dict:
        return {"path": self.path, "who": self.who, "email": self.email, "since": self.since,
                "branch": self.branch, "mine": self.mine}


class LockError(VcsError):
    """Занять или освободить не удалось (текст понятен человеку, файлы проекта не тронуты)."""


class BusyError(LockError):
    """Сервер отказал: файлы уже заняты (другими людьми)."""

    def __init__(self, busy: list[Lock], taken: list[Lock] | None = None, changed: list[str] | None = None):
        self.busy = busy
        self.taken = taken or []
        self.changed = changed or []
        lines = [f"«{lock.path}» {lock.text()}" + (f" (ветка {lock.branch})" if lock.branch else "")
                 for lock in busy]
        lines += [f"«{path}»: запись на сервере только что изменилась, проверьте сервер и повторите"
                  for path in self.changed]
        head = "Сервер не дал занять файлы, ничего не занято:" if not self.taken else \
            "Заняты не все файлы (сервер не умеет отправку «всё или ничего»):"
        text = head + "\n" + "\n".join(f"  {line}" for line in lines)
        if self.taken:
            text += "\nЗаняты вами: " + ", ".join(lock.path for lock in self.taken)
        super().__init__(text)


def foreign_text(locks: list[Lock], action: str) -> str:
    """Текст вопроса перед фиксацией, возвратом или отправкой файлов, занятых другими."""
    lines = "\n".join(f"  {lock.path}: {lock.text()}" for lock in locks[:10])
    more = f"\n  … и ещё {len(locks) - 10}" if len(locks) > 10 else ""
    return (f"Эти файлы взяли в работу другие люди (по последней проверке сервера):\n{lines}{more}\n\n"
            f"Если {action}, их работа и ваша разойдутся, и при «Получить» одну из версий двоичной детали придётся "
            "выбрать вручную. Лучше договориться с ними. Занятость это предупреждение, а не запрет.")


def _parse_push(stdout: bytes) -> dict[str, tuple[str, str]]:
    """Итоги `git push --porcelain` по ссылкам: {ссылка на сервере: (флаг, пояснение)}."""
    out: dict[str, tuple[str, str]] = {}
    for line in stdout.decode("utf-8", "replace").splitlines():
        parts = line.split("\t")
        if len(parts) < 3 or len(parts[0]) != 1:
            continue
        flag, refs, summary = parts[0], parts[1], parts[2]
        _src, _sep, dst = refs.rpartition(":")
        if dst:
            out[dst] = (flag, summary)
    return out


class Locks:
    """Занятость файлов одного проекта. `sync` это `mkga.vcs.sync.Sync` (папка, сервер, сеть)."""

    def __init__(self, sync):
        self.sync = sync
        self.repo = sync.repo

    # --- служебное ------------------------------------------------------------------------
    def _try(self, *args) -> str | None:
        return self.sync._try(*args)

    def _state_path(self) -> Path:
        return self.sync._gitdir() / STATE_FILE

    def _state(self) -> dict:
        try:
            data = json.loads(self._state_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save_state(self, checked: str | None) -> None:
        path = self._state_path()
        data = {"schema": SCHEMA, "checked": checked, "remote": self.sync.remote_url() or ""}
        try:
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(path)
        except OSError:
            pass                                    # время проверки не главное: записи уже скопированы

    def mark_checked(self) -> None:
        """Запомнить время проверки сервера (вызывается после удачного `fetch`)."""
        self._save_state(_now())

    def _remember_server(self) -> None:
        """Своя запись в копии: копия относится к нынешнему серверу (время проверки не меняется)."""
        if not self._same_server():
            self._save_state(None)

    def _same_server(self) -> bool:
        """Копия записей сделана с нынешнего сервера (после смены сервера старые записи не показываются)."""
        state = self._state()
        return "remote" in state and state.get("remote", "") == (self.sync.remote_url() or "")

    def checked_at(self) -> str | None:
        """Когда сервер проверялся последний раз (ISO) или None."""
        return self._state().get("checked") or None if self._same_server() else None

    def checked_text(self) -> str:
        checked = self.checked_at()
        if checked is None:
            return "сервер ещё не проверялся: чужие отметки не видны"
        return f"по проверке сервера {format_time(checked)}"

    def me(self) -> tuple[str, str]:
        """Имя и почта git этого репозитория (как у фиксаций)."""
        return (self.repo._config_get("user.name") or "", self.repo._config_get("user.email") or "")

    def _is_mine(self, name: str, email: str, me: tuple[str, str]) -> bool:
        my_name, my_email = me
        if email and my_email and email.casefold() == my_email.casefold():
            if email.casefold() != PLACEHOLDER_EMAIL:
                return True
            return name == my_name
        return not email and not my_email and bool(name) and name == my_name

    def _checked(self, path) -> str:
        rel = self.repo.checked_path(path)
        if _is_service(rel):
            raise LockError(f"«{rel}» это служебный файл MKGA: занимать его не нужно")
        return rel

    # --- чтение (без сети) ----------------------------------------------------------------------
    def _read_records(self, namespace: str) -> list[tuple[str, str, dict]]:
        """(ссылка, id записи, данные) для всех записей в `namespace`."""
        text = self._try("for-each-ref", "--format=%(objectname) %(refname)", namespace) or ""
        refs = []
        for line in text.splitlines():
            oid, _sep, ref = line.strip().partition(" ")
            if oid and ref:
                refs.append((ref, oid))
        if not refs:
            return []
        query = "".join(f"{oid}:{LOCK_FILE}\n" for _ref, oid in refs)
        try:
            data = self.repo._run("cat-file", "--batch", input=query, read_only=True)
        except VcsError:
            return []
        out = []
        pos = 0
        for ref, oid in refs:
            end = data.find(b"\n", pos)
            if end < 0:
                break
            header = data[pos:end].decode("ascii", "replace").split()
            pos = end + 1
            if len(header) != 3 or not header[2].isdigit():
                continue                            # «missing»: запись не нашего вида
            size = int(header[2])
            body = data[pos:pos + size]
            pos += size + 1
            try:
                record = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                continue
            if isinstance(record, dict) and isinstance(record.get("path"), str):
                out.append((ref, oid, record))
        return out

    def all(self) -> list[Lock]:
        """Все занятые файлы по последней проверке сервера (по пути)."""
        if not self.repo.is_repo() or not self._same_server():
            return []
        me = self.me()
        out = []
        for ref, oid, record in self._read_records(MIRROR_NS):
            path = record["path"]
            if ref[len(MIRROR_NS):] != lock_key(path):
                continue                            # запись лежит не под своим ключом: не доверяем ей
            name, email = str(record.get("name") or ""), str(record.get("email") or "")
            out.append(Lock(path=path, name=name, email=email, since=str(record.get("since") or ""),
                            branch=str(record.get("branch") or ""), oid=oid, mine=self._is_mine(name, email, me)))
        return sorted(out, key=lambda lock: lock.path.casefold())

    def by_path(self) -> dict[str, Lock]:
        return {lock.path: lock for lock in self.all()}

    def _find(self, rel: str, current: dict[str, Lock]) -> Lock | None:
        key = lock_key(rel)
        return next((lock for lock in current.values() if lock.key == key), None)

    def foreign(self, paths) -> list[Lock]:
        """Какие из `paths` заняты другими людьми (по последней проверке)."""
        current = self.by_path()
        found = {}
        for path in paths:
            lock = self._find(str(path).replace("\\", "/"), current)
            if lock is not None and not lock.mine:
                found[lock.path] = lock
        return [found[p] for p in sorted(found)]

    def own(self, paths=None) -> list[Lock]:
        """Свои записи (все или только для `paths`)."""
        mine = [lock for lock in self.all() if lock.mine]
        if paths is None:
            return mine
        keys = {lock_key(str(p).replace("\\", "/")) for p in paths}
        return [lock for lock in mine if lock.key in keys]

    def outgoing_paths(self) -> list[str]:
        """Файлы проекта, которые изменит на сервере «Отправить» (сравнение с веткой на сервере)."""
        if self.sync.head() is None:
            return []
        if self.sync.upstream() is not None:
            args = ("diff", "--name-only", "--no-renames", "-z", "@{u}", "HEAD")
        else:
            args = ("log", "--format=", "--name-only", "--no-renames", "-z", "HEAD", "--not",
                    f"--remotes={REMOTE}")
        try:
            data = self.repo._run(*args, read_only=True)
        except VcsError:
            return []
        names = {n.strip("\n") for n in self.sync._names(data)}
        return sorted(n for n in names if n and not _is_service(n))

    # --- сеть (только по нажатию) ---------------------------------------------------------------
    def refresh(self, on_line=None, cancel=None) -> list[Lock]:
        """Скопировать записи с сервера (только занятость, файлы проекта и ветки не трогаются)."""
        self.repo._require_repo()
        self.sync._require_remote()
        result = self.sync._net("fetch", "--prune", "--no-tags", REMOTE, fetch_refspec(),
                                on_line=on_line, cancel=cancel)
        if result.returncode != 0:
            raise _friendly(result, "Проверка занятости")
        self.mark_checked()
        return self.all()

    def _make_record(self, rel: str, name: str, email: str, branch: str) -> str:
        """Коммит записи (без родителей, дерево с `lock.json`); возвращает его id."""
        record = {"schema": SCHEMA, "path": rel, "name": name, "email": email, "branch": branch, "since": _now(),
                  "nonce": secrets.token_hex(8)}        # каждая запись своя, даже в ту же секунду
        text = json.dumps(record, ensure_ascii=False, indent=1) + "\n"
        blob = self.repo._run("hash-object", "-w", "--stdin", input=text).decode("ascii").strip()
        tree = self.repo._run("mktree", input=f"100644 blob {blob}\t{LOCK_FILE}\n").decode("ascii").strip()
        env = {"GIT_AUTHOR_NAME": name or "MKGA", "GIT_AUTHOR_EMAIL": email or PLACEHOLDER_EMAIL,
               "GIT_COMMITTER_NAME": name or "MKGA", "GIT_COMMITTER_EMAIL": email or PLACEHOLDER_EMAIL}
        message = f"MKGA: в работе {rel}"
        return self.repo._run("commit-tree", tree, "-m", message, env=env).decode("ascii").strip()

    def _push(self, refspecs: list[str], leases: list[str], on_line, cancel) -> GitResult:
        args = ["push", "--porcelain", "--no-verify"]
        if len(refspecs) > 1:
            args.append("--atomic")
        args += leases
        result = self.sync._net(*args, REMOTE, *refspecs, on_line=on_line, cancel=cancel)
        if len(refspecs) > 1 and result.returncode != 0 and "does not support --atomic" in result.text:
            args.remove("--atomic")                 # сервер не умеет «всё или ничего»: по одному
            result = self.sync._net(*args, REMOTE, *refspecs, on_line=on_line, cancel=cancel)
        return result

    def _update_mirror(self, key: str, oid: str | None) -> None:
        self._remember_server()
        try:
            if oid is None:
                self.repo._run("update-ref", "-d", MIRROR_NS + key)
            else:
                self.repo._run("update-ref", MIRROR_NS + key, oid)
        except VcsError:
            pass                                    # копия обновится при следующей проверке сервера

    def lock(self, paths, on_line=None, cancel=None) -> list[Lock]:
        """«Взять в работу»: занять файлы на сервере (все или ни одного). Уже свои пропускаются.

        Возвращает записи, которые теперь ваши. Файлы заняты другими: `BusyError` (кто и с какого времени)."""
        self.repo._require_repo()
        self.sync._require_remote()
        rels: dict[str, str] = {}
        for path in paths:
            rel = self._checked(path)
            target = self.repo.folder / rel
            if not target.is_file() and self._try("cat-file", "-e", f"HEAD:{rel}") is None:
                raise LockError(f"Файла «{rel}» нет ни в папке проекта, ни в последней фиксации")
            rels.setdefault(lock_key(rel), rel)
        if not rels:
            raise LockError("Не выбрано ни одного файла")
        current = self.by_path()
        already = [lock for key, rel in rels.items() if (lock := self._find(rel, current)) is not None and lock.mine]
        todo = {key: rel for key, rel in rels.items() if not any(lock.key == key for lock in already)}
        if not todo:
            return already
        name, email = self.me()
        branch = self.sync.branch()
        oids = {key: self._make_record(rel, name, email, branch) for key, rel in todo.items()}
        result = self._push([f"{oids[k]}:{LOCKS_NS}{k}" for k in todo], [], on_line, cancel)
        status = _parse_push(result.stdout)
        if not status and result.returncode != 0:
            raise _friendly(result, "Взять в работу")
        taken, failed = [], []
        for key, rel in todo.items():
            flag, _summary = status.get(LOCKS_NS + key, ("!", ""))
            if flag in ("*", " ", "="):
                self._update_mirror(key, oids[key])
                taken.append(key)
            else:
                failed.append(key)
        if failed:
            fresh = {lock.key: lock for lock in self.refresh(on_line=on_line, cancel=cancel)}
            busy = [fresh[k] for k in failed if k in fresh and not fresh[k].mine]
            mine_now = [fresh[k] for k in failed if k in fresh and fresh[k].mine]
            changed = [todo[k] for k in failed if k not in fresh]
            if busy or changed:
                mine_taken = [lock for k in taken if (lock := fresh.get(k)) is not None]
                raise BusyError(busy, taken=mine_taken, changed=changed)
            already += mine_now                     # заняли вы сами с другого компьютера
        current = self.by_path()
        return sorted(already + [lock for k in taken if (lock := self._find(todo[k], current)) is not None],
                      key=lambda lock: lock.path.casefold())

    def unlock(self, paths, *, others: bool = False, on_line=None, cancel=None) -> list[str]:
        """«Освободить»: снять записи с сервера. Чужие только с `others=True` (после отдельного вопроса).

        Снимается ровно та запись, что видна по последней проверке: если её уже сменили, сервер откажет.
        Возвращает пути, которые теперь свободны."""
        self.repo._require_repo()
        self.sync._require_remote()
        current = self.by_path()
        targets: list[Lock] = []
        free: list[str] = []
        for path in paths:
            rel = self._checked(path)
            lock = self._find(rel, current)
            if lock is None:
                free.append(rel)
                continue
            if not lock.mine and not others:
                raise LockError(f"«{lock.path}» {lock.text()}. Снять чужую занятость можно только отдельно: в окне "
                                "это отдельный вопрос, в командной строке ключ --others. Ничего не изменено.")
            if all(t.key != lock.key for t in targets):
                targets.append(lock)
        if not targets:
            return free
        leases = [f"--force-with-lease={LOCKS_NS}{lock.key}:{lock.oid}" for lock in targets]
        result = self._push([f":{LOCKS_NS}{lock.key}" for lock in targets], leases, on_line, cancel)
        status = _parse_push(result.stdout)
        if not status and result.returncode != 0:
            raise _friendly(result, "Освободить")
        failed = []
        for lock in targets:
            flag, _summary = status.get(LOCKS_NS + lock.key, ("!", ""))
            if flag in ("-", "="):
                self._update_mirror(lock.key, None)
                free.append(lock.path)
            else:
                failed.append(lock)
        if failed:
            fresh = {lock.key: lock for lock in self.refresh(on_line=on_line, cancel=cancel)}
            changed = [lock for lock in failed if lock.key in fresh]
            free += [lock.path for lock in failed if lock.key not in fresh]   # уже сняли до нас
            if changed:
                names = "; ".join(f"«{lock.path}» {fresh[lock.key].text()}" for lock in changed)
                raise LockError(f"Запись о занятости на сервере изменилась после проверки: {names}. Ничего из этого "
                                "не снято. Посмотрите, кто занял теперь, и решите заново.")
        return sorted(set(free), key=str.casefold)


__all__ = [
    "BusyError", "LOCKS_NS", "Lock", "LockError", "Locks", "MIRROR_NS", "fetch_refspec", "foreign_text",
    "format_time", "lock_key", "lock_ref",
]
