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


class ProvidersDialog(tk.Toplevel):
    """Диалог «Провайдеры»: список подключений слева, форма выбранного справа."""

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
        self.geometry(f"{t.px(880)}x{t.px(640)}")
        self.minsize(t.px(640), t.px(560))
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self._current = ""
        self._kind = "openai_compatible"
        self._preset = ""
        self._models: list[str] = []
        self._key_edited = False
        self._queue: "queue.Queue" = queue.Queue()
        self._build()
        self._refresh_list(select)
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.after(60, self._poll)

    # ------------------------------------------------------------------ построение

    def _build(self) -> None:
        t, p = self.theme, self.theme.palette
        frame = ttk.Frame(self, padding=t.pad)
        frame.grid(row=0, column=0, sticky="nsew")
        frame.columnconfigure(1, weight=1)
        frame.rowconfigure(0, weight=1)

        left = ttk.Frame(frame)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, t.pad))
        left.columnconfigure(0, weight=1)
        left.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(left, show="tree", selectmode="browse", height=8)
        self.tree.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(left, orient="vertical", command=self.tree.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        left_buttons = ttk.Frame(left)
        left_buttons.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(t.pad_small, 0))
        left_buttons.columnconfigure(0, weight=1)
        self.add_btn = ttk.Button(left_buttons, text="Добавить", command=self._show_add_menu)
        self.add_btn.grid(row=0, column=0, sticky="ew")
        self.del_btn = ttk.Button(left_buttons, text="Удалить", command=self._delete)
        self.del_btn.grid(row=0, column=1, sticky="ew", padx=(t.px(4), 0))

        card = ttk.Frame(frame, style="Card.TFrame", padding=t.pad)
        card.grid(row=0, column=1, sticky="nsew")
        card.columnconfigure(0, weight=1)
        card.rowconfigure(0, weight=1)

        form = ttk.Frame(card, style="CardInner.TFrame")
        form.grid(row=0, column=0, sticky="nsew")
        form.columnconfigure(1, weight=1)

        row = 0

        def label(text: str) -> None:
            nonlocal row
            ttk.Label(form, text=text, style="Card.Muted.TLabel").grid(
                row=row, column=0, sticky="w", pady=(0, t.px(4)), padx=(0, t.pad_small))

        label("Название")
        self.name_var = tk.StringVar()
        ttk.Entry(form, textvariable=self.name_var, style="Card.TEntry").grid(
            row=row, column=1, sticky="ew", pady=(0, t.px(4)))
        row += 1

        label("Адрес (base_url)")
        self.url_var = tk.StringVar()
        ttk.Entry(form, textvariable=self.url_var, style="Card.TEntry").grid(
            row=row, column=1, sticky="ew", pady=(0, t.px(4)))
        row += 1

        label("Модель")
        model_row = ttk.Frame(form, style="CardInner.TFrame")
        model_row.grid(row=row, column=1, sticky="ew", pady=(0, t.px(4)))
        model_row.columnconfigure(0, weight=1)
        self.model_var = tk.StringVar()
        self.model_box = ttk.Combobox(model_row, textvariable=self.model_var,
                                      style="Card.TCombobox")
        self.model_box.grid(row=0, column=0, sticky="ew")
        self.models_btn = ttk.Button(model_row, text="Список моделей", style="Card.TButton",
                                     command=self._list_models)
        self.models_btn.grid(row=0, column=1, padx=(t.px(4), 0))
        row += 1

        label("Окно контекста (токенов)")
        self.ctx_var = tk.StringVar()
        ttk.Entry(form, textvariable=self.ctx_var, style="Card.TEntry").grid(
            row=row, column=1, sticky="ew", pady=(0, t.px(4)))
        row += 1

        label("Ключ API")
        key_frame = ttk.Frame(form, style="CardInner.TFrame")
        key_frame.grid(row=row, column=1, sticky="ew", pady=(0, t.px(4)))
        key_frame.columnconfigure(0, weight=1)
        self.key_var = tk.StringVar()
        self.key_entry = ttk.Entry(key_frame, textvariable=self.key_var, style="Card.TEntry",
                                   show="•")
        self.key_entry.grid(row=0, column=0, sticky="ew")
        self.key_entry.bind("<KeyRelease>", self._on_key_edit)
        self.key_note = ttk.Label(key_frame, text="", style="Card.Small.Muted.TLabel")
        self.key_note.grid(row=1, column=0, sticky="w")
        row += 1

        label("Цена за 1 млн токенов")
        price_row = ttk.Frame(form, style="CardInner.TFrame")
        price_row.grid(row=row, column=1, sticky="ew", pady=(0, t.px(4)))
        price_row.columnconfigure(1, weight=1)
        price_row.columnconfigure(3, weight=1)
        ttk.Label(price_row, text="вход", style="Card.Small.Muted.TLabel").grid(row=0, column=0)
        self.price_in_var = tk.StringVar()
        ttk.Entry(price_row, textvariable=self.price_in_var, style="Card.TEntry").grid(
            row=0, column=1, sticky="ew", padx=(t.px(4), t.px(8)))
        ttk.Label(price_row, text="выход", style="Card.Small.Muted.TLabel").grid(row=0, column=2)
        self.price_out_var = tk.StringVar()
        ttk.Entry(price_row, textvariable=self.price_out_var, style="Card.TEntry").grid(
            row=0, column=3, sticky="ew", padx=(t.px(4), 0))
        row += 1

        self.show_usage_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(form, text="Показывать расход и лимиты",
                        variable=self.show_usage_var, style="Card.TCheckbutton").grid(
            row=row, column=1, sticky="w", pady=(0, t.px(4)))
        row += 1

        self.notes_label = ttk.Label(card, text="", style="Card.Small.Muted.TLabel",
                                     wraplength=t.px(420), justify="left")
        self.notes_label.grid(row=1, column=0, sticky="w", pady=(t.pad_small, 0))

        self.status_label = ttk.Label(card, text="", style="Card.TLabel",
                                      wraplength=t.px(420), justify="left")
        self.status_label.grid(row=2, column=0, sticky="w", pady=(t.px(4), 0))

        buttons = ttk.Frame(card, style="CardInner.TFrame")
        buttons.grid(row=3, column=0, sticky="ew", pady=(t.pad_small, 0))
        buttons.columnconfigure(0, weight=1)
        self.check_btn = ttk.Button(buttons, text="Проверить подключение",
                                    style="Card.TButton", command=self._check)
        self.check_btn.grid(row=0, column=0, sticky="w")
        self.active_btn = ttk.Button(buttons, text="Сделать основным",
                                     style="Card.TButton", command=self._make_active)
        self.active_btn.grid(row=0, column=1, padx=t.px(4))
        self.save_btn = ttk.Button(buttons, text="Сохранить", style="Card.Primary.TButton",
                                   command=self._save)
        self.save_btn.grid(row=0, column=2)

        bottom = ttk.Frame(frame)
        bottom.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(t.pad_small, 0))
        bottom.columnconfigure(0, weight=1)
        ttk.Button(bottom, text="Закрыть", command=self._close).grid(row=0, column=1, sticky="e")

    # ------------------------------------------------------------------ список и форма

    def _refresh_list(self, select: str | None = None) -> None:
        try:
            self.tree.delete(*self.tree.get_children(""))
        except tk.TclError:
            return
        for provider in self.config.providers:
            self.tree.insert("", "end", iid=provider.name, text=provider.name)
        target = None
        if select and self.config.get(select) is not None:
            target = self.config.get(select)
        else:
            target = self.config.active_provider()
        if target is not None:
            self.tree.selection_set(target.name)
            self.tree.see(target.name)
            self._load(target)
        else:
            self._clear_form()

    def _on_select(self, _event=None) -> None:
        selection = self.tree.selection()
        if not selection:
            return
        provider = self.config.get(selection[0])
        if provider is not None:
            self._load(provider)

    def _clear_form(self) -> None:
        self._current = ""
        self._kind = "openai_compatible"
        self._preset = ""
        self._models = []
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
        self.notes_label.configure(text="")
        self._set_status("")

    def _load(self, provider) -> None:
        self._current = provider.name
        self._kind = provider.kind
        self._preset = provider.preset
        self.name_var.set(provider.name)
        self.url_var.set(provider.base_url)
        self.model_var.set(provider.model)
        self._models = list(provider.models)
        self.model_box.configure(values=self._models)
        self.ctx_var.set("" if provider.context_window is None else str(provider.context_window))
        self.price_in_var.set("" if provider.price_in is None else _num(provider.price_in))
        self.price_out_var.set("" if provider.price_out is None else _num(provider.price_out))
        self.show_usage_var.set(bool(provider.show_usage))
        self.key_var.set("")
        self._key_edited = False
        self.key_note.configure(
            text="ключ сохранён в Windows" if self._has_key(provider.name) else "ключ не сохранён")
        preset = self._preset_by_id(provider.preset)
        self.notes_label.configure(text=(preset or {}).get("notes", "") or "")
        self._set_status("")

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
        try:
            presets = ai_config.load_presets()
        except ai_config.ConfigError as exc:
            self._set_status(str(exc), True)
            return
        menu = tk.Menu(self, tearoff=0)
        for preset in presets:
            menu.add_command(label=preset.get("title") or preset.get("id"),
                             command=lambda pid=preset["id"]: self._add_preset(pid))
        try:
            menu.tk_popup(self.add_btn.winfo_rootx(),
                          self.add_btn.winfo_rooty() + self.add_btn.winfo_height())
        finally:
            try:
                menu.grab_release()
            except tk.TclError:
                pass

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
        try:
            self.config.add(provider)
        except ai_config.ConfigError as exc:
            self._set_status(str(exc), True)
            return
        self._refresh_list(name)
        self._set_status("Добавлено. Не забудьте сохранить.")

    def _delete(self) -> None:
        name = self._current or (self.tree.selection()[0] if self.tree.selection() else "")
        if not name:
            return
        if not messagebox.askyesno("Удалить провайдера",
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
            return None

    def _save(self) -> None:
        provider = self._apply_form()
        if provider is None:
            return
        old = self._current
        try:
            if old and self.config.get(old) is not None:
                self.config.replace(old, provider)
            else:
                self.config.add(provider)
        except ai_config.ConfigError as exc:
            self._set_status(str(exc), True)
            return
        # перенос ключа при переименовании
        if old and old != provider.name:
            try:
                key = self.keys.get(old)
                if key:
                    self.keys.set(provider.name, key)
                self.keys.delete(old)
            except KeyStoreError as exc:
                self._set_status(str(exc), True)
        if self._key_edited:
            try:
                self.keys.set(provider.name, self.key_var.get().strip())
            except KeyStoreError as exc:
                self._set_status(str(exc), True)
                return
        try:
            self.config.save()
        except ai_config.ConfigError as exc:
            self._set_status(str(exc), True)
            return
        self._current = provider.name
        self._key_edited = False
        self.key_var.set("")
        self._notify()
        self._refresh_list(provider.name)
        self._set_status("Сохранено")

    def _make_active(self) -> None:
        name = self._current
        if not name or self.config.get(name) is None:
            self._set_status("Сначала сохраните провайдера", True)
            return
        self.config.active = name
        try:
            self.config.save()
        except ai_config.ConfigError as exc:
            self._set_status(str(exc), True)
            return
        self._notify()
        self._set_status(f"Основной провайдер: {name}")

    def _check(self) -> None:
        provider = self._apply_form()
        if provider is None:
            return
        self._set_status("Проверяю подключение…")
        self.check_btn.state(["disabled"])
        key = self.key_var.get().strip() if self._key_edited else self._key(provider.name)
        factory = self.client_factory

        def work() -> None:
            try:
                client = factory(provider, key)
                models = client.list_models()
                text = f"Подключение есть: {len(models)} моделей"
                self._queue.put(lambda: self._check_done(text, False))
            except Exception as exc:  # noqa: BLE001 - текст ошибки показываем пользователю
                message = str(exc)
                self._queue.put(lambda: self._check_done(message, True))

        threading.Thread(target=work, daemon=True, name="mkga-provider-check").start()

    def _check_done(self, text: str, error: bool) -> None:
        try:
            self.check_btn.state(["!disabled"])
        except tk.TclError:
            return
        self._set_status(text, error)

    def _list_models(self) -> None:
        provider = self._apply_form()
        if provider is None:
            return
        self._set_status("Запрашиваю список моделей…")
        key = self.key_var.get().strip() if self._key_edited else self._key(provider.name)
        factory = self.client_factory

        def work() -> None:
            try:
                client = factory(provider, key)
                names = [model.id for model in client.list_models()]
                self._queue.put(lambda: self._models_loaded(names))
            except Exception as exc:  # noqa: BLE001
                message = str(exc)
                self._queue.put(lambda: self._set_status(message, True))

        threading.Thread(target=work, daemon=True, name="mkga-provider-models").start()

    def _models_loaded(self, names: list[str]) -> None:
        self._models = list(names)
        try:
            self.model_box.configure(values=self._models)
        except tk.TclError:
            return
        if not self.model_var.get().strip() and self._models:
            self.model_var.set(self._models[0])
        self._set_status(f"Моделей: {len(self._models)}")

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

    def _close(self) -> None:
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.destroy()
