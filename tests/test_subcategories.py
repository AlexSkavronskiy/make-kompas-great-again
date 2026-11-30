"""Подгруппы каталога (внутри папок дерева): данные и разбиение. Окно: tests/test_components.py (test_subgroups_*)."""

import json
import sys
import unittest
from pathlib import Path

MOD = Path(__file__).resolve().parent.parent / "mods" / "components"
sys.path.insert(0, str(MOD))

from mkga_components.catalog import load_catalog, validate  # noqa: E402

DATA = MOD / "data"
CAT = load_catalog(DATA)


class SubcategoryDataTests(unittest.TestCase):
    def test_every_folder_with_subgroups_places_all_its_standards_in_them(self):
        for cid, subs in CAT.subcategories.items():
            if not subs:
                continue
            ids = {sid for sid, _ in subs}
            for std in CAT.in_category(cid):
                self.assertIn(std.subcategory, ids, f"{std.id}: подгруппа «{std.subcategory}» не описана в categories.json")

    def test_no_empty_subgroups_and_names_are_unique(self):
        for cid, subs in CAT.subcategories.items():
            used = {s.subcategory for s in CAT.in_category(cid)}
            for sid, name in subs:
                self.assertIn(sid, used, f"{cid}/{sid}: подгруппа пуста")
            self.assertEqual(len({n for _, n in subs}), len(subs))
            self.assertEqual(len({i for i, _ in subs}), len(subs))

    def test_subgroups_follow_the_declared_order_and_keep_ungrouped_at_the_end(self):
        std = CAT.in_category("profiles")
        groups = CAT.subgroups("profiles", std)
        self.assertEqual([g[0] for g in groups], [sid for sid, _ in CAT.subcategories["profiles"]])
        self.assertEqual(sum(len(g[2]) for g in groups), len(std))
        # стандарт без подгруппы показывается прямо в папке, после подгрупп; неизвестная подгруппа не теряется
        from dataclasses import replace
        loose = replace(std[0], id="loose", subcategory="")
        odd = replace(std[0], id="odd", subcategory="новая")
        groups = CAT.subgroups("profiles", std + [loose, odd])
        self.assertEqual(groups[-1][0], "")
        self.assertEqual([s.id for s in groups[-1][2]], ["loose"])
        self.assertIn("новая", [g[0] for g in groups])

    def test_validate_rejects_non_string_subcategory(self):
        data = json.loads((DATA / "standards" / "din-912.json").read_text(encoding="utf-8"))
        self.assertEqual(validate(data), [])
        data["subcategory"] = 5
        self.assertTrue(any("subcategory" in e for e in validate(data)))

    def test_profiles_are_split_by_kind(self):
        names = {sid: name for sid, name in CAT.subcategories["profiles"]}
        by = {s.id: s.subcategory for s in CAT.in_category("profiles")}
        self.assertEqual(names[by["profile-30"]], "Профиль алюминиевый")
        self.assertEqual(names[by["t-bolt"]], "Гайки и болты для паза")
        self.assertEqual(names[by["plate-x"]], "Пластины-соединители")
        self.assertEqual(names[by["roller-v"]], "Ролики для V-паза")


if __name__ == "__main__":
    unittest.main()
