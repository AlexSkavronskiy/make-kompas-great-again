"""Окно настройки провайдеров ИИ и окно согласия на отправку данных.

Оба окна работают в главном потоке. Сеть (`list_models`, `account`) вызывается в отдельных потоках,
результат возвращается через очередь и показывается в главном потоке. Ключ из хранилища в поле ввода
не читается и в тексты не попадает.
"""

from __future__ import annotations

import queue
import threading
import tkinter as tk
from tkinter import messagebox, ttk

from mkga.ai import config as ai_config
from mkga.ai.credentials import KeyStoreError
from mkga.ui.theme import LIGHT
from mkga.ui.tooltip import help_icon, link_label

__all__ = ["ProvidersDialog", "ask_consent"]


def _theme_of(parent):
    """Тема окна (у Toplevel её нет, она лежит на корне)."""
    root = None
    try:
        root = parent.winfo_toplevel()
    except (AttributeError, tk.TclError):
        pass
    theme = getattr(root, "_mkga_theme", None)
    if theme is not None:
        return theme
    from types import SimpleNamespace

    return SimpleNamespace(px=lambda n: max(1, int(n)), pad=12, pad_small=8,
                           palette=LIGHT, font_small=None)


def _num(value) -> str:
    """Число без хвостовых нулей (для полей формы)."""
    try:
        return f"{float(value):g}"
    except (TypeError, ValueError):
        return ""


def ask_consent(parent, provider, preset=None) -> bool:
    """Спросить разрешение на отправку данных провайдеру. Возвращает True, если разрешено."""
    theme = _theme_of(parent)
    t = theme
    p = t.palette
    dialog = tk.Toplevel(parent)
    dialog.title("Согласие на отправку данных")
    dialog.transient(parent.winfo_toplevel())
    dialog.configure(background=p.bg)
    dialog.resizable(False, False)
    body = ttk.Frame(dialog, padding=t.pad)
    body.grid(row=0, column=0, sticky="nsew")
    body.columnconfigure(0, weight=1)
    ttk.Label(body, text="Согласие", style="Title.TLabel").grid(row=0, column=0, sticky="w")
    text = ai_config.consent_text(provider, preset)
    ttk.Label(body, text=text, style="TLabel", justify="left",
              wraplength=t.px(520)).grid(row=1, column=0, sticky="w", pady=(t.pad_small, t.pad))
    buttons = ttk.Frame(body)
    buttons.grid(row=2, column=0, sticky="e")
    result = {"ok": False}

    def allow() -> None:
        result["ok"] = True
        dialog.destroy()

    def deny() -> None:
        dialog.destroy()

    ttk.Button(buttons, text="Разрешить", style="Primary.TButton", command=allow).grid(
        row=0, column=0, padx=(0, t.pad_small))
    ttk.Button(buttons, text="Отказаться", command=deny).grid(row=0, column=1)
    dialog.protocol("WM_DELETE_WINDOW", deny)
    dialog.grab_set()
    parent.wait_window(dialog)
    return bool(result["ok"])


# Пояснения к терминам (значки «?»). Тексты для человека, который видит это окно впервые.
HELP = {
    "key": (
        "Ключ API — это пароль для программ: по нему провайдер узнаёт ваш аккаунт и списывает оплату "
        "за запросы.\n\n"
        "Где взять: нажмите на синюю надпись «Ключ API» — откроется страница создания ключа у провайдера. "
        "Войдите или зарегистрируйтесь, пополните счёт, если провайдер этого требует, нажмите «Create key» "
        "(«Создать ключ»), скопируйте ключ и вставьте сюда.\n\n"
        "Подписка Claude Pro или ChatGPT Plus ключом не является: доступ по API оплачивается отдельно.\n\n"
        "Ключ хранится только в Диспетчере учётных данных Windows и в файлы MKGA не попадает."
    ),
    "server": (
        "MKGA обращается к приложению (Ollama или LM Studio) на этом компьютере, ключ не нужен.\n\n"
        "Модели, скачанные в приложение, работают на компьютере: бесплатно, данные никуда не уходят.\n\n"
        "Облачные модели Ollama (название оканчивается на «cloud», например deepseek-v4.1-flash:cloud) тоже "
        "идут через приложение: войдите в нём в аккаунт Ollama. Такие запросы уходят на серверы Ollama, "
        "поэтому перед первым из них MKGA спросит согласие.\n\n"
        "Установите приложение по ссылке «скачать», оставьте его запущенным и нажмите «Проверить подключение»: "
        "MKGA получит список моделей."
    ),
    "model": (
        "Какая нейросеть будет отвечать. Список приходит от провайдера после проверки ключа.\n\n"
        "Крупные модели (Opus, Pro, большие числа в названии) умнее, но медленнее и дороже; "
        "Flash, Mini, Haiku быстрее и дешевле. Для рецептов деталей обычно хватает средней модели."
    ),
    "name": "Как подключение называется в списке и в окне чата. Можно любое, например «Claude рабочий».",
    "url": (
        "Адрес сервера провайдера (base_url). Для готовых вариантов заполнен сам, менять не нужно.\n\n"
        "Меняют, только если подключаются к своему серверу или прокси с OpenAI-совместимым API."
    ),
    "context": (
        "Окно контекста — сколько текста модель держит в памяти за один разговор: ваши сообщения, ответы "
        "и результаты инструментов. Считается в токенах (токен — примерно 3-4 буквы или часть слова; "
        "100 000 токенов — около 300 страниц).\n\n"
        "По этому числу панель «Расход» показывает, насколько заполнен диалог; когда он почти полон, "
        "лучше начать новый. Если поле пустое, MKGA берёт число из списка моделей, когда провайдер его "
        "сообщает. Узнать вручную: на странице модели у провайдера («context window»)."
    ),
    "price": (
        "Нужна только для примерной стоимости в панели «Расход», на работу не влияет. Можно оставить пустым.\n\n"
        "Где взять: на странице тарифов провайдера (ссылка «тарифы» рядом) — цена в долларах за 1 млн "
        "входных токенов (input: ваш текст и вся история диалога) и выходных (output: ответ модели). "
        "Цены есть у всех платных провайдеров, не только у открытых моделей.\n\n"
        "Локальные модели (Ollama, LM Studio) бесплатны — оставьте пустым."
    ),
    "usage": (
        "Панель «Расход» в широком окне чата: заполнение контекста, сколько токенов потрачено в диалоге "
        "и примерная стоимость (считает MKGA по ответам сервера), лимиты запросов, если сервер их "
        "сообщает, а для DeepSeek и OpenRouter ещё и остаток на счёте.\n\n"
        "Отдельный вход или регистрация не нужны: используется тот же ключ API. Лимиты подписок "
        "(Claude Pro, ChatGPT Plus) не видны, потому что ключ API — отдельный счёт."
    ),
}

# Короткое описание плитки выбора; полное — в presets.json (notes).
TILE_HINTS = {
    "anthropic": "Модели Claude",
    "openai": "Модели GPT",
    "gemini": "Модели Google Gemini",
    "deepseek": "Недорогие модели DeepSeek",
    "qwen-intl": "Модели Qwen, международный аккаунт Alibaba Cloud",
    "qwen-cn": "Модели Qwen, аккаунт Alibaba Cloud China",
    "openrouter": "Сотни моделей по одному ключу",
    "ollama-cloud": "Облачные модели Ollama без приложения",
    "ollama": "Свои модели бесплатно и облачные :cloud",
    "lmstudio": "Свои модели на компьютере, бесплатно",
}

SUBSCRIPTION_TEXT = (
    "Подписка (Claude Pro/Max, ChatGPT Plus, Google AI Pro) и доступ по API — разные вещи.\n\n"
    "Подписку можно использовать только в программах самого провайдера: Claude Code и Claude Desktop "
    "у Anthropic, Codex у OpenAI. Сторонним программам, в том числе MKGA, Anthropic прямо запрещает "
    "входить через подписку; у OpenAI ChatGPT и API — отдельные счета. Поэтому окно «ИИ-агент» "
    "работает только по ключу API (оплата за токены) или с моделями через приложение на компьютере.\n\n"
    "Как работать по подписке без оплаты API: подключите MKGA к Claude Code, Claude Desktop или Codex "
    "как MCP-сервер. Тогда модель из вашей подписки получает те же инструменты MKGA (каталог, чтение "
    "детали, рецепты, версии), а запись в файлы так же идёт только после «Разрешить».\n\n"
    "Готовые настройки выдаёт команда в папке MKGA:\n"
    "    mkga-cli.exe mcp-config --client claude-code\n"
    "    mkga-cli.exe mcp-config --client claude-desktop --install\n"
    "    mkga-cli.exe mcp-config --client codex\n\n"
    "Подробно: docs/MCP.md в репозитории MKGA."
)


class _Tile(tk.Frame):
    """Плитка выбора провайдера: название и подпись, вся плитка нажимается."""

    def __init__(self, parent, theme, title: str, hint: str, command):
        p = theme.palette
        self._colors = (p.surface, p.accent_soft, p.border, p.accent)
        super().__init__(parent, background=p.border, cursor="hand2")
        inner = tk.Frame(self, background=p.surface, padx=theme.px(12), pady=theme.px(8))
        inner.pack(fill="both", expand=True, padx=1, pady=1)
        self.inner = inner
        heading = getattr(theme, "font_heading", None)
        small = getattr(theme, "font_small", None)
        self.title = tk.Label(inner, text=title, background=p.surface, foreground=p.text,
                              font=heading, anchor="w")
        self.title.pack(fill="x")
        self.hint = tk.Label(inner, text=hint, background=p.surface, foreground=p.muted,
                             font=small, anchor="w")
        self.hint.pack(fill="x")
        self.command = command
        for widget in (self, inner, self.title, self.hint):
            widget.bind("<Enter>", lambda _e: self._paint(True), add="+")
            widget.bind("<Leave>", lambda _e: self._paint(False), add="+")
            widget.bind("<Button-1>", lambda _e: self.command(), add="+")

    def _paint(self, hover: bool) -> None:
        bg, bg_hover, border, border_hover = self._colors
        try:
            self.configure(background=border_hover if hover else border)
            for widget in (self.inner, self.title, self.hint):
                widget.configure(background=bg_hover if hover else bg)
        except tk.TclError:
            pass


class ProvidersDialog(tk.Toplevel):
    """Диалог «Провайдеры ИИ».

    Слева список подключений и заметная кнопка «Добавить подключение». Справа либо выбор провайдера
    плитками (когда подключений нет или нажато «Добавить»), либо настройка по шагам сверху вниз:
    1) ключ API (надпись — ссылка на страницу создания ключа), проверка ключа загружает список моделей;
    2) модель; 3) «Дополнительно» (название, адрес, окно контекста, цены, панель «Расход»).
    Новое подключение попадает в настройки только по «Сохранить».
    """

    def __init__(self, window, select: str | None = None):
        self.window = window
        self.theme = window.theme
        self.config = window.config
        self.keys = window.keys
        self.client_factory = window.client_factory
        t = self.theme
        super().__init__(window.root)
        self.title("Провайдеры ИИ")
        self.transient(window.root)
        self.configure(background=t.palette.bg)
        height = min(t.px(760), max(t.px(600), self.winfo_screenheight() - t.px(80)))
        self.geometry(f"{t.px(900)}x{height}")
        self.minsize(t.px(700), min(height, t.px(600)))
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self._current = ""          # имя сохранённого подключения в форме ("" — новое, ещё не сохранено)
        self._draft = False         # в форме новое подключение
        self._kind = "openai_compatible"
        self._preset = ""
        self._models: list[str] = []
        self._model_info: dict[str, int | None] = {}
        self._key_edited = False
        self._advanced = False
        self._queue: "queue.Queue" = queue.Queue()
        self._build()
        self._refresh_list(select)
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.after(60, self._poll)

    # ------------------------------------------------------------------ построение

    def _build(self) -> None:
        t = self.theme
        frame = ttk.Frame(self, padding=t.pad)
        frame.grid(row=0, column=0, sticky="nsew")
        frame.columnconfigure(1, weight=1)
        frame.rowconfigure(0, weight=1)

        left = ttk.Frame(frame)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, t.pad))
        left.columnconfigure(0, weight=1)
        left.rowconfigure(2, weight=1)
        self.add_btn = ttk.Button(left, text="+  Добавить подключение", style="Primary.TButton",
                                  command=self._show_choose)
        self.add_btn.grid(row=0, column=0, columnspan=2, sticky="ew")
        ttk.Label(left, text="Мои подключения", style="Muted.TLabel").grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(t.pad, t.px(4)))
        self.tree = ttk.Treeview(left, show="tree", selectmode="browse", height=8)
        self.tree.grid(row=2, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(left, orient="vertical", command=self.tree.yview)
        scroll.grid(row=2, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.empty_note = ttk.Label(left, text="Пока пусто.\nНажмите «Добавить\nподключение».",
                                    style="Card.Small.Muted.TLabel", justify="left")
        self.del_btn = ttk.Button(left, text="Удалить", command=self._delete)
        self.del_btn.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(t.pad_small, 0))

        self.right = ttk.Frame(frame)
        self.right.grid(row=0, column=1, sticky="nsew")
        self.right.columnconfigure(0, weight=1)
        self.right.rowconfigure(0, weight=1)
        self._build_choose()
        self._build_form()

        bottom = ttk.Frame(frame)
        bottom.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(t.pad_small, 0))
        bottom.columnconfigure(0, weight=1)
        ttk.Button(bottom, text="Закрыть", command=self._close).grid(row=0, column=1, sticky="e")

    def _build_choose(self) -> None:
        t = self.theme
        page = ttk.Frame(self.right, style="Card.TFrame", padding=t.pad)
        page.columnconfigure(0, weight=1)
        page.columnconfigure(1, weight=1)
        self.choose_page = page
        ttk.Label(page, text="Подключите модель ИИ", style="Card.Heading.TLabel").grid(
            row=0, column=0, columnspan=2, sticky="w")
        ttk.Label(page, style="Card.Muted.TLabel", justify="left", wraplength=t.px(560),
                  text="Выберите, где будет работать модель. Дальше: вставить ключ и выбрать модель, "
                       "это пара минут.").grid(row=1, column=0, columnspan=2, sticky="w",
                                                pady=(t.px(2), t.pad_small))
        try:
            presets = ai_config.load_presets()
        except ai_config.ConfigError as exc:
            presets = []
            ttk.Label(page, text=str(exc), style="Card.TLabel").grid(row=2, column=0, columnspan=2)
        cloud = [item for item in presets if item.get("needs_key")]
        local = [item for item in presets if not item.get("needs_key")]
        self.subscription_tile = _Tile(page, t, "У меня подписка Claude или ChatGPT",
                                       "Как работать по подписке без оплаты API", self._show_subscription)
        self.tiles: dict[str, _Tile] = {}
        row = 2
        for caption, items in (("В облаке по ключу API: оплата за токены у провайдера", cloud),
                               ("Через приложение на компьютере: без ключа", local)):
            if not items:
                continue
            ttk.Label(page, text=caption, style="Card.TLabel").grid(
                row=row, column=0, columnspan=2, sticky="w", pady=(t.pad_small, t.px(4)))
            row += 1
            for index, preset in enumerate(items):
                pid = preset["id"]
                tile = _Tile(page, t, preset.get("title") or pid, TILE_HINTS.get(pid, ""),
                             lambda pid=pid: self._add_preset(pid))
                tile.grid(row=row + index // 2, column=index % 2, sticky="ew",
                          padx=(0 if index % 2 == 0 else t.px(4), 0 if index % 2 else t.px(4)),
                          pady=(0, t.px(6)))
                self.tiles[pid] = tile
            row += (len(items) + 1) // 2
        ttk.Label(page, text="По подписке", style="Card.TLabel").grid(
            row=row, column=0, columnspan=2, sticky="w", pady=(t.pad_small, t.px(4)))
        self.subscription_tile.grid(row=row + 1, column=0, sticky="ew", padx=(0, t.px(4)), pady=(0, t.px(6)))
        row += 2
        self.choose_cancel = ttk.Button(page, text="Отмена", style="Card.TButton",
                                        command=self._cancel_choose)
        self.choose_cancel.grid(row=row, column=1, sticky="e", pady=(t.pad_small, 0))

    def _build_form(self) -> None:
        t = self.theme
        page = ttk.Frame(self.right, style="Card.TFrame", padding=t.pad)
        page.columnconfigure(0, weight=1)
        self.form_page = page

        self.form_title = ttk.Label(page, text="", style="Card.Heading.TLabel")
        self.form_title.grid(row=0, column=0, sticky="w")
        self.notes_label = ttk.Label(page, text="", style="Card.Small.Muted.TLabel",
                                     wraplength=t.px(560), justify="left")
        self.notes_label.grid(row=1, column=0, sticky="w", pady=(t.px(2), t.pad_small))

        # шаг 1: ключ (или сервер для локальных)
        step1 = ttk.Frame(page, style="CardInner.TFrame")
        step1.grid(row=2, column=0, sticky="ew")
        step1.columnconfigure(0, weight=1)
        self.step1_head = ttk.Frame(step1, style="CardInner.TFrame")
        self.step1_head.grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, t.px(4)))
        self.key_row = ttk.Frame(step1, style="CardInner.TFrame")
        self.key_row.grid(row=1, column=0, sticky="ew")
        self.key_row.columnconfigure(0, weight=1)
        self.key_var = tk.StringVar()
        self.key_entry = ttk.Entry(self.key_row, textvariable=self.key_var, style="Card.TEntry", show="•")
        self.key_entry.grid(row=0, column=0, sticky="ew")
        self.key_entry.bind("<KeyRelease>", self._on_key_edit)
        self.key_entry.bind("<<Paste>>", lambda _e: self.after(1, self._on_key_edit))
        self.key_entry.bind("<Return>", lambda _e: self._check())
        self.check_btn = ttk.Button(step1, text="Проверить ключ", style="Card.Primary.TButton",
                                    command=self._check)
        self.check_btn.grid(row=1, column=1, sticky="e", padx=(t.px(6), 0))
        self.key_note = ttk.Label(step1, text="", style="Card.Small.Muted.TLabel",
                                  wraplength=t.px(560), justify="left")
        self.key_note.grid(row=2, column=0, columnspan=2, sticky="w", pady=(t.px(2), 0))

        # шаг 2: модель
        step2 = ttk.Frame(page, style="CardInner.TFrame")
        step2.grid(row=3, column=0, sticky="ew", pady=(t.pad, 0))
        step2.columnconfigure(0, weight=1)
        head2 = ttk.Frame(step2, style="CardInner.TFrame")
        head2.grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, t.px(4)))
        ttk.Label(head2, text="2.  Модель", style="Card.TLabel").grid(row=0, column=0)
        help_icon(head2, HELP["model"]).grid(row=0, column=1, padx=(t.px(6), 0))
        self.model_var = tk.StringVar()
        self.model_box = ttk.Combobox(step2, textvariable=self.model_var, style="Card.TCombobox")
        self.model_box.grid(row=1, column=0, sticky="ew")
        self.model_box.bind("<<ComboboxSelected>>", self._on_model_selected)
        self.models_btn = ttk.Button(step2, text="Обновить список", style="Card.TButton",
                                     command=self._list_models)
        self.models_btn.grid(row=1, column=1, sticky="e", padx=(t.px(6), 0))
        self.model_note = ttk.Label(step2, text="", style="Card.Small.Muted.TLabel")
        self.model_note.grid(row=2, column=0, columnspan=2, sticky="w", pady=(t.px(2), 0))

        # шаг 3: дополнительно (свёрнуто)
        self.adv_btn = ttk.Button(page, text="", style="Card.TButton", command=self._toggle_advanced)
        self.adv_btn.grid(row=4, column=0, sticky="w", pady=(t.pad, 0))
        adv = ttk.Frame(page, style="CardInner.TFrame")
        adv.columnconfigure(2, weight=1)
        self.adv_frame = adv
        row = 0

        def field(text: str, help_key: str) -> None:
            ttk.Label(adv, text=text, style="Card.Muted.TLabel").grid(
                row=row, column=0, sticky="w", pady=(0, t.px(4)))
            help_icon(adv, HELP[help_key]).grid(row=row, column=1, sticky="w",
                                                padx=(t.px(4), t.pad_small), pady=(0, t.px(4)))

        field("Название", "name")
        self.name_var = tk.StringVar()
        ttk.Entry(adv, textvariable=self.name_var, style="Card.TEntry").grid(
            row=row, column=2, sticky="ew", pady=(0, t.px(4)))
        row += 1
        field("Адрес (base_url)", "url")
        self.url_var = tk.StringVar()
        ttk.Entry(adv, textvariable=self.url_var, style="Card.TEntry").grid(
            row=row, column=2, sticky="ew", pady=(0, t.px(4)))
        row += 1
        field("Окно контекста, токенов", "context")
        self.ctx_var = tk.StringVar()
        ttk.Entry(adv, textvariable=self.ctx_var, style="Card.TEntry").grid(
            row=row, column=2, sticky="ew", pady=(0, t.px(4)))
        row += 1
        field("Цена за 1 млн токенов, $", "price")
        price_row = ttk.Frame(adv, style="CardInner.TFrame")
        price_row.grid(row=row, column=2, sticky="ew", pady=(0, t.px(4)))
        price_row.columnconfigure(1, weight=1)
        price_row.columnconfigure(3, weight=1)
        ttk.Label(price_row, text="вход", style="Card.Small.Muted.TLabel").grid(row=0, column=0)
        self.price_in_var = tk.StringVar()
        ttk.Entry(price_row, textvariable=self.price_in_var, style="Card.TEntry", width=8).grid(
            row=0, column=1, sticky="ew", padx=(t.px(4), t.px(8)))
        ttk.Label(price_row, text="выход", style="Card.Small.Muted.TLabel").grid(row=0, column=2)
        self.price_out_var = tk.StringVar()
        ttk.Entry(price_row, textvariable=self.price_out_var, style="Card.TEntry", width=8).grid(
            row=0, column=3, sticky="ew", padx=(t.px(4), 0))
        self.pricing_slot = ttk.Frame(price_row, style="CardInner.TFrame")
        self.pricing_slot.grid(row=0, column=4, padx=(t.px(8), 0))
        row += 1
        usage_row = ttk.Frame(adv, style="CardInner.TFrame")
        usage_row.grid(row=row, column=0, columnspan=3, sticky="w", pady=(t.px(2), 0))
        self.show_usage_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(usage_row, text="Показывать панель «Расход»: токены, стоимость, лимиты",
                        variable=self.show_usage_var, style="Card.TCheckbutton").grid(row=0, column=0)
        help_icon(usage_row, HELP["usage"]).grid(row=0, column=1, padx=(t.px(4), 0))

        self.status_label = ttk.Label(page, text="", style="Card.TLabel",
                                      wraplength=t.px(560), justify="left")
        self.status_label.grid(row=6, column=0, sticky="w", pady=(t.pad_small, 0))
        page.rowconfigure(7, weight=1)

        buttons = ttk.Frame(page, style="CardInner.TFrame")
        buttons.grid(row=8, column=0, sticky="ew", pady=(t.pad_small, 0))
        buttons.columnconfigure(0, weight=1)
        self.active_btn = ttk.Button(buttons, text="Сделать основным", style="Card.TButton",
                                     command=self._make_active)
        self.active_btn.grid(row=0, column=1, padx=t.px(4))
        self.save_btn = ttk.Button(buttons, text="Сохранить", style="Card.Primary.TButton",
                                   command=self._save)
        self.save_btn.grid(row=0, column=2)
        self._set_advanced(False)

    # ------------------------------------------------------------------ страницы

    def _show_page(self, page) -> None:
        for other in (self.choose_page, self.form_page):
            if other is not page:
                other.grid_remove()
        page.grid(row=0, column=0, sticky="nsew")

    def _show_choose(self) -> None:
        if self.config.providers:
            self.choose_cancel.grid()
        else:
            self.choose_cancel.grid_remove()
        self._show_page(self.choose_page)

    def _show_subscription(self) -> None:
        messagebox.showinfo("Подписка и ключ API", SUBSCRIPTION_TEXT, parent=self)

    def _cancel_choose(self) -> None:
        self._refresh_list(self._current or None)

    def _toggle_advanced(self) -> None:
        self._set_advanced(not self._advanced)

    def _set_advanced(self, shown: bool) -> None:
        self._advanced = shown
        self.adv_btn.configure(text=("▾  Дополнительно" if shown else
                                     "▸  Дополнительно: название, адрес, окно контекста, цены"))
        if shown:
            self.adv_frame.grid(row=5, column=0, sticky="ew", pady=(t_px(self, 6), 0))
        else:
            self.adv_frame.grid_remove()

    def _fill_step1(self, preset: dict | None, needs_key: bool) -> None:
        """Заголовок шага 1: ссылка на страницу ключа (или установки программы) и пояснение."""
        t = self.theme
        for child in self.step1_head.winfo_children():
            child.destroy()
        preset = preset or {}
        if needs_key:
            ttk.Label(self.step1_head, text="1. ", style="Card.TLabel").grid(row=0, column=0)
            link_label(self.step1_head, "Ключ API", preset.get("key_url")).grid(row=0, column=1)
            help_icon(self.step1_head, HELP["key"]).grid(row=0, column=2, padx=(t.px(6), 0))
            if preset.get("key_url"):
                ttk.Label(self.step1_head, text="← нажмите, чтобы создать ключ на сайте провайдера",
                          style="Card.Small.Muted.TLabel").grid(row=0, column=3, padx=(t.px(8), 0))
            self.key_row.grid()
            self.check_btn.grid_configure(column=1, sticky="e", padx=(t.px(6), 0))
            self.check_btn.configure(text="Проверить ключ")
        else:
            ttk.Label(self.step1_head, text="1.  Приложение на компьютере", style="Card.TLabel").grid(
                row=0, column=0)
            help_icon(self.step1_head, HELP["server"]).grid(row=0, column=1, padx=(t.px(6), 0))
            if preset.get("setup_url"):
                link_label(self.step1_head, "скачать", preset.get("setup_url")).grid(
                    row=0, column=2, padx=(t.px(8), 0))
            self.key_row.grid_remove()
            self.check_btn.grid_configure(column=0, sticky="w", padx=0)
            self.check_btn.configure(text="Проверить подключение")
        for child in self.pricing_slot.winfo_children():
            child.destroy()
        if preset.get("pricing_url"):
            link_label(self.pricing_slot, "тарифы", preset.get("pricing_url")).grid(row=0, column=0)

    # ------------------------------------------------------------------ список и форма

    def _refresh_list(self, select: str | None = None) -> None:
        try:
            self.tree.delete(*self.tree.get_children(""))
        except tk.TclError:
            return
        for provider in self.config.providers:
            label = provider.name + ("  (основной)" if provider.name == self.config.active else "")
            self.tree.insert("", "end", iid=provider.name, text=label)
        if self.config.providers:
            self.empty_note.grid_remove()
            self.del_btn.state(["!disabled"])
        else:
            self.empty_note.grid(row=2, column=0, sticky="nw", pady=(t_px(self, 4), 0))
            self.del_btn.state(["disabled"])
        target = None
        if select and self.config.get(select) is not None:
            target = self.config.get(select)
        else:
            target = self.config.active_provider() or (self.config.providers[0]
                                                       if self.config.providers else None)
        if target is not None:
            self.tree.selection_set(target.name)
            self.tree.see(target.name)
            self._load(target)
        else:
            self._clear_form()
            self._show_choose()

    def _on_select(self, _event=None) -> None:
        selection = self.tree.selection()
        if not selection:
            return
        provider = self.config.get(selection[0])
        if provider is not None and (provider.name != self._current or self._draft
                                     or not self.form_page.winfo_ismapped()):
            self._load(provider)

    def _clear_form(self) -> None:
        self._current = ""
        self._draft = False
        self._kind = "openai_compatible"
        self._preset = ""
        self._models = []
        self._model_info = {}
        self.name_var.set("")
        self.url_var.set("")
        self.model_var.set("")
        self.model_box.configure(values=[])
        self.ctx_var.set("")
        self.price_in_var.set("")
        self.price_out_var.set("")
        self.show_usage_var.set(True)
        self.key_var.set("")
        self._key_edited = False
        self.key_note.configure(text="")
        self.model_note.configure(text="")
        self.notes_label.configure(text="")
        self._set_status("")

    def _load(self, provider, draft: bool = False) -> None:
        self._current = "" if draft else provider.name
        self._draft = draft
        self._kind = provider.kind
        self._preset = provider.preset
        preset = self._preset_by_id(provider.preset)
        needs_key = bool((preset or {}).get("needs_key", not ai_config.is_local(provider.base_url)))
        self.form_title.configure(text=(f"Новое подключение: {provider.name}" if draft else provider.name))
        self.name_var.set(provider.name)
        self.url_var.set(provider.base_url)
        self.model_var.set(provider.model)
        self._models = list(provider.models)
        self._model_info = {}
        self.model_box.configure(values=self._models)
        self.ctx_var.set("" if provider.context_window is None else str(provider.context_window))
        self.price_in_var.set("" if provider.price_in is None else _num(provider.price_in))
        self.price_out_var.set("" if provider.price_out is None else _num(provider.price_out))
        self.show_usage_var.set(bool(provider.show_usage))
        self.key_var.set("")
        self._key_edited = False
        self._fill_step1(preset, needs_key)
        if needs_key:
            if not draft and self._has_key(provider.name):
                self.key_note.configure(
                    text="Ключ сохранён в Windows. Чтобы заменить, вставьте новый.")
            else:
                self.key_note.configure(text="Вставьте ключ и нажмите «Проверить ключ».")
        else:
            self.key_note.configure(text="Запустите приложение, затем нажмите «Проверить подключение».")
        self._update_model_note()
        self.notes_label.configure(text=(preset or {}).get("notes", "") or "")
        if draft:
            self.tree.selection_remove(*self.tree.selection())
            self.active_btn.grid_remove()
            self.save_btn.configure(text="Сохранить подключение")
        else:
            self.active_btn.grid()
            self.save_btn.configure(text="Сохранить")
        self._set_status("")
        self._show_page(self.form_page)
        if draft and needs_key:
            self.key_entry.focus_set()

    def _update_model_note(self) -> None:
        if self._models:
            text = f"Доступно моделей: {len(self._models)}. Можно вписать название вручную."
        else:
            text = "Список появится после проверки на шаге 1."
        self.model_note.configure(text=text)

    def _preset_by_id(self, preset_id: str) -> dict | None:
        if not preset_id:
            return None
        try:
            for preset in ai_config.load_presets():
                if preset.get("id") == preset_id:
                    return preset
        except ai_config.ConfigError:
            return None
        return None

    def _needs_key(self) -> bool:
        preset = self._preset_by_id(self._preset)
        if preset is not None:
            return bool(preset.get("needs_key"))
        return not ai_config.is_local(self.url_var.get().strip())

    def _has_key(self, name: str) -> bool:
        try:
            return self.keys.get(name) is not None
        except KeyStoreError:
            return False

    def _key(self, name: str) -> str | None:
        try:
            return self.keys.get(name)
        except KeyStoreError:
            return None

    def _on_key_edit(self, _event=None) -> None:
        self._key_edited = True

    def _set_status(self, text: str, error: bool = False) -> None:
        try:
            self.status_label.configure(
                text=text, foreground=self.theme.palette.error if error else self.theme.palette.text)
        except tk.TclError:
            pass

    # ------------------------------------------------------------------ действия

    def _show_add_menu(self) -> None:
        """Совместимость: раньше «Добавить» открывало меню, теперь — страницу выбора."""
        self._show_choose()

    def _add_preset(self, preset_id: str) -> None:
        try:
            provider = ai_config.provider_from_preset(preset_id)
        except ai_config.ConfigError as exc:
            self._set_status(str(exc), True)
            return
        name = provider.name
        number = 2
        while self.config.get(name) is not None:
            name = f"{provider.name} {number}"
            number += 1
        provider.name = name
        self._set_advanced(False)
        self._load(provider, draft=True)

    def _delete(self) -> None:
        name = self._current or (self.tree.selection()[0] if self.tree.selection() else "")
        if not name:
            return
        if not messagebox.askyesno("Удалить подключение",
                                   f"Удалить «{name}» и сохранённый ключ?", parent=self):
            return
        try:
            self.keys.delete(name)
        except KeyStoreError:
            pass
        self.config.remove(name)
        try:
            self.config.save()
        except ai_config.ConfigError as exc:
            self._set_status(str(exc), True)
        self._current = ""
        self._notify()
        self._refresh_list()
        self._set_status("Удалено")

    def _apply_form(self):
        models = list(self._models)
        model = self.model_var.get().strip()
        if model and model not in models:
            models.insert(0, model)
        data = {
            "name": self.name_var.get().strip(),
            "kind": self._kind,
            "base_url": self.url_var.get().strip(),
            "model": model,
            "models": models,
            "context_window": self.ctx_var.get().strip() or None,
            "preset": self._preset,
            "price_in": self.price_in_var.get().strip() or None,
            "price_out": self.price_out_var.get().strip() or None,
            "show_usage": bool(self.show_usage_var.get()),
        }
        try:
            return ai_config.validate_provider(data)
        except ai_config.ConfigError as exc:
            self._set_status(str(exc), True)
            if not self._advanced:
                self._set_advanced(True)
            return None

    def _current_key(self, name: str) -> str | None:
        typed = self.key_var.get().strip()
        if typed:
            return typed
        return None if self._draft else self._key(name)

    def _save(self) -> bool:
        provider = self._apply_form()
        if provider is None:
            return False
        if self._needs_key() and not self._current_key(provider.name):
            self._set_status("Сначала вставьте ключ API (шаг 1). Где его взять — нажмите «Ключ API».",
                             True)
            return False
        if not provider.model:
            self._set_status("Выберите модель (шаг 2): нажмите «Проверить» на шаге 1, и список "
                             "заполнится сам.", True)
            return False
        old = self._current
        first = not self.config.active or self.config.get(self.config.active) is None
        try:
            if old and self.config.get(old) is not None:
                self.config.replace(old, provider)
            else:
                self.config.add(provider)
        except ai_config.ConfigError as exc:
            self._set_status(str(exc), True)
            return False
        # перенос ключа при переименовании
        if old and old != provider.name:
            try:
                key = self.keys.get(old)
                if key:
                    self.keys.set(provider.name, key)
                self.keys.delete(old)
            except KeyStoreError as exc:
                self._set_status(str(exc), True)
        typed = self.key_var.get().strip()
        if typed:
            try:
                self.keys.set(provider.name, typed)
            except KeyStoreError as exc:
                self._set_status(str(exc), True)
                return False
        if first or not self.config.active:
            self.config.active = provider.name
        try:
            self.config.save()
        except ai_config.ConfigError as exc:
            self._set_status(str(exc), True)
            return False
        self._current = provider.name
        self._draft = False
        self._key_edited = False
        self.key_var.set("")
        self._notify()
        self._refresh_list(provider.name)
        self._set_status("Сохранено. Можно закрыть окно и писать в чат." if first else "Сохранено")
        return True

    def _make_active(self) -> None:
        name = self._current
        if not name or self.config.get(name) is None:
            self._set_status("Сначала сохраните подключение", True)
            return
        self.config.active = name
        try:
            self.config.save()
        except ai_config.ConfigError as exc:
            self._set_status(str(exc), True)
            return
        self._notify()
        self._refresh_list(name)
        self._set_status(f"Основное подключение: {name}")

    def _check(self) -> None:
        """Шаг 1: проверить ключ (или локальный сервер) и сразу загрузить список моделей."""
        self._fetch_models(check=True)

    def _list_models(self) -> None:
        self._fetch_models(check=False)

    def _fetch_models(self, check: bool) -> None:
        provider = self._apply_form()
        if provider is None:
            return
        key = self._current_key(provider.name)
        if self._needs_key() and not key:
            self._set_status("Сначала вставьте ключ API в поле шага 1. Где его взять — нажмите на "
                             "синюю надпись «Ключ API».", True)
            try:
                self.key_entry.focus_set()
            except tk.TclError:
                pass
            return
        self._set_status("Проверяю…" if check else "Запрашиваю список моделей…")
        for button in (self.check_btn, self.models_btn):
            button.state(["disabled"])
        factory = self.client_factory
        local = not self._needs_key()

        def work() -> None:
            try:
                client = factory(provider, key)
                infos = client.list_models()
                data = [(info.id, getattr(info, "context_window", None)) for info in infos]
                self._queue.put(lambda: self._models_loaded(data, check, local))
            except Exception as exc:  # noqa: BLE001 - текст ошибки показываем пользователю
                message = str(exc)
                self._queue.put(lambda: self._fetch_failed(message, local))

        threading.Thread(target=work, daemon=True, name="mkga-provider-models").start()

    def _enable_buttons(self) -> bool:
        try:
            for button in (self.check_btn, self.models_btn):
                button.state(["!disabled"])
        except tk.TclError:
            return False
        return True

    def _fetch_failed(self, message: str, local: bool) -> None:
        if not self._enable_buttons():
            return
        if local:
            message += "\nПриложение запущено? Проверьте, что оно открыто и в нём есть модель (или вход в аккаунт для :cloud)."
        self._set_status(message, True)

    def _models_loaded(self, data: list, check: bool, local: bool) -> None:
        if not self._enable_buttons():
            return
        self._models = [name for name, _ctx in data]
        self._model_info = {name: ctx for name, ctx in data}
        self.model_box.configure(values=self._models)
        if self._models and self.model_var.get().strip() not in self._models:
            if not self.model_var.get().strip():
                self.model_var.set(self._models[0])
        self._on_model_selected()
        self._update_model_note()
        if not self._models:
            self._set_status("Подключение есть, но моделей нет." + (
                " Скачайте модель в приложении." if local else ""), True)
            return
        ok = "Подключение работает." if local else "Ключ работает."
        if not local and self.key_var.get().strip():
            self.key_note.configure(text="Ключ проверен. Он сохранится в Диспетчере учётных данных Windows "
                                         "по кнопке «Сохранить».")
        tail = " Проверьте модель (шаг 2) и нажмите «Сохранить подключение»." if self._draft else ""
        self._set_status(f"{ok} Моделей: {len(self._models)}.{tail}")

    def _on_model_selected(self, _event=None) -> None:
        window = self._model_info.get(self.model_var.get().strip())
        if window and not self.ctx_var.get().strip():
            self.ctx_var.set(str(window))

    def _notify(self) -> None:
        hook = getattr(self.window, "on_providers_changed", None)
        if hook is not None:
            try:
                hook()
            except Exception:  # noqa: BLE001 - обновление окна не должно ломать диалог
                pass

    # ------------------------------------------------------------------ поток сообщений

    def _poll(self) -> None:
        try:
            while True:
                callback = self._queue.get_nowait()
                try:
                    callback()
                except tk.TclError:
                    return
        except queue.Empty:
            pass
        try:
            if self.winfo_exists():
                self.after(60, self._poll)
        except tk.TclError:
            pass

    def _unsaved(self) -> bool:
        return self._draft and bool(self.key_var.get().strip() or not self._needs_key())

    def _close(self) -> None:
        if self._unsaved():
            answer = messagebox.askyesnocancel(
                "Подключение не сохранено", "Сохранить новое подключение перед закрытием?", parent=self)
            if answer is None:
                return
            if answer and not self._save():
                return
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.destroy()


def t_px(widget, n: float) -> int:
    return widget.theme.px(n)
