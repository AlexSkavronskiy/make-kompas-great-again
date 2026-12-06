import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from mkga.installer import (
    INSTALL, KEEP, REMOVE, REPLACE, InstallError, install_zip, list_installed, plan_install, plan_install_entry,
    plan_uninstall, sha256_file, uninstall,
)
from tests.helpers import good_manifest, make_zip


class InstallerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.mods = self.tmp / "mods"

    def tearDown(self):
        self._tmp.cleanup()

    def test_install_list_uninstall(self):
        z = make_zip(self.tmp / "a.zip", good_manifest())
        m = install_zip(z, self.mods, expected_id="demo-mod", expected_sha256=sha256_file(z))
        self.assertEqual(m.id, "demo-mod")
        self.assertTrue((self.mods / "demo-mod" / "main.py").is_file())
        self.assertEqual([x.id for x in list_installed(self.mods)], ["demo-mod"])
        self.assertTrue(uninstall("demo-mod", self.mods))
        self.assertEqual(list_installed(self.mods), [])
        self.assertFalse(uninstall("demo-mod", self.mods))

    def test_single_top_folder(self):
        z = make_zip(self.tmp / "a.zip", good_manifest(), prefix="demo-mod-v1/")
        install_zip(z, self.mods)
        self.assertTrue((self.mods / "demo-mod" / "mkga-mod.json").is_file())

    def test_update_replaces_old_version(self):
        install_zip(make_zip(self.tmp / "a.zip", good_manifest(), extra={"old.txt": "x"}), self.mods)
        install_zip(make_zip(self.tmp / "b.zip", good_manifest(version="2.0.0")), self.mods)
        self.assertFalse((self.mods / "demo-mod" / "old.txt").exists())
        self.assertEqual(list_installed(self.mods)[0].version, "2.0.0")
        self.assertEqual([p.name for p in self.mods.iterdir()], ["demo-mod"])  # без временных папок

    def test_wrong_hash(self):
        z = make_zip(self.tmp / "a.zip", good_manifest())
        with self.assertRaisesRegex(InstallError, "хеш"):
            install_zip(z, self.mods, expected_sha256="0" * 64)
        self.assertFalse((self.mods / "demo-mod").exists())

    def test_wrong_id(self):
        z = make_zip(self.tmp / "a.zip", good_manifest())
        with self.assertRaisesRegex(InstallError, "id"):
            install_zip(z, self.mods, expected_id="other")

    def test_zip_slip_rejected(self):
        z = make_zip(self.tmp / "a.zip", good_manifest(), extra={"../evil.txt": "x"})
        with self.assertRaisesRegex(InstallError, "небезопасный"):
            install_zip(z, self.mods)
        self.assertFalse((self.tmp / "evil.txt").exists())

    def test_absolute_path_rejected(self):
        z = make_zip(self.tmp / "a.zip", good_manifest(), extra={"/abs.txt": "x"})
        with self.assertRaises(InstallError):
            install_zip(z, self.mods)

    def test_missing_entry_and_manifest(self):
        z = self.tmp / "a.zip"
        with zipfile.ZipFile(z, "w") as zf:
            zf.writestr("readme.txt", "no manifest")
        with self.assertRaises(InstallError):
            install_zip(z, self.mods)
        z2 = self.tmp / "b.zip"
        import json
        with zipfile.ZipFile(z2, "w") as zf:
            zf.writestr("mkga-mod.json", json.dumps(good_manifest()))
        with self.assertRaisesRegex(InstallError, "entry"):
            install_zip(z2, self.mods)

    def test_not_a_zip(self):
        p = self.tmp / "a.zip"
        p.write_text("not a zip")
        with self.assertRaisesRegex(InstallError, "zip"):
            install_zip(p, self.mods)


def _snapshot(folder: Path) -> list[tuple[str, int]]:
    """Состояние папки (пути и размеры): план не должен ничего в ней менять."""
    if not folder.exists():
        return []
    return sorted((str(p.relative_to(folder)), p.stat().st_size if p.is_file() else -1) for p in folder.rglob("*"))


class PlanTests(unittest.TestCase):
    """План установки и удаления (T06): без побочных эффектов, те же проверки архива, что и у установки."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.mods = self.tmp / "mods"

    def tearDown(self):
        self._tmp.cleanup()

    def test_plan_install_new_mod_touches_nothing(self):
        z = make_zip(self.tmp / "a.zip", good_manifest(), extra={"data/x.json": "{}"})
        before = _snapshot(self.tmp)
        (change,) = plan_install(z, self.mods, expected_id="demo-mod")
        self.assertEqual(_snapshot(self.tmp), before)            # ни папки модов, ни временных файлов
        self.assertFalse(self.mods.exists())
        self.assertEqual((change.kind, change.path, change.mod_id, change.version, change.files),
                         (INSTALL, str(self.mods / "demo-mod"), "demo-mod", "1.2.3", 3))
        self.assertEqual(change.size, len(json.dumps(good_manifest(), ensure_ascii=False).encode("utf-8"))
                         + len(b"def run(ctx):\n    return 'ok'\n") + 2)

    def test_plan_install_over_old_version_names_it_and_keeps_data(self):
        install_zip(make_zip(self.tmp / "a.zip", good_manifest(version="1.0.0")), self.mods)
        (self.tmp / "data" / "demo-mod").mkdir(parents=True)
        z = make_zip(self.tmp / "b.zip", good_manifest(version="2.0.0"), prefix="demo-mod-v2/")
        before = _snapshot(self.tmp)
        replace, keep = plan_install(z, self.mods)
        self.assertEqual(_snapshot(self.tmp), before)
        self.assertEqual((replace.kind, replace.old_version, replace.version, replace.files), (REPLACE, "1.0.0", "2.0.0", 2))
        self.assertEqual((keep.kind, keep.path), (KEEP, str(self.tmp / "data" / "demo-mod")))

    def test_plan_install_rejects_what_install_rejects(self):
        cases = {
            "небезопасный": make_zip(self.tmp / "slip.zip", good_manifest(), extra={"../evil.txt": "x"}),
            "entry": self.tmp / "noentry.zip",
            "нет mkga-mod.json": self.tmp / "nomanifest.zip",
            "zip": self.tmp / "text.zip",
            "id": make_zip(self.tmp / "id.zip", good_manifest()),
        }
        with zipfile.ZipFile(cases["entry"], "w") as zf:
            zf.writestr("mkga-mod.json", json.dumps(good_manifest()))
        with zipfile.ZipFile(cases["нет mkga-mod.json"], "w") as zf:
            zf.writestr("readme.txt", "no manifest")
        cases["zip"].write_text("not a zip")
        for text, archive in cases.items():
            with self.subTest(text), self.assertRaisesRegex(InstallError, text):
                plan_install(archive, self.mods, expected_id="other" if text == "id" else None)
        with self.assertRaisesRegex(InstallError, "архив"):
            plan_install(self.tmp / "missing.zip", self.mods)
        self.assertFalse(self.mods.exists())

    def test_plan_install_entry_needs_no_network(self):
        from mkga.registry import RegistryEntry
        entry = RegistryEntry("demo-mod", "Демо", "d", "o/r", "v1.2.3", "0" * 64)
        (change,) = plan_install_entry(entry, self.mods)
        self.assertEqual((change.kind, change.version, change.files, change.size), (INSTALL, "1.2.3", None, None))
        self.assertFalse(self.mods.exists())

    def test_plan_uninstall(self):
        self.assertEqual(plan_uninstall("demo-mod", self.mods), [])
        install_zip(make_zip(self.tmp / "a.zip", good_manifest(), extra={"pkg/x.py": "12345"}), self.mods)
        (self.tmp / "data" / "demo-mod").mkdir(parents=True)
        before = _snapshot(self.tmp)
        remove, keep = plan_uninstall("demo-mod", self.mods)
        self.assertEqual(_snapshot(self.tmp), before)
        self.assertEqual((remove.kind, remove.path, remove.name, remove.version, remove.files),
                         (REMOVE, str(self.mods / "demo-mod"), "Демо", "1.2.3", 3))
        self.assertEqual(keep.kind, KEEP)
        with self.assertRaises(InstallError):
            (self.tmp / "outside").mkdir()
            plan_uninstall("../outside", self.mods)


if __name__ == "__main__":
    unittest.main()
