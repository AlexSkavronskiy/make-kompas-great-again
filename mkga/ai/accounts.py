"""Разрешения агентов ACP, выход из подписки и удаление подключений (A14, A15, A22). Без интерфейса.

Разрешения (A14). Claude Code в окне MKGA спрашивает перед каждым действием («Manual»). Вариант «Разрешать всегда»
адаптер `claude-agent-acp` возвращает агенту как правило с `destination: "localSettings"`, а Claude Code пишет его в
`.claude/settings.local.json` рабочей папки агента (у MKGA это `%APPDATA%\\MKGA\\data\\acp\\claude-code`, не папка
человека). Здесь: прочитать сохранённые правила, сбросить их и добавить готовый набор «чтение КОМПАС всегда» —
только через сессию отката (`safe_io`), как любая запись MKGA. У Codex своё устройство разрешений («всегда» у него,
по описанию адаптера, на время сессии), MKGA его файлов не трогает.

Выход (A15). Вход в подписку хранит сам агент, MKGA его не видит. Выйти может только агент:
1) метод ACP `logout`, если агент его объявил (`agentCapabilities.auth.logout`; claude-agent-acp с 0.53.0, внутри
   вызывает `claude auth logout`);
2) иначе команда агента `/logout` в разговоре (так выход описан у codex-acp);
3) иначе текст с командой для терминала.
После выхода MKGA проверяет, что агент просит вход заново (новая сессия -> ошибка «нужен вход»).

Ключи API (A15). «Удалить ключ»: подключение уходит из `providers.json` через сессию отката, запись
`MKGA/<имя>` удаляется из Диспетчера учётных данных; если ключ удалить не удалось, файл возвращается как был.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from . import acp, permission_policy

__all__ = [
    "AgentAccount", "ACCOUNTS", "LogoutResult", "PermissionsError", "READ_ONLY_TOOLS",
    "READ_ONLY_TOOL_NAMES", "SETTINGS_FILE", "WRITING_TOOL_NAMES", "account", "allow_read_only",
    "has_read_only_preset", "logout", "permissions_path", "read_only_rules", "remove_provider",
    "reset_permissions", "saved_rules",
]

#: файл правил Claude Code в рабочей папке агента (`localSettings`)
SETTINGS_FILE = Path(".claude") / "settings.local.json"

#: имя MCP-сервера MKGA у агента (`acp.mkga_mcp_server()`), правила Claude Code: `mcp__<сервер>__<инструмент>`
MCP_SERVER = "mkga"

#: исторический узкий набор A14 (оставлен для совместимости). Полный набор незаписывающих инструментов,
#: включая предпросмотры и знания, считается из реестра: `permission_policy.read_only_tool_names()`.
READ_ONLY_TOOLS = (
    "kompas_status", "catalog_search", "catalog_describe", "part_inspect", "part_image", "recipe_validate",
    "vcs_status", "vcs_log",
)

#: Полная классификация инструментов MKGA (A22): читающие и пишущие. Проверяется тестом на весь реестр.
READ_ONLY_TOOL_NAMES = permission_policy.READ_ONLY_TOOLS
WRITING_TOOL_NAMES = permission_policy.WRITING_TOOLS

#: виды правил в `permissions` Claude Code
RULE_KINDS = ("allow", "deny", "ask")


@dataclass(frozen=True)
class AgentAccount:
    """Что MKGA знает о входе и разрешениях агента ACP."""

    agent_id: str
    settings_file: Path | None     # файл сохранённых разрешений относительно рабочей папки (None: MKGA не знает)
    logout_prompt: str | None      # команда выхода в разговоре, если нет метода ACP `logout`
    logout_hint: str               # как выйти вручную
    uninstall: str                 # команда удаления адаптера (MKGA сам ничего не удаляет)


ACCOUNTS: tuple[AgentAccount, ...] = (
    AgentAccount(
        agent_id="claude-code", settings_file=SETTINGS_FILE, logout_prompt=None,
        logout_hint="В терминале выполните: claude auth logout (или в Claude Code команду /logout).",
        uninstall="npm uninstall -g @agentclientprotocol/claude-agent-acp",
    ),
    AgentAccount(
        agent_id="codex", settings_file=None, logout_prompt="/logout",
        logout_hint="В терминале выполните: codex logout.",
        uninstall="npm uninstall -g @agentclientprotocol/codex-acp",
    ),
    AgentAccount(
        agent_id="antigravity", settings_file=None, logout_prompt=None,
        logout_hint="выйдите из аккаунта Google в Antigravity (настройки) или удалите вход командой agy "
                    "и /logout, если она есть",
        uninstall="удалите папку %LOCALAPPDATA%\\agy (MKGA сам ничего не удаляет)",
    ),
)


def account(agent_id: str) -> AgentAccount:
    """Описание входа агента по id; KeyError, если такого нет."""
    for item in ACCOUNTS:
        if item.agent_id == agent_id:
            return item
    raise KeyError(agent_id)


class PermissionsError(ValueError):
    """Файл разрешений агента повреждён: MKGA его не перезаписывает (текст понятен человеку)."""


# ---------------------------------------------------------------------------- разрешения (A14)

def read_only_rules(project_dir: str | Path | None = None) -> list[str]:
    """Правила Claude Code «разрешать всегда» для инструментов MKGA, которые не пишут (A22).

    Без `project_dir` это исторический формат: только правила `mcp__mkga__*` (совместимо с A14). Если папка
    проекта известна, добавляются правила чтения `Read(<папка проекта>/**)` и `Read(%APPDATA%\\MKGA\\data/**)`
    из `permission_policy.default_rules`. Запись и команды оболочки в набор не входят.
    """
    if project_dir is None:
        return permission_policy.tool_rules()
    return permission_policy.default_rules("claude-code", project_dir)


def permissions_path(agent_id: str, cwd: str | Path) -> Path | None:
    """Файл сохранённых разрешений агента в его рабочей папке (None: у агента такого файла MKGA не знает)."""
    item = account(agent_id)
    return Path(cwd) / item.settings_file if item.settings_file is not None else None


def _load(path: Path) -> dict:
    """Содержимое файла настроек ({} если файла нет). Повреждённый файл -> PermissionsError."""
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise PermissionsError(f"Не удалось прочитать {path}: {exc}") from exc
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise PermissionsError(f"Файл {path.name} повреждён (не JSON), MKGA его не трогает: {exc}") from exc
    if not isinstance(data, dict):
        raise PermissionsError(f"Файл {path.name} не похож на настройки Claude Code, MKGA его не трогает.")
    return data


def _dumps(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def saved_rules(path: Path | None) -> dict[str, list[str]]:
    """Сохранённые правила: {"allow": [...], "deny": [...], "ask": [...]} (только непустые виды).
    Нет файла, нет правил или файл повреждён -> {} (окно скажет «сохранённых разрешений нет»)."""
    if path is None:
        return {}
    try:
        data = _load(path)
    except PermissionsError:
        return {}
    permissions = data.get("permissions")
    if not isinstance(permissions, dict):
        return {}
    result = {}
    for kind in RULE_KINDS:
        rules = permissions.get(kind)
        if isinstance(rules, list):
            rules = [str(rule) for rule in rules if isinstance(rule, str)]
            if rules:
                result[kind] = rules
    return result


def has_read_only_preset(path: Path | None, project_dir: str | Path | None = None) -> bool:
    """Набор «чтение КОМПАС всегда» уже разрешён целиком (с `project_dir`: вместе с чтением папок)."""
    allowed = set(saved_rules(path).get("allow", []))
    return bool(path is not None and set(read_only_rules(project_dir)) <= allowed)


def reset_permissions(path: Path, begin: Callable[[str], Any]):
    """Сбросить сохранённые разрешения агента: убрать из файла раздел `permissions` (правила allow/deny/ask и
    добавленные папки), остальные настройки агента оставить. Запись через сессию отката (`begin(title)` ->
    `safe_io.Session`, обычно `ctx.session`). Нечего сбрасывать -> None. Повреждённый файл -> PermissionsError."""
    data = _load(path)
    if "permissions" not in data:
        return None
    data = dict(data)
    data.pop("permissions")
    with begin("Сбросить разрешения ИИ-агента") as session:
        session.write_text(path, _dumps(data))
    return session


def allow_read_only(path: Path, begin: Callable[[str], Any], project_dir: str | Path | None = None):
    """Добавить в `permissions.allow` незаписывающие инструменты MKGA (A22: без записи и команд).

    `project_dir` добавляет чтение папки проекта и папки данных MKGA (`permission_policy.default_rules`).
    Без него сохраняется совместимый набор A14: только правила `mcp__mkga__*`. Через сессию отката; всё уже
    разрешено -> None. Повреждённый файл -> PermissionsError.
    """
    data = _load(path)
    permissions = data.get("permissions")
    permissions = dict(permissions) if isinstance(permissions, dict) else {}
    allow = permissions.get("allow")
    allow = [rule for rule in allow if isinstance(rule, str)] if isinstance(allow, list) else []
    missing = [rule for rule in read_only_rules(project_dir) if rule not in allow]
    if not missing:
        return None
    permissions["allow"] = allow + missing
    data = dict(data)
    data["permissions"] = permissions
    path.parent.mkdir(parents=True, exist_ok=True)       # служебная папка агента в данных MKGA
    with begin("Разрешить ИИ-агенту чтение КОМПАС всегда") as session:
        session.write_text(path, _dumps(data))
    return session


# ---------------------------------------------------------------------------- выход из подписки (A15)

@dataclass
class LogoutResult:
    """Итог выхода.

    status: "done"     — агент вышел и просит вход заново;
            "still"    — агент вышел, но работает и без входа (другой способ входа, например ключ в переменных среды);
            "already"  — входа и так не было;
            "manual"   — агент не умеет выходить сам: `text` говорит, что выполнить;
            "missing"  — адаптер не установлен;
            "error"    — не получилось, `text` с причиной.
    """

    status: str
    text: str = ""
    method: str = ""        # "acp" | "prompt" | ""

    @property
    def ok(self) -> bool:
        return self.status in ("done", "already")


def logout(spec: acp.AgentSpec, *, cwd: str | Path, session_factory: Callable[..., Any] = acp.AcpSession,
           timeout: float = 40.0, **kwargs) -> LogoutResult:
    """Попросить агента выйти из подписки (отдельный процесс агента без инструментов MKGA, закрывается в конце).

    Порядок: метод ACP `logout` (если объявлен) -> команда `/logout` в разговоре (если она известна для агента)
    -> текст для ручного выхода. После выхода новая сессия должна потребовать вход (иначе status "still")."""
    item = account(spec.id)
    Path(cwd).mkdir(parents=True, exist_ok=True)          # служебная папка MKGA
    session = session_factory(spec, cwd=cwd, mcp_servers=[], timeout=timeout, **kwargs)
    try:
        try:
            session.start(open_session=False)
        except acp.AcpError as exc:
            if exc.kind == "missing":
                return LogoutResult("missing", str(exc))
            return LogoutResult("error", str(exc))
        method = ""
        if session.can_logout:
            try:
                session.logout()
            except acp.AcpError as exc:
                return LogoutResult("error", f"Агент не смог выйти: {exc}")
            method = "acp"
        elif item.logout_prompt:
            try:
                session.new_session()
            except acp.AcpError as exc:
                if exc.kind == "auth":
                    return LogoutResult("already", f"Вход в {spec.title} и так не выполнен.")
                return LogoutResult("error", str(exc))
            texts: list[str] = []

            def on_event(event: dict) -> None:
                if event.get("type") == "text":
                    texts.append(str(event.get("delta") or ""))
                elif event.get("type") == "error":
                    texts.append(str(event.get("message") or ""))

            session.prompt(item.logout_prompt, on_event, lambda tool, options: None)
            method = "prompt"
        else:
            return LogoutResult("manual", f"{spec.title} не умеет выходить по просьбе MKGA. {item.logout_hint}")
        # проверка: после выхода новая сессия должна просить вход
        try:
            session.new_session()
        except acp.AcpError as exc:
            if exc.kind == "auth":
                return LogoutResult("done", f"Вы вышли из {spec.title}: агент просит войти заново.", method)
            return LogoutResult("done", f"Вы вышли из {spec.title}.", method)
        return LogoutResult(
            "still",
            f"{spec.title} выполнил выход, но продолжает работать без входа: вероятно, у него есть другой способ "
            f"входа (например, ключ в переменных среды). {item.logout_hint}", method)
    finally:
        try:
            session.close()
        except Exception:  # noqa: BLE001 - процесс мог уже завершиться
            pass


# ---------------------------------------------------------------------------- ключи API (A15)

def remove_provider(config, name: str, keys, begin: Callable[[str], Any]):
    """Убрать подключение `name`: `providers.json` без него через сессию отката, затем ключ из Диспетчера учётных
    данных (если был). Не удалось удалить ключ -> файл возвращается (откат сессии), ошибка уходит наверх.
    Открытые диалоги не трогаются. Возвращает сессию (её можно отменить в хабе; ключ при этом не вернётся)."""
    from .config import Config

    if config.get(name) is None:
        raise KeyError(name)
    rest = Config(providers=[p for p in config.providers if p.name != name], active=config.active)
    rest.path = config.target_path()
    target = rest.path
    target.parent.mkdir(parents=True, exist_ok=True)
    session = begin(f"Удалить подключение ИИ «{name}» и его ключ")
    try:
        session.write_text(target, rest.dumps())
        if keys is not None and keys.has(name):
            keys.delete(name)
    except BaseException:
        session.rollback()
        raise
    session.commit()
    config.remove(name)
    config.active = rest.active
    config.path = target
    return session
