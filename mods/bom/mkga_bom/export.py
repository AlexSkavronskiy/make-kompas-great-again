"""Выгрузка ведомости: CSV для русского Excel и минимальный .xlsx без сторонних библиотек.

Запись файла пользователя делает только :func:`save` через переданную сессию
``ctx.session`` — напрямую мод ничего не пишет. XLSX собирается как ZIP с XML:
inlineStr для текста, числа записываются числами (не строками).
"""

from __future__ import annotations

import csv
import io
import math
import zipfile
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence
from xml.etree import ElementTree as ET

from .collect import KIND_NAMES, Bom, BomRow, ProfileRow

PURCHASED_SHEET = "Покупные и стандартные"
PROFILE_SHEET = "Профиль"
CUTTING_SHEET = "Раскрой"

_XLSX_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"


def fmt_number(value: Any) -> str:
    """Число для CSV: десятичная запятая, без лишних нулей."""
    if isinstance(value, bool) or value is None:
        return "—"
    if isinstance(value, int):
        return str(value)
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if not math.isfinite(number):
        return "—"
    return f"{number:.6f}".rstrip("0").rstrip(".").replace(".", ",")


def _csv_bytes(headers: Sequence[str], rows: Iterable[Sequence[Any]]) -> bytes:
    out = io.StringIO(newline="")
    writer = csv.writer(out, delimiter=";", lineterminator="\r\n")
    writer.writerow(headers)
    for row in rows:
        writer.writerow([fmt_number(value) if isinstance(value, (int, float)) and not isinstance(value, bool)
                         else ("—" if value is None else value) for value in row])
    return b"\xef\xbb\xbf" + out.getvalue().encode("utf-8")


def to_csv(rows: Iterable[Any]) -> bytes:
    """CSV в UTF-8 с BOM, разделитель ``;``, русские заголовки, десятичная запятая."""
    if isinstance(rows, Bom):
        rows = rows.rows
    rows = list(rows)
    if rows and all(isinstance(row, ProfileRow) for row in rows):
        headers = ["Сечение", "Материал", "Длина, мм", "Источник длины", "Проверка",
                   "Количество", "Сумма длин, мм", "Файл"]
        body = []
        for row in rows:
            total = row.length_mm * row.quantity if row.length_mm is not None else None
            body.append([row.section_key, row.material, row.length_mm, row.length_source,
                         "проверьте" if row.needs_check else "", row.quantity, total, row.file])
        return _csv_bytes(headers, body)
    headers = ["Обозначение", "Наименование", "Раздел", "Материал", "Масса, кг",
               "Количество", "Файл", "Вид"]
    body = [[row.designation, row.name, row.section, row.material, row.mass_kg,
             row.quantity, row.file, KIND_NAMES.get(row.kind, row.kind)] for row in rows]
    return _csv_bytes(headers, body)


def _column_name(index: int) -> str:
    name = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        name = chr(65 + rem) + name
    return name


def _text(value: Any) -> str:
    text = str(value)
    # XML 1.0: управляющие символы недопустимы даже через числовые ссылки.
    return "".join(ch if ch in "\t\n\r" or ord(ch) >= 32 else "\ufffd" for ch in text)


def _sheet_xml(rows: Sequence[Sequence[Any]]) -> bytes:
    root = ET.Element("worksheet", {"xmlns": _XLSX_NS})
    data = ET.SubElement(root, "sheetData")
    for r_index, values in enumerate(rows, 1):
        row_el = ET.SubElement(data, "row", {"r": str(r_index)})
        for c_index, value in enumerate(values):
            if value is None:
                continue
            ref = f"{_column_name(c_index)}{r_index}"
            cell = ET.SubElement(row_el, "c", {"r": ref})
            if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value)):
                ET.SubElement(cell, "v").text = repr(value) if isinstance(value, int) else format(float(value), ".15g")
            else:
                cell.set("t", "inlineStr")
                inline = ET.SubElement(cell, "is")
                text = ET.SubElement(inline, "t")
                text.text = _text(value)
                if text.text[:1].isspace() or text.text[-1:].isspace():
                    text.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _workbook_xml(names: Sequence[str]) -> bytes:
    root = ET.Element("workbook", {"xmlns": _XLSX_NS, "xmlns:r": _REL_NS})
    sheets = ET.SubElement(root, "sheets")
    for index, name in enumerate(names, 1):
        ET.SubElement(sheets, "sheet", {"name": name[:31], "sheetId": str(index), f"{{{_REL_NS}}}id": f"rId{index}"})
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _workbook_rels(count: int) -> bytes:
    root = ET.Element("Relationships", {"xmlns": _PKG_REL_NS})
    for index in range(1, count + 1):
        ET.SubElement(root, "Relationship", {
            "Id": f"rId{index}", "Type": f"{_REL_NS}/worksheet",
            "Target": f"worksheets/sheet{index}.xml"})
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _content_types(count: int) -> bytes:
    root = ET.Element("Types", {"xmlns": _CT_NS})
    ET.SubElement(root, "Default", {"Extension": "rels",
                                    "ContentType": "application/vnd.openxmlformats-package.relationships+xml"})
    ET.SubElement(root, "Default", {"Extension": "xml", "ContentType": "application/xml"})
    ET.SubElement(root, "Override", {"PartName": "/xl/workbook.xml",
                                      "ContentType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"})
    for index in range(1, count + 1):
        ET.SubElement(root, "Override", {
            "PartName": f"/xl/worksheets/sheet{index}.xml",
            "ContentType": "application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"})
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _root_rels() -> bytes:
    root = ET.Element("Relationships", {"xmlns": _PKG_REL_NS})
    ET.SubElement(root, "Relationship", {
        "Id": "rId1", "Type": f"{_REL_NS}/officeDocument", "Target": "xl/workbook.xml"})
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def to_xlsx(sheets: Mapping[str, Sequence[Sequence[Any]]]) -> bytes:
    """Минимальный валидный XLSX: inlineStr-ячейки, числа как числа, кириллица в UTF-8."""
    if not sheets:
        raise ValueError("XLSX: нужен хотя бы один лист")
    names = list(sheets)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", _content_types(len(names)))
        archive.writestr("_rels/.rels", _root_rels())
        archive.writestr("xl/workbook.xml", _workbook_xml(names))
        archive.writestr("xl/_rels/workbook.xml.rels", _workbook_rels(len(names)))
        for index, name in enumerate(names, 1):
            archive.writestr(f"xl/worksheets/sheet{index}.xml", _sheet_xml(list(sheets[name])))
    return buffer.getvalue()


def _profile_masses(rows: Iterable[BomRow]) -> dict[str, float | None]:
    return {row.file: row.mass_kg for row in rows if row.kind == "profile"}


def make_sheets(bom: Bom, plans: Mapping[str, Any] | None = None) -> dict[str, list[list[Any]]]:
    """Три листа для окна и XLSX: покупные/стандартные, профиль, раскрой."""
    plans = plans or {}
    masses = _profile_masses(bom.rows)
    purchased: list[list[Any]] = [["Обозначение", "Наименование", "Раздел", "Материал",
                                   "Масса, кг", "Количество", "Файл", "Вид"]]
    for row in bom.rows:
        if row.kind in ("purchased", "standard"):
            purchased.append([row.designation, row.name, row.section, row.material,
                              row.mass_kg, row.quantity, row.file, KIND_NAMES.get(row.kind, row.kind)])

    profiles: list[list[Any]] = [["Сечение", "Материал", "Длина, мм", "Источник длины",
                                  "Проверка", "Количество", "Сумма длин, мм", "Масса, кг", "Файл"]]
    for row in bom.profiles:
        total = row.length_mm * row.quantity if row.length_mm is not None else None
        profiles.append([row.section_key, row.material, row.length_mm, row.length_source,
                         "проверьте" if row.needs_check else "", row.quantity, total,
                         masses.get(row.file), row.file])

    cutting: list[list[Any]] = [["Сечение", "Хлыст", "Источник", "Длина хлыста, мм",
                                 "Куски", "Пропил, мм", "Торцовка, мм", "Остаток, мм"]]
    for section, plan in plans.items():
        cutting.append([section, "Новых хлыстов", "", "", "", "", "", int(getattr(plan, "new_bars", 0))])
        used = getattr(plan, "used_stock", ()) or ()
        if used:
            cutting.append([section, "Остатки со склада", "", ", ".join(fmt_number(v) for v in used),
                            "", "", "", ""])
        for number, bar in enumerate(getattr(plan, "bars", ()) or (), 1):
            pieces = ", ".join(f"{fmt_number(piece.length)} ({piece.label})" if piece.label
                               else fmt_number(piece.length) for piece in bar.pieces)
            cutting.append([section, number, "остаток" if bar.from_stock else "новый",
                            bar.length, pieces, bar.kerf_total, bar.trim, bar.remainder])
        for error in getattr(plan, "errors", ()) or ():
            cutting.append([section, "Ошибка", "", "", str(error), "", "", ""])
        for piece in getattr(plan, "unplaced", ()) or ():
            cutting.append([section, "Не размещено", "", "", fmt_number(piece.length), piece.label, "", ""])
    return {PURCHASED_SHEET: purchased, PROFILE_SHEET: profiles, CUTTING_SHEET: cutting}


def save(session, path: str | Path, data: bytes) -> None:
    """Записать готовый файл ТОЛЬКО через сессию отката ``ctx.session``."""
    if not isinstance(data, (bytes, bytearray)):
        raise TypeError("данные файла должны быть bytes")
    # session — это Session из safe_io, переданная вызывающим кодом; страж не видит её происхождение.
    session.write_bytes(path, bytes(data))  # mkga: allow-unsafe-io (запись через переданную сессию safe_io)