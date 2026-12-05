# Контракт новой формы детали (C04)

Каждая новая форма живёт в своём модуле `mkga_components/shape_<имя>.py`. Модуль экспортирует три словаря, ядро мода
подключает их само (`shapes.EXTRA_MODULES`, `shapes._load_extra`; там же регистрируются чертежи и расшифровки):

```python
SHAPES: dict[str, Shape]                 # id формы -> shapes.Shape(...)
DRAWERS: dict[str, Callable]             # id формы -> draw_<форма>(dims, length=None) -> drawing.Drawing
LEGENDS: dict[str, list[tuple[str, str, str]]]   # id формы -> [(буква, смысл по-русски, ключ размера; "" для длины l)]
```

`shapes.py`, `drawing.py`, `catalog.py`, `builder.py` и `mkga/core/*` НЕ править. Импортировать из них можно:

```python
from .shapes import Shape, ShapeError, revolved_volume, hexagon_area, hex_chamfer_volume, internal_minor_diameter, \
    _need, _positive, _revolve_profile, TAN30, Point
from .drawing import Drawing, Line, Circle, Poly, OUTLINE, THIN, CENTER, HIDDEN, dim_h, dim_v, num, _poly, _rect, \
    _center_h, _center_v, _finish
```
(`from .shapes import ...` внутри модуля формы работает: модуль грузится в самом конце shapes.py.)

## Shape

`Shape(id, title, required, has_length, threaded, check, volume, build, volume_tol=1e-6, verify=None)`, см. shapes.py:

- `check(dims, length)`: ShapeError с понятным русским текстом для невозможных размеров (всё, что сломает построение).
- `volume(dims, length)`: ТОЧНЫЙ объём построенного тела в мм³ (формулой: теорема Паппа `revolved_volume` для тел
  вращения, площадь × толщина для выдавливаний, минус вырезы). Это главная проверка: на живом КОМПАС объём построенной
  детали сверяется с этим числом с допуском `volume_tol` (по умолчанию 1e-6; у форм с коническими фасками он шире, а точность держит `verify`). Поэтому модель должна строить РОВНО то, что считает
  формула: если упрощаете (без зубьев, без витков резьбы, без скруглений), упрощайте и формулу, и опишите в `notes` JSON.
- `build(part, dims, length)`: построение через `mkga.core.model3d.Part` ТОЛЬКО существующими операциями:
  `part.sketch("XOY"|"XOZ"|"YOZ")` с `circle`, `line`, `arc`, `polyline`, `rect`, `regular_polygon`;
  `part.extrude(sk, depth, direction=normal|reverse|both|middle)`, `part.cut_extrude(...)`,
  `part.revolve(sk, axis="OX"|"OY"|"OZ", cut=False)`, `part.thread(radius, length=None, start_near=(x,y,z))`.
  Новых операций (фаски, скругления, смещённые плоскости, массивы) нет и добавлять нельзя.
  Обязательно прочитайте `../../docs/MODEL3D.md` (направления выдавливания, знаки осей эскиза на XOZ/YOZ, ловушки) и посмотрите
  соседние формы в shapes.py как образец (`_bolt_build`, `_nut_build`, `_pin_build`, `_tbolt_build`).
- Правило осей мода: ось детали это OY, верх детали в плоскости XOZ (y = 0) или симметрично ей, тело ниже (y < 0).
- Резьба только условным изображением `part.thread` (на цилиндрической грани радиуса d/2 или отверстия D1/2).

## Чертёж

Упрощённый 2D-чертёж: вид сбоку и при необходимости вид с торца, размерные линии с буквами как в стандарте
(образцы `draw_pin`, `draw_lead_screw`, `draw_bolt` в drawing.py). Заканчивается `_finish(prims, regions, caption)`.

## Данные

`../data/standards/<id>.json` по образцу соседних файлов и [`../docs/ADDING_PARTS.md`](../docs/ADDING_PARTS.md): `id`, `category`, `subcategory`, `number`,
`aliases`, `kind_name`, `full_name`, `section: "standard"`, `shape`, `classes`, `lengths` (если есть длина), `source`,
`verified: false`, `notes`, `sizes` (`lmin`/`lmax` у типоразмеров с длиной). Числа только из черновика с источником,
который дан в задании (ничего не выдумывать; нет числа, нет типоразмера). Ключи типоразмеров вида "M8", "M2.5", для
штифтов "6" и т.п. как в iso-2338.json.

## Тесты (свои файлы)

- `tests/test_shape_<имя>.py` (без КОМПАС, без окон): таблица грузится без ошибок (`load_catalog(...).problems` пусто
  для вашего файла), `check` принимает каждую пару (типоразмер, длина из `lengths_for`) и отклоняет заведомо плохие
  размеры; объём сверяется с НЕЗАВИСИМЫМ расчётом для одного-двух типоразмеров (другой способ счёта, например через
  цилиндры и конусы, а не тот же код); `drawing.draw` и `drawing.legend` работают для каждого типоразмера;
  деталь создаётся на фейковом КОМПАС через `builder.create_part` (образец: `BuilderTests` в tests/test_components.py,
  там же как подменить `verify_volume` на фейке); имя файла и «Наименование» правильные.
- `tests/test_live_shape_<имя>.py`: живой тест по образцу `tests/test_live_components.py` (класс с `skipUnless(LIVE)`,
  2-3 типоразмера: деталь строится, объём совпал, файл сохранён). Сами вы его НЕ запускаете (КОМПАС нет), его запустит
  оркестратор.

Запуск своих тестов: `python -m unittest tests.test_shape_<имя> -v` из корня репозитория. НЕ запускать
`tests.test_components` и весь набор целиком (там тесты окон, они открывают окна на рабочем столе).
