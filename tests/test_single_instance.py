"""Один экземпляр хаба (T10): файл адреса, токен, передача команды, отказ от второго сервера."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from mkga import single_instance as si


def request(port: int, payload, timeout: float = 2.0) -> bytes:
    """Одна команда на соединение; вернуть ответ сервера (b"" если его нет)."""
    if isinstance(payload, dict):
        payload = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if not payload.endswith(b"\n"):
        payload += b"\n"
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(payload)
        chunks = []
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                return b"".join(chunks)
            chunks.append(chunk)
            if b"\n" in chunk:
                return b"".join(chunks)


def dead_pid() -> int:
    """pid заведомо завершившегося процесса (его мог занять только кто-то другой)."""
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


class InstanceServerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self._env = mock.patch.dict(os.environ, {"MKGA_HOME": str(self.home)})
        self._env.start()
        self.info_path = si.instance_info_path()
        self.servers: list[si.InstanceServer] = []

    def tearDown(self):
        for server in reversed(self.servers):
            server.close()
        self._env.stop()
        self._tmp.cleanup()

    def start_server(self, handler=None) -> si.InstanceServer:
        server = si.InstanceServer(handler if handler is not None else (lambda cmd: None))
        self.servers.append(server)
        return server

    def read_info(self) -> dict:
        return json.loads(self.info_path.read_text(encoding="utf-8"))

    # --- папка и файл -----------------------------------------------------------------------
    def test_app_data_uses_mkga_home(self):
        self.assertEqual(si.app_data_dir(), self.home)
        self.assertEqual(self.info_path, self.home / "hub-instance.json")

    def test_app_data_uses_platform_folder_without_override(self):
        env = {k: v for k, v in os.environ.items() if k not in ("MKGA_HOME", "XDG_DATA_HOME")}
        env["LOCALAPPDATA"] = str(self.home / "local")
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(si.app_data_dir().parts[-1], "MKGA")
        if os.name == "nt":
            return                      # на Windows XDG_DATA_HOME не используется
        env.pop("LOCALAPPDATA", None)
        env["XDG_DATA_HOME"] = str(self.home / "xdg")
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(si.app_data_dir(), self.home / "xdg" / "MKGA")

    def test_info_file_is_written_atomically_and_removed_on_close(self):
        server = self.start_server()
        info = self.read_info()
        self.assertEqual(info["pid"], os.getpid())
        self.assertEqual(info["port"], server.port)
        self.assertGreater(server.port, 0)
        self.assertRegex(info["token"], r"^[0-9a-f]{32}$")
        self.assertIsInstance(info["started"], (int, float))
        self.assertEqual(set(p.name for p in self.home.iterdir()), {"hub-instance.json"})
        if os.name != "nt":
            self.assertEqual(self.info_path.stat().st_mode & 0o777, 0o600)
        server.close()
        self.assertFalse(self.info_path.exists())

    def test_old_server_does_not_remove_info_of_new_server(self):
        first = self.start_server()
        second = self.start_server()
        self.assertEqual(self.read_info()["token"], second.token)
        first.close()
        self.assertTrue(self.info_path.exists())
        self.assertEqual(self.read_info()["token"], second.token)
        second.close()
        self.assertFalse(self.info_path.exists())

    # --- команды ----------------------------------------------------------------------------
    def test_handler_runs_in_server_thread_and_command_roundtrips(self):
        seen = []
        called = threading.Event()

        def handler(cmd):
            seen.append((cmd, threading.current_thread()))
            called.set()

        server = self.start_server(handler)
        self.assertTrue(si.send_command({"cmd": "open_mod", "mod": "components", "args": {"x": 1}}))
        self.assertTrue(called.wait(2))
        cmd, thread = seen[0]
        self.assertIsNot(thread, threading.main_thread())
        self.assertEqual(cmd["cmd"], "open_mod")
        self.assertEqual(cmd["mod"], "components")
        self.assertEqual(cmd["args"], {"x": 1})
        self.assertEqual(cmd["token"], server.token)
        self.assertTrue(si.send_command({"cmd": "show"}))
        self.assertEqual([c["cmd"] for c, _ in seen], ["open_mod", "show"])

    def test_wrong_token_is_ignored(self):
        seen = []
        server = self.start_server(seen.append)
        self.assertEqual(request(server.port, {"token": "0" * 32, "cmd": "show"}), b"")
        self.assertEqual(request(server.port, {"token": "неверный", "cmd": "show"}), b"")
        self.assertEqual(seen, [])
        self.assertTrue(si.send_command({"cmd": "show"}))
        self.assertEqual(len(seen), 1)

    def test_malformed_json_gets_error_and_server_survives(self):
        seen = []
        server = self.start_server(seen.append)
        self.assertEqual(request(server.port, "{не json".encode()), b"error\n")
        self.assertEqual(request(server.port, '["не объект"]'.encode()), b"error\n")
        self.assertEqual(seen, [])
        self.assertTrue(si.send_command({"cmd": "show"}))
        self.assertEqual(len(seen), 1)

    def test_big_message_is_rejected(self):
        seen = []
        server = self.start_server(seen.append)
        big = {"token": server.token, "cmd": "show", "pad": "x" * (si.MAX_MESSAGE_SIZE + 100)}
        self.assertEqual(request(server.port, big, timeout=5), b"error\n")
        self.assertEqual(seen, [])
        self.assertTrue(si.send_command({"cmd": "show"}))

    def test_handler_error_replies_error(self):
        calls = []

        def flaky(cmd):
            calls.append(cmd)
            if len(calls) == 1:
                raise RuntimeError("мод упал")

        server = self.start_server(flaky)
        self.assertFalse(si.send_command({"cmd": "show"}))
        self.assertTrue(self.info_path.exists())
        self.assertTrue(si.send_command({"cmd": "show"}))
        self.assertEqual(len(calls), 2)

    # --- второй экземпляр и просроченный файл ----------------------------------------------
    def test_second_instance_forwards_to_running_hub(self):
        seen = []
        event = threading.Event()

        def handler(cmd):
            seen.append(cmd)
            event.set()

        first = si.acquire_or_forward({"cmd": "show"}, handler)
        self.assertIsNotNone(first)
        self.servers.append(first)
        self.assertIsNone(si.acquire_or_forward({"cmd": "open_mod", "mod": "components", "args": {}}))
        self.assertTrue(event.wait(2))
        self.assertEqual(seen[0]["cmd"], "open_mod")
        self.assertEqual(seen[0]["mod"], "components")
        first.close()
        third = si.acquire_or_forward({"cmd": "show"})
        self.assertIsNotNone(third)
        self.servers.append(third)

    def test_concurrent_acquire_leaves_one_server(self):
        barrier = threading.Barrier(3)
        results = []

        def run():
            barrier.wait()
            results.append(si.acquire_or_forward({"cmd": "show"}))

        threads = [threading.Thread(target=run) for _ in range(2)]
        for thread in threads:
            thread.start()
        barrier.wait()
        for thread in threads:
            thread.join(5)
        servers = [r for r in results if r is not None]
        self.assertEqual(len(servers), 1)
        self.assertEqual(len(results), 2)
        self.servers.extend(servers)

    def test_stale_info_is_not_removed_and_gets_overwritten(self):
        stale = {"pid": dead_pid(), "port": 1, "token": "старый", "started": 1.0}
        self.info_path.write_text(json.dumps(stale, ensure_ascii=False), encoding="utf-8")
        self.assertFalse(si.send_command({"cmd": "show"}, timeout=0.5))
        self.assertTrue(self.info_path.exists())
        self.assertEqual(self.read_info(), stale)
        server = si.acquire_or_forward({"cmd": "show"})
        self.assertIsNotNone(server)
        self.servers.append(server)
        info = self.read_info()
        self.assertEqual(info["pid"], os.getpid())
        self.assertNotEqual(info["token"], "старый")

    def test_missing_and_broken_info_means_no_hub(self):
        self.assertFalse(si.send_command({"cmd": "show"}))
        self.info_path.write_text("{не json", encoding="utf-8")
        self.assertFalse(si.send_command({"cmd": "show"}))
        self.info_path.write_text(json.dumps({"pid": os.getpid(), "port": 70000, "token": "x"}),
                                  encoding="utf-8")
        self.assertFalse(si.send_command({"cmd": "show"}))

    def test_send_command_does_not_care_about_caller_token(self):
        seen = []
        self.start_server(seen.append)
        self.assertTrue(si.send_command({"token": "чужой", "cmd": "show"}))
        self.assertEqual(seen[0]["token"], self.read_info()["token"])

    def test_commands_wait_for_handler_until_hub_window_is_ready(self):
        server = si.InstanceServer()
        self.servers.append(server)
        self.assertTrue(si.send_command({"cmd": "show"}))
        seen = []
        server.on_command = seen.append
        self.assertEqual([cmd["cmd"] for cmd in seen], ["show"])


class PidTests(unittest.TestCase):
    def test_current_and_invalid_pid(self):
        self.assertTrue(si.pid_alive(os.getpid()))
        self.assertFalse(si.pid_alive(0))
        self.assertFalse(si.pid_alive(-1))
        self.assertFalse(si.pid_alive(True))
        self.assertFalse(si.pid_alive("123"))
        self.assertFalse(si.pid_alive(None))

    def test_dead_process(self):
        self.assertFalse(si.pid_alive(dead_pid()))

    def test_windows_open_process_logic(self):
        kernel32 = mock.MagicMock()
        kernel32.OpenProcess.return_value = 1234
        fake = mock.MagicMock()
        fake.WinDLL.return_value = kernel32
        with mock.patch.object(si.sys, "platform", "win32"), mock.patch.object(si, "ctypes", fake):
            self.assertTrue(si.pid_alive(4321))
        kernel32.CloseHandle.assert_called_once_with(1234)

        kernel32 = mock.MagicMock()
        kernel32.OpenProcess.return_value = 0
        fake = mock.MagicMock()
        fake.WinDLL.return_value = kernel32
        fake.get_last_error.return_value = si._ERROR_ACCESS_DENIED
        with mock.patch.object(si.sys, "platform", "win32"), mock.patch.object(si, "ctypes", fake):
            self.assertTrue(si.pid_alive(4321))       # процесс есть, но доступ запрещён
        fake.get_last_error.return_value = 87          # ERROR_INVALID_PARAMETER: процесса нет
        with mock.patch.object(si.sys, "platform", "win32"), mock.patch.object(si, "ctypes", fake):
            self.assertFalse(si.pid_alive(4321))

    def test_windows_code_does_nothing_on_other_systems(self):
        with mock.patch.object(si.sys, "platform", "linux"):
            self.assertFalse(si._windows_pid_alive(os.getpid()))


if __name__ == "__main__":
    unittest.main()