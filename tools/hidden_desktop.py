"""Запустить команду на отдельном (невидимом) рабочем столе Windows и дождаться её; вывод в файл.

Для тестов окон (tkinter) на машине, где человек работает: окна создаются на своём рабочем столе и на экран не попадают.

    python tools/hidden_desktop.py <вывод.txt> <полный путь к python.exe> -m unittest tests.test_updater -v

Код возврата команды печатается строкой «exit N». Только Windows.
"""
import ctypes
import subprocess
import sys
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32.CreateDesktopW.restype = wintypes.HANDLE
user32.CreateDesktopW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p, wintypes.DWORD,
                                  wintypes.DWORD, ctypes.c_void_p)
GENERIC_ALL = 0x10000000

class STARTUPINFO(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
                ("lpTitle", wintypes.LPWSTR), ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
                ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD), ("dwXCountChars", wintypes.DWORD),
                ("dwYCountChars", wintypes.DWORD), ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD), ("lpReserved2", ctypes.c_void_p),
                ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE)]

class PROCINFO(ctypes.Structure):
    _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE), ("dwProcessId", wintypes.DWORD),
                ("dwThreadId", wintypes.DWORD)]

def main():
    out, cmd = sys.argv[1], sys.argv[2:]
    name = "MKGA-hidden-tests"
    desk = user32.CreateDesktopW(name, None, None, 0, GENERIC_ALL, None)
    if not desk:
        raise SystemExit(f"CreateDesktop failed {ctypes.get_last_error()}")
    line = 'cmd.exe /s /c "' + subprocess.list2cmdline(cmd) + f' > "{out}" 2>&1"' 
    si = STARTUPINFO(); si.cb = ctypes.sizeof(si); si.lpDesktop = name
    pi = PROCINFO()
    ok = kernel32.CreateProcessW(None, ctypes.create_unicode_buffer(line), None, None, False, 0x08000000, None, None,
                                 ctypes.byref(si), ctypes.byref(pi))
    if not ok:
        raise SystemExit(f"CreateProcess failed {ctypes.get_last_error()}")
    kernel32.WaitForSingleObject(pi.hProcess, 0xFFFFFFFF)
    code = wintypes.DWORD(); kernel32.GetExitCodeProcess(pi.hProcess, ctypes.byref(code))
    print("exit", code.value)

main()
