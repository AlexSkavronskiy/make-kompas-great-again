"""Шаблон мода MKGA.

Хаб вызывает run(ctx). Что есть в ctx:
  ctx.kompas()  подключение к КОМПАСу (API5 + API7), создаётся при первом вызове
  ctx.log(text) вывод сообщения
  ctx.mod_dir   папка мода
  ctx.data_dir  папка для данных мода (настройки, кэш)
"""


def _show_active(ctx):
    """Общее действие для run() и для вкладки: имя активного документа в журнал."""
    k = ctx.kompas()
    doc = k.active_document
    if doc is None:
        ctx.log("Нет открытого документа")
        return
    # Только чтение. Сообщения идут в журнал мода, а не в окно КОМПАСа:
    # блокирующее окно (k.message) подвесило бы и мод, и КОМПАС.
    ctx.log(f"Активный документ: {doc.Name}")


def run(ctx):
    _show_active(ctx)


def build_tab(ctx, parent):
    """Тот же мод вкладкой хаба: ModWindow строится внутри parent, mainloop не нужен."""
    from tkinter import ttk

    from mkga.ui.window import ModWindow

    win = ModWindow(ctx, "Привет, КОМПАС", version="0.1.0", parent=parent)
    t = win.theme
    ttk.Label(
        win.params,
        text="Покажите имя активного документа КОМПАС в журнале окна.",
        style="Card.TLabel",
        wraplength=t.px(240),
        justify="left",
    ).pack(anchor="w", pady=(0, t.pad))
    win.add_action("Активный документ", _show_active, icon="view")
    return win
