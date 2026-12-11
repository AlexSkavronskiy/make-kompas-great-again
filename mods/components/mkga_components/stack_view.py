"""Схема набора крепежа сбоку на холсте Tk: плита (стенка), отверстие, детали в масштабе, зазоры и подписи.

Рисует по `sets.stack_outline` (только размеры таблиц каталога, без КОМПАС). Общая для карточки «Наборы
крепежа» и окна редактора набора.
"""

from __future__ import annotations

from .catalog import fmt_number

PLANE_TEXT = "выбранная\nплоскость"


def draw(canvas, theme, parts: list[dict] | None, message: str = "", error: bool = False) -> None:
    """Нарисовать схему. `parts` из `sets.stack_outline`; без деталей показывается `message`."""
    canvas.delete("all")
    p, t = theme.palette, theme
    w, h = max(canvas.winfo_width(), t.px(200)), max(canvas.winfo_height(), t.px(160))
    if not parts:
        canvas.create_text(w // 2, h // 2, text=message or "Выберите или создайте набор",
                           fill=p.error if error else p.muted, width=w - t.px(20), font=t.font_small)
        return
    seat = next((i for i, x in enumerate(parts) if x.get("seat")), 0)
    widest = max(x["width"] for x in parts)
    # плита: если под плоскостью есть детали, её толщина это зазор между деталью на плоскости и деталью ниже
    wall = parts[seat - 1]["gap"] if seat > 0 and parts[seat - 1].get("gap") else 0.0
    top_mm = max(x["bottom"] + x["height"] for x in parts)
    low_mm = min(x["bottom"] for x in parts)
    shank_low = min((x["bottom"] - x["shank_len"] for x in parts if "shank_len" in x), default=0.0)
    plate_mm = wall if wall else max(-min(shank_low, 0.0) * 1.15, top_mm * 0.5, 4.0)
    y_low = min(low_mm, shank_low, -plate_mm - top_mm * 0.1)  # самая нижняя точка рисунка, мм
    span = top_mm - y_low
    wall_text = f"{fmt_number(wall)} мм" if wall else ""
    margin = max(t.font_small.measure("плоскость"), t.font_small.measure(wall_text)) + t.px(12)   # слева подписи
    draw_w = (w - margin) * 0.45                               # рисунок, справа от него подписи деталей
    scale = min(draw_w / (widest * 1.6), (h - t.px(24)) / span)
    cx = margin + draw_w / 2
    base = t.px(12) + top_mm * scale                           # экранный y выбранной плоскости
    half_plate = widest * 0.8 * scale
    hole = (max((x.get("shank_d", 0.0) for x in parts), default=0.0) or widest / 2) * 1.1 * scale

    def sy(mm: float) -> float:
        return base - mm * scale

    canvas.create_rectangle(cx - half_plate, sy(0), cx + half_plate, sy(-plate_mm), fill=p.disabled_bg,
                            outline=p.border_strong)
    canvas.create_rectangle(cx - hole / 2, sy(0), cx + hole / 2, sy(-plate_mm), fill=p.surface, outline=p.border_strong)
    canvas.create_line(t.px(2), sy(0), cx + half_plate + t.px(8), sy(0), fill=p.accent, width=t.px(2))
    label_x = cx + half_plate + t.px(16)
    text_w = max(t.px(60), int(w - label_x - t.px(4)))
    canvas.create_text(t.px(2), sy(0) - t.px(2), anchor="sw", text=PLANE_TEXT, fill=p.accent, font=t.font_small)
    if wall:
        canvas.create_text(margin - t.px(6), (sy(0) + sy(-wall)) / 2, anchor="e", text=wall_text, fill=p.muted,
                           font=t.font_small)

    fills = [p.accent_soft if i % 2 == 0 else p.ok_soft for i in range(len(parts))]
    for i, part in enumerate(parts):                            # сначала стержни: остальное рисуется поверх
        if "shank_len" in part:
            sd = part["shank_d"] * scale / 2
            canvas.create_rectangle(cx - sd, sy(part["bottom"]), cx + sd, sy(part["bottom"] - part["shank_len"]),
                                    fill=fills[i], outline=p.accent)
    free_y = float("inf")                                       # подписи снизу вверх; в узком окне они в 2 строки
    for i, part in enumerate(parts):
        y1, y2 = sy(part["bottom"] + part["height"]), sy(part["bottom"])
        half = part["width"] * scale / 2
        width = t.px(2) if part.get("seat") else 1
        canvas.create_rectangle(cx - half, y1, cx + half, y2, fill=fills[i], outline=p.accent, width=width)
        text = part["label"] + ("  (на плоскости)" if part.get("seat") and len(parts) > 1 else "")
        mid = (y1 + y2) / 2
        item = canvas.create_text(label_x, mid, anchor="w", text=text, fill=p.text, width=text_w, font=t.font_small)
        top, bottom = canvas.bbox(item)[1], canvas.bbox(item)[3]
        shift = min(0, free_y - bottom)
        canvas.move(item, 0, shift)
        canvas.create_line(cx + half, mid, label_x - t.px(4), mid + shift, fill=p.border_strong)
        free_y = top + shift - t.px(2)
