# A03. Чтение детали: сводка и картинка

**Статус:** готово на v25 (живой прогон 01.12.2026), прогон на v24 делает человек. **Нужен КОМПАС:** да (живой тест на v25 и, у человека, на v24). **Человек:** прогон на v24.
**Зависит от:** ничего (A02 не нужна, но сводка рецепта-детали использует те же поля). Результаты исследования: [../AI_AND_VERSIONS.md](../AI_AND_VERSIONS.md), раздел 3;
рабочий код-образец: `tools/probe_ai_api.py` (`python tools/probe_ai_api.py all`).

## Контекст

MCP-инструменты `part_inspect` и `part_image` (A04), сводка в фиксации версий (A06) и «было/стало» (A07) требуют одного и того же: прочитать сохранённую деталь
(дерево построения, масса, объём, габарит, свойства, переменные) и получить её картинку, не показывая окно и не меняя файл. Всё нужное проверено на v25, код есть в
`tools/probe_ai_api.py`; он перенесён в ядро (`mkga/core/inspect3d.py`), доведён и покрыт тестами, живой прогон на v25 выполнен.

## Цель

`python -m mkga inspect <файл.m3d> [--image out.png] [--json]` печатает сводку (и сохраняет картинку), документ открывается скрыто, только чтение, число открытых
документов и активный документ до и после те же.

## Что сделать

1. **`mkga/core/api5.py`**: обобщить вызовы API5 по номеру члена из библиотеки типов (класс `_Api5` из `tools/probe_ai_api.py`: `query(obj, iface)`, `call(pair, name, *args)`),
   рядом с `mkga/core/com_iface.py` (тот работает с API7). Для фейка предусмотреть крючок `_iface_` как в `com_iface`.
2. **`mkga/core/inspect3d.py`**:
   - `read_tree(top)`, `read_bounds(top)`, `read_variables(top)` (перенести из `tools/probe_ai_api.py`; обрабатывать коллекции `Extrusions`, `Rotateds`, `Cuts`, `Holes3D`, `Chamfers`,
     `Fillets`: для необработанных типов элемент дерева идёт как `{"kind": "other", "name": ...}`).
   - `summarize(kompas, path) -> dict` строго по схеме: `{"schema": 1, "file": имя, "kompas_version": [..], "mass_g", "volume_mm3", "bbox_mm": [6 чисел], "props":
     {"title", "marking", "material", "density_g_cm3", "spec_section"}, "variables": [{"name","value","note"}], "tree": [...]}`. Открывать `Documents.Open(path, False, True)` (скрыто, только
     чтение), закрывать `Close(0)` в `finally`. Объём через `IPart7`/существующее в `model3d` чтение (см. `Part.volume_mm3`), не изобретать новое.
   - `render_image(kompas, path, target, fmt="png", dpi=150)`: API5 `Document3D().Open(path, True)` -> `RasterFormatParam()` (поля `format`, `colorBPP`, `extResolution`, `extScale` через `dynamic.Dispatch`)
     -> `SaveAsToRasterFormat` -> `close()`. Если файл уже открыт в КОМПАС (`Open` вернул False), ошибка с понятным текстом «закройте документ» (не пытаться закрывать чужой).
3. **CLI** `inspect` в `mkga/__main__.py`.
4. **Фейковый КОМПАС:** дополнить `mkga/core/fake.py` (`Sketchs`, `Extrusions` с `Depth`/`Direction`/`ExtrusionType`/`OperationResult`, `SubFeatures`, `ResultBodies`/`GetGabarit`, переменные,
   `KompasObject.Document3D`) настолько, чтобы `summarize` работал на фейке; `render_image` на фейке пишет заглушку PNG.
5. **`tools/probe_ai_api.py`** оставить как исследовательский скрипт, но заменить его внутренности вызовами `mkga.core.inspect3d`.

## Файлы

`mkga/core/api5.py`, `mkga/core/inspect3d.py`, `mkga/core/fake.py`, `mkga/__main__.py`, `tests/test_inspect3d.py`, `tests/test_live_inspect.py`, `docs/MODEL3D.md` (раздел про чтение).

## Критерии готовности

- Тесты на фейке: структура сводки, порядок и параметры `tree`, ошибка «файл открыт», что `Close` вызывается даже при исключении.
- Живой тест (`MKGA_LIVE_KOMPAS=1`): строится цилиндр R10x20 с отверстием R3 (как в образце), сохраняется во временную папку, документ закрывается; `summarize` возвращает габарит
  (-10,-10,0,10,10,20) и объём по формуле (1e-6); `tree` содержит два эскиза и две операции выдавливания (результат 1 и 2); `render_image` создаёт PNG (заголовок `\x89PNG`, размер > 2 КБ) и JPG;
  `Documents.Count` до и после одинаков.
- Прогон на v25 записан в `docs/COMPATIBILITY.md`; прогон на v24 сделать человеку (если нет v24, написать «не выполнено»).

## Как проверить без КОМПАС

Тесты на фейке. Живую часть подготовить и честно пометить «не выполнена».

## Ловушки

- API5 по имени не отвечает: только по номеру члена (`QueryInterface` + `memid`). В API7 растрового экспорта документа нет (`SaveAs("x.png")` сохраняет `.m3d`).
- Формат картинки задаёт поле `format` (3 PNG, 2 JPG), а не расширение. Без `format` получится BMP.
- `FeatureType` у элементов дерева всегда 105: тип определять по коллекции, где элемент найден.
- Скрытый документ виден в `Documents.Count`, пока открыт; не оставлять открытым при ошибке. После работы проверять, что активный документ пользователя не менялся.
- Временные файлы КОМПАС (`~$*`) могут держаться секунду: `TemporaryDirectory(ignore_cleanup_errors=True)`.
