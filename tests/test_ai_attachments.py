"""Вложения в задании ИИ-агенту (A17): чтение файлов, PNG из буфера, что принимает модель, история, ACP."""

from __future__ import annotations

import base64
import os
import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

from mkga.ai import attachments as att
from mkga.ai import history
from mkga.ai.config import Provider
from mkga.ai.history import HistoryError, HistoryStore
from mkga.ai.providers import _anthropic_messages, _openai_messages


def png_bytes(width: int = 3, height: int = 2, color=(255, 0, 0)) -> bytes:
    row = b"\x00" + bytes(color) * width
    return att.encode_png(width, height, row * height)


def decode_png(data: bytes) -> tuple[int, int, list[bytes]]:
    """Маленький разбор PNG RGB 8 бит с фильтром 0 (ровно то, что пишет `encode_png`)."""
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    pos = 8
    idat = b""
    width = height = 0
    while pos < len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        tag = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + length]
        crc = struct.unpack(">I", data[pos + 8 + length:pos + 12 + length])[0]
        assert crc == zlib.crc32(tag + body) & 0xFFFFFFFF
        if tag == b"IHDR":
            width, height, depth, color = struct.unpack(">IIBB", body[:10])
            assert (depth, color) == (8, 2)
        elif tag == b"IDAT":
            idat += body
        pos += 12 + length
    raw = zlib.decompress(idat)
    stride = 1 + width * 3
    rows = [raw[i * stride + 1:(i + 1) * stride] for i in range(height)]
    assert all(raw[i * stride] == 0 for i in range(height))
    return width, height, rows


def dib(width: int, height: int, pixels_bottom_up: list[list[tuple[int, int, int]]], bits: int = 32,
        top_down: bool = False, bitfields: bool = False) -> bytes:
    """BITMAPINFOHEADER + пиксели, как кладёт Windows в CF_DIB."""
    header = struct.pack("<IiiHHIIiiII", 40, width, -height if top_down else height, 1, bits,
                         3 if bitfields else 0, 0, 0, 0, 0, 0)
    if bitfields:
        header += struct.pack("<III", 0x00FF0000, 0x0000FF00, 0x000000FF)
    stride = ((width * bits + 31) // 32) * 4
    body = b""
    for row in pixels_bottom_up:
        line = b"".join(bytes((b, g, r)) + (b"\x00" if bits == 32 else b"") for r, g, b in row)
        body += line + b"\x00" * (stride - len(line))
    return header + body


class SniffAndLoadTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def test_kinds_by_content(self):
        self.assertEqual(att.sniff(png_bytes(), "a.png"), ("image", "image/png"))
        self.assertEqual(att.sniff(b"\xff\xd8\xff\xe0" + b"\x00" * 20, "a.jpg"), ("image", "image/jpeg"))
        self.assertEqual(att.sniff(b"%PDF-1.7\n...", "лист.pdf"), ("pdf", "application/pdf"))
        self.assertEqual(att.sniff("Размеры: 20×6".encode("utf-8"), "заметка.txt"), ("text", "text/plain"))
        self.assertEqual(att.sniff("Размеры".encode("cp1251"), "старый.txt"), ("text", "text/plain"))

    def test_rejects_kompas_and_binary(self):
        with self.assertRaises(att.AttachmentError) as cm:
            att.sniff(b"\x00\x01binary", "деталь.m3d")
        self.assertIn("файл КОМПАС", str(cm.exception))
        with self.assertRaises(att.AttachmentError):
            att.sniff(b"\x00\x01\x02\x03" * 10, "a.bin")
        with self.assertRaises(att.AttachmentError):
            att.sniff(b"BM....", "снимок.bmp")

    def test_load_file_only_reads(self):
        path = self.dir / "чертёж.png"
        data = png_bytes(4, 5)
        path.write_bytes(data)
        os.utime(path, (1_000_000, 1_000_000))
        item = att.load_file(path)
        self.assertEqual((item.kind, item.mime, item.width, item.height), ("image", "image/png", 4, 5))
        self.assertEqual(item.data, data)
        self.assertEqual(path.stat().st_mtime, 1_000_000)        # исходный файл не тронут
        self.assertEqual(path.read_bytes(), data)
        self.assertIn("PNG 4×5", item.label())

    def test_limits(self):
        big = self.dir / "big.pdf"
        with open(big, "wb") as f:
            f.write(b"%PDF-1.4\n")
            f.truncate(att.MAX_FILE_BYTES + 10)
        with self.assertRaises(att.AttachmentError) as cm:
            att.load_file(big)
        self.assertIn("до 20,0 МБ", str(cm.exception))
        text = self.dir / "long.txt"
        text.write_bytes(b"a" * (att.MAX_TEXT_BYTES + 1))
        with self.assertRaises(att.AttachmentError):
            att.load_file(text)
        with self.assertRaises(att.AttachmentError):
            att.load_file(self.dir)                     # папка
        with self.assertRaises(att.AttachmentError):
            att.load_file(self.dir / "нет.png")

    def test_jpeg_and_gif_size(self):
        sof = b"\xff\xd8" + b"\xff\xe0\x00\x04ab" + b"\xff\xc0\x00\x11\x08" + struct.pack(">HH", 480, 640) + b"\x00" * 12
        self.assertEqual(att.image_size(sof, "image/jpeg"), (640, 480))
        gif = b"GIF89a" + struct.pack("<HH", 7, 9) + b"\x00" * 10
        self.assertEqual(att.image_size(gif, "image/gif"), (7, 9))

    def test_clipboard_name_and_safe_name(self):
        self.assertTrue(att.clipboard_name().endswith(".png"))
        self.assertEqual(att.safe_name("..\\..\\evil:name?.png"), "evil_name_.png")
        self.assertEqual(att.safe_name(""), "файл")
        long = att.safe_name("я" * 200 + ".pdf")
        self.assertTrue(long.endswith(".pdf") and len(long) <= 80)


class DibToPngTests(unittest.TestCase):
    RED, GREEN, BLUE, WHITE = (255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255)

    def check(self, data: bytes) -> None:
        width, height, rows = decode_png(att.dib_to_png(data))
        self.assertEqual((width, height), (3, 2))
        # верхняя строка картинки: красный, зелёный, синий; нижняя белая
        self.assertEqual(rows[0], bytes(self.RED + self.GREEN + self.BLUE))
        self.assertEqual(rows[1], bytes(self.WHITE * 3))

    def test_32_bit_bottom_up(self):
        self.check(dib(3, 2, [[self.WHITE] * 3, [self.RED, self.GREEN, self.BLUE]]))

    def test_24_bit_with_row_padding(self):
        self.check(dib(3, 2, [[self.WHITE] * 3, [self.RED, self.GREEN, self.BLUE]], bits=24))

    def test_top_down_and_bitfields(self):
        self.check(dib(3, 2, [[self.RED, self.GREEN, self.BLUE], [self.WHITE] * 3], top_down=True))
        self.check(dib(3, 2, [[self.WHITE] * 3, [self.RED, self.GREEN, self.BLUE]], bitfields=True))

    def test_bad_dib(self):
        with self.assertRaises(att.AttachmentError):
            att.dib_to_png(b"short")
        palette = struct.pack("<IiiHHIIiiII", 40, 2, 2, 1, 8, 0, 0, 0, 0, 0, 0) + b"\x00" * 64
        with self.assertRaises(att.AttachmentError):
            att.dib_to_png(palette)
        truncated = dib(3, 2, [[self.WHITE] * 3, [self.RED] * 3])[:-5]
        with self.assertRaises(att.AttachmentError):
            att.dib_to_png(truncated)

    def test_converted_clipboard_image_is_attachment(self):
        png = att.dib_to_png(dib(3, 2, [[self.WHITE] * 3, [self.RED] * 3]))
        item = att.from_bytes(att.clipboard_name(), png)
        self.assertEqual((item.kind, item.width, item.height), ("image", 3, 2))


class ModelCapsTests(unittest.TestCase):
    def provider(self, preset: str, url: str, kind: str = "openai_compatible", model: str = "") -> Provider:
        return Provider(name=preset, kind=kind, base_url=url, model=model, preset=preset)

    def test_known_models(self):
        claude = att.model_caps(self.provider("anthropic", "https://api.anthropic.com", "anthropic"), "claude-x")
        self.assertEqual((claude.image, claude.pdf), (True, True))
        openai = self.provider("openai", "https://api.openai.com/v1")
        self.assertEqual((att.model_caps(openai, "gpt-4o").image, att.model_caps(openai, "gpt-4o").pdf), (True, True))
        self.assertFalse(att.model_caps(openai, "gpt-3.5-turbo").image)
        self.assertFalse(att.model_caps(openai, "o3-mini").image)
        deepseek = self.provider("deepseek", "https://api.deepseek.com")
        self.assertFalse(att.model_caps(deepseek, "deepseek-chat").image)
        self.assertIsNone(att.model_caps(deepseek, "deepseek-v4-flash").image)   # неизвестно: спросим человека
        self.assertFalse(att.model_caps(deepseek, "deepseek-v4-flash").pdf)
        ollama = self.provider("ollama", "http://localhost:11434/v1")
        self.assertTrue(att.model_caps(ollama, "llama3.2-vision:11b").image)
        self.assertTrue(att.model_caps(ollama, "qwen2.5vl:7b").image)
        self.assertTrue(att.model_caps(ollama, "qwen3-vl:8b").image)
        self.assertFalse(att.model_caps(ollama, "qwen3-coder:30b").image)
        self.assertFalse(att.model_caps(ollama, "gemma3:4b").pdf)
        router = self.provider("openrouter", "https://openrouter.ai/api/v1")
        self.assertTrue(att.model_caps(router, "anthropic/claude-sonnet-4").image)
        self.assertTrue(att.model_caps(router, "deepseek/deepseek-chat").pdf)   # OpenRouter разбирает PDF сам

    def test_warnings(self):
        image = att.Attachment("чертёж.png", "image", "image/png", png_bytes())
        pdf = att.Attachment("лист.pdf", "pdf", "application/pdf", b"%PDF-1.4")
        self.assertEqual(att.send_warnings([image, pdf], att.ModelCaps(True, True)), [])
        lines = att.send_warnings([image, pdf], att.ModelCaps(False, False, "только текст"), "deepseek-chat")
        self.assertEqual(len(lines), 2)
        self.assertIn("не принимает картинки", lines[0])
        self.assertIn("deepseek-chat", lines[0])
        self.assertIn("PDF", lines[1])
        self.assertIn("Win+Shift+S", lines[1])
        unsure = att.send_warnings([image], att.ModelCaps(None, False, "неизвестно"))
        self.assertIn("Неизвестно", unsure[0])
        big = att.Attachment("фото.jpg", "image", "image/jpeg", b"\xff\xd8\xff" + b"0" * att.API_IMAGE_BYTES)
        self.assertIn("больше 5,0 МБ", att.send_warnings([big], att.ModelCaps(True, True))[0])


class StoreAndExpandTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = HistoryStore(Path(self._tmp.name) / "conversations")
        self.conv = self.store.new()

    def add(self, item: att.Attachment) -> dict:
        return item.block(self.store.add_attachment(self.conv.id, item.name, item.data))

    def test_copies_in_conversation_folder(self):
        block = self.add(att.from_bytes("чертёж.png", png_bytes()))
        path = self.store.attachment_path(block["file"])
        self.assertEqual(path.parent, self.store.folder / self.conv.id)
        self.assertEqual(path.name, "01-чертёж.png")
        self.assertEqual(self.store.read_attachment(block["file"]), png_bytes())
        again = self.add(att.from_bytes("чертёж.png", png_bytes()))
        self.assertNotEqual(again["file"], block["file"])
        # список разговоров не видит папку вложений
        self.conv.messages.append(att.user_message("по чертежу", [block]))
        self.store.save(self.conv)
        self.assertEqual([i.id for i in self.store.list()], [self.conv.id])
        loaded = self.store.load(self.conv.id)
        self.assertEqual(att.attachments_of(loaded.messages[0])[0]["file"], block["file"])

    def test_bad_references_and_limit(self):
        for bad in ("../x", f"{self.conv.id}/../../x.png", f"{self.conv.id}/x.png", "x", f"..\\{self.conv.id}/01-a"):
            with self.assertRaises(HistoryError):
                self.store.attachment_path(bad)
        with mock.patch.object(history, "MAX_ATTACHMENTS_BYTES", 10):
            with self.assertRaises(HistoryError):
                self.store.add_attachment(self.conv.id, "a.png", png_bytes())

    def test_delete_moves_folder_to_recycle_bin(self):
        self.add(att.from_bytes("a.png", png_bytes()))
        self.store.save(self.conv)
        trashed = []
        with mock.patch.object(history, "move_to_recycle_bin", trashed.append):
            self.store.delete(self.conv.id)
        self.assertEqual({p.name for p in trashed}, {f"{self.conv.id}.json", self.conv.id})

    def test_expand_for_model(self):
        image = self.add(att.from_bytes("чертёж.png", png_bytes()))
        pdf = self.add(att.from_bytes("лист.pdf", b"%PDF-1.4 test"))
        text = self.add(att.from_bytes("размеры.txt", "Ø20, длина 40".encode("utf-8")))
        messages = [att.user_message("построй", [image, pdf, text])]
        out = att.expand_for_model(messages, self.store.read_attachment, att.ModelCaps(True, True))
        kinds = [b["type"] for b in out[0]["content"]]
        self.assertEqual(kinds, ["text", "text", "image", "text", "document", "text"])
        self.assertEqual(base64.b64decode(out[0]["content"][2]["data"]), png_bytes())
        self.assertIn(att.DATA_MARK, out[0]["content"][5]["text"])
        self.assertIn("Ø20, длина 40", out[0]["content"][5]["text"])
        self.assertEqual(messages[0]["content"][1]["type"], "attachment")      # история не изменилась
        self.assertIn("не выдумывай", out[0]["content"][0]["text"])           # как читать чертёж: в задании
        self.assertNotIn("не выдумывай", messages[0]["content"][0]["text"])

        plain = att.expand_for_model(messages, self.store.read_attachment, att.ModelCaps(False, False))
        texts = [b["text"] for b in plain[0]["content"] if b["type"] == "text"]
        self.assertFalse(any(b["type"] in ("image", "document") for b in plain[0]["content"]))
        self.assertTrue(any("модель не принимает картинки" in t for t in texts))
        self.assertTrue(any("не принимает PDF" in t for t in texts))

        # провайдеры: Anthropic document, OpenAI image_url и file по порядку с подписями
        anthropic = _anthropic_messages(out)
        self.assertEqual([b["type"] for b in anthropic[0]["content"]],
                         ["text", "text", "image", "text", "document", "text"])
        self.assertEqual(anthropic[0]["content"][4]["source"]["media_type"], "application/pdf")
        openai = _openai_messages(out, "")
        parts = openai[0]["content"]
        self.assertEqual([p["type"] for p in parts], ["text", "image_url", "text", "file", "text"])
        self.assertEqual(parts[3]["file"]["filename"], "лист.pdf")
        self.assertTrue(parts[3]["file"]["file_data"].startswith("data:application/pdf;base64,"))

    def test_missing_copy_becomes_note(self):
        block = self.add(att.from_bytes("a.png", png_bytes()))
        self.store.attachment_path(block["file"]).unlink()
        out = att.expand_for_model([att.user_message("", [block])], self.store.read_attachment,
                                   att.ModelCaps(True, True))
        self.assertIn("копия не найдена", out[0]["content"][-1]["text"])

    def test_acp_prompt_blocks(self):
        image = self.add(att.from_bytes("чертёж.png", png_bytes()))
        pdf = self.add(att.from_bytes("лист.pdf", b"%PDF-1.4 test"))
        text = self.add(att.from_bytes("размеры.txt", "Ø20".encode("utf-8")))
        full = att.acp_prompt("построй", [image, pdf, text], {"image": True, "embeddedContext": True},
                              self.store.attachment_path, self.store.read_attachment)
        self.assertEqual([b["type"] for b in full], ["text", "image", "resource_link", "resource"])
        self.assertIn("построй", full[0]["text"])
        self.assertIn(str(self.store.attachment_path(pdf["file"])), full[0]["text"])
        self.assertIn("не выдумывай", full[0]["text"])
        self.assertEqual(full[1]["mimeType"], "image/png")
        self.assertEqual(full[3]["resource"]["text"], "Ø20")
        self.assertTrue(full[2]["uri"].startswith("file://"))

        bare = att.acp_prompt("построй", [image, text], {}, self.store.attachment_path, self.store.read_attachment)
        self.assertEqual([b["type"] for b in bare], ["text", "resource_link", "resource_link"])
        self.assertIn(str(self.store.attachment_path(image["file"])), bare[0]["text"])

        notes = att.with_attachment_notes([att.user_message("раньше", [image])], self.store.attachment_path)
        self.assertIn("[вложение: чертёж.png", notes[0]["content"][-1]["text"])


if __name__ == "__main__":
    unittest.main()
