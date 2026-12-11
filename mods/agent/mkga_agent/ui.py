"""Окно ИИ-агента MKGA: переписка, инструменты, расход и провайдеры."""

from __future__ import annotations

import os
import threading
import tkinter as tk
import tkinter.font as tkfont
from tkinter import messagebox, simpledialog, ttk

from mkga.ai import acp
from mkga.ai import attachments as ai_attachments
from mkga.ai import chat as chat_mod
from mkga.ai import config as ai_config
from mkga.ai import credentials
from mkga.ai import history as ai_history
from mkga.ai import messages as msg_mod
from mkga.ai import providers
from mkga.ai import result_card as result_card_mod
from mkga.ai.notify_rules import NotifySettings, looks_like_question, message_for, should_notify
from mkga.ui import dock
from mkga.ui import mod_icon
from mkga.ui.base import WindowBase
from mkga.ui.notify import Notifier
from mkga.ui.theme import LIGHT, Palette, palette_by_name

from . import account_ui
from . import acp_ui
from .acp_ui import AcpBridge, label_of
from .attach_ui import AttachmentStrip
from .clients_ui import ClientsDialog
from .connect_ui import ConnectDialog
from .providers_ui import ProvidersDialog, ask_consent
from .render import TranscriptRenderer

__all__ = ["AgentWindow", "run_app"]

PLACEHOLDER = "Опишите задачу: «сделай втулку 20×6×20»"
HINT = ("Enter: отправить · Shift+Enter: новая строка · Ctrl+V: вставить картинку · "
        "запись файлов только после вашего подтверждения")
DEFAULT_W = 1100
DEFAULT_H = 760
#: уже этой ширины (логические пиксели) селектор модели уезжает под заголовок
SELECTOR_BELOW_W = 560


def _fmt(number) -> str:
    try:
        return f"{int(number):,}".replace(",", " ")
    except (TypeError, ValueError):
        return "?"


def _duration(seconds: float) -> str:
    total = max(0, int(round(float(seconds or 0))))
    if total < 60:
        return f"{total} с"
    minutes, sec = divmod(total, 60)
    if minutes < 60:
        return f"{minutes} мин" if not sec else f"{minutes} мин {sec} с"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} ч {minutes} мин" if minutes else f"{hours} ч"


def _cost(provider, usage) -> float | None:
    if provider is None:
        return None
    if provider.price_in is None and provider.price_out is None:
        return None
    return (usage.input_tokens / 1_000_000.0 * (provider.price_in or 0.0)
            + usage.output_tokens / 1_000_000.0 * (provider.price_out or 0.0))


def _shorten(text: str, limit: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _limit_lines(limits) -> list[str]:
    """Строки лимитов из ответа провайдера (пусто, если он их не сообщил)."""
    if limits is None:
        return []
    parts: list[str] = []
    if limits.requests_remaining is not None:
        if limits.requests_limit:
            parts.append(f"Запросов осталось {limits.requests_remaining} "
                         f"из {limits.requests_limit}")
        else:
            parts.append(f"Запросов осталось {limits.requests_remaining}")
    if limits.tokens_remaining is not None:
        text = f"Токенов осталось {_fmt(limits.tokens_remaining)}"
        if limits.tokens_limit:
            text += f" из {_fmt(limits.tokens_limit)}"
        if limits.reset_seconds is not None:
            text += f" · сброс через {_duration(limits.reset_seconds)}"
        parts.append(text)
    elif limits.reset_seconds is not None:
        parts.append(f"Сброс через {_duration(limits.reset_seconds)}")
    return parts


class _DirectWorker:
    """Запасной «рабочий поток»: выполняет функцию сразу (не Windows или тестовые инструменты)."""

    class _Call:
        def __init__(self, fn):
            self._fn = fn

        def result(self):
            return self._fn()

    def submit(self, fn):
        return self._Call(fn)

    def shutdown(self) -> None:
        pass


START_TITLE = "Что построим?"
START_HINT = ("Опишите деталь, сборку или чертёж. Агент видит КОМПАС и каталог через инструменты MKGA; "
              "записать файл он может только после вашего «Разрешить».")
#: примеры-кнопки на стартовом экране (заполняют строку запроса, не отправляют сами)
EXAMPLES = ("Фланец с отверстиями", "Вал по чертежу", "Сборка с крепежом")
CONNECT_LABEL = "＋ Подключить ИИ…"


class AgentWindow(WindowBase):
    """Окно агента: слева история, в центре переписка и ввод, справа расход."""

    TITLE = "ИИ-агент: MKGA"

    def __init__(self, ctx, *, palette: Palette = LIGHT, config=None, history=None, keys=None,
                 client_factory=None, tools=None, auto_kompas: bool = True, parent=None):
        super().__init__(ctx, self.TITLE, size=(DEFAULT_W, DEFAULT_H), min_size=(360, 480),
                         palette=palette, parent=parent)
        t = self.theme
        self._config_error = ""
        if config is not None:
            self.config = config
        else:
            try:
                self.config = ai_config.Config().load()
            except ai_config.ConfigError as exc:
                self.config = ai_config.Config()
                self._config_error = str(exc)
        self.history = history if history is not None else ai_history.HistoryStore()
        self.keys = keys if keys is not None else credentials.default_store()
        self.client_factory = client_factory or providers.make_client
        self._tools_custom = tools is not None
        self._tools_cache = list(tools) if tools is not None else None
        self._com_worker = None
        self._cancel = threading.Event()
        self._running = False
        self._steps = 0
        self._limits = None
        self._kompas_connected = False
        self._kompas_version = ""
        self._kompas_edition = ""
        self._show_start = False
        self._wide: bool | None = None
        self._resize_after = None
        self._placeholder_on = False
        self._model_map: dict[str, tuple] = {}
        self._provider = None
        self._model = ""
        self._acp_spec: acp.AgentSpec | None = None     # Claude Code / Codex / Antigravity по ACP
        self._acp_config_options: list[dict] = []
        self._acp_model_names: dict[str, str] = {}     # подпись в списке -> value настройки
        self._acp_model_name = ""
        self.acp = AcpBridge(self, model_getter=self._saved_acp_model)
        self._account_var = None
        self.conversation = None
        try:
            saved = str(getattr(ctx, "settings", {}).get("acp_agent", "") or "")
            self._acp_spec = acp.agent_spec(saved) if saved else None
        except (KeyError, AttributeError, TypeError):
            self._acp_spec = None

        self._build()
        self.notify_settings = NotifySettings.from_dict(self.ctx.settings.get("notify", {}))
        self.notifier = Notifier(self.root, sound=self.notify_settings.sound)
        self._turn_error = False
        self._turn_cancelled = False
        self.render = TranscriptRenderer(self.text, t)
        self.render.attachment_loader = getattr(self.history, "read_attachment", None)
        self.render.path_dirs = self._path_link_dirs
        self.render.open_path_callback = self.open_created_path
        self.render.copy_path_callback = self.copy_text
        self.render.message_actions_callback = self._message_action
        self.register("agent", self._on_agent_event)
        self.register("agent_finished", self._on_agent_finished)
        self.register("account", self._on_account)
        self.register("account_error", self._on_account_error)
        self.register("log", self._on_log)
        self.register("acp_permission", self.acp.show_permission)
        self.register("acp_problem", self.acp.show_problem)
        self.register("acp_models", self._on_acp_models)
        self.register("acp_note", self.render_note)
        self.register("kompas_link", self._on_kompas_link)
        self.register("append_selection", self._on_append_selection)
        self._refresh_models()
        self._refresh_list()
        self.new_conversation()
        if self._config_error:
            self.render.add_system(f"Настройки провайдеров: {self._config_error}")
        if not self.embedded:
            self.root.bind("<Configure>", self._on_root_configure, add="+")
        self.attachments.enable_drop()          # перетаскивание файлов в окно (Windows)
        self._apply_layout(t.px(DEFAULT_W))
        self.root.after(60, self._show_placeholder)
        if auto_kompas:
            self.root.after(400, self.check_kompas)

    # ------------------------------------------------------------------ построение

    def _build(self) -> None:
        t, p = self.theme, self.theme.palette
        page = self.page
        page.columnconfigure(0, weight=0)
        page.columnconfigure(1, weight=1)
        page.columnconfigure(2, weight=0)
        page.rowconfigure(0, weight=1)

        # --- левая панель: список разговоров
        self.sidebar = ttk.Frame(page, padding=(t.pad, t.pad))
        self.sidebar.grid(row=0, column=0, sticky="nsew")
        self.sidebar.columnconfigure(0, weight=1)
        self.sidebar.rowconfigure(1, weight=1)

        self.new_btn = ttk.Button(self.sidebar, text="Новый диалог", style="Primary.TButton",
                                  command=self.new_conversation)
        self.new_btn.grid(row=0, column=0, sticky="ew", pady=(0, t.pad_small))
        self._buttons.append(self.new_btn)

        tree_box = ttk.Frame(self.sidebar)
        tree_box.grid(row=1, column=0, sticky="nsew")
        tree_box.columnconfigure(0, weight=1)
        tree_box.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(tree_box, show="tree", selectmode="browse", height=5)
        self.tree.grid(row=0, column=0, sticky="nsew")
        tree_scroll = ttk.Scrollbar(tree_box, orient="vertical", command=self.tree.yview)
        tree_scroll.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=tree_scroll.set)
        self.tree.bind("<<TreeviewSelect>>", self._on_tree_select)
        self.tree.bind("<Button-3>", self._on_tree_menu)

        bottom = ttk.Frame(self.sidebar)
        bottom.grid(row=2, column=0, sticky="ew", pady=(t.pad_small, 0))
        bottom.columnconfigure(0, weight=1)
        self.connect_btn = ttk.Button(bottom, text="Подключить ИИ", style="Ghost.TButton",
                                      command=self.open_connect)
        self.connect_btn.grid(row=0, column=0, sticky="ew")
        self.beside_btn = ttk.Button(bottom, text=self._beside_text(), style="Ghost.TButton",
                                     command=self.place_beside)
        self.beside_btn.grid(row=2, column=0, sticky="ew")
        self._buttons.extend([self.connect_btn, self.beside_btn])
        pill_row = ttk.Frame(bottom)
        pill_row.grid(row=3, column=0, sticky="ew", pady=(t.pad_small, 0))
        pill_row.columnconfigure(0, weight=1)
        pill, check = self.build_kompas_pill(pill_row)
        pill.grid(row=0, column=0, sticky="w")
        if check is not None:
            check.grid(row=1, column=0, sticky="w", pady=(t.px(4), 0))

        # --- центр
        self.center = ttk.Frame(page, padding=(t.pad_small, t.pad))
        self.center.grid(row=0, column=1, sticky="nsew")
        self.center.columnconfigure(0, weight=1)
        self.center.rowconfigure(1, weight=1)

        self.header = ttk.Frame(self.center)
        self.header.grid(row=0, column=0, sticky="ew")
        self.header.columnconfigure(1, weight=1)

        # компактная «гамбургер»-кнопка: заголовок идёт сразу за ней
        self.hamburger = ttk.Button(self.header, text="☰", style="Ghost.TButton", width=3,
                                    padding=t.px(2), command=self._show_menu)
        self.hamburger.grid(row=0, column=0, sticky="w")

        self.title_var = tk.StringVar(value="Новый диалог")
        self.title_label = ttk.Label(self.header, textvariable=self.title_var,
                                     style="Heading.TLabel")
        self.title_label.grid(row=0, column=1, sticky="w", padx=(t.px(4), t.pad_small))

        # селектор модели живёт в своём фрейме: раскладка переносит фрейм целиком
        self.model_frame = ttk.Frame(self.header)
        self.model_frame.grid(row=0, column=2, sticky="e")
        self.model_frame.columnconfigure(0, weight=1)
        self._model_var = tk.StringVar()
        self.model_box = ttk.Combobox(self.model_frame, textvariable=self._model_var,
                                      state="readonly", width=30)
        self.model_box.grid(row=0, column=0, sticky="ew")
        self.model_box.bind("<<ComboboxSelected>>", self._on_model_selected)

        # Модель агента ACP: у Claude Code, Codex и Antigravity она отдельная (configOptions, категория model).
        self._acp_model_var = tk.StringVar()
        self.acp_model_box = ttk.Combobox(self.model_frame, textvariable=self._acp_model_var,
                                          state="readonly", width=16)
        self.acp_model_box.grid(row=0, column=1, sticky="e", padx=(t.px(4), 0))
        self.acp_model_box.bind("<<ComboboxSelected>>", self._on_acp_model_selected)
        self.acp_model_note = ttk.Label(self.model_frame, text="модель выбирает агент",
                                        style="Small.Muted.TLabel")
        self.acp_model_note.grid(row=0, column=1, sticky="e", padx=(t.px(4), 0))
        self.acp_model_box.grid_remove()
        self.acp_model_note.grid_remove()

        # Шапка, вторая строка (A38): точка связи с КОМПАС, активный документ и расход/лимиты.
        self.status_row = ttk.Frame(self.header)
        self.status_row.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(t.px(4), 0))
        self.status_row.columnconfigure(1, weight=1)
        self.kompas_dot = tk.Label(self.status_row, text="●", font=("TkDefaultFont", 12, "bold"),
                                   foreground=p.muted, background=p.bg, cursor="hand2")
        self.kompas_dot.grid(row=0, column=0, sticky="w")
        self.kompas_dot.bind("<Button-1>", self._show_kompas_menu)
        self.doc_var = tk.StringVar(value="КОМПАС не подключён")
        self.doc_label = ttk.Label(self.status_row, textvariable=self.doc_var, style="Small.Muted.TLabel",
                                   anchor="w")
        self.doc_label.grid(row=0, column=1, sticky="w", padx=(t.px(6), t.pad_small))
        self.refresh_btn = ttk.Button(self.status_row, text="Обновить", style="Ghost.TButton",
                                      command=self.check_kompas)
        self.refresh_btn.grid(row=0, column=2, sticky="w")
        self._buttons.append(self.refresh_btn)
        self._usage_var = tk.StringVar(value="")
        self.usage_label = ttk.Label(self.status_row, textvariable=self._usage_var,
                                     style="Small.Muted.TLabel", anchor="e", justify="right")
        self.usage_label.grid(row=0, column=3, sticky="e", padx=(t.pad_small, 0))

        self.transcript_card = ttk.Frame(self.center, style="Card.TFrame")
        self.transcript_card.grid(row=1, column=0, sticky="nsew", pady=(t.pad_small, 0))
        self.transcript_card.columnconfigure(0, weight=1)
        self.transcript_card.rowconfigure(0, weight=1)
        self.text = tk.Text(self.transcript_card, wrap="word", height=5, width=2, relief="flat",
                            borderwidth=0, highlightthickness=0, background=p.surface,
                            foreground=p.text, insertbackground=p.text,
                            selectbackground=p.accent_soft, selectforeground=p.text,
                            padx=t.px(8), pady=t.px(8), state="disabled", cursor="arrow",
                            font=tkfont.nametofont("TkTextFont"))
        self.text.grid(row=0, column=0, sticky="nsew")
        self.text_sb = ttk.Scrollbar(self.transcript_card, orient="vertical",
                                     command=self.text.yview)
        self.text_sb.grid(row=0, column=1, sticky="ns")
        self.text.configure(yscrollcommand=self.text_sb.set)

        self._build_start_card()

        self.input_card = ttk.Frame(self.center, style="Card.TFrame", padding=t.pad_small)
        self.input_card.grid(row=2, column=0, sticky="ew", pady=(t.pad_small, 0))
        self.input_card.columnconfigure(0, weight=0)
        self.input_card.columnconfigure(1, weight=1)

        # строка «Выделено: …» над запросом (A27): обновляется вместе с проверкой КОМПАС.
        self.selection_var = tk.StringVar(value="")
        self.selection_label = ttk.Label(self.input_card, textvariable=self.selection_var,
                                         style="Card.Small.Muted.TLabel", anchor="w")
        self.selection_label.grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, t.px(2)))
        self.selection_label.grid_remove()   # видна только когда КОМПАС подключён и что-то выделено

        # «+» слева от поля: контекст вложения/знания/набросок (A38). Пока только то, что уже есть: «Прикрепить файл».
        self.plus_btn = ttk.Button(self.input_card, text="＋", style="Card.Ghost.TButton", width=3,
                                   padding=t.px(2), command=self._show_plus_menu)
        self.plus_btn.grid(row=1, column=0, sticky="w", padx=(0, t.px(4)))

        self.input = tk.Text(self.input_card, height=3, width=2, wrap="word", relief="flat",
                             borderwidth=0, background=p.surface, foreground=p.text,
                             insertbackground=p.text, highlightthickness=1,
                             highlightbackground=p.border, highlightcolor=p.accent,
                             padx=t.px(8), pady=t.px(6),
                             font=tkfont.nametofont("TkTextFont"), undo=True)
        self.input.grid(row=1, column=1, sticky="ew")
        self.input.bind("<Return>", self._on_return)
        self.input.bind("<Shift-Return>", self._on_shift_return)
        self.input.bind("<KeyPress>", self._on_input_keypress, add="+")
        self.input.bind("<KeyRelease>", self._on_input_key, add="+")
        self.input.bind("<FocusIn>", self._on_input_focus_in, add="+")
        self.input.bind("<FocusOut>", self._on_input_focus_out, add="+")

        # вложения (A17): миниатюры под полем ввода, Ctrl+V с картинкой, перетаскивание
        self.attachments = AttachmentStrip(self, self.input_card)
        self.attachments.on_change = self._update_send_state
        self.attachments.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(t.pad_small, 0))
        self.input.bind("<Control-KeyPress>", self.attachments.on_ctrl_key, add="+")

        input_buttons = ttk.Frame(self.input_card, style="CardInner.TFrame")
        input_buttons.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(t.pad_small, 0))
        input_buttons.columnconfigure(0, weight=1)
        self.hint = ttk.Label(input_buttons, text=HINT, style="Card.Small.Muted.TLabel",
                              wraplength=t.px(420))
        self.hint.grid(row=0, column=0, sticky="w")
        self.send_btn = ttk.Button(input_buttons, text="Отправить",
                                   style="Card.Primary.TButton", command=self._on_send,
                                   state="disabled")
        self.send_btn.grid(row=0, column=1, sticky="e")

        # --- правая панель: расход
        self.info = ttk.Frame(page, style="Card.TFrame", padding=t.pad)
        self.info.grid(row=0, column=2, sticky="nsew")
        self.info.columnconfigure(0, weight=1)
        self.info.rowconfigure(8, weight=1)
        ttk.Label(self.info, text="Расход", style="Card.Heading.TLabel").grid(
            row=0, column=0, sticky="w")
        self._ctx_var = tk.StringVar(value="")
        self.ctx_bar = ttk.Progressbar(self.info, style="Card.Horizontal.TProgressbar",
                                       mode="determinate", maximum=100)
        self.ctx_bar.grid(row=1, column=0, sticky="ew", pady=(t.px(6), t.px(4)))
        ttk.Label(self.info, textvariable=self._ctx_var, style="Card.Small.Muted.TLabel",
                  wraplength=t.px(228), justify="left").grid(row=2, column=0, sticky="w")
        self._dialog_var = tk.StringVar(value="")
        ttk.Label(self.info, textvariable=self._dialog_var, style="Card.Small.Muted.TLabel",
                  wraplength=t.px(228), justify="left").grid(row=3, column=0, sticky="w",
                                                             pady=(t.px(4), 0))
        self._cost_var = tk.StringVar(value="")
        ttk.Label(self.info, textvariable=self._cost_var, style="Card.Small.Muted.TLabel",
                  wraplength=t.px(228), justify="left").grid(row=4, column=0, sticky="w")
        self._limits_var = tk.StringVar(value="")
        ttk.Label(self.info, textvariable=self._limits_var, style="Card.Small.Muted.TLabel",
                  wraplength=t.px(228), justify="left").grid(row=5, column=0, sticky="w",
                                                             pady=(t.px(4), 0))
        # строка баланса нужна только провайдеру с методом account() — см. _update_account_row
        self.account_row = ttk.Frame(self.info, style="CardInner.TFrame")
        self.account_row.grid(row=6, column=0, sticky="ew", pady=(t.px(6), 0))
        self.account_row.columnconfigure(0, weight=1)
        self._account_var = tk.StringVar(value="Баланс счёта")
        ttk.Label(self.account_row, textvariable=self._account_var,
                  style="Card.Small.Muted.TLabel", wraplength=t.px(160),
                  justify="left").grid(row=0, column=0, sticky="w")
        self.account_btn = ttk.Button(self.account_row, text="Обновить",
                                      style="Card.Ghost.TButton",
                                      command=self._refresh_account)
        self.account_btn.grid(row=0, column=1, sticky="e")
        self._steps_var = tk.StringVar(value="Шагов в ответе: 0")
        ttk.Label(self.info, textvariable=self._steps_var, style="Card.Small.Muted.TLabel").grid(
            row=7, column=0, sticky="w", pady=(t.px(6), 0))

        # --- нижняя строка состояния
        self._status_var = tk.StringVar(value="Готово")
        self.status_label = ttk.Label(page, textvariable=self._status_var,
                                      style="Small.Muted.TLabel", padding=(t.pad, 2))
        self.status_label.grid(row=1, column=0, columnspan=3, sticky="ew")

    def _build_start_card(self) -> None:
        """Стартовый экран нового диалога (A38): значок мода, «Что построим?», подсказка и примеры-кнопки."""
        t, p = self.theme, self.theme.palette
        self.start_card = ttk.Frame(self.center, style="Card.TFrame", padding=t.pad)
        self.start_card.columnconfigure(0, weight=1)
        self.start_card.rowconfigure(0, weight=1)
        self.start_card.rowconfigure(6, weight=1)

        choice = mod_icon.choose_for_context(self.ctx)
        photo = self.icon_photo(choice, 56)
        icon = tk.Label(self.start_card, background=p.surface, borderwidth=0)
        if photo is not None:
            icon.configure(image=photo)
        icon.grid(row=1, column=0, pady=(0, t.pad_small))
        self.start_icon = icon

        tk.Label(self.start_card, text=START_TITLE, background=p.surface, foreground=p.text,
                 font=t.font_title).grid(row=2, column=0, pady=(0, t.pad_small))
        ttk.Label(self.start_card, text=START_HINT, style="Card.Muted.TLabel",
                  wraplength=t.px(380), justify="center").grid(row=3, column=0, pady=(0, t.pad))

        self.examples_frame = ttk.Frame(self.start_card, style="CardInner.TFrame")
        self.examples_frame.grid(row=4, column=0)
        for index, example in enumerate(EXAMPLES):
            ttk.Button(self.examples_frame, text=example, style="Card.TButton",
                       command=lambda text=example: self._use_example(text)).grid(
                row=index, column=0, sticky="ew", padx=t.px(4), pady=t.px(2))

        self.start_connect_btn = ttk.Button(self.start_card, text="Подключить ИИ",
                                            style="Card.Primary.TButton", command=self.open_connect)
        self.start_connect_btn.grid(row=5, column=0, pady=(0, t.pad))

    def _show_start_screen(self) -> None:
        """Показать стартовый экран вместо переписки (пустой диалог); примеры или кнопка подключения."""
        t = self.theme
        self._show_start = True
        self.render.clear()
        if self._ready():
            self.start_connect_btn.grid_remove()
            self.examples_frame.grid()
        else:
            self.examples_frame.grid_remove()
            self.start_connect_btn.grid()
        try:
            self.transcript_card.grid_remove()
            self.start_card.grid(row=1, column=0, sticky="nsew", pady=(t.pad_small, 0))
        except tk.TclError:
            pass

    def _hide_start_screen(self) -> None:
        """Скрыть стартовый экран и вернуть переписку (первое сообщение в диалоге)."""
        t = self.theme
        self._show_start = False
        try:
            self.start_card.grid_remove()
            self.transcript_card.grid(row=1, column=0, sticky="nsew", pady=(t.pad_small, 0))
        except tk.TclError:
            pass

    def _use_example(self, text: str) -> None:
        """Кнопка-пример: заполняет строку запроса (человек правит и отправляет сам)."""
        self._fill_input(text)
        try:
            self.input.focus_set()
        except tk.TclError:
            pass

    def _show_plus_menu(self) -> None:
        """Меню «+» у строки запроса (A38, A27): способы добавить контекст к заданию.

        Точка расширения: сюда добавятся «Знания» (A35), «Набросок» (A37) и «Автоматизация» (A34), когда их
        инструменты будут построены — сейчас пунктов для них нет.
        """
        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(label="Прикрепить файл", command=self.attachments.choose)
        menu.add_command(label="Приложить выделенное", command=self._append_selection)
        try:
            x = self.plus_btn.winfo_rootx()
            y = self.plus_btn.winfo_rooty() + self.plus_btn.winfo_height()
            menu.tk_popup(x, y)
        finally:
            try:
                menu.grab_release()
            except tk.TclError:
                pass

    def _append_selection(self) -> None:
        """«Приложить выделенное»: прочитать выделение в активном 3D-документе и добавить его описание в задание."""
        def read(ctx) -> None:
            try:
                from mkga.core.selection import read_selection
                k = ctx.kompas()
                doc = k.active_document
                if doc is None:
                    self.post("acp_note", "Нет активного документа: откройте деталь или сборку.")
                    return
                items = read_selection(k, doc)
            except Exception as exc:  # noqa: BLE001 - без КОМПАСа/не 3D: честное сообщение
                self.post("acp_note", f"Выделение недоступно: {exc}")
                return
            if not items:
                self.post("acp_note", "Ничего не выделено: выделите объект в активном документе.")
                return
            from mkga.mcp.read_tools import describe_selection
            self.post("append_selection", describe_selection(items))

        self.run_in_background(read, "Чтение выделения")

    def _on_append_selection(self, text: str) -> None:
        """Событие из рабочего потока: добавить описание выделения к тексту задания (A27)."""
        existing = self._input_text().strip()
        value = f"{existing}\n{text}" if existing else str(text)
        self._fill_input(value)
        try:
            self.input.focus_set()
        except tk.TclError:
            pass

    def _beside_text(self) -> str:
        return "Рядом с КОМПАС" if os.name == "nt" else "Доступно только в Windows"

    # ------------------------------------------------------------------ размеры и раскладка

    def fit_min_size(self) -> None:
        """Не даём широкой раскладке раздуть минимальный размер окна."""
        if self.embedded:
            return
        self.root.minsize(self.theme.px(360), self.theme.px(480))

    def _on_root_configure(self, event) -> None:
        if event.widget is not self.root:
            return
        width = int(event.width)
        if width <= 1:
            return
        wide = width >= self.theme.px(900)
        if self._wide is None or wide != self._wide:
            self._apply_layout(width)
            return
        if self._resize_after is not None:
            try:
                self.root.after_cancel(self._resize_after)
            except tk.TclError:
                pass
        self._resize_after = self.root.after(
            80, lambda: self._apply_layout(self.root.winfo_width()))

    def _apply_layout(self, width: int) -> None:
        t = self.theme
        self._resize_after = None
        if width <= 1:
            width = t.px(DEFAULT_W)
        wide = width >= t.px(900)
        self._wide = wide

        if wide:
            self.page.columnconfigure(0, minsize=t.px(240))
            self.sidebar.grid(row=0, column=0, sticky="nsew")
        else:
            self.page.columnconfigure(0, minsize=0)
            self.sidebar.grid_remove()

        show_info = bool(wide and width >= t.px(1250) and self._show_usage())
        if show_info:
            self.page.columnconfigure(2, minsize=t.px(260))
            self.info.grid(row=0, column=2, sticky="nsew")
        else:
            self.page.columnconfigure(2, minsize=0)
            self.info.grid_remove()

        if wide:
            self.hamburger.grid_remove()
            self.hint.grid()
        else:
            self.hamburger.grid(row=0, column=0, sticky="w")
            self.hint.grid_remove()

        narrow = not wide
        selector_below = bool(narrow and width < t.px(SELECTOR_BELOW_W))
        try:
            if selector_below:
                self.model_box.configure(width=20)
                self.model_frame.grid(row=2, column=0, columnspan=3, sticky="ew",
                                      pady=(t.px(4), 0))
            else:
                self.model_box.configure(width=30 if wide else 22)
                self.model_frame.grid(row=0, column=2, columnspan=1, sticky="e", pady=0)
            self.acp_model_box.configure(width=14 if selector_below else (16 if wide else 12))
        except tk.TclError:
            pass

        self._update_title()
        self._update_usage()

    def _show_usage(self) -> bool:
        return bool(self._provider is not None and getattr(self._provider, "show_usage", True))

    # ------------------------------------------------------------------ провайдер и модель

    def _refresh_models(self) -> None:
        self._model_map = {}
        values: list[str] = []
        hidden = account_ui.hidden_agents(self.ctx)          # «Убрать из MKGA» (A15)
        for spec in acp.AGENTS:
            # агент в списке, только если он установлен (или уже выбран): неготовое не предлагаем
            selected = bool(self._acp_spec and self._acp_spec.id == spec.id)
            if (acp.resolve_command(spec) is None or spec.id in hidden) and not selected:
                continue
            self._model_map[label_of(spec)] = ("acp", spec)
            values.append(label_of(spec))
        for provider in self.config.providers:
            models = list(provider.models)
            if provider.model and provider.model not in models:
                models.insert(0, provider.model)
            if not models:
                models = [""]
            for model in models:
                label = f"{provider.name} · {model}" if model else provider.name
                self._model_map[label] = (provider, model)
                values.append(label)
        self._model_map[CONNECT_LABEL] = ("connect", None)
        values.append(CONNECT_LABEL)
        self.model_box.configure(values=values)
        if self._acp_spec is not None:
            self._provider = None
            self._model = ""
            self._model_var.set(label_of(self._acp_spec))
            self._refresh_acp_model_box()
            return
        provider = self._provider if self._provider is not None else self.config.active_provider()
        if provider is None or self.config.get(provider.name) is None:
            self._provider = None
            self._model = ""
            self._model_var.set(CONNECT_LABEL)      # ничего не подключено: список сам предлагает подключить
            self._refresh_acp_model_box()
            return
        model = self._model or provider.model
        label = f"{provider.name} · {model}" if model else provider.name
        if label not in self._model_map:
            self._model_map[label] = (provider, model)
            values.insert(len(values) - 1, label)
            self.model_box.configure(values=values)
        self._provider = provider
        self._model = model
        self._model_var.set(label)
        self._refresh_acp_model_box()

    def _on_model_selected(self, _event=None) -> None:
        pair = self._model_map.get(self._model_var.get())
        if pair is None:
            return
        provider, model = pair
        if provider == "connect":
            self._model_var.set(self._current_label() or CONNECT_LABEL)
            self.open_connect()
            return
        if provider == "acp":
            self._select_acp(model)
            return
        if self._acp_spec is not None:
            self.acp.session_allow.clear()
        self._acp_spec = None
        self._remember_acp("")
        self._acp_config_options = []
        self._acp_model_name = ""
        self._provider = provider
        self._model = model or provider.model
        if self.conversation is not None:
            self.conversation.provider = provider.name
            self.conversation.model = self._model
        if self.config.active != provider.name:
            self.config.active = provider.name
            try:
                self.config.save()
            except ai_config.ConfigError as exc:
                self.log(f"Настройки не сохранены: {exc}", tag="error")
        self._refresh_acp_model_box()
        self._update_title()
        self._update_usage()

    def _current_label(self) -> str:
        if self._acp_spec is not None:
            return label_of(self._acp_spec)
        if self._provider is not None:
            model = self._model or self._provider.model
            return f"{self._provider.name} · {model}" if model else self._provider.name
        return ""

    def _saved_acp_model(self, spec: acp.AgentSpec) -> str:
        return acp_ui.load_saved_model(self.ctx, spec.id)

    def _acp_model_option(self) -> dict | None:
        for option in self._acp_config_options:
            if isinstance(option, dict) and option.get("category") == "model":
                return option
        return None

    def _current_acp_model_name(self) -> str:
        if self._acp_spec is None:
            return ""
        if self._acp_model_name:
            return self._acp_model_name
        return acp_ui.load_saved_model(self.ctx, self._acp_spec.id)

    def _on_acp_models(self, payload: dict) -> None:
        """Агент при запуске сообщил свои configOptions (в главном потоке)."""
        spec = payload.get("spec") if isinstance(payload, dict) else None
        if self._acp_spec is None or not isinstance(spec, acp.AgentSpec) \
                or spec.id != self._acp_spec.id:
            return
        options = payload.get("options")
        self._acp_config_options = [option for option in options if isinstance(option, dict)] \
            if isinstance(options, list) else []
        self._refresh_acp_model_box()

    def _refresh_acp_model_box(self) -> None:
        """Список моделей работающего агента: скрыт для провайдера, подпись, если моделей агент не дал."""
        box = getattr(self, "acp_model_box", None)
        if box is None:
            return
        if self._acp_spec is None:
            box.grid_remove()
            self.acp_model_note.grid_remove()
            self._acp_model_name = ""
            return
        option = self._acp_model_option()
        choices = acp_ui.model_values(option)
        if not choices:
            box.grid_remove()
            self.acp_model_note.configure(text="модель выбирает агент")
            self.acp_model_note.grid()
            if not self._acp_model_name:
                self._acp_model_name = acp_ui.load_saved_model(self.ctx, self._acp_spec.id)
            self._update_title()
            return
        self.acp_model_note.grid_remove()
        box.grid()
        self._acp_model_names = {}
        labels: list[str] = []
        for value, name in choices:
            label = name
            if label in self._acp_model_names and self._acp_model_names[label] != value:
                label = f"{name} ({value})"
            self._acp_model_names[label] = value
            labels.append(label)
        box.configure(values=labels)
        saved = acp_ui.load_saved_model(self.ctx, self._acp_spec.id)
        values = {value for value, _name in choices}
        current = saved if saved in values else str(option.get("currentValue") or "")
        selected = next((label for label, value in self._acp_model_names.items() if value == current),
                        labels[0])
        self._acp_model_var.set(selected)
        self._acp_model_name = selected
        self._update_title()

    def _on_acp_model_selected(self, _event=None) -> None:
        """Выбор запоминается; агент получит его при следующем запуске (session/new)."""
        if self._acp_spec is None:
            return
        label = self._acp_model_var.get()
        value = self._acp_model_names.get(label)
        if value is None:
            return
        self._acp_model_name = label
        try:
            acp_ui.save_model(self.ctx, self._acp_spec.id, value)
        except Exception as exc:  # noqa: BLE001 - настройка не критична
            self.log(f"Модель не сохранена: {exc}", tag="error")
        self._update_title()
        self.set_status(f"{self._acp_spec.title} · {label}: применится при следующем запуске агента")

    def _select_acp(self, spec: acp.AgentSpec) -> None:
        """Выбран Claude Code, Codex или Antigravity: провайдер и расход токенов не нужны (вход в самом агенте)."""
        changed = self._acp_spec is None or self._acp_spec.id != spec.id
        if self._acp_spec is not None and self._acp_spec.id != spec.id:
            self.acp.close_session_only()
        if changed:
            self._acp_config_options = []
            self._acp_model_name = ""
        self._acp_spec = spec
        self._provider = None
        self._model = ""
        self._remember_acp(spec.id)
        if self.conversation is not None and not self.conversation.messages and not self._running:
            self._show_welcome()                 # был «Подключите ИИ»: теперь обычное приветствие
        if self.conversation is not None:
            self.conversation.provider = "acp:" + spec.id
            self.conversation.model = ""
        self._refresh_acp_model_box()
        self._apply_layout(self.root.winfo_width())

    def select_acp(self, spec: acp.AgentSpec) -> None:
        """Выбрать агента ACP из окна «По подписке» (тот же путь, что выбор в списке моделей)."""
        account_ui.set_hidden(self.ctx, spec.id, False)
        self._select_acp(spec)
        self._refresh_models()
        self._model_var.set(label_of(spec))
        self._refresh_acp_model_box()
        self._update_title()
        self.set_status(f"{spec.title}: пишите в чат")

    def _remember_acp(self, agent_id: str) -> None:
        try:
            self.ctx.settings.set("acp_agent", agent_id)
        except Exception:  # noqa: BLE001 - настройка не критична
            pass

    def forget_acp(self, spec: acp.AgentSpec) -> None:
        """«Убрать из MKGA» (A15): агент остаётся установленным и с входом, но пропадает из списка над чатом."""
        account_ui.set_hidden(self.ctx, spec.id, True)
        if self._acp_spec is not None and self._acp_spec.id == spec.id:
            self.acp.close_session_only()
            self._acp_spec = None
            self._remember_acp("")
        self.on_providers_changed()

    def provider_removed(self, name: str) -> None:
        """Подключение удалено в «Подключить ИИ» (A15): модель пропадает из списка, открытые диалоги остаются."""
        if self._provider is not None and self._provider.name == name:
            self._provider = None
            self._model = ""
        self.on_providers_changed()

    def reset_agent_permissions(self) -> None:
        """Меню: «Сбросить разрешения агента» (A14), через сессию отката."""
        if self._running:
            self.set_status("Дождитесь ответа агента или нажмите «Стоп»")
            return
        text = account_ui.reset_permissions(self)
        if text:
            self.set_status(text)

    def on_providers_changed(self) -> None:
        self._refresh_models()
        self._update_usage()
        if self.conversation is not None and not self.conversation.messages and not self._running:
            self._show_start_screen()             # пустой диалог: убрать «Подключите ИИ», если уже подключено

    # ------------------------------------------------------------------ разговоры

    def new_conversation(self) -> None:
        if self._running:
            return
        provider = self._provider
        self.acp.close_session_only()
        try:
            self.conversation = self.history.new(
                provider=provider.name if provider else "",
                model=(self._model if provider else ""))
        except Exception:  # noqa: BLE001 - история не должна мешать новому диалогу
            self.conversation = ai_history.Conversation()
        self.render.clear()
        self._steps = 0
        self._limits = None
        self._update_title()
        self._update_usage()
        self._show_start_screen()
        try:
            selection = self.tree.selection()
            if selection:
                self.tree.selection_remove(*selection)
        except tk.TclError:
            pass

    def _ready(self) -> bool:
        """Есть, с кем говорить: выбран агент ACP или подключён провайдер."""
        return bool(self._acp_spec is not None or self.config.providers)

    def _show_welcome(self) -> None:
        """Пустой диалог: стартовый экран (примеры или кнопка «Подключить ИИ»)."""
        self._show_start_screen()

    def open_conversation(self, conv_id: str) -> None:
        if self._running:
            messagebox.showinfo("ИИ-агент",
                                "Агент ещё работает. Дождитесь ответа или нажмите «Стоп».",
                                parent=self.root)
            return
        try:
            conversation = self.history.load(conv_id)
        except ai_history.HistoryError as exc:
            self.set_status(str(exc))
            return
        self.conversation = conversation
        self.acp.close_session_only()
        self._steps = 0
        self._limits = None
        self.render.clear()
        if conversation.messages or conversation.plan:
            self._hide_start_screen()
            self.render.render_conversation(conversation.messages)
            if conversation.plan:
                self.render.add_plan(conversation.plan)
        else:
            self._show_start_screen()
        self._update_title()
        self._update_usage()

    def _refresh_list(self) -> None:
        try:
            self.tree.delete(*self.tree.get_children(""))
        except tk.TclError:
            return
        try:
            items = self.history.list()
        except Exception as exc:  # noqa: BLE001
            self.log(f"История недоступна: {exc}", tag="error")
            return
        current = self.conversation.id if self.conversation is not None else ""
        for info in items:
            try:
                self.tree.insert("", "end", iid=info.id,
                                 text=_shorten(info.title or "Без названия", 40))
            except tk.TclError:
                continue
            if info.id == current:
                try:
                    self.tree.selection_set(info.id)
                    self.tree.see(info.id)
                except tk.TclError:
                    pass

    def _on_tree_select(self, _event=None) -> None:
        selection = self.tree.selection()
        if not selection:
            return
        conv_id = selection[0]
        if self.conversation is not None and conv_id == self.conversation.id:
            return
        self.open_conversation(conv_id)

    def _on_tree_menu(self, event) -> None:
        row = self.tree.identify_row(event.y)
        if not row:
            return
        try:
            self.tree.selection_set(row)
        except tk.TclError:
            return
        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(label="Переименовать", command=lambda: self._rename(row))
        menu.add_command(label="Удалить", command=lambda: self._delete(row))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            try:
                menu.grab_release()
            except tk.TclError:
                pass

    def _title_of(self, conv_id: str) -> str:
        try:
            for info in self.history.list():
                if info.id == conv_id:
                    return info.title or ""
        except Exception:  # noqa: BLE001
            pass
        return ""

    def _rename(self, conv_id: str) -> None:
        if not conv_id:
            return
        title = simpledialog.askstring("Переименовать", "Название разговора:",
                                       initialvalue=self._title_of(conv_id), parent=self.root)
        if not title:
            return
        try:
            self.history.set_title(conv_id, title)
        except ai_history.HistoryError as exc:
            self.set_status(str(exc))
            return
        if self.conversation is not None and self.conversation.id == conv_id:
            self.conversation.title = " ".join(title.split())[:120]
            self._update_title()
        self._refresh_list()

    def _delete(self, conv_id: str) -> None:
        if not conv_id:
            return
        if not messagebox.askyesno("Удалить разговор",
                                   "Удалить разговор? Файл будет перемещён в корзину.",
                                   parent=self.root):
            return
        try:
            self.history.delete(conv_id)
        except Exception as exc:  # noqa: BLE001
            self.set_status(f"Не удалось удалить: {exc}")
            return
        if self.conversation is not None and self.conversation.id == conv_id:
            self.new_conversation()
        self._refresh_list()

    def _update_title(self) -> None:
        if self.conversation is None:
            base = "Новый диалог"
        else:
            base = self.conversation.title or "Новый диалог"
        title = base
        if self._wide is False:
            width = self.root.winfo_width()
            if width <= 1:
                width = self.theme.px(400)
            chars = max(10, int((width - self.theme.px(160)) / max(1, self.theme.px(8))))
            title = _shorten(base, chars)
        model = self._current_acp_model_name()
        if model:
            title = f"{title} · {model}"
        try:
            self.title_var.set(title)
        except tk.TclError:
            pass

    # ------------------------------------------------------------------ ввод

    def _input_text(self) -> str:
        try:
            raw = self.input.get("1.0", "end-1c")
        except tk.TclError:
            return ""
        if raw.startswith(PLACEHOLDER):
            raw = raw[len(PLACEHOLDER):]
        return raw

    def _show_placeholder(self) -> None:
        try:
            if self.root.focus_get() is self.input:
                return
            if self.input.get("1.0", "end-1c").strip():
                return
            self.input.delete("1.0", "end")
            self.input.insert("1.0", PLACEHOLDER, ("placeholder",))
            self.input.tag_configure("placeholder", foreground=self.theme.palette.muted)
            self._placeholder_on = True
        except (tk.TclError, KeyError):
            pass
        self._update_send_state()

    def _clear_input(self) -> None:
        try:
            self.input.delete("1.0", "end")
        except tk.TclError:
            pass
        self._placeholder_on = False

    def _on_input_keypress(self, _event=None) -> None:
        if self._placeholder_on:
            self._clear_input()

    def _on_input_key(self, event=None) -> None:
        self._update_send_state()
        if event is not None and event.keysym in ("Return", "Shift_L", "Shift_R"):
            return
        self._autosize_input()

    def _on_input_focus_in(self, _event=None) -> None:
        if self._placeholder_on:
            self._clear_input()
        self._update_send_state()

    def _on_input_focus_out(self, _event=None) -> None:
        try:
            if not self.input.get("1.0", "end-1c").strip():
                self._show_placeholder()
        except tk.TclError:
            pass
        self._update_send_state()

    def _on_return(self, event):
        if event.state & 0x0001:  # Shift: новая строка
            return None
        self._on_send()
        return "break"

    def _on_shift_return(self, _event=None):
        return None

    def _autosize_input(self) -> None:
        try:
            result = self.input.count("1.0", "end-1c", "displaylines", return_ints=True)
        except (tk.TclError, TypeError):
            return
        if isinstance(result, (tuple, list)):
            lines = int(result[0]) if result else 1
        elif result is None:
            lines = 1
        else:
            lines = int(result)
        lines = max(3, min(8, lines))
        try:
            if int(self.input.cget("height")) != lines:
                self.input.configure(height=lines)
        except (tk.TclError, ValueError):
            pass

    def _update_send_state(self) -> None:
        try:
            if self._running:
                self.send_btn.configure(text="Стоп", state="normal")
            else:
                has = bool(self._input_text().strip()) or bool(self.attachments.items)
                self.send_btn.configure(text="Отправить",
                                        state="normal" if has else "disabled")
        except tk.TclError:
            pass

    def _set_running(self, running: bool) -> None:
        self._running = bool(running)
        if running:
            self._steps = 0
            self._limits = None
        self._update_send_state()
        self._update_usage()

    # ------------------------------------------------------------------ отправка

    def _on_send(self) -> None:
        if self._running:
            self._cancel.set()
            self.set_status("Останавливаю…")
            return
        text = self._input_text().strip()
        if not text and not self.attachments.items:
            return
        if self._acp_spec is not None:
            self._send_acp(self._acp_spec, text)
            return
        provider = self._provider
        if provider is None:
            self.set_status("Сначала подключите ИИ")
            self.open_connect()
            return
        if not self._consent_ok(provider):
            return
        key = None
        try:
            key = self.keys.get(provider.name)
        except credentials.KeyStoreError as exc:
            self.render.add_error(str(exc), "auth")
            return
        if not key and self._needs_key(provider):
            self.render.add_system(
                f"Для «{provider.name}» не сохранён ключ. Откройте «Провайдеры…».")
            self.set_status("Нужен ключ API")
            self.open_providers()
            return
        try:
            client = self.client_factory(provider, key)
        except Exception as exc:  # noqa: BLE001 - ошибка клиента показывается в переписке
            self.render.add_error(str(exc), getattr(exc, "kind", "other"))
            return
        caps = ai_attachments.model_caps(provider, self._model or provider.model)
        if self.attachments.items:
            lines = ai_attachments.send_warnings(self.attachments.items, caps, self._model or provider.model)
            if lines and not self._confirm_attachments(lines):
                self.set_status("Отправка отменена, вложения остались")
                return
        blocks = self._store_attachments()
        if blocks is None:
            return

        self._clear_input()
        message = ai_attachments.user_message(text, blocks)
        self._hide_start_screen()
        self.render.add_user(text, attachments=blocks, message=message)
        self.render.scroll_to_end()
        self.conversation.messages.append(message)
        self.conversation.provider = provider.name
        self.conversation.model = self._model or provider.model
        self._steps = 0
        self._limits = None
        self._cancel = threading.Event()
        cancel = self._cancel
        self._set_running(True)
        self._turn_error = self._turn_cancelled = False

        messages = list(self.conversation.messages)
        model = self.conversation.model
        tools = self._get_tools()
        try:
            runner = self._build_runner()
        except Exception as exc:  # noqa: BLE001
            self.render.add_error(f"Инструменты недоступны: {exc}", "other")
            self._set_running(False)
            return

        read_attachment = getattr(self.history, "read_attachment", None)

        def work() -> None:
            nonlocal messages
            try:
                if read_attachment is not None:     # копии вложений -> картинки, PDF и текст для модели
                    messages = ai_attachments.expand_for_model(messages, read_attachment, caps)
                agent = chat_mod.Agent(client, tools, runner, model=model or None)
                added = agent.run(messages,
                                  on_event=lambda event: self.post("agent", event),
                                  cancel=cancel)
            except Exception as exc:  # noqa: BLE001 - окно не должно падать из-за агента
                self.post("agent", {"type": "error", "message": str(exc), "kind": "other"})
                self.post("agent", {"type": "done"})
                added = []
            self.post("agent_finished", added)

        threading.Thread(target=work, daemon=True, name="mkga-agent").start()

    def _send_acp(self, spec: acp.AgentSpec, text: str) -> None:
        """Ход Claude Code / Codex / Antigravity по ACP: агент свой, MKGA только показывает переписку."""
        blocks = self._store_attachments()
        if blocks is None:
            return
        self._clear_input()
        message = ai_attachments.user_message(text, blocks)
        self._hide_start_screen()
        self.render.add_user(text, attachments=blocks, message=message)
        self.render.scroll_to_end()
        history = list(self.conversation.messages)
        self.conversation.messages.append(message)
        self.conversation.provider = "acp:" + spec.id
        self.conversation.model = ""
        conv_id = self.conversation.id
        self._cancel = threading.Event()
        cancel = self._cancel
        self._set_running(True)
        self._turn_error = self._turn_cancelled = False
        self.acp.problem_shown = False
        model = self._current_acp_model_name()
        self.set_status(f"{spec.title}{' · ' + model if model else ''} работает…")
        bridge = self.acp

        def work() -> None:
            try:
                added = bridge.turn(spec, conv_id, history, text, cancel, attachments=blocks)
            except Exception as exc:  # noqa: BLE001 - окно не должно падать из-за агента
                self.post("agent", {"type": "error", "message": str(exc), "kind": "other"})
                self.post("agent", {"type": "done"})
                added = []
            self.post("agent_finished", added)

        threading.Thread(target=work, daemon=True, name="mkga-acp").start()

    def _store_attachments(self) -> list[dict] | None:
        """Копии вложений в папку диалога (A17). None: не удалось, вложения остаются в полосе, ничего не отправлено."""
        items = list(self.attachments.items)
        if not items:
            return []
        blocks: list[dict] = []
        for item in items:
            try:
                file = self.history.add_attachment(self.conversation.id, item.name, item.data)
            except (ai_history.HistoryError, AttributeError) as exc:
                self.render.add_error(f"Вложение «{item.name}» не сохранено: {exc}", "other")
                self.set_status("Вложения не сохранены, сообщение не отправлено")
                return None
            blocks.append(item.block(file))
        self.attachments.take()
        return blocks

    def _confirm_attachments(self, lines: list[str]) -> bool:
        """Честное предупреждение до отправки: что модель не примет. True: отправить (без того, что не примет)."""
        try:
            return bool(messagebox.askyesno(
                "ИИ-агент: вложения", "\n\n".join(lines) + "\n\nОтправить сообщение?", parent=self.root))
        except tk.TclError:
            return False

    def copy_text(self, text: str) -> None:
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
            self.set_status("Скопировано")
        except tk.TclError:
            pass

    def render_note(self, text: str) -> None:
        # Системная строка не должна исчезнуть при следующем flush_stream (A22: авто-разрешение чтения).
        if self._acp_spec is not None:
            self.render.flush_stream()
        self.render.add_system(str(text or ""))

    # ------------------------------------------------------------------ уведомления (A21)

    def notify_event(self, kind, detail="") -> None:
        """Уведомить о событии, если окно не активно и настройка это разрешает."""
        if not should_notify(kind, self.notify_settings, self.notifier.is_active()):
            return
        title, text = message_for(kind, detail)
        self.notifier.sound = self.notify_settings.sound
        self.notifier.notify(title, text, self._reveal_from_notification)

    def _reveal_from_notification(self) -> None:
        """Щелчок по уведомлению: поднять окно и показать карточку разрешения или конец ответа."""
        try:
            self.root.deiconify()
            self.root.lift()
            self.root.focus_force()
        except tk.TclError:
            return
        for card in reversed(getattr(self.acp, "_cards", [])):
            if not getattr(card, "done", True):
                self.render.scroll_to_card(card)
                return
        self.render.scroll_to_end()

    def _set_notify_option(self, field, value) -> None:
        setattr(self.notify_settings, field, bool(value))
        self.notifier.sound = self.notify_settings.sound
        try:
            self.ctx.settings.set("notify", self.notify_settings.to_dict())
        except Exception as exc:  # noqa: BLE001
            self.log(f"Настройки уведомлений не сохранены: {exc}", tag="error")

    # ------------------------------------------------------------------ открытие созданного (A23)

    def _path_link_dirs(self) -> list:
        """Папки, в которых путь к документу в ответе агента становится ссылкой."""
        folders = []
        project = getattr(self, "project_dir", None)
        if project:
            folders.append(project)
        try:
            from mkga.mcp.tools import default_output_dir
            folders.append(default_output_dir())
        except Exception:  # noqa: BLE001 - без MCP остаётся рабочая папка агента
            pass
        if self._acp_spec is not None:
            folders.append(acp_ui.work_dir(self._acp_spec))
        return folders

    def open_created_path(self, path) -> None:
        """Открыть созданный документ в КОМПАС: COM вызывается только в рабочем потоке окна."""
        def work():
            try:
                message = result_card_mod.open_in_kompas(self.ctx.kompas(), path)
            except Exception as exc:  # noqa: BLE001 - сообщение показывается в переписке
                message = f"Не удалось открыть в КОМПАС: {exc}"
            finally:
                # подключение принадлежит потоку ComWorker: не оставлять его в ctx для других потоков окна
                self.ctx.reset_kompas()
            self.post("acp_note", message)

        self._worker().submit(work)

    def _consent_ok(self, provider) -> bool:
        if not ai_config.needs_consent(provider):
            return True
        address = ai_config.consent_address(provider)
        state = ai_config.consent_state(address)
        if state is None:
            try:
                allowed = ask_consent(self.root, provider, self._preset(provider))
            except Exception:  # noqa: BLE001 - не показали окно, значит не разрешаем
                allowed = False
            try:
                ai_config.set_consent(address, allowed)
            except ai_config.ConfigError as exc:
                self.log(f"Согласие не сохранено: {exc}", tag="error")
            state = allowed
        if state:
            return True
        self.render.add_system(
            "Отправка этому провайдеру запрещена (Провайдеры… чтобы изменить)")
        return False

    def _preset(self, provider) -> dict | None:
        preset_id = getattr(provider, "preset", "") or ""
        if not preset_id:
            return None
        try:
            for preset in ai_config.load_presets():
                if preset.get("id") == preset_id:
                    return preset
        except ai_config.ConfigError:
            return None
        return None

    def _preset_has_account(self, provider) -> bool:
        """Умеет ли провайдер отдавать баланс (поле account в описании пресета)."""
        preset = self._preset(provider)
        return bool(preset is not None and preset.get("account") is not None)

    def _needs_key(self, provider) -> bool:
        preset = self._preset(provider)
        if preset is not None:
            return bool(preset.get("needs_key"))
        return not ai_config.is_local(provider.base_url)

    # ------------------------------------------------------------------ инструменты

    def _get_tools(self):
        if self._tools_cache is not None:
            return self._tools_cache
        try:
            from mkga.mcp.tools import all_tools, window_tools
            self._tools_cache = list(all_tools()) + list(window_tools())
        except Exception as exc:  # noqa: BLE001 - без инструментов чат тоже работает
            self.log(f"Инструменты недоступны: {exc}", tag="error")
            self._tools_cache = []
        return self._tools_cache

    def _kompas_getter(self):
        holder: dict = {}

        def get():
            if "value" not in holder:
                connect = getattr(self.ctx, "connect", None)
                if connect is not None:
                    holder["value"] = connect()
                else:
                    from mkga.core.kompas import connect as kompas_connect
                    holder["value"] = kompas_connect()
            return holder["value"]

        return get

    def _tool_env(self):
        from mkga.mcp import confirm
        from mkga.mcp import tools as tools_module

        kwargs = {
            "source": "chat",
            "confirm": confirm.request_confirmation,
            "kompas": self._kompas_getter(),
        }
        env_class = tools_module.ToolEnv
        try:
            return env_class(**kwargs)
        except TypeError:
            import dataclasses

            if dataclasses.is_dataclass(env_class):
                names = {field.name for field in dataclasses.fields(env_class)}
                return env_class(**{key: value for key, value in kwargs.items() if key in names})
            raise

    def _worker(self):
        if self._com_worker is not None:
            return self._com_worker
        try:
            from mkga.mcp.worker import ComWorker
            self._com_worker = ComWorker()
        except Exception as exc:  # noqa: BLE001 - COM доступен только в Windows
            self.log(f"Рабочий поток КОМПАСа недоступен: {exc}", tag="muted")
            self._com_worker = _DirectWorker()
        return self._com_worker

    def _build_runner(self):
        env = None
        try:
            env = self._tool_env()
        except Exception as exc:  # noqa: BLE001
            self.log(f"Окружение инструментов: {exc}", tag="error")
        if os.name != "nt" or self._tools_custom:
            tools = self._get_tools()

            def run_direct(name: str, arguments: dict):
                return chat_mod.call_tool(env, tools, name, arguments)

            return run_direct
        return chat_mod.tool_runner(env, self._get_tools(), self._worker())

    def _shutdown_worker(self) -> None:
        worker, self._com_worker = self._com_worker, None
        if worker is None:
            return
        try:
            worker.shutdown()
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ события агента

    def _on_log(self, text: str, tag: str = "") -> None:
        if tag == "error":
            self.render.add_error(str(text), "other")

    def _store_plan(self, entries) -> None:
        """Запомнить последний план в разговоре (A24): при открытии диалога он виден."""
        if self.conversation is not None:
            self.conversation.plan = [dict(entry) for entry in entries]

    def _apply_plan_arguments(self, arguments) -> None:
        """Инструмент plan_update (свой чат): список шагов -> тот же блок плана, что у ACP."""
        steps = arguments.get("steps") if isinstance(arguments, dict) else None
        entries = []
        if isinstance(steps, list):
            for step in steps:
                if not isinstance(step, dict) or not str(step.get("content") or "").strip():
                    continue
                entries.append({"content": str(step["content"]).strip(),
                                "status": step.get("status") or "pending",
                                "priority": ""})
        self._store_plan(entries)
        self.render.add_plan(entries)

    def _on_agent_event(self, event: dict) -> None:
        if not isinstance(event, dict):
            return
        kind = event.get("type")
        if self._acp_spec is not None and kind not in ("text", "thought", "usage", "step", "done", "mode"):
            # агент ACP перемежает текст с инструментами: пришедший текст оформляем до следующей строки
            self.render.flush_stream()
            if kind == "assistant":
                return
        if kind == "text":
            self.render.append_delta(str(event.get("delta") or ""))
        elif kind == "assistant":
            self.render.finish_assistant(event.get("message") or {})
        elif kind == "tool_start":
            name = str(event.get("name") or "")
            if name == "plan_update":
                self._apply_plan_arguments(event.get("arguments") or {})
            else:
                self.render.add_tool_start(str(event.get("id") or ""), name,
                                           event.get("arguments") or {})
        elif kind == "tool_result":
            name = str(event.get("name") or "")
            if name != "plan_update":
                self.render.add_tool_result(str(event.get("id") or ""), name,
                                            bool(event.get("is_error")),
                                            event.get("message") or {})
        elif kind == "usage":
            usage = event.get("usage")
            if usage is not None and self.conversation is not None:
                self.conversation.usage.add(usage)
                self.conversation.last_input_tokens = usage.input_tokens
            self._limits = event.get("limits")
            self._update_usage()
        elif kind == "step":
            self._steps = int(event.get("n") or 0)
            self._update_usage()
        elif kind == "error":
            self._turn_error = True
            self.notify_event("error", str(event.get("message") or "неизвестная ошибка"))
            self.render.add_error(str(event.get("message") or "неизвестная ошибка"),
                                  str(event.get("kind") or "other"))
        elif kind == "limit":
            # у своего цикла текст «достигнут предел шагов» приходит обычным ответом модели — второй раз в
            # переписке его не пишем; агент ACP присылает только событие
            self.set_status(str(event.get("message") or ""))
            if self._acp_spec is not None:
                self.render.add_system(str(event.get("message") or ""))
        elif kind == "cancelled":
            self._turn_cancelled = True
            self.acp.finish_cards("Отменено")
            self.render.add_system("Остановлено")
        elif kind == "thought":
            self.set_status("Агент думает…")
        elif kind == "plan":
            entries = [entry for entry in (event.get("entries") or []) if isinstance(entry, dict)]
            self._store_plan(entries)
            self.render.add_plan(entries)
        elif kind == "refusal":
            self.render.add_system(str(event.get("message") or "Агент отказался отвечать"))
        elif kind == "done":
            self.acp.finish_cards()

    def _on_agent_finished(self, added) -> None:
        if added and self.conversation is not None:
            self.conversation.messages.extend(added)
        if self.conversation is not None and not self.conversation.title:
            first = ""
            for message in self.conversation.messages:
                if isinstance(message, dict) and message.get("role") == "user":
                    first = msg_mod.message_text(message)
                    if first:
                        break
            title = ai_history.auto_title(first)
            if title:
                self.conversation.title = title
        self._set_running(False)
        if self._acp_spec is not None and not self.acp.problem_shown:
            model = self._current_acp_model_name()
            self.set_status(f"{self._acp_spec.title}{' · ' + model if model else ''}: готово")
        self._save_conversation()
        self._update_title()
        self._update_usage()
        if self._turn_error or self._turn_cancelled or (
                self._acp_spec is not None and self.acp.problem_shown):
            return
        last = ""
        for message in reversed(self.conversation.messages if self.conversation else []):
            if isinstance(message, dict) and message.get("role") == "assistant":
                last = msg_mod.message_text(message)
                break
        self.notify_event("question" if looks_like_question(last) else "finished", last)

    def _save_conversation(self) -> None:
        if self.conversation is None:
            return
        try:
            self.history.save(self.conversation)
        except ai_history.HistoryError as exc:
            self.set_status(f"Не удалось сохранить разговор: {exc}")
            self.render.add_system(f"Не удалось сохранить разговор: {exc}")
        self._refresh_list()

    # ------------------------------------------------------------------ расход и счёт

    def _update_usage(self) -> None:
        conversation = self.conversation
        usage = msg_mod.Usage() if conversation is None else conversation.usage
        last = 0 if conversation is None else conversation.last_input_tokens
        provider = self._provider
        window = getattr(provider, "context_window", None) if provider else None
        percent = 0
        if window:
            percent = max(0, min(100, int(round(last * 100.0 / window))))
        try:
            self.ctx_bar.configure(value=percent)
        except tk.TclError:
            pass
        if window:
            ctx_text = f"{_fmt(last)} из {_fmt(window)} токенов ({percent}%)"
        elif last:
            ctx_text = f"{_fmt(last)} токенов (окно контекста неизвестно)"
        else:
            ctx_text = "Контекст: нет данных"
        dialog_text = (f"За диалог: вход {_fmt(usage.input_tokens)}, "
                       f"выход {_fmt(usage.output_tokens)}")
        cost = _cost(provider, usage)
        cost_text = f"Стоимость ≈ {cost:.4f}" if cost is not None else ""
        limits_text = self._limits_text(self._limits)
        for var, text in ((self._ctx_var, ctx_text), (self._dialog_var, dialog_text),
                          (self._cost_var, cost_text), (self._limits_var, limits_text),
                          (self._steps_var, f"Шагов в ответе: {self._steps}")):
            try:
                var.set(text)
            except tk.TclError:
                pass
        bits: list[str] = []
        if window:
            bits.append(f"Контекст {percent}%")
        bits.append(f"{_fmt(usage.total)} ток.")
        if cost is not None:
            bits.append(f"{cost:.3f}")
        try:
            self._usage_var.set(" · ".join(bits))
        except tk.TclError:
            pass
        self._update_account_row()

    def _update_account_row(self) -> None:
        """Строку баланса показываем только провайдеру с методом account()."""
        visible = bool(self._show_usage() and self._preset_has_account(self._provider))
        try:
            if visible:
                self.account_row.grid()
            else:
                self.account_row.grid_remove()
        except tk.TclError:
            pass

    @staticmethod
    def _limits_text(limits) -> str:
        """Строки лимитов провайдера; если их нет — короткое пояснение."""
        if limits is None:
            return ""
        parts = _limit_lines(limits)
        if not parts:
            # Limits.known() is False: провайдер лимиты не сообщает
            return "Лимиты: провайдер их не сообщает"
        return "\n".join(parts)

    def _refresh_account(self) -> None:
        provider = self._provider
        if provider is None:
            self._account_var.set("Выберите провайдера")
            return
        if not getattr(provider, "show_usage", True):
            return
        if not self._preset_has_account(provider):
            return
        self._account_var.set("Баланс: запрос…")
        try:
            key = self.keys.get(provider.name)
        except credentials.KeyStoreError:
            key = None
        factory = self.client_factory

        def work() -> None:
            try:
                client = factory(provider, key)
                info = client.account()
                text = info.text if info is not None else None
                self.post("account", text)
            except Exception as exc:  # noqa: BLE001
                self.post("account_error", str(exc))

        threading.Thread(target=work, daemon=True, name="mkga-account").start()

    def _on_account(self, text) -> None:
        self._account_var.set(text or "Баланс: нет данных")

    def _on_account_error(self, text: str) -> None:
        self._account_var.set(f"Баланс: {text}")

    # ------------------------------------------------------------------ меню и КОМПАС

    def check_kompas(self) -> None:
        """Проверить КОМПАС и показать точку связи, версию и активный документ в шапке (не блокируя окно)."""
        def probe(ctx) -> None:
            k = ctx.kompas()
            edition = "учебная" if k.is_study else "домашняя" if k.is_home else "полная"
            doc = k.active_document
            version = ".".join(map(str, k.version))
            selection_text = ""
            if doc is not None:
                try:
                    from mkga.core.selection import read_selection, summary
                    items = read_selection(k, doc)
                    if items:
                        selection_text = summary(items)
                except Exception:  # noqa: BLE001 - не 3D/нет выделения: строки нет
                    selection_text = ""
            self.post("kompas", f"●  КОМПАС-3D v{version} ({edition})", "ok", k.version)
            self.post("kompas_link", {"connected": True, "version": version, "edition": edition,
                                      "document": doc.Name if doc else "", "selection": selection_text})
            ctx.log(f"Активный документ: {doc.Name}" if doc else "Активного документа нет", tag="muted")

        def failed(ctx) -> None:
            try:
                probe(ctx)
            except Exception:
                self.post("kompas", "●  КОМПАС не подключён", "error", None)
                self.post("kompas_link", {"connected": False, "version": "", "edition": "",
                                          "document": ""})
                raise

        self.run_in_background(failed, "Проверка КОМПАСа")

    def _on_kompas_link(self, payload: dict) -> None:
        """Событие «kompas_link» из рабочего потока: точка связи и документ в шапке."""
        if not isinstance(payload, dict):
            return
        connected = bool(payload.get("connected"))
        self._kompas_connected = connected
        self._kompas_version = str(payload.get("version") or "")
        self._kompas_edition = str(payload.get("edition") or "")
        try:
            self.kompas_dot.configure(
                foreground=self.theme.palette.ok if connected else self.theme.palette.muted)
        except tk.TclError:
            pass
        doc = str(payload.get("document") or "")
        try:
            self.doc_var.set(doc if doc else ("—" if connected else "КОМПАС не подключён"))
        except tk.TclError:
            pass
        selection = str(payload.get("selection") or "")
        try:
            if connected and selection:
                self.selection_var.set(selection)
                self.selection_label.grid()
            else:
                self.selection_var.set("")
                self.selection_label.grid_remove()
        except tk.TclError:
            pass

    def _agent_state_text(self) -> str:
        if self._acp_spec is not None:
            return f"Агент: {self._acp_spec.title}"
        if self._provider is not None:
            model = self._model or self._provider.model
            return f"Модель: {self._provider.name}" + (f" · {model}" if model else "")
        return "ИИ не подключён"

    def _show_kompas_menu(self, _event=None) -> None:
        """Клик по точке связи: версия КОМПАС, документ, состояние агента и «Переподключить»."""
        menu = tk.Menu(self.root, tearoff=0)
        if self._kompas_connected:
            menu.add_command(label=f"КОМПАС-3D v{self._kompas_version} ({self._kompas_edition})",
                             state="disabled")
        else:
            menu.add_command(label="КОМПАС не подключён", state="disabled")
        doc = self.doc_var.get()
        menu.add_command(label=f"Документ: {doc}" if doc and doc != "—" else "Активного документа нет",
                         state="disabled")
        menu.add_separator()
        menu.add_command(label=self._agent_state_text(), state="disabled")
        menu.add_separator()
        menu.add_command(label="Переподключить", command=self.check_kompas)
        try:
            x = self.kompas_dot.winfo_rootx()
            y = self.kompas_dot.winfo_rooty() + self.kompas_dot.winfo_height()
            menu.tk_popup(x, y)
        finally:
            try:
                menu.grab_release()
            except tk.TclError:
                pass

    def _fill_input(self, text: str) -> None:
        self._clear_input()
        try:
            self.input.insert("1.0", text)
        except tk.TclError:
            pass
        self._update_send_state()

    def _send_text(self, text: str) -> None:
        """Отправить текст, как если бы его набрали в строке (для «Повторить» и примеров-отправок)."""
        if self._running:
            return
        self._fill_input(text)
        self._on_send()

    def _last_user_text(self) -> str:
        for message in reversed(self.conversation.messages if self.conversation else []):
            if isinstance(message, dict) and message.get("role") == "user":
                return msg_mod.message_text(message).strip()
        return ""

    def _message_action(self, message, action: str) -> None:
        """Действие над сообщением (A38): Копировать / Повторить / Изменить и отправить."""
        if not isinstance(message, dict):
            return
        text = msg_mod.message_text(message).strip()
        if action == "copy":
            if text:
                self.copy_text(text)
        elif action == "edit":
            self._fill_input(text)
            try:
                self.input.focus_set()
            except tk.TclError:
                pass
        elif action == "repeat":
            if message.get("role") == "user":
                self._send_text(text)
            else:
                last = self._last_user_text()
                if last:
                    self._send_text(last)

    def _show_menu(self) -> None:
        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(label="Новый диалог", command=self.new_conversation)
        history_menu = tk.Menu(menu, tearoff=0)
        try:
            items = self.history.list()[:15]
        except Exception:  # noqa: BLE001
            items = []
        if items:
            for info in items:
                history_menu.add_command(
                    label=_shorten(info.title or "Без названия", 50),
                    command=lambda conv_id=info.id: self.open_conversation(conv_id))
        else:
            history_menu.add_command(label="Пусто", state="disabled")
        menu.add_cascade(label="История…", menu=history_menu)
        menu.add_separator()
        menu.add_command(label="Подключить ИИ…", command=self.open_connect)
        menu.add_command(label="Сбросить разрешения агента…", command=self.reset_agent_permissions)
        menu.add_command(label=self._beside_text(), command=self.place_beside)
        menu.add_command(label="Проверить КОМПАС", command=self.check_kompas)
        notify_menu = tk.Menu(menu, tearoff=0)
        self._notify_vars = {}
        for label, field in (("Разрешения", "permissions"), ("Вопросы", "questions"),
                             ("Конец ответа", "finished"), ("Ошибки", "errors"),
                             ("Звук", "sound")):
            var = tk.BooleanVar(value=getattr(self.notify_settings, field))
            self._notify_vars[field] = var
            notify_menu.add_checkbutton(
                label=label, variable=var,
                command=lambda f=field, v=var: self._set_notify_option(f, v.get()))
        menu.add_cascade(label="Уведомления", menu=notify_menu)
        try:
            x = self.hamburger.winfo_rootx()
            y = self.hamburger.winfo_rooty() + self.hamburger.winfo_height()
            menu.tk_popup(x, y)
        finally:
            try:
                menu.grab_release()
            except tk.TclError:
                pass

    def open_connect(self, start: str | None = None) -> None:
        """Одно окно для всех способов подключить ИИ (подписка, ключ API, своя модель, окно приложения)."""
        ConnectDialog(self, start)

    def open_clients(self) -> None:
        """Подключить MKGA к Claude Desktop, Claude Code, Codex, Antigravity (без ключа API)."""
        ClientsDialog(self)

    def open_providers(self) -> None:
        dialog = ProvidersDialog(self, select=self._provider.name if self._provider else None)
        try:
            self.root.wait_window(dialog)
        except tk.TclError:
            pass
        self._refresh_models()
        self._refresh_list()
        self._update_usage()

    def place_beside(self) -> None:
        if os.name != "nt":
            message = "Доступно только в Windows"
            self.set_status(message)
            self.render.add_system("Разместить окно рядом с КОМПАС можно только в Windows")
            return
        t = self.theme
        width = self.root.winfo_width()
        screen = self.root.winfo_screenwidth()
        if not (t.px(340) <= width <= screen // 2):
            # окно сейчас широкое: берём запомненную ширину агента (логические px) или 460
            try:
                remembered = int(self.ctx.settings.get("dock_width", 460))
            except (TypeError, ValueError, AttributeError):
                remembered = 460
            width = t.px(min(max(remembered, 340), 900))
        try:
            handle = dock.tk_hwnd(self.root)
            error = dock.place_beside_kompas(handle, width, "right")
        except Exception as exc:  # noqa: BLE001 - текст ошибки показываем пользователю
            error = f"Не удалось расположить окна рядом: {exc}"
        if error:
            self.set_status(error)
            self.render.add_system(error)
            return
        try:
            self.ctx.settings.set("dock_width", round(width / max(t.px(100) / 100, 0.01)))   # в логических px
        except Exception:  # noqa: BLE001 - настройка не критична
            pass
        self.set_status("Окно размещено рядом с КОМПАС")

    # ------------------------------------------------------------------ закрытие

    def _on_close(self) -> None:
        if self._running:
            if not messagebox.askyesno("Закрыть окно",
                                       "Агент ещё работает. Остановить и закрыть?",
                                       parent=self.root):
                return
            self._cancel.set()
        self.close()

    # ------------------------------------------------------------------ контракт вкладки (TabMod)
    @property
    def widget(self):
        return self.page

    def state(self) -> dict:
        return {}

    def restore(self, state: dict) -> None:
        pass

    def close(self) -> bool:
        if self.embedded and (self._running or self._busy):      # вкладку не закрываем посреди ответа
            return False
        try:
            self._cancel.set()
        except Exception:  # noqa: BLE001
            pass
        self._shutdown_worker()
        try:
            self.acp.close()
        except Exception:  # noqa: BLE001 - процесс агента мог уже завершиться
            pass
        try:
            self.notifier.close()
        except Exception:  # noqa: BLE001 - уведомления могли быть не созданы
            pass
        super().close()
        return True


def run_app(ctx) -> None:
    """Открыть окно агента (точка входа мода)."""
    settings = getattr(ctx, "settings", None) or {}
    palette = palette_by_name(settings.get("theme", "system"))
    window = AgentWindow(ctx, palette=palette)
    window.mainloop()

