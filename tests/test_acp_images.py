"""Тесты A20: картинки из ACP в переписке и окно просмотра внутри мода."""

from __future__ import annotations

import base64
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
MOD_DIR = ROOT / "mods" / "agent"
if str(MOD_DIR) not in sys.path:
    sys.path.insert(0, str(MOD_DIR))

from mkga.ai import acp_images  # noqa: E402
from mkga.ai.acp_images import allowed_image_dirs, extract_images  # noqa: E402
from mkga.png import Pixels, encode  # noqa: E402
from tests.test_ui import display_available  # noqa: E402

PNG = encode(Pixels(4, 2, bytes([
    255, 0, 0, 255, 0, 255, 0, 255, 0, 0, 255, 255, 255, 255, 255, 255,
    10, 20, 30, 255, 40, 50, 60, 255, 70, 80, 90, 255, 100, 110, 120, 255,
])))
PNG_B64 = base64.b64encode(PNG).decode("ascii")
GIF = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")
#: заведомо не JPEG: его не покажет даже Tk с поддержкой формата, поэтому проверяется заглушка
JPEG_STUB = b"\xff\xd8\xff\xe0not a real jpeg\xff\xd9"


def image_block(data=PNG, mime="image/png", name="part.png") -> dict:
    return {"type": "image", "data": base64.b64encode(data).decode("ascii"),
            "mimeType": mime, "name": name}


def resource_link(path: Path, name="part.png", mime=None) -> dict:
    block = {"type": "resource_link", "uri": path.as_uri(), "name": name}
    if mime:
        block["mimeType"] = mime
    return block


class ExtractImagesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.allowed = Path(self.tmp.name) / "allowed"
        self.allowed.mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_inline_image_direct(self) -> None:
        images = extract_images([image_block()], [])
        self.assertEqual(images, [{"mime": "image/png", "data": PNG, "name": "part.png"}])

    def test_inline_gif(self) -> None:
        images = extract_images([image_block(data=GIF, mime="image/gif", name="anim.gif")], [])
        self.assertEqual(images, [{"mime": "image/gif", "data": GIF, "name": "anim.gif"}])

    def test_tool_call_content_wrapper_and_text(self) -> None:
        content = [
            {"type": "content", "content": {"type": "text", "text": "Картинка детали"}},
            {"type": "content", "content": image_block(name="detail.png")},
            {"type": "content", "content": {"type": "image", "data": PNG_B64,
                                              "mimeType": "image/png"}},
        ]
        images = extract_images(content, [])
        self.assertEqual([item["name"] for item in images], ["detail.png", "картинка.png"])
        self.assertTrue(all(item["data"] == PNG for item in images))

    def test_data_url_and_mime_sniff(self) -> None:
        block = {"type": "image", "data": "data:image/png;base64," + PNG_B64}
        self.assertEqual(extract_images([block], []), [
            {"mime": "image/png", "data": PNG, "name": "картинка.png"}])

    def test_resource_link_inside_allowed_file_uri(self) -> None:
        path = self.allowed / "part.png"
        path.write_bytes(PNG)
        images = extract_images([resource_link(path)], [self.allowed])
        self.assertEqual(images, [{"mime": "image/png", "data": PNG, "name": "part.png"}])

    def test_resource_link_inside_allowed_plain_path_jpeg(self) -> None:
        path = self.allowed / "photo.jpg"
        path.write_bytes(JPEG_STUB)
        block = {"type": "resource_link", "uri": str(path)}
        images = extract_images([block], [self.allowed])
        self.assertEqual(images, [{"mime": "image/jpeg", "data": JPEG_STUB, "name": "photo.jpg"}])

    def test_resource_link_relative_to_allowed_dir(self) -> None:
        (self.allowed / "rel.gif").write_bytes(GIF)
        block = {"type": "resource_link", "uri": "rel.gif", "name": "rel.gif"}
        self.assertEqual(extract_images([block], [self.allowed]), [
            {"mime": "image/gif", "data": GIF, "name": "rel.gif"}])

    def test_resource_link_outside_allowed(self) -> None:
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        path = outside / "part.png"
        path.write_bytes(PNG)
        self.assertEqual(extract_images([resource_link(path)], [self.allowed]), [])

    def test_resource_link_missing_file(self) -> None:
        path = self.allowed / "missing.png"
        self.assertEqual(extract_images([resource_link(path)], [self.allowed]), [])

    def test_resource_link_symlink_escape(self) -> None:
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        secret = outside / "secret.png"
        secret.write_bytes(PNG)
        link = self.allowed / "link.png"
        try:
            link.symlink_to(secret)
        except (OSError, NotImplementedError):
            self.skipTest("символические ссылки недоступны")
        self.assertEqual(extract_images([resource_link(link)], [self.allowed]), [])

    def test_resource_link_too_big(self) -> None:
        path = self.allowed / "huge.png"
        with path.open("wb") as handle:
            handle.truncate(acp_images.MAX_IMAGE_BYTES + 1)
        self.assertEqual(extract_images([resource_link(path)], [self.allowed]), [])

    def test_inline_too_big(self) -> None:
        block = {"type": "image", "data": base64.b64encode(b"123456789").decode("ascii"),
                 "mimeType": "image/png"}
        with mock.patch.object(acp_images, "MAX_IMAGE_BYTES", 8):
            self.assertEqual(extract_images([block], []), [])

    def test_embedded_resource_blob(self) -> None:
        content = [{"type": "resource", "resource": {
            "uri": "file:///tmp/embedded.png", "mimeType": "image/png",
            "blob": PNG_B64, "name": "embedded.png",
        }}]
        self.assertEqual(extract_images(content, []), [
            {"mime": "image/png", "data": PNG, "name": "embedded.png"}])

    def test_embedded_resource_without_blob_skipped(self) -> None:
        content = [{"type": "resource", "resource": {
            "uri": "file:///tmp/note.txt", "mimeType": "text/plain", "text": "текст",
        }}]
        self.assertEqual(extract_images(content, []), [])

    def test_bad_base64_and_empty_skipped(self) -> None:
        content = [
            {"type": "image", "data": "!!!не base64!!!", "mimeType": "image/png"},
            {"type": "image", "data": "", "mimeType": "image/png"},
            {"type": "text", "text": "просто текст"},
        ]
        self.assertEqual(extract_images(content, []), [])

    def test_allowed_dirs_follow_mkga_home(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, {"MKGA_HOME": tmp}):
            base = Path(tmp)
            self.assertEqual(allowed_image_dirs(), [
                base / "mcp" / "tmp",
                base / "data" / "chat" / "conversations",
            ])

    @unittest.skipUnless(display_available(), "нужен tkinter")
    def test_external_file_is_in_mkga_tmp(self) -> None:
        from mkga_agent import image_view

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, {"MKGA_HOME": tmp}):
            path = image_view.external_file({"mime": "image/png", "data": PNG, "name": "a.png"})
            self.assertEqual(path.read_bytes(), PNG)
            self.assertTrue(path.is_relative_to(Path(tmp) / "mcp" / "tmp"))

    @unittest.skipUnless(display_available(), "нужен tkinter")
    def test_open_external_is_windows_only(self) -> None:
        from mkga_agent import image_view

        fake = object()
        with mock.patch.object(image_view.sys, "platform", "linux"), \
                mock.patch.object(image_view.os, "startfile", create=True) as start:
            image_view.ImageViewer.open_external(fake)
            start.assert_not_called()
        with mock.patch.object(image_view.sys, "platform", "win32"), \
                mock.patch.object(image_view, "external_file", return_value=Path("x.png")) as make, \
                mock.patch.object(image_view.os, "startfile", create=True) as start:
            fake = mock.Mock()
            fake.image = {"mime": "image/png", "data": PNG, "name": "a.png"}
            image_view.ImageViewer.open_external(fake)
            make.assert_called_once_with(fake.image)
            start.assert_called_once()


@unittest.skipUnless(display_available(), "нужен дисплей для tkinter")
class ImageUiTests(unittest.TestCase):
    """Проверка рисуется только с дисплеем; без него класс пропускается."""

    def setUp(self) -> None:
        import tkinter as tk
        from mkga.ui.theme import LIGHT, apply_theme
        self.root = tk.Tk()
        self.root.geometry("500x400+0+0")
        self.theme = apply_theme(self.root, LIGHT)
        self.root.update()

    def tearDown(self) -> None:
        self.root.destroy()

    def test_renderer_adds_clickable_image_and_jpeg_placeholder(self) -> None:
        import tkinter as tk
        from mkga_agent.render import TranscriptRenderer

        text = tk.Text(self.root)
        renderer = TranscriptRenderer(text, self.theme)
        renderer.add_images([{"mime": "image/png", "data": PNG, "name": "part.png"}])
        self.assertEqual(len(renderer._images), 1)
        self.assertTrue(any(tag.startswith("image_link_") for tag in text.tag_names()))
        renderer.add_images([{"mime": "image/jpeg", "data": JPEG_STUB, "name": "photo.jpg"}])
        self.assertIn("photo.jpg", text.get("1.0", "end"))
        self.assertIn("JPEG", text.get("1.0", "end"))

    def test_viewer_zoom_fit_and_jpeg_placeholder(self) -> None:
        from mkga_agent.image_view import ImageViewer

        viewer = ImageViewer(self.root, {"mime": "image/png", "data": PNG, "name": "part.png"},
                             self.theme)
        self.root.update()
        self.assertIsNotNone(viewer._source)
        viewer.zoom_in()
        self.assertGreater(viewer.scale, 1.0)
        viewer.actual_size()
        self.assertEqual(viewer.scale, 1.0)
        viewer.fit_to_window()
        self.assertGreater(viewer.scale, 0.0)
        viewer.destroy()

        viewer = ImageViewer(self.root, {"mime": "image/jpeg", "data": JPEG_STUB, "name": "photo.jpg"},
                             self.theme)
        self.root.update()
        self.assertIsNone(viewer._source)
        self.assertIn("JPEG", viewer.placeholder)
        viewer.destroy()


if __name__ == "__main__":  # pragma: no cover
    unittest.main()