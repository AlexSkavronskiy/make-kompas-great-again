"""Предложение записи файлов и окно подтверждения человека (задача A05, docs/AI_AND_VERSIONS.md 6.3).

Инструмент с записью ничего не пишет сам: он строит предложение, `request_confirmation` кладёт его
в `%LOCALAPPDATA%\\MKGA\\mcp\\proposals\\<uuid>.json` и запускает отдельный процесс
`mkga-cli.exe confirm <файл>` (из исходников `python -m mkga confirm <файл>`). Окно показывает человеку
список файлов, картинку и текст от ИИ; код выхода 0 значит «разрешено», любой другой (в том числе
закрытие окна и таймаут) значит «отклонено». Запись выполняет сервер только после разрешения.

Предложение это данные, а не команды: `note` и пути показываются как текст и никогда не исполняются.
Файлы предложений лежат в служебной папке MKGA (не файлы пользователя), поэтому пишутся напрямую.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..core.settings import Settings
from .tools import local_dir

SCHEMA = 1
DEFAULT_TIMEOUT = 180.0
PROPOSALS_DIR = "proposals"
KINDS = ("create", "replace")
OPEN_AFTER_KEY = "open_after"


@dataclass(frozen=True)
class Decision:
    """Решение человека: разрешена ли запись и надо ли открыть результат в КОМПАС.

    `open_after=None` значит «особого выбора нет»: инструмент использует свой аргумент `open`.
    Отказ, таймаут и отсутствие дисплея это `Decision(False)`.
    """

    allowed: bool
    open_after: bool | None = None

    def __bool__(self) -> bool:
        return bool(self.allowed)

    def __eq__(self, other: object) -> bool:
        # Совместимость со старыми проверками `result == True/False`.
        if isinstance(other, bool):
            return self.allowed is other
        if isinstance(other, Decision):
            return (self.allowed, self.open_after) == (other.allowed, other.open_after)
        return NotImplemented

    def __hash__(self) -> int:
        return hash(self.allowed)


# Короткое имя для тех, кто импортирует решение окна по имени.
ConfirmDecision = Decision


class ProposalError(ValueError):
    """Предложение не соответствует схеме (понятный текст для пользователя и журнала)."""


# --- схема предложения -----------------------------------------------------------------------------

def _text(data: dict, key: str, where: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ProposalError(f"{where}: поле '{key}' должно быть непустой строкой")
    return value


def validate_proposal(data: Any) -> dict:
    """Проверить структуру предложения и вернуть его. Неизвестная или новая схема это ошибка."""
    if not isinstance(data, dict):
        raise ProposalError("предложение: ожидается объект JSON")
    if "schema" not in data:
        raise ProposalError("предложение: нет поля 'schema'")
    schema = data["schema"]
    if isinstance(schema, bool) or not isinstance(schema, int):
        raise ProposalError("предложение: поле 'schema' должно быть целым числом")
    if schema > SCHEMA:
        raise ProposalError(
            f"предложение создано более новой версией MKGA (схема {schema}, эта версия понимает до {SCHEMA}). "
            f"Обновите MKGA или повторите запрос."
        )
    if schema != SCHEMA:
        raise ProposalError(f"неизвестная схема предложения: {schema} (поддерживается схема {SCHEMA})")

    _text(data, "title", "предложение")
    _text(data, "tool", "предложение")

    changes = data.get("changes")
    if not isinstance(changes, list) or not changes:
        raise ProposalError("предложение: поле 'changes' должно быть непустым списком")
    for number, change in enumerate(changes, 1):
        where = f"предложение.changes[{number}]"
        if not isinstance(change, dict):
            raise ProposalError(f"{where}: ожидается объект")
        kind = change.get("kind")
        if kind not in KINDS:
            raise ProposalError(f"{where}: поле 'kind' должно быть 'create' или 'replace', получено {kind!r}")
        _text(change, "path", where)

    for key in ("image_png_base64", "note"):
        value = data.get(key)
        if value is not None and not isinstance(value, str):
            raise ProposalError(f"предложение: поле '{key}' должно быть строкой")
    return data


def write_proposal(proposal: dict, work_dir: Path) -> Path:
    """Записать предложение в `<work_dir>/proposals/<uuid>.json`; вернуть путь к файлу."""
    validate_proposal(proposal)
    try:
        payload = json.dumps(proposal, ensure_ascii=False, indent=1)
    except (TypeError, ValueError) as e:
        raise ProposalError(f"предложение не сохраняется в JSON: {e}") from e

    folder = Path(work_dir) / PROPOSALS_DIR
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise ProposalError(f"не удалось создать папку предложений {folder}: {e}") from e
    path = folder / f"{uuid.uuid4().hex}.json"
    try:
        path.write_text(payload + "\n", encoding="utf-8")
    except OSError as e:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        raise ProposalError(f"не удалось записать предложение {path}: {e}") from e
    return path


def load_proposal(path: Path) -> dict:
    """Прочитать и проверить предложение (окно подтверждения). Ошибки объясняются по-русски."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError as e:
        raise ProposalError(f"файл предложения не найден: {path}") from e
    except OSError as e:
        raise ProposalError(f"не удалось прочитать предложение {path}: {e}") from e
    try:
        data = json.loads(text)
    except ValueError as e:
        raise ProposalError(f"файл предложения повреждён ({path}): {e}") from e
    return validate_proposal(data)


# --- запуск окна -----------------------------------------------------------------------------------

def gui_available() -> bool:
    """Может ли дочерний процесс показать окно Tk (на Linux нужен X11 или Wayland)."""
    if os.name == "nt":
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def _exe_directory(executable: str) -> str:
    """Папка исполняемого файла с разделителем в конце (понимает `\\` и `/` на любой ОС)."""
    cut = max(executable.rfind("\\"), executable.rfind("/"))
    return executable[:cut + 1] if cut >= 0 else ""


def confirm_command(proposal_path: Path) -> list[str]:
    """Команда окна подтверждения: собранный `mkga-cli.exe` или `python -m mkga` из исходников."""
    path = str(proposal_path)
    if getattr(sys, "frozen", False):
        # Рядом с MKGA.exe лежит консольный mkga-cli.exe: он умеет говорить по stdio и запускать окно.
        return [_exe_directory(sys.executable) + "mkga-cli.exe", "confirm", path]
    return [sys.executable, "-m", "mkga", "confirm", path]


def settings_path() -> Path:
    """Файл настроек окна подтверждения (собственные данные MKGA, не файлы пользователя)."""
    return local_dir().parent / "settings.json"


def read_open_after() -> bool | None:
    """Запомненный флажок «Открыть в КОМПАС после создания»; None: человек ещё не выбирал."""
    try:
        value = Settings(settings_path()).get(OPEN_AFTER_KEY)
    except (OSError, ValueError):
        return None
    return value if isinstance(value, bool) else None


def load_open_after() -> bool:
    """Значение флажка по умолчанию: включён, пока человек не выключил его в прошлый раз."""
    value = read_open_after()
    return True if value is None else value


def save_open_after(value: bool) -> None:
    """Запомнить выбор человека (файл настроек MKGA пишется через штатный помощник)."""
    try:
        Settings(settings_path()).set(OPEN_AFTER_KEY, bool(value))
    except OSError:
        pass  # настройка не сохранилась: окно всё равно работает


def _decision_from_file(path: Path) -> Decision | None:
    """Прочитать решение, которое дочерний процесс дописал в файл предложения."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    decision = data.get("decision") if isinstance(data, dict) else None
    if not isinstance(decision, dict):
        return None
    open_after = decision.get(OPEN_AFTER_KEY)
    if open_after is not None and not isinstance(open_after, bool):
        open_after = None
    if decision.get("allowed") is False:
        return Decision(False)
    return Decision(True, open_after)


def request_confirmation(proposal: dict, work_dir: Path | None = None,
                         timeout: float = DEFAULT_TIMEOUT) -> Decision:
    """Показать предложение человеку. `Decision.allowed` истинно только после «Разрешить».

    Окно это отдельный процесс: stdout/stderr сервера MCP не должны попасть в протокол. Любая ошибка
    (нет дисплея, не удалось запустить окно, таймаут) считается отказом: безопаснее не записать файл.
    Выбор «Открыть в КОМПАС после создания» возвращается в `decision.open_after` (None: без выбора).
    """
    if not gui_available():
        print("Окно подтверждения недоступно: нет графического дисплея. Запись отменена.", file=sys.stderr)
        return Decision(False)

    path: Path | None = None
    try:
        path = write_proposal(proposal, work_dir if work_dir is not None else local_dir())
        command = confirm_command(path)
        # CREATE_NO_WINDOW убирает только консольное окно mkga-cli.exe; окно Tk всё равно показывается.
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            shell=False,
            **({"creationflags": flags} if flags else {}),
        )
        try:
            code = process.wait(timeout=float(timeout) + 10.0)
        except subprocess.TimeoutExpired:
            try:
                process.kill()
                process.wait()
            except Exception:  # noqa: BLE001 - процесс мог завершиться сам
                pass
            print("Окно подтверждения не ответило вовремя (таймаут). Запись отменена.", file=sys.stderr)
            return Decision(False)
        if code != 0:
            return Decision(False)
        decision = _decision_from_file(path)
        return Decision(True) if decision is None else decision
    except Exception as e:  # noqa: BLE001 - отказ безопаснее записи без подтверждения
        print(f"Окно подтверждения не открылось: {type(e).__name__}: {e}", file=sys.stderr)
        return Decision(False)
    finally:
        if path is not None:
            try:
                path.unlink(missing_ok=True)
            except OSError as e:
                print(f"Не удалось удалить файл предложения {path}: {e}", file=sys.stderr)


# --- команда `mkga confirm <файл>` ----------------------------------------------------------------

def _ask(proposal: dict, timeout: float) -> Decision:
    """Открыть окно (импорт Tk ленивый: сервер MCP должен работать и без графической библиотеки)."""
    from ..ui.confirm_window import ask
    return ask(proposal, timeout=timeout)


def _coerce_decision(answer: Any) -> Decision:
    """Старое окно/тест может вернуть bool: для него особого выбора открытия нет."""
    if isinstance(answer, Decision):
        return answer
    if isinstance(answer, dict):
        open_after = answer.get(OPEN_AFTER_KEY)
        allowed = answer.get("allowed", answer.get("allow", False))
        return Decision(bool(allowed), open_after if isinstance(open_after, bool) else None)
    if hasattr(answer, "allowed") or hasattr(answer, "allow"):
        allowed = getattr(answer, "allowed", getattr(answer, "allow", False))
        open_after = getattr(answer, "open_after", None)
        return Decision(bool(allowed), open_after if isinstance(open_after, bool) else None)
    return Decision(bool(answer))


def _store_decision(path: Path, decision: Decision) -> None:
    """Дописать выбор окна в файл предложения: его прочитает родительский процесс."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            return
        data["decision"] = {"allowed": True, OPEN_AFTER_KEY: decision.open_after}
        path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    except (OSError, ValueError):
        pass  # код выхода 0 уже разрешает запись, а open_after останется None


def run(args) -> int:
    """Показать окно подтверждения. 0 разрешено, 1 отклонено, закрыто, таймаут или ошибка."""
    path = Path(args.proposal)
    try:
        proposal = load_proposal(path)
    except (ProposalError, TypeError, ValueError) as e:
        print(f"Ошибка: {e}", file=sys.stderr)
        return 1
    try:
        timeout = DEFAULT_TIMEOUT if getattr(args, "timeout", None) is None else float(args.timeout)
    except (TypeError, ValueError) as e:
        print(f"Ошибка: неверный таймаут: {e}", file=sys.stderr)
        return 1
    try:
        decision = _coerce_decision(_ask(proposal, timeout))
    except Exception as e:  # noqa: BLE001 - ошибка окна значит отказ, а не запись без подтверждения
        print(f"Ошибка окна подтверждения: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    if not decision:
        return 1
    _store_decision(path, decision)
    return 0


def register(subparsers) -> argparse.ArgumentParser:
    """Добавить в `mkga/__main__.py` команду `confirm <файл предложения>`."""
    parser = subparsers.add_parser(
        "confirm",
        help="окно подтверждения записи файлов ИИ (служебная команда для MCP-сервера)",
        description="Показать человеку предложение ИИ и вернуть код 0 («Разрешить») или 1 (отклонено).",
    )
    parser.add_argument("proposal", type=Path, help="файл предложения JSON")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT,
                        help=f"через сколько секунд окно само закроется (по умолчанию {DEFAULT_TIMEOUT:g})")
    parser.set_defaults(func=run)
    return parser
