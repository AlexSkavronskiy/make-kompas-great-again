### 4.1. Формат `*.mkga.json`, `schema: 1` (нормативный)

```json
{
  "schema": 1,
  "name": "Втулка 20x6x20",
  "params": {"D": 20, "d": 6, "L": 20},
  "ops": [
    {"op": "sketch", "id": "s1", "plane": "XOY", "shapes": [{"circle": {"x": 0, "y": 0, "r": "D/2"}}]},
    {"op": "extrude", "sketch": "s1", "depth": "L"},
    {"op": "sketch", "id": "s2", "plane": "XOY", "shapes": [{"circle": {"x": 0, "y": 0, "r": "d/2"}}]},
    {"op": "cut_extrude", "sketch": "s2", "direction": "both"},
    {"op": "thread", "radius": "d/2"}
  ],
  "props": {"title": "Втулка 20x6x20", "marking": "", "material": {"name": "Сталь 45", "density_g_cm3": 7.85},
            "spec_section": 30, "color": [180, 180, 190]},
  "expect": {"volume_mm3": "pi*(D**2-d**2)*L/4", "volume_tol": 1e-6, "bbox_mm": [-10, -10, 0, 10, 10, 20], "bbox_tol_mm": 0.001}
}
```

Правила формата:

- **Единицы:** мм и градусы. Числа JSON или строки-выражения.
- **Выражения** (любое числовое поле): число или строка с арифметикой над `params`. Разрешено: числа, имена из `params`, `+ - * / **`,
  скобки, унарный минус, `pi`, функции `sqrt sin cos tan asin acos atan min max abs round` (углы тригонометрии в градусах).
  Вычисляется **разбором AST с белым списком**, не `eval` (никакого произвольного кода, п. 6.1).
- **`ops`** выполняются по порядку; поле `op`:
  - `sketch`: `id` (уникальный), `plane` (`XOY`, `XOZ`, `YOZ`), `shapes` (список объектов с ровно одним ключом): `circle {x,y,r}`,
    `line {x1,y1,x2,y2}`, `arc {cx,cy,r,start_deg,end_deg}`, `polyline {points:[[x,y],...], closed}`, `rect {x,y,w,h}`,
    `polygon {sides, cx, cy, circumradius | across_flats, angle_deg}`. Соответствует `mkga.core.model3d.Sketch`.
  - `extrude`: `sketch`, `depth`, `direction` (`normal` по умолчанию, `reverse`, `both`, `middle`), необязательное `depth2`.
  - `cut_extrude`: `sketch`, `depth` (нет поля = сквозной), `direction` как у `extrude`.
  - `revolve`: `sketch`, `axis` (`OX`, `OY`, `OZ`, по умолчанию `OY`), `angle` (по умолчанию 360), `cut` (булево).
  - `thread`: `radius`, необязательные `length` (нет = на всю длину цилиндра), `start_near` `[x,y,z]`, `face_index`.
- **`props`** (необязательно): `title` (Наименование), `marking`, `material {name, density_g_cm3}`, `spec_section` (25 стандартные, 30 прочие),
  `object_type` (по умолчанию не меняется; проверено значение «Стандартное изделие»), `color [r,g,b]`.
- **`expect`** (необязательно, но рекомендуется для рецептов от ИИ): `volume_mm3` с допуском `volume_tol` (относительный, по умолчанию 1e-3
  для рецептов от ИИ и 1e-6 для рецептов с формулой), `bbox_mm` [x1,y1,z1,x2,y2,z2] с допуском `bbox_tol_mm`.
- **Лимиты:** не более 200 операций, 50 фигур в эскизе, 50 параметров, |значение| не больше 10000 мм, длина выражения не больше 200 символов.
  Нарушение: ошибка проверки до обращения к КОМПАС.
- Поле `schema` другое или неизвестные ключи верхнего уровня: ошибка (не «молча игнорировать»).
- Рецепт хранится рядом с деталью: `Втулка.m3d` и `Втулка.mkga.json`. Файл рецепта это данные пользователя, пишется только через сессию отката.

Пример готового рецепта (docs/recipes/01-bushing.mkga.json):

```json
{
  "schema": 1,
  "name": "Втулка 20x6x20; V = pi/4*(D^2 - d^2)*L",
  "params": {
    "D": 20,
    "d": 6,
    "L": 20
  },
  "ops": [
    {
      "op": "sketch",
      "id": "outer",
      "plane": "XOY",
      "shapes": [
        {
          "circle": {
            "x": 0,
            "y": 0,
            "r": "D/2"
          }
        }
      ]
    },
    {
      "op": "extrude",
      "sketch": "outer",
      "depth": "L"
    },
    {
      "op": "sketch",
      "id": "bore",
      "plane": "XOY",
      "shapes": [
        {
          "circle": {
            "x": 0,
            "y": 0,
            "r": "d/2"
          }
        }
      ]
    },
    {
      "op": "cut_extrude",
      "sketch": "bore",
      "direction": "both"
    }
  ],
  "props": {
    "title": "Втулка 20x6x20",
    "material": {
      "name": "Сталь 45",
      "density_g_cm3": 7.85
    }
  },
  "expect": {
    "volume_mm3": "pi/4*(D**2 - d**2)*L",
    "volume_tol": 1e-06,
    "bbox_mm": ["-D/2", "-D/2", 0, "D/2", "D/2", "L"],
    "bbox_tol_mm": 0.001
  }
}
```
