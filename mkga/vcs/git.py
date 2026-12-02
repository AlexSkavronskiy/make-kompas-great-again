"""Поиск, запуск и установка git для контроля версий (задача A06).

Нормативно: `docs/AI_AND_VERSIONS.md`, разделы 2 (решение 1: хранилище это git) и 5. Пользователю не нужно
ставить git: MKGA ищет его в известных местах, а если его нет, по согласию пользователя скачивает **MinGit** с
официального релиза `git-for-windows/git` в `%LOCALAPPDATA%\\MKGA\\git` и сверяет SHA-256 с `git_pin.json`.

Порядок поиска (`find_git`): `%LOCALAPPDATA%\\MKGA\\git\\cmd\\git.exe` (MinGit, скачанный MKGA), `git` в `PATH`,
`C:\\Program Files\\Git\\cmd\\git.exe`, `C:\\Program Files (x86)\\Git\\cmd\\git.exe`,
`%LOCALAPPDATA%\\Programs\\Git\\cmd\\git.exe`.

Все команды git запускаются списком аргументов (`shell=False`) с `-C <папка> -c core.quotepath=false
-c core.longpaths=true`; строки пользователя и ИИ никогда не склеиваются в командную строку. Окружение:
`GIT_TERMINAL_PROMPT=0` (git не спрашивает пароль и логин), `LC_ALL=C` (стабильный разбор ошибок),
`GIT_OPTIONAL_LOCKS=0` для чтения (git не создаёт `index.lock`), `GIT_DIR`/`GIT_WORK_TREE`/`GIT_INDEX_FILE`
убираются, чтобы команда всегда работала с папкой, которую ей передали.

Ошибки git (код выхода не 0) превращаются в `VcsError` с русским текстом и командой, которую пользователь может
выполнить сам. Сетевые запросы делает только `ensure_git` (и только после согласия).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable, Mapping

from ..installer import InstallError, _safe_extract, sha256_file
from ..updater import UpdateError, _download

#: Предел ожидания одной команды git, секунды.
TIMEOUT = 120
#: Закреплённая версия MinGit (версия, тег, файл, адрес, размер, SHA-256, источник, дата проверки).
PIN_FILE = Path(__file__).with_name("git_pin.json")


class VcsError(RuntimeError):
    """Операция контроля версий не выполнена (текст понятен пользователю, файлы не тронуты)."""


# --- поиск git ---------------------------------------------------------------------------------------
def _local_app_data(env: Mapping[str, str] | None = None) -> Path:
    """Корень данных MKGA: `%LOCALAPPDATA%\\MKGA` (на других системах `~/.local/share/MKGA`, `MKGA_HOME` важнее)."""
    env = os.environ if env is None else env
    override = env.get("MKGA_HOME")
    if override:
        return Path(override)
    if os.name == "nt":
        return Path(env.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "MKGA"
    return Path(env.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "MKGA"


def git_install_dir(env: Mapping[str, str] | None = None) -> Path:
    """Куда MKGA ставит скачанный MinGit: `%LOCALAPPDATA%\\MKGA\\git` (`MKGA_HOME\\git`, если задан)."""
    return _local_app_data(env) / "git"


def git_candidates(env: Mapping[str, str] | None = None,
                   which: Callable[[str], str | None] | None = None) -> list[Path]:
    """Возможные места git в порядке из раздела 2 (без проверки существования; для тестов и `find_git`)."""
    env = os.environ if env is None else env
    which = shutil.which if which is None else which
    local = _local_app_data(env)
    found: list[Path] = [local / "git" / "cmd" / "git.exe"]
    in_path = which("git")
    if in_path:
        found.append(Path(in_path))
    found.append(Path(r"C:\Program Files\Git\cmd\git.exe"))
    found.append(Path(r"C:\Program Files (x86)\Git\cmd\git.exe"))
    found.append(local / "Programs" / "Git" / "cmd" / "git.exe")
    return found


def find_git(env: Mapping[str, str] | None = None,
             which: Callable[[str], str | None] | None = None) -> Path | None:
    """Первый найденный git или None. Порядок строго по `AI_AND_VERSIONS.md`, п. 2."""
    for candidate in git_candidates(env, which):
        if candidate.is_file():
            return candidate
    return None


def _run_env(read_only: bool, extra: Mapping[str, str] | None = None) -> dict[str, str]:
    base = os.environ if extra is None else {**os.environ, **extra}
    env = {k: v for k, v in base.items() if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")}
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["LC_ALL"] = "C"
    if read_only:
        env["GIT_OPTIONAL_LOCKS"] = "0"
    return env


def _command_hint(folder: Path, args) -> str:
    return f'git -C "{folder}" ' + " ".join(str(a) for a in args)


#: Без консоли: из программы без окна консоли (MKGA.exe, хаб из меню КОМПАС) иначе каждый вызов git открывает своё
#: окно консоли, а закрытие такого окна обрывает git с кодом 0xC000013A (STATUS_CONTROL_C_EXIT).
_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
#: Код выхода «консоль закрыта / Ctrl+C» (0xC000013A): git прерван снаружи, а не отказал.
INTERRUPTED = 0xC000013A


def _git_error(folder: Path, args, returncode: int, stderr: bytes, stdout: bytes) -> VcsError:
    text = (stderr or stdout).decode("utf-8", "replace").strip()
    if returncode & 0xFFFFFFFF == INTERRUPTED:          # вывод при этом обрывочный, по нему не судим
        return VcsError("git прерван снаружи (код 0xC000013A: закрыто окно консоли или нажато Ctrl+C), "
                        f"файлы не тронуты. Повторите действие. Проверить самому: {_command_hint(folder, args)}")
    if "index.lock" in text:
        lock = folder / ".git" / "index.lock"
        return VcsError(
            "Репозиторий занят другой программой (файл .git/index.lock), поэтому ничего не сделано. "
            f"Закройте git-клиент или редактор, который сейчас работает с папкой «{folder}», и повторите. "
            f"Если git точно не запущен, удалите файл {lock} вручную.")
    first = text.splitlines()[0] if text else f"код выхода {returncode}"
    return VcsError(f"git не выполнил команду ({first}). Проверить самому: {_command_hint(folder, args)}")


def _argv(folder: Path, exe: Path | None, args) -> list[str]:
    if exe is None:
        raise VcsError("Git не найден: установите Git for Windows или выполните python -m mkga vcs git-status "
                       "(MKGA умеет скачать MinGit с проверкой SHA-256)")
    if not exe.is_file():
        raise VcsError(f"Git не найден по пути {exe}: проверьте установку или выполните "
                       f"python -m mkga vcs git-status")
    return [str(exe), "-C", str(folder), "-c", "core.quotepath=false", "-c", "core.longpaths=true",
            *(str(a) for a in args)]


def run_git(repo: str | Path, *args, input: bytes | str | None = None, read_only: bool = False,
            git: str | Path | None = None, env: Mapping[str, str] | None = None,
            timeout: float | None = None) -> bytes:
    """Запустить git в папке `repo` и вернуть stdout (UTF-8 байты).

    `read_only=True` для чтения: git не берёт `index.lock`. `input` передаётся в stdin, а не через оболочку.
    `env` дополняет окружение (не заменяет). `timeout` в секундах (по умолчанию `TIMEOUT`).
    Ошибка git: `VcsError` с русским текстом и готовой командой для самостоятельного запуска.
    """
    folder = Path(repo)
    exe = Path(git) if git is not None else find_git(env)
    argv = _argv(folder, exe, args)
    limit = TIMEOUT if timeout is None else timeout
    data = input.encode("utf-8") if isinstance(input, str) else input
    # Чтение, прерванное снаружи (0xC000013A), безопасно повторить один раз; запись не повторяется.
    for attempt in range(2 if read_only else 1):
        try:
            proc = subprocess.run(argv, input=data, capture_output=True, shell=False, timeout=limit,
                                  env=dict(_run_env(read_only, env)), cwd=None, stdin=None if data is not None
                                  else subprocess.DEVNULL, creationflags=_CREATE_NO_WINDOW)
        except subprocess.TimeoutExpired:
            raise VcsError(f"git не ответил за {limit:g} секунд: команда прервана (файлы не тронуты)") from None
        except OSError as e:
            raise VcsError(f"не удалось запустить git ({exe}): {e}") from None
        if proc.returncode & 0xFFFFFFFF != INTERRUPTED:
            break
    if proc.returncode != 0:
        raise _git_error(folder, args, proc.returncode, proc.stderr, proc.stdout)
    return proc.stdout


class GitResult:
    """Итог `run_git_stream`: код выхода, stdout и stderr (байты); ошибкой не считается сам по себе."""

    def __init__(self, returncode: int, stdout: bytes, stderr: bytes):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr

    @property
    def text(self) -> str:
        return (self.stderr or self.stdout).decode("utf-8", "replace")


class Cancelled(VcsError):
    """Пользователь нажал «Отмена»: git остановлен."""


def run_git_stream(repo: str | Path, *args, git: str | Path | None = None, env: Mapping[str, str] | None = None,
                   timeout: float = 600, on_line: Callable[[str], None] | None = None,
                   cancel: Callable[[], bool] | None = None, check: bool = True) -> GitResult:
    """Сетевая команда git (fetch, push, clone) с прогрессом строками и отменой.

    stderr читается построчно (git пишет прогресс через `\\r`) и отдаётся в `on_line`. `cancel()` проверяется
    между строками и раз в 0,2 с: при True процесс останавливается, поднимается `Cancelled`. `check=False`
    возвращает `GitResult` и при ненулевом коде (разбор отказа делает вызывающий).
    """
    import threading
    import time

    folder = Path(repo)
    exe = Path(git) if git is not None else find_git(env)
    argv = _argv(folder, exe, args)
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                shell=False, env=dict(_run_env(False, env)), creationflags=_CREATE_NO_WINDOW)
    except OSError as e:
        raise VcsError(f"не удалось запустить git ({exe}): {e}") from None
    out_chunks: list[bytes] = []
    err_chunks: list[bytes] = []

    def read_out() -> None:
        out_chunks.append(proc.stdout.read())

    def read_err() -> None:
        buf = b""
        while True:
            ch = proc.stderr.read(1)
            if not ch:
                break
            err_chunks.append(ch)
            if ch in (b"\r", b"\n"):
                line = buf.decode("utf-8", "replace").strip()
                buf = b""
                if line and on_line is not None:
                    try:
                        on_line(line)
                    except Exception:      # ошибка окна не должна обрывать git
                        pass
            else:
                buf += ch
        if buf.strip() and on_line is not None:
            try:
                on_line(buf.decode("utf-8", "replace").strip())
            except Exception:
                pass

    readers = [threading.Thread(target=read_out, daemon=True), threading.Thread(target=read_err, daemon=True)]
    for r in readers:
        r.start()
    end = time.monotonic() + timeout
    stopped = None
    while proc.poll() is None:
        if cancel is not None and cancel():
            stopped = "cancel"
        elif time.monotonic() > end:
            stopped = "timeout"
        if stopped:
            proc.kill()
            proc.wait()
            break
        time.sleep(0.05)
    for r in readers:
        r.join(5)
    for stream in (proc.stdout, proc.stderr):
        try:
            stream.close()
        except OSError:
            pass
    if stopped == "cancel":
        raise Cancelled("Действие отменено: git остановлен. Если это было получение или отправка, ничего не "
                        "изменилось (git меняет ссылки только в самом конце).")
    if stopped == "timeout":
        raise VcsError(f"git не ответил за {timeout:g} секунд (сеть?): команда прервана")
    result = GitResult(proc.returncode, b"".join(out_chunks), b"".join(err_chunks))
    if check and result.returncode != 0:
        raise _git_error(folder, args, result.returncode, result.stderr, result.stdout)
    return result


def git_version(git: str | Path) -> str:
    """Версия git строкой («2.56.1»). Для `vcs git-status`: пользователю полезно видеть, что нашлось."""
    exe = Path(git)
    try:
        proc = subprocess.run([str(exe), "--version"], capture_output=True, shell=False, timeout=30,
                              creationflags=_CREATE_NO_WINDOW,
                              env=dict(_run_env(True)))
    except (OSError, subprocess.SubprocessError) as e:
        raise VcsError(f"не удалось запустить git ({exe}): {e}") from None
    text = (proc.stdout or proc.stderr).decode("utf-8", "replace").strip()
    if proc.returncode != 0:
        raise VcsError(f"git --version завершился с ошибкой: {text or proc.returncode}")
    m = re.search(r"\d+(?:\.\d+)+", text)
    return m.group(0) if m else text


# --- установка MinGit --------------------------------------------------------------------------------
def load_pin(path: str | Path | None = None) -> dict:
    """Закреплённая версия MinGit из `git_pin.json` (проверяются обязательные поля)."""
    file = Path(path) if path is not None else PIN_FILE
    try:
        data = json.loads(file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as e:
        raise VcsError(f"не удалось прочитать {file.name}: {e}") from None
    if not isinstance(data, dict):
        raise VcsError(f"{file.name}: ожидался объект JSON")
    for key in ("version", "file", "url", "size", "sha256"):
        if key not in data:
            raise VcsError(f"{file.name}: нет поля {key!r}")
    data["sha256"] = str(data["sha256"]).strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", data["sha256"]):
        raise VcsError(f"{file.name}: поле sha256 должно быть 64 шестнадцатеричных символа")
    if not str(data["url"]).startswith("https://"):
        raise VcsError(f"{file.name}: скачивание разрешено только по https")
    return data


def download_prompt(pin: dict, target: Path | None = None) -> str:
    """Текст для пользователя: адрес, размер и сумма (показывается ДО скачивания, согласие обязательно)."""
    folder = target or git_install_dir()
    size = int(pin.get("size") or 0)
    mb = f"{size / (1024 * 1024):.1f} МБ" if size else "размер не указан"
    return (f"Git не найден, а он нужен для контроля версий.\n"
            f"MKGA может скачать MinGit {pin['version']} с официального сайта Git for Windows:\n"
            f"  {pin['url']}\n"
            f"  размер {mb}, SHA-256 {pin['sha256']}\n"
            f"  установка в {folder} (проверка суммы, распаковка с защитой от zip-slip)")


def ensure_git(confirm: Callable[[str], bool], *, find: Callable[[], Path | None] | None = None,
               pin: dict | None = None, target: str | Path | None = None,
               opener: Callable = urllib.request.urlopen) -> Path:
    """Найти git, а если его нет: спросить (`confirm`) и скачать MinGit, сверив SHA-256.

    Без согласия ничего не скачивается. Несовпадение суммы, zip-slip и битый архив: `VcsError`, скачанное
    удаляется, папка установки не появляется. `find`, `pin`, `target`, `opener` нужны тестам (подставной
    сервер и архив); в обычной работе вызывается `ensure_git(confirm)`.
    """
    found = (find or find_git)()
    if found is not None:
        return found
    info = pin if pin is not None else load_pin()
    folder = Path(target) if target is not None else git_install_dir()
    if not confirm(download_prompt(info, folder)):
        raise VcsError("Без git контроль версий не работает: установите Git for Windows или разрешите "
                       "скачивание MinGit (оно идёт только с официального сайта и с проверкой SHA-256)")
    folder.parent.mkdir(parents=True, exist_ok=True)
    zip_path = folder.parent / (str(info["file"]) + ".download")
    tmp = Path(tempfile.mkdtemp(prefix=".mkga-minigit-", dir=folder.parent))
    try:
        try:
            _download(str(info["url"]), zip_path, None, opener)
        except UpdateError as e:
            raise VcsError(f"не удалось скачать MinGit: {e}") from None
        got = sha256_file(zip_path)
        if got != info["sha256"]:
            raise VcsError("Контрольная сумма MinGit не совпала с закреплённой: файл повреждён или подменён, "
                           "установка отменена (скачанное удалено)")
        try:
            with zipfile.ZipFile(zip_path) as zf:
                _safe_extract(zf, tmp)
        except (zipfile.BadZipFile, InstallError, OSError) as e:
            raise VcsError(f"архив MinGit не распакован: {e} — установка отменена") from None
        exe = tmp / "cmd" / "git.exe"
        if not exe.is_file():
            raise VcsError("в архиве MinGit нет cmd/git.exe — установка отменена")
        if folder.exists():
            shutil.rmtree(folder)
        shutil.move(str(tmp), str(folder))
        return folder / "cmd" / "git.exe"
    finally:
        zip_path.unlink(missing_ok=True)
        shutil.rmtree(tmp, ignore_errors=True)
