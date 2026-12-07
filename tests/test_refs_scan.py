"""Поиск сборок, которые используют файл (`mkga/core/refs_scan.py`, задача M01, п. 2).

Синтетические `.a3d` (ZIP с записью `Sources` в UTF-16), как в `tests/test_vcs_refs.py`. КОМПАС не нужен:
проверяются прямые и косвенные ссылки, регистр, Windows-пути на Linux, циклы, битые файлы и режим без
рекурсии. Отдельно читается сырая запись настоящей сборки v25 (`tests/data/a13/sources.bin`).
"""

from __future__ import annotations

import os
import tempfile
import unittest
import zipfile
from pathlib import Path

from mkga.core import refs_scan
from mkga.core.refs_scan import RefHit, ScanResult, build_ref_graph, find_users


def sources_xml(paths: list[str], *, as_text: bool = False) -> bytes:
    """`Sources` как на v25: XML в UTF-16 с меткой; рядом служебные суммы (их брать нельзя)."""
    if as_text:
        items = "".join(f"<Component><Hash>9f86d081</Hash><Path>{p}</Path></Component>" for p in paths)
    else:
        items = "".join(f'<Source Index="{i}" FileName="{p}" Checksum="ab12cd34"/>' for i, p in enumerate(paths))
    text = f'<?xml version="1.0" encoding="UTF-16"?>\r\n<Sources Version="1">{items}</Sources>'
    return text.encode("utf-16")


def write_a3d(path: Path, paths: list[str], *, as_text: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("FileInfo", "<FileInfo/>".encode("utf-16"))
        zf.writestr("Sources", sources_xml(paths, as_text=as_text))
        zf.writestr("Contents", b"\x00\x01binary")
    return path


def touch(path: Path, data: bytes = b"part") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


class RefsScanCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.project = self.tmp / "Проект"
        self.project.mkdir()
        self.target = touch(self.project / "Детали" / "Корпус.m3d")


class DirectTests(RefsScanCase):
    def test_direct_hit_and_not_referenced(self):
        a = write_a3d(self.project / "Сборка.a3d", ["Детали\\Корпус.m3d"])
        write_a3d(self.project / "Другая.a3d", ["Детали\\Крышка.m3d"])
        result = find_users(self.target, self.project)
        self.assertIsInstance(result, ScanResult)
        self.assertEqual(result.target, self.target)
        self.assertEqual(result.scanned, 2)
        self.assertEqual(result.errors, [])
        self.assertEqual(len(result.hits), 1)
        hit = result.hits[0]
        self.assertIsInstance(hit, RefHit)
        self.assertEqual(hit.assembly, a)
        self.assertEqual(hit.raw, "Детали\\Корпус.m3d")
        self.assertTrue(hit.direct)
        self.assertEqual(hit.chain, (a, self.target))

        other = find_users(self.project / "Детали" / "Крышка.m3d", self.project)
        self.assertEqual([h.assembly for h in other.hits], [self.project / "Другая.a3d"])
        self.assertEqual(find_users(self.project / "Нет такой.m3d", self.project).hits, [])

    def test_case_differences(self):
        a = write_a3d(self.project / "Сборка.a3d", ["детали\\корпус.M3D"])
        result = find_users(self.project / "Детали" / "КОРПУС.m3d", self.project)
        self.assertEqual(len(result.hits), 1)
        self.assertEqual(result.hits[0].assembly, a)
        self.assertTrue(result.hits[0].direct)
        self.assertEqual(result.hits[0].raw, "детали\\корпус.M3D")

    def test_relative_target_from_folder(self):
        a = write_a3d(self.project / "Сборка.a3d", ["Детали\\Корпус.m3d"])
        result = find_users("Детали/Корпус.m3d", self.project)
        self.assertEqual([h.assembly for h in result.hits], [a])
        self.assertEqual(result.target, Path("Детали/Корпус.m3d"))

    @unittest.skipIf(os.name == "nt", "на Windows путь с диском проверяется на диске")
    def test_windows_absolute_and_unc_refs_on_linux(self):
        a = write_a3d(self.project / "Сборка.a3d", [r"D:\Общая папка\Деталь.m3d",
                                                     r"\\server\share\Узел.a3d"])
        hit = find_users(r"D:\Общая папка\Деталь.m3d", self.project).hits
        self.assertEqual([h.assembly for h in hit], [a])
        self.assertEqual(hit[0].raw, r"D:\Общая папка\Деталь.m3d")
        self.assertTrue(hit[0].direct)
        # Тот же путь с прямыми слешами и другим регистром: это тот же файл Windows.
        self.assertEqual(len(find_users("d:/общая папка/деталь.M3D", self.project).hits), 1)
        unc = find_users(r"\\server\share\Узел.a3d", self.project)
        self.assertEqual([h.assembly for h in unc.hits], [a])

    def test_real_v25_sources_sample(self):
        raw = (Path(__file__).parent / "data" / "a13" / "sources.bin").read_bytes()
        assembly = self.project / "Сборка.a3d"
        with zipfile.ZipFile(assembly, "w") as zf:
            zf.writestr("Sources", raw)
        target = touch(self.tmp / "outside" / "Покупная.m3d")
        result = find_users(target, self.project)
        self.assertEqual(len(result.hits), 1)
        self.assertEqual(result.hits[0].raw, "..\\outside\\Покупная.m3d")
        self.assertTrue(result.hits[0].direct)


class IndirectTests(RefsScanCase):
    def test_indirect_through_subassembly(self):
        b = write_a3d(self.project / "Узлы" / "Узел.a3d", ["..\\Детали\\Корпус.m3d"])
        a = write_a3d(self.project / "Сборка.a3d", ["Узлы\\Узел.a3d"])
        write_a3d(self.project / "Посторонняя.a3d", ["Детали\\Крышка.m3d"])
        result = find_users(self.target, self.project)
        self.assertEqual(result.scanned, 3)
        by_assembly = {h.assembly: h for h in result.hits}
        self.assertEqual(set(by_assembly), {a, b})
        self.assertTrue(by_assembly[b].direct)
        self.assertEqual(by_assembly[b].chain, (b, self.target))
        self.assertFalse(by_assembly[a].direct)
        self.assertEqual(by_assembly[a].raw, "Узлы\\Узел.a3d")
        self.assertEqual(by_assembly[a].chain, (a, b, self.target))
        # Прямые раньше косвенных.
        self.assertEqual([h.direct for h in result.hits], [True, False])

    def test_indirect_false_only_direct(self):
        b = write_a3d(self.project / "Узлы" / "Узел.a3d", ["..\\Детали\\Корпус.m3d"])
        write_a3d(self.project / "Сборка.a3d", ["Узлы\\Узел.a3d"])
        result = find_users(self.target, self.project, indirect=False)
        self.assertEqual([h.assembly for h in result.hits], [b])
        self.assertTrue(result.hits[0].direct)

    def test_cycle_does_not_loop(self):
        a = write_a3d(self.project / "A.a3d", ["B.a3d"])
        b = write_a3d(self.project / "B.a3d", ["A.a3d", "Детали\\Корпус.m3d"])
        result = find_users(self.target, self.project)
        by_assembly = {h.assembly: h for h in result.hits}
        self.assertEqual(set(by_assembly), {a, b})
        self.assertTrue(by_assembly[b].direct)
        self.assertFalse(by_assembly[a].direct)
        self.assertEqual(by_assembly[a].chain, (a, b, self.target))

    def test_assembly_target_is_not_its_own_user_through_cycle(self):
        a = write_a3d(self.project / "A.a3d", ["B.a3d"])
        b = write_a3d(self.project / "B.a3d", ["A.a3d"])
        result = find_users(a, self.project)
        self.assertEqual([h.assembly for h in result.hits], [b])
        self.assertTrue(result.hits[0].direct)
        self.assertEqual(result.hits[0].chain, (b, a))

    def test_recursive_false(self):
        b = write_a3d(self.project / "Узлы" / "Узел.a3d", ["..\\Детали\\Корпус.m3d"])
        a = write_a3d(self.project / "Сборка.a3d", ["Узлы\\Узел.a3d"])
        deep = find_users(self.target, self.project, recursive=True)
        self.assertEqual({h.assembly for h in deep.hits}, {a, b})
        shallow = find_users(self.target, self.project, recursive=False)
        self.assertEqual(shallow.hits, [])
        self.assertEqual(shallow.scanned, 1)
        # Прямая ссылка сборки верхнего уровня находится и без рекурсии.
        write_a3d(self.project / "Сборка.a3d", ["Детали\\Корпус.m3d"])
        self.assertEqual([h.assembly for h in find_users(self.target, self.project, recursive=False).hits], [a])


class ErrorTests(RefsScanCase):
    def test_corrupt_zip_is_error_not_exception(self):
        good = write_a3d(self.project / "Сборка.a3d", ["Детали\\Корпус.m3d"])
        bad = touch(self.project / "Битая.a3d", b"this is not a zip")
        result = find_users(self.target, self.project)
        self.assertEqual([h.assembly for h in result.hits], [good])
        self.assertEqual(result.scanned, 2)   # обе сборки найдены, одна не прочиталась
        self.assertEqual([path for path, _reason in result.errors], [bad])
        self.assertIn("не удалось прочитать", result.errors[0][1])
        self.assertIn("ZIP", result.errors[0][1])

    def test_corrupt_only_no_hits(self):
        bad = touch(self.project / "Битая.a3d", b"not zip")
        result = find_users(self.target, self.project)
        self.assertEqual(result.hits, [])
        self.assertEqual([path for path, _ in result.errors], [bad])

    def test_scan_does_not_write_anything(self):
        write_a3d(self.project / "Сборка.a3d", ["Детали\\Корпус.m3d"])
        write_a3d(self.project / "Узлы" / "Узел.a3d", ["..\\Детали\\Корпус.m3d"])
        before = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in self.tmp.rglob("*") if p.is_file()}
        find_users(self.target, self.project)
        build_ref_graph(self.project)
        after = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in self.tmp.rglob("*") if p.is_file()}
        self.assertEqual(before, after)


class GraphTests(RefsScanCase):
    def test_graph_content_and_errors(self):
        a = write_a3d(self.project / "Сборка.a3d", ["Детали\\Корпус.m3d", "Узлы\\Узел.a3d"])
        write_a3d(self.project / "Узлы" / "Узел.a3d", ["..\\Детали\\Корпус.m3d"])
        graph, errors = build_ref_graph(self.project)
        self.assertEqual(errors, [])
        self.assertEqual(graph[a], [
            ("Детали\\Корпус.m3d", self.project / "Детали" / "Корпус.m3d"),
            ("Узлы\\Узел.a3d", self.project / "Узлы" / "Узел.a3d"),
        ])
        self.assertEqual(set(graph), {a, self.project / "Узлы" / "Узел.a3d"})

    def test_graph_non_recursive_and_skip_service_dirs(self):
        top = write_a3d(self.project / "Сборка.a3d", ["Детали\\Корпус.m3d"])
        write_a3d(self.project / "Узлы" / "Узел.a3d", ["..\\Детали\\Корпус.m3d"])
        write_a3d(self.project / ".git" / "Скрытая.a3d", ["Детали\\Корпус.m3d"])
        write_a3d(self.project / ".mkga" / "summaries" / "Старая.a3d", ["Детали\\Корпус.m3d"])
        write_a3d(self.project / "backups" / "Копия.a3d", ["Детали\\Корпус.m3d"])
        write_a3d(self.project / "~$lock.a3d", ["Детали\\Корпус.m3d"])
        graph, _errors = build_ref_graph(self.project)
        self.assertEqual(set(graph), {top, self.project / "Узлы" / "Узел.a3d"})
        graph_top, _errors = build_ref_graph(self.project, recursive=False)
        self.assertEqual(set(graph_top), {top})

    def test_graph_errors_do_not_raise(self):
        bad = touch(self.project / "Битая.a3d", b"x")
        graph, errors = build_ref_graph(self.project)
        self.assertEqual(graph, {})
        self.assertEqual([path for path, _ in errors], [bad])
        self.assertIn("не удалось прочитать", errors[0][1])

    def test_module_has_no_write_api(self):
        # Модуль только читает: у него нет ни записи ZIP, ни функций изменения файлов.
        self.assertEqual(refs_scan.__all__, ["RefHit", "ScanResult", "build_ref_graph", "find_users"])


if __name__ == "__main__":
    unittest.main()