"""Разрешения агента, выход и «Убрать из MKGA» в окне агента (A14, A15, A22). Логика без окна: `mkga.ai.accounts`.

Здесь только то, что связывает её с окном агента: пояснение над первой карточкой разрешения, сброс разрешений из
меню (через `ctx.session`, с кнопкой «Вернуть как было»), набор «чтение КОМПАС всегда», скрытые из списка агенты и
что показать в переписке после выхода из подписки.
"""

from __future__ import annotations

from tkinter import messagebox

from mkga.ai import accounts, acp

from .acp_ui import label_of, work_dir

__all__ = [
    "FIRST_RUN_LABEL", "PERMISSION_NOTE", "READ_ONLY_LABEL", "READ_ONLY_NOTE", "after_logout",
    "allow_read_only", "first_run_offer", "hidden_agents", "needs_read_only_offer", "permissions_file",
    "permission_intro", "reset_permissions", "set_hidden",
]

#: пояснение над первой карточкой разрешения в разговоре и на последнем шаге «Подключить ИИ» (A14)
PERMISSION_NOTE = ("Агент спрашивает перед каждым новым действием. «Разрешать всегда» запоминает ответ, со временем "
                   "вопросов станет меньше. Запись файлов MKGA всё равно подтверждает отдельным окном. Передумали: "
                   "меню ☰ → «Сбросить разрешения агента».")
#: предложение при первом запуске (A22): безопасные чтения и инструменты MKGA без вопросов
FIRST_RUN_LABEL = "Разрешать чтение и инструменты MKGA без вопросов"
READ_ONLY_LABEL = FIRST_RUN_LABEL
READ_ONLY_NOTE = ("Чтение КОМПАС, каталога, сохранённых деталей, истории версий и предпросмотры без вопросов. "
                  "Если папка проекта известна, добавляется чтение её файлов и папки данных MKGA. "
                  "Создание и запись деталей, коммиты и команды оболочки в набор не входят.")

_HIDDEN_KEY = "acp_hidden"


def permissions_file(spec: acp.AgentSpec):
    """Файл сохранённых разрешений агента (None: у этого агента MKGA такого файла не знает, например Codex)."""
    return accounts.permissions_path(spec.id, work_dir(spec))


def _begin(window):
    return lambda title: window.ctx.session(title)


# ------------------------------------------------------------------ скрытые агенты («Убрать из MKGA»)

def hidden_agents(ctx) -> set[str]:
    try:
        value = ctx.settings.get(_HIDDEN_KEY, []) or []
    except Exception:  # noqa: BLE001 - настройки не критичны
        return set()
    return {str(item) for item in value} if isinstance(value, list) else set()


def set_hidden(ctx, agent_id: str, hidden: bool) -> None:
    items = hidden_agents(ctx)
    if hidden:
        items.add(agent_id)
    else:
        items.discard(agent_id)
    try:
        ctx.settings.set(_HIDDEN_KEY, sorted(items))
    except Exception:  # noqa: BLE001 - настройка не критична
        pass


# ------------------------------------------------------------------ разрешения (A14)

def allow_read_only(window, spec: acp.AgentSpec, project_dir=None) -> tuple[bool, str]:
    """Набор «чтение и инструменты MKGA без вопросов» для агента. (успех, текст для человека).

    `project_dir` (если окно его знает) добавляет чтение папки проекта и данных MKGA.
    """
    path = permissions_file(spec)
    if path is None:
        return False, f"У {spec.title} MKGA не умеет сохранять разрешения заранее: отвечайте на вопросы агента."
    if project_dir is None:
        project_dir = getattr(window, "project_dir", None)
    try:
        session = accounts.allow_read_only(path, _begin(window), project_dir=project_dir)
    except (accounts.PermissionsError, OSError) as exc:
        return False, str(exc)
    if session is None:
        return True, "Чтение файлов, инструментов MKGA и предпросмотров уже разрешено всегда."
    return True, ("Чтение файлов, инструментов MKGA и предпросмотров разрешено всегда (действует со следующего "
                  "разговора). Отменить: «Сбросить разрешения агента» или «История изменений» в хабе.")


def needs_read_only_offer(spec: acp.AgentSpec, project_dir=None) -> bool:
    """Нужно ли предложить набор при первом запуске: агент хранит правила и набор ещё не применён."""
    path = permissions_file(spec)
    return path is not None and not accounts.has_read_only_preset(path, project_dir)


def first_run_offer(window, spec: acp.AgentSpec, project_dir=None) -> bool:
    """Показать предложение «Разрешать чтение и инструменты MKGA без вопросов», если набор ещё не применён.

    Возвращает True, если предложение показано. Кнопка применяет `allow_read_only` через сессию отката.
    """
    if not needs_read_only_offer(spec, project_dir):
        return False

    def apply() -> None:
        ok, text = allow_read_only(window, spec, project_dir)
        if ok:
            window.render.add_system(text)
        else:
            window.render.add_error(text, "other")

    window.render.add_actions(PERMISSION_NOTE, [(READ_ONLY_LABEL, apply, False)], note=READ_ONLY_NOTE)
    return True


def permission_intro(window, spec: acp.AgentSpec) -> None:
    """Пояснение над первой карточкой разрешения и предложение набора по умолчанию (A22)."""
    if first_run_offer(window, spec):
        return
    window.render.add_system(PERMISSION_NOTE)


def reset_permissions(window, confirm=None) -> str:
    """«Сбросить разрешения агента»: убрать сохранённые правила всех агентов, которые их хранят (через сессию).
    confirm(text) -> bool спрашивает человека (по умолчанию окно «Да/Нет»). Возвращает итог для строки состояния."""
    found = []
    for spec in acp.AGENTS:
        path = permissions_file(spec)
        rules = accounts.saved_rules(path)
        if rules:
            found.append((spec, path, sum(len(v) for v in rules.values())))
    render = window.render
    if not found:
        text = "Сохранённых разрешений агента нет: агент спросит перед каждым действием."
        render.add_system(text)
        return text
    lines = ", ".join(f"{spec.title}: {count}" for spec, _path, count in found)
    question = (f"Сбросить сохранённые разрешения ({lines})? Агент снова будет спрашивать перед каждым действием. "
                "Вернуть можно кнопкой «Вернуть как было» или в «Истории изменений» хаба.")
    if confirm is None:
        def confirm(text: str) -> bool:
            return messagebox.askyesno("Сбросить разрешения агента", text, parent=window.root)
    if not confirm(question):
        return ""
    sessions = []
    for spec, path, _count in found:
        try:
            session = accounts.reset_permissions(path, _begin(window))
        except (accounts.PermissionsError, OSError) as exc:
            render.add_error(f"{spec.title}: {exc}", "other")
            continue
        if session is not None:
            sessions.append(session)
    if not sessions:
        return "Разрешения не сброшены"
    window.acp.close_session_only()          # агент перечитает правила при следующем сообщении
    store = window.ctx.store()

    def undo() -> None:
        for session in reversed(sessions):
            report = store.undo(session.info.id)
            if not report.ok:
                files = ", ".join(report.conflicts) or "файл изменён после сброса"
                render.add_error(f"Не удалось вернуть разрешения: {files}", "other")
                return
        window.acp.close_session_only()
        render.add_system("Разрешения возвращены.")

    render.add_actions("Разрешения агента сброшены: он снова спросит перед каждым действием.",
                       [("Вернуть как было", undo, False)])
    return "Разрешения агента сброшены"


# ------------------------------------------------------------------ выход (A15)

def after_logout(window, spec: acp.AgentSpec, result: accounts.LogoutResult) -> None:
    """После выхода: разговор с этим агентом закрыт (процесс агента остановлен), в переписке «Подключить ИИ»."""
    if getattr(window, "_acp_spec", None) is not None and window._acp_spec.id == spec.id:
        window.acp.close_session_only()
    window.render.add_actions(f"{result.text} Чтобы снова работать с {label_of(spec)}, войдите заново.",
                              [("Подключить ИИ", window.open_connect, True)])
    window.set_status(f"{spec.title}: выход выполнен")
