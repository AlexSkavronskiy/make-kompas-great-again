"""Путь папок программы для Проводника под Python из Microsoft Store (`mkga.appdata.visible_path`)."""
import os
import unittest

from mkga.appdata import package_family_name, visible_path

ENV = {"LOCALAPPDATA": r"C:\Users\f\AppData\Local", "APPDATA": r"C:\Users\f\AppData\Roaming"}
FAMILY = "PythonSoftwareFoundation.Python.3.12_qbz5n2kfra8p0"
CACHE = r"C:\Users\f\AppData\Local\Packages" + "\\" + FAMILY + r"\LocalCache"


def norm(p) -> str:
    return str(p).replace("/", "\\")


class VisiblePathTests(unittest.TestCase):
    def test_not_packaged_returns_same_path(self):
        p = r"C:\Users\f\AppData\Local\MKGA\logs"
        self.assertEqual(norm(visible_path(p, family="", env=ENV, exists=lambda _p: True)), p)

    def test_local_redirected_when_cache_exists(self):
        got = visible_path(r"C:\Users\f\AppData\Local\MKGA\logs", family=FAMILY, env=ENV, exists=lambda _p: True)
        self.assertEqual(norm(got), CACHE + r"\Local\MKGA\logs")

    def test_roaming_redirected(self):
        got = visible_path(r"C:\Users\f\AppData\Roaming\MKGA\mods", family=FAMILY, env=ENV, exists=lambda _p: True)
        self.assertEqual(norm(got), CACHE + r"\Roaming\MKGA\mods")

    def test_case_insensitive(self):
        got = visible_path(r"c:\users\F\appdata\local\MKGA\logs", family=FAMILY, env=ENV, exists=lambda _p: True)
        self.assertEqual(norm(got), CACHE + r"\Local\MKGA\logs")

    def test_kept_when_redirected_folder_missing(self):
        p = r"C:\Users\f\AppData\Local\MKGA\logs"
        self.assertEqual(norm(visible_path(p, family=FAMILY, env=ENV, exists=lambda _p: False)), p)

    def test_outside_appdata_untouched(self):
        p = r"D:\Work\MKGA\logs"
        self.assertEqual(norm(visible_path(p, family=FAMILY, env=ENV, exists=lambda _p: True)), p)

    def test_path_already_inside_package_untouched(self):
        p = CACHE + r"\Local\MKGA\logs"
        self.assertEqual(norm(visible_path(p, family=FAMILY, env=ENV, exists=lambda _p: True)), p)

    @unittest.skipIf(os.name == "nt", "на Windows ответ зависит от того, какой Python запущен")
    def test_package_family_name_off_windows(self):
        self.assertIsNone(package_family_name())


if __name__ == "__main__":
    unittest.main()
