"""Политика разрешений ИИ-агента: какие инструменты MKGA безопасны без вопроса (A22). Без интерфейса.

Агент ACP спрашивает разрешение на каждое действие. Часть вопросов лишняя: инструменты MKGA, которые только
читают, чтение файлов проекта и служебной папки MKGA, не меняют файлы человека. Здесь собраны правила для
Claude Code (`default_rules`), решение без карточки (`auto_decision`), группировка однотипных вопросов
(`group_key`) и выбор режима агента (`pick_default_mode`). Модуль не знает про Tk и ничего не пишет.

Источник истины о том, пишет ли инструмент, это реестр `mkga.mcp.tools`: у `Tool` есть атрибут `writes`.
Явные списки `READ_ONLY_TOOLS` и `WRITING_TOOLS` нужны для проверки полноты: новый инструмент реестра обязан
попасть в один из них, это проверяет `tests/test_permission_policy.py`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable

from ..mcp.tools import all_tools

#: Группа вопросов, которую человек может разрешить на весь разговор.
MKGA_READ_GROUP = "mkga_read"

#: Инструменты MKGA, которые не пишут файлы человека. Список явный, чтобы новый инструмент нельзя было
#: случайно оставить без классификации; фактический набор правил берётся из реестра (`writes=False`).
READ_ONLY_TOOLS = frozenset({
    "kompas_status", "kompas_selection", "catalog_search", "catalog_describe", "part_inspect", "part_image",
    "recipe_validate",
    "modeling_guide", "recipe_examples", "recipe_example", "recipe_preview", "assembly_preview",
    "vcs_status", "vcs_log",
})

#: Инструменты MKGA, которые пишут файлы или версии. Их нельзя разрешать автоматически: запись подтверждается
#: окном MKGA (`mkga/mcp/confirm.py`) и сессией отката.
WRITING_TOOLS = frozenset({
    "part_create_from_standard", "recipe_create", "assembly_create", "vcs_commit", "vcs_restore",
})

#: Псевдонимы для вызовов из других модулей (множества имён, а не список `Tool`).
READ_ONLY_TOOL_NAMES = READ_ONLY_TOOLS
WRITING_TOOL_NAMES = WRITING_TOOLS

#: Порядок выбора режима ACP. `default` безопаснее: наши allow-правила убирают вопросы чтения и инструментов
#: MKGA, а остальные действия агент спрашивает. `acceptEdits` и `plan` это запасные варианты, если `default`
#: агент не предлагает. Режимы с «yolo» или «bypass» в id не выбираются никогда: они отключают вопросы.
MODE_PREFERENCE = ("default", "acceptEdits", "plan")

#: Части id режима, которые означают «не спрашивать разрешения» (без учёта регистра).
NEVER_MODE_MARKERS = ("yolo", "bypass")


def all_tool_names() -> frozenset[str]:
    """Имена всех зарегистрированных инструментов MKGA."""
    return frozenset(tool.name for tool in all_tools())


def read_only_tools() -> list:
    """Инструменты реестра с `writes=False`, в порядке реестра."""
    return [tool for tool in all_tools() if not tool.writes]


def read_only_tool_names() -> tuple[str, ...]:
    """Имена инструментов MKGA, которые не пишут (порядок реестра)."""
    return tuple(tool.name for tool in read_only_tools())


def writing_tool_names() -> frozenset[str]:
    """Имена инструментов MKGA, которые пишут (по атрибуту `writes` реестра)."""
    return frozenset(tool.name for tool in all_tools() if tool.writes)


def mkga_data_dir() -> Path:
    """Папка данных MKGA `%APPDATA%\\MKGA\\data` (`MKGA_HOME/data` при переопределении)."""
    from .paths import data_dir

    return data_dir().parent


def read_rule(path: str | Path) -> str:
    """Правило Claude Code на чтение папки: `Read(<path>/**)`."""
    text = Path(path).expanduser().as_posix()
    if text != "/":
        text = text.rstrip("/")
    return f"Read({text}/**)"


def tool_rule(name: str) -> str:
    """Правило Claude Code на один инструмент MCP-сервера MKGA."""
    return f"mcp__mkga__{name}"


def tool_rules() -> list[str]:
    """Правила Claude Code для всех инструментов MKGA, которые не пишут."""
    return [tool_rule(name) for name in read_only_tool_names()]


def default_rules(agent_id: str, project_dir: str | Path | None) -> list[str]:
    """Правила Claude Code по умолчанию для агента (A22).

    Для `claude-code`: все незаписывающие инструменты MKGA и чтение (`Read`) папки проекта и папки данных
    MKGA. Правил `Bash`, `Write`, `Edit` и инструментов записи MKGA здесь нет: их агент спрашивает отдельно.
    Для остальных агентов MKGA не знает формата их настроек, поэтому возвращается пустой список.
    """
    if agent_id != "claude-code":
        return []
    rules = tool_rules()
    folders: list[Path] = []
    if project_dir is not None:
        folders.append(Path(project_dir))
    folders.append(mkga_data_dir())
    for folder in folders:
        rule = read_rule(folder)
        if rule not in rules:
            rules.append(rule)
    return rules


# ---------------------------------------------------------------------------- вызов инструмента

def _field(tool_info: Any, name: str, default: Any = None) -> Any:
    if isinstance(tool_info, dict):
        return tool_info.get(name, default)
    return getattr(tool_info, name, default)


def _known_tool_names() -> tuple[str, ...]:
    return tuple(sorted(all_tool_names(), key=len, reverse=True))


def mkga_tool_name(tool_info: Any) -> str | None:
    """Имя инструмента MKGA из вызова агента (`ToolInfo.title`) или None.

    Адаптеры показывают MCP-инструменты по-разному: `mcp__mkga__kompas_status`, `MKGA: kompas_status`,
    `mkga__recipe_preview`, иногда просто имя. Для автоматического разрешения важно не перепутать чужой
    инструмент с инструментом MKGA, поэтому имя сверяется с реестром.
    """
    if isinstance(tool_info, str):
        title = tool_info
    else:
        title = _field(tool_info, "title", "") or _field(tool_info, "name", "") or ""
    title = str(title).strip()
    if not title:
        return None
    known = _known_tool_names()
    lowered = title.lower()
    if lowered in known:
        return lowered
    parts = [part for part in "".join(ch if ch.isalnum() else "_" for ch in lowered).split("_") if part]
    normalized = "_" + "_".join(parts) + "_"
    # Сначала точное имя после префикса MKGA (самый частый вид Claude Code). Неизвестный инструмент, имя
    # которого лишь начинается с известного, не считаем чтением: иначе будущий `kompas_status_write` прошёл бы
    # автоматически. Допускаем только короткие служебные окончания названия.
    marker = "_mkga_"
    start = normalized.find(marker)
    if start >= 0:
        tail = normalized[start + len(marker):].strip("_")
        if tail:
            for name in known:
                if tail == name or any(tail == f"{name}_{suffix}" for suffix in ("mcp", "tool", "read", "other")):
                    return name
            return None
    # Имя может стоять перед пометкой MKGA: "kompas_status (MKGA)".
    if "mkga" in normalized:
        for name in known:
            if f"_{name}_mkga_" in normalized or normalized.startswith(f"_{name}_mkga"):
                return name
    return None


def is_mkga_read_tool(tool_info: Any) -> bool:
    """True, если вызов относится к незаписывающему инструменту MKGA."""
    return mkga_tool_name(tool_info) in READ_ONLY_TOOLS


def group_key(tool_info: Any) -> str | None:
    """Ключ группового разрешения для карточки: `mkga_read` (инструмент чтения MKGA или чтение файла) или None."""
    if is_mkga_read_tool(tool_info):
        return MKGA_READ_GROUP
    kind = str(_field(tool_info, "kind", "") or "").lower()
    return MKGA_READ_GROUP if kind == "read" else None


def _allow_option(options: Iterable[dict] | None) -> str | None:
    """Id разрешающего варианта ACP. Предпочитаем `allow_once`: не меняем настройки агента молча."""
    options = [option for option in (options or []) if isinstance(option, dict)]
    for wanted in ("allow_once", "allow_always"):
        for option in options:
            if option.get("kind") == wanted and option.get("optionId"):
                return str(option["optionId"])
    for option in options:
        if option.get("optionId") in ("allow_once", "allow_always"):
            return str(option["optionId"])
    return None


def auto_decision(tool_info: Any, options: list[dict] | None, session_allow: set[str] | None) -> str | None:
    """Решить запрос разрешения без вопроса. Возвращает id варианта или None (нужна карточка).

    Без вопроса разрешаются только незаписывающие инструменты MKGA. Если человек нажал «разрешать чтение файлов
    в этом разговоре», дополнительно разрешаются вызовы с видом `read`: это чтение, а не изменение файлов.
    Запись, команды и неизвестные инструменты всегда остаются человеку.
    """
    option_id = _allow_option(options)
    if option_id is None:
        return None
    if is_mkga_read_tool(tool_info):
        return option_id
    allowed = session_allow or set()
    kind = str(_field(tool_info, "kind", "") or "").lower()
    if MKGA_READ_GROUP in allowed and kind == "read":
        return option_id
    return None


def _mode_ids(available_modes: Any) -> list[str]:
    if isinstance(available_modes, dict):
        available_modes = available_modes.get("availableModes") or []
    if not isinstance(available_modes, (list, tuple)):
        return []
    ids = []
    for mode in available_modes:
        if isinstance(mode, str):
            ids.append(mode)
        elif isinstance(mode, dict) and isinstance(mode.get("id"), str):
            ids.append(mode["id"])
    return ids


def pick_default_mode(available_modes: Any) -> str | None:
    """Выбрать безопасный режим ACP, в котором чтение не спрашивается. None, если подходящего нет.

    Предпочтение: `default` с правилами (вопросы записи остаются), затем `acceptEdits`, затем `plan`.
    Режимы, id которых содержит `yolo` или `bypass` (без учёта регистра), не выбираются никогда, даже если
    агент назвал их `default`-подобно; неизвестные режимы тоже пропускаются.
    """
    ids = [mode_id for mode_id in _mode_ids(available_modes)
           if not any(marker in mode_id.lower() for marker in NEVER_MODE_MARKERS)]
    by_lower = {mode_id.lower(): mode_id for mode_id in ids}
    for wanted in MODE_PREFERENCE:
        found = by_lower.get(wanted.lower())
        if found is not None:
            return found
    return None


__all__ = [
    "MKGA_READ_GROUP", "MODE_PREFERENCE", "NEVER_MODE_MARKERS", "READ_ONLY_TOOLS", "READ_ONLY_TOOL_NAMES",
    "WRITING_TOOLS", "WRITING_TOOL_NAMES", "all_tool_names", "auto_decision", "default_rules", "group_key",
    "is_mkga_read_tool", "mkga_data_dir", "mkga_tool_name", "pick_default_mode", "read_only_tool_names",
    "read_only_tools", "read_rule", "tool_rule", "tool_rules", "writing_tool_names",
]
