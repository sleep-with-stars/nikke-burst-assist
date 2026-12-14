import ctypes
import os
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

# ---------------- Win32 Constants & 64-bit Safe Structs ----------------

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
kernel32 = ctypes.windll.kernel32

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

KEYEVENTF_SCANCODE = 0x0008
KEYEVENTF_KEYUP = 0x0002

SRCCOPY = 0x00CC0020
DIB_RGB_COLORS = 0

VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12   # Alt
VK_PRIOR = 0x21  # PageUp
VK_NEXT = 0x22   # PageDown
VK_END = 0x23
VK_F6 = 0x75
VK_F7 = 0x76
VK_F8 = 0x77
VK_F9 = 0x78
VK_F10 = 0x79

GW_HWNDPREV = 3
GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_TERMINATE = 0x0001
SYNCHRONIZE = 0x00100000
STILL_ACTIVE = 259
ERROR_ACCESS_DENIED = 5
WAIT_OBJECT_0 = 0x00000000
DWMWA_CLOAKED = 14
MB_YESNOCANCEL = 0x00000003
MB_ICONINFORMATION = 0x00000040
MB_SETFOREGROUND = 0x00010000
MB_TOPMOST = 0x00040000
IDYES = 6
IDNO = 7
IDCANCEL = 2

try:
    dwmapi = ctypes.windll.dwmapi
    dwmapi.DwmGetWindowAttribute.argtypes = [
        wintypes.HWND,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    dwmapi.DwmGetWindowAttribute.restype = ctypes.HRESULT
except Exception:
    dwmapi = None

ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32
WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [
        ("type", wintypes.DWORD),
        ("u", _INPUT_UNION),
    ]


# Explicit 64-bit safe argtypes/restypes
user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wintypes.UINT
user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
user32.GetCursorPos.restype = wintypes.BOOL
user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
user32.MapVirtualKeyW.restype = wintypes.UINT
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = wintypes.SHORT
user32.GetForegroundWindow.argtypes = []
user32.GetForegroundWindow.restype = wintypes.HWND
user32.MessageBoxW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT]
user32.MessageBoxW.restype = ctypes.c_int
user32.AllowSetForegroundWindow.argtypes = [wintypes.DWORD]
user32.AllowSetForegroundWindow.restype = wintypes.BOOL
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.ShowWindow.restype = wintypes.BOOL
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.SetForegroundWindow.restype = wintypes.BOOL
user32.BringWindowToTop.argtypes = [wintypes.HWND]
user32.BringWindowToTop.restype = wintypes.BOOL
user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
user32.AttachThreadInput.restype = wintypes.BOOL
user32.SetWindowPos.argtypes = [
    wintypes.HWND,
    wintypes.HWND,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.UINT,
]
user32.SetWindowPos.restype = wintypes.BOOL
kernel32.GetCurrentThreadId.argtypes = []
kernel32.GetCurrentThreadId.restype = wintypes.DWORD
user32.GetDC.argtypes = [wintypes.HWND]
user32.GetDC.restype = wintypes.HDC
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
user32.ReleaseDC.restype = ctypes.c_int
user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
user32.EnumWindows.restype = wintypes.BOOL
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsWindowVisible.restype = wintypes.BOOL
user32.IsIconic.argtypes = [wintypes.HWND]
user32.IsIconic.restype = wintypes.BOOL
user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.GetWindowRect.restype = wintypes.BOOL
user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.GetClientRect.restype = wintypes.BOOL
user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(POINT)]
user32.ClientToScreen.restype = wintypes.BOOL
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.restype = ctypes.c_int
user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetWindow.restype = wintypes.HWND
user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindowLongW.restype = wintypes.LONG
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetSystemMetrics.restype = ctypes.c_int
user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL
kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
]
kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
kernel32.GetExitCodeProcess.restype = wintypes.BOOL
kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
kernel32.TerminateProcess.restype = wintypes.BOOL
kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
kernel32.WaitForSingleObject.restype = wintypes.DWORD
kernel32.GetLastError.argtypes = []
kernel32.GetLastError.restype = wintypes.DWORD

gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.DeleteDC.argtypes = [wintypes.HDC]
gdi32.DeleteDC.restype = wintypes.BOOL
gdi32.CreateDIBSection.argtypes = [
    wintypes.HDC,
    ctypes.POINTER(BITMAPINFOHEADER),
    wintypes.UINT,
    ctypes.POINTER(ctypes.c_void_p),
    wintypes.HANDLE,
    wintypes.DWORD,
]
gdi32.CreateDIBSection.restype = wintypes.HBITMAP
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteObject.restype = wintypes.BOOL
gdi32.BitBlt.argtypes = [
    wintypes.HDC,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.HDC,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.DWORD,
]
gdi32.BitBlt.restype = wintypes.BOOL


# ---------------- DPI & Elevation ----------------

def set_dpi_aware():
    try:
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def build_elevate_command(
    script_path: Optional[Path] = None,
    extra_args: str = "",
    frozen: Optional[bool] = None,
    executable: Optional[str] = None,
) -> Tuple[str, str, str]:
    """Build (target_exe, params, work_dir) for ShellExecuteW UAC elevation in source or frozen mode."""
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else bool(frozen)
    exe = str(executable or sys.executable)
    extra = extra_args.strip()

    if is_frozen:
        exe_path = Path(exe).resolve()
        params = f"--no-admin {extra}" if extra else "--no-admin"
        return str(exe_path), params, str(exe_path.parent)

    if script_path is None:
        raise ValueError("script_path is required when not frozen")
    sp = Path(script_path).resolve()
    params = f'"{sp}" --no-admin {extra}' if extra else f'"{sp}" --no-admin'
    return exe, params, str(sp.parent)


def elevate_self(script_path: Optional[Path] = None, extra_args: str = "") -> bool:
    """Re-launch current script or packaged executable with UAC elevation. Returns True if child launched."""
    target_exe, params, work_dir = build_elevate_command(script_path=script_path, extra_args=extra_args)
    rc = ctypes.windll.shell32.ShellExecuteW(
        None,
        "runas",
        target_exe,
        params,
        work_dir,
        1,
    )
    return rc > 32


# ---------------- Window Locator ----------------

def get_foreground_hwnd() -> int:
    return int(user32.GetForegroundWindow() or 0)


_EXCLUDED_CLASSES = {
    "chrome_widgetwin_1",
    "mozillawindowclass",
    "cabinetwclass",
    "consolewindowclass",
    "cascadia_hosting_window_class",
    "nikkeburstassistoverlay",
    "txguifoundation",
    "applicationframewindow",
}

_EXCLUDED_EXES = {
    "chrome.exe",
    "msedge.exe",
    "firefox.exe",
    "brave.exe",
    "opera.exe",
    "vivaldi.exe",
    "360chrome.exe",
    "explorer.exe",
    "qq.exe",
    "wechat.exe",
    "weixin.exe",
    "cmd.exe",
    "powershell.exe",
    "pwsh.exe",
    "windowsterminal.exe",
    "python.exe",
    "pythonw.exe",
    "nikke-burst-assist.exe",
    "nikke_launcher.exe",
    "launcher.exe",
    "wegame.exe",
}

_EXCLUDED_TITLE_SUBSTRS = (
    "爆裂轴助手",
    "burst assist",
    "overlay",
    "nikke photos",
    "launcher",
    "启动器",
)

_SHELL_OCCLUDE_IGNORE_CLASSES = {
    "shell_traywnd",
    "shell_secondarytraywnd",
    "progman",
    "workerw",
    "nikkeburstassistoverlay",
}


def _get_process_exe_name(pid: int) -> str:
    if pid <= 0:
        return ""
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(520)
        buf = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value)
    except Exception:
        pass
    finally:
        kernel32.CloseHandle(handle)
    return ""


def is_process_alive(pid: int) -> bool:
    """Return True if process with pid is still running (handles access-denied safely)."""
    if pid <= 0:
        return False
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return int(kernel32.GetLastError()) == ERROR_ACCESS_DENIED
    try:
        code = wintypes.DWORD(0)
        ok = bool(kernel32.GetExitCodeProcess(handle, ctypes.byref(code)))
        return bool(ok and code.value == STILL_ACTIVE)
    except Exception:
        return False
    finally:
        kernel32.CloseHandle(handle)


def find_existing_assist_pids(own_pid: Optional[int] = None) -> List[int]:
    """Find PIDs of other running NIKKE Burst Assist instances via their dedicated overlay window class."""
    self_pid = int(own_pid if own_pid is not None else os.getpid())
    pids = set()

    @WNDENUMPROC
    def _enum_cb(hwnd, _lparam):
        cbuf = ctypes.create_unicode_buffer(128)
        cn_len = user32.GetClassNameW(hwnd, cbuf, 128)
        if cn_len > 0 and cbuf.value[:cn_len] == "NikkeBurstAssistOverlay":
            pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            p_val = int(pid.value)
            if p_val > 0 and p_val != self_pid:
                pids.add(p_val)
        return True

    user32.EnumWindows(_enum_cb, 0)
    return sorted(pids)


def terminate_assist_pid(pid: int, timeout_ms: int = 1500) -> bool:
    """Safely terminate an existing NIKKE Burst Assist process after verifying exe whitelist."""
    if pid <= 0 or pid == os.getpid():
        return False
    exe_low = _get_process_exe_name(int(pid)).lower()
    if exe_low and exe_low not in {"python.exe", "pythonw.exe", "nikke-burst-assist.exe"}:
        return False
    handle = kernel32.OpenProcess(PROCESS_TERMINATE | SYNCHRONIZE, False, int(pid))
    if not handle:
        return False
    try:
        if not kernel32.TerminateProcess(handle, 0):
            return False
        kernel32.WaitForSingleObject(handle, max(100, int(timeout_ms)))
    except Exception:
        return False
    finally:
        kernel32.CloseHandle(handle)
    return not is_process_alive(int(pid))


def _classify_nikke_candidate(
    title: str,
    class_name: str,
    exe_name: str,
    pid: int,
    keywords: Sequence[str],
    own_pid: int = 0,
) -> int:
    """Return priority tier (0=reject, 1=keyword, 2=exe/Unity, 3=nikke.exe+UnityWndClass)."""
    if own_pid and pid == own_pid:
        return 0

    lowered_keywords = [str(k).lower() for k in keywords if str(k).strip()]
    exe_low = (exe_name or "").lower()
    cls_low = (class_name or "").lower()
    t_low = (title or "").lower()

    if exe_low == "nikke.exe" and cls_low == "unitywndclass":
        return 3
    if exe_low == "nikke.exe" and not any(bad in t_low for bad in ("launcher", "启动器")):
        return 2
    if cls_low == "unitywndclass" and any(k in t_low for k in lowered_keywords):
        return 2
    if (
        cls_low in _EXCLUDED_CLASSES
        or exe_low in _EXCLUDED_EXES
        or any(bad in t_low for bad in _EXCLUDED_TITLE_SUBSTRS)
    ):
        return 0
    if any(k in t_low for k in lowered_keywords):
        return 1
    return 0


def is_region_occluded_above(
    target_hwnd: int,
    rect: Tuple[int, int, int, int],
    ignore_hwnds: Sequence[int] = (),
    min_overlap_ratio: float = 0.18,
) -> bool:
    """Return True if a visible non-overlay window above target_hwnd covers >= min_overlap_ratio of rect."""
    try:
        if not target_hwnd:
            return False
        if get_foreground_hwnd() == int(target_hwnd):
            return False
        rx0, ry0, rx1, ry1 = [int(v) for v in rect]
        rw = rx1 - rx0
        rh = ry1 - ry0
        if rw <= 0 or rh <= 0:
            return False
        rect_area = float(rw * rh)
        ignore_set = {int(h) for h in ignore_hwnds if h}

        cur = int(target_hwnd)
        for _ in range(200):
            cur = int(user32.GetWindow(cur, GW_HWNDPREV) or 0)
            if not cur:
                break
            if cur in ignore_set:
                continue
            if not user32.IsWindowVisible(cur) or user32.IsIconic(cur):
                continue

            if dwmapi is not None:
                cloaked = wintypes.DWORD(0)
                hr = dwmapi.DwmGetWindowAttribute(
                    cur,
                    DWMWA_CLOAKED,
                    ctypes.byref(cloaked),
                    ctypes.sizeof(cloaked),
                )
                if hr == 0 and cloaked.value != 0:
                    continue

            ex_style = int(user32.GetWindowLongW(cur, GWL_EXSTYLE))
            if (ex_style & WS_EX_LAYERED) and (ex_style & WS_EX_TRANSPARENT):
                continue
            if (ex_style & WS_EX_TOOLWINDOW) or (ex_style & WS_EX_NOACTIVATE):
                continue

            cbuf = ctypes.create_unicode_buffer(128)
            cn_len = user32.GetClassNameW(cur, cbuf, 128)
            cls_low = cbuf.value[:cn_len].lower() if cn_len > 0 else ""
            if cls_low in _SHELL_OCCLUDE_IGNORE_CLASSES:
                continue

            wr = wintypes.RECT()
            if not user32.GetWindowRect(cur, ctypes.byref(wr)):
                continue
            ix0 = max(rx0, int(wr.left))
            iy0 = max(ry0, int(wr.top))
            ix1 = min(rx1, int(wr.right))
            iy1 = min(ry1, int(wr.bottom))
            if ix1 > ix0 and iy1 > iy0:
                overlap_area = float((ix1 - ix0) * (iy1 - iy0))
                if (overlap_area / rect_area) >= min_overlap_ratio:
                    return True
        return False
    except Exception:
        return False


def find_nikke_window(keywords: Sequence[str]) -> Dict[str, Any]:
    """Locate visible, non-iconic NIKKE window and return its geometry."""
    own_pid = os.getpid()
    matches: List[Tuple[Tuple[int, int], Dict[str, Any]]] = []

    @WNDENUMPROC
    def enum_cb(hwnd, _lparam):
        if user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            if n > 0:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                title = buf.value
                cbuf = ctypes.create_unicode_buffer(128)
                cn_len = user32.GetClassNameW(hwnd, cbuf, 128)
                class_name = cbuf.value[:cn_len] if cn_len > 0 else ""
                pid = wintypes.DWORD(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                exe_name = _get_process_exe_name(int(pid.value))
                tier = _classify_nikke_candidate(
                    title=title,
                    class_name=class_name,
                    exe_name=exe_name,
                    pid=int(pid.value),
                    keywords=keywords,
                    own_pid=own_pid,
                )
                if tier > 0:
                    cr = wintypes.RECT()
                    if user32.GetClientRect(hwnd, ctypes.byref(cr)):
                        cw = int(cr.right - cr.left)
                        ch = int(cr.bottom - cr.top)
                        if cw >= 400 and ch >= 400:
                            pt = POINT(0, 0)
                            user32.ClientToScreen(hwnd, ctypes.byref(pt))
                            wr = wintypes.RECT()
                            user32.GetWindowRect(hwnd, ctypes.byref(wr))
                            matches.append((
                                (tier, cw * ch),
                                {
                                    "found": True,
                                    "hwnd": int(hwnd),
                                    "pid": int(pid.value),
                                    "title": title,
                                    "class_name": class_name,
                                    "exe_name": exe_name,
                                    "win_rect": (
                                        int(wr.left),
                                        int(wr.top),
                                        int(wr.right - wr.left),
                                        int(wr.bottom - wr.top),
                                    ),
                                    "client_rect": (int(pt.x), int(pt.y), cw, ch),
                                },
                            ))
        return True

    user32.EnumWindows(enum_cb, 0)
    if matches:
        matches.sort(key=lambda item: item[0], reverse=True)
        return matches[0][1]

    sw = int(user32.GetSystemMetrics(0))
    sh = int(user32.GetSystemMetrics(1))
    return {
        "found": False,
        "hwnd": None,
        "pid": None,
        "title": None,
        "class_name": None,
        "exe_name": None,
        "win_rect": None,
        "client_rect": (0, 0, sw, sh),
    }


# ---------------- Fast Capture (DXGI + BitBlt) ----------------

class FastCapture:
    """Uses GPU DXGI (dxcam) when available, with automatic Win32 BitBlt fallback."""

    def __init__(self):
        self.w = 0
        self.h = 0
        self.hdc_screen = user32.GetDC(0)
        self.hdc_mem = gdi32.CreateCompatibleDC(self.hdc_screen)
        self.hbmp = None
        self.old_obj = None
        self.arr = None
        self.screen_w = int(user32.GetSystemMetrics(0))
        self.screen_h = int(user32.GetSystemMetrics(1))
        self.backend = "BitBlt"
        self._dx = None
        self.dxgi_init_error: Optional[str] = None

        try:
            import dxcam
            self._dx = dxcam.create(output_color="BGR")
            if self._dx is not None:
                self.backend = "DXGI"
            else:
                self.dxgi_init_error = "dxcam.create() returned None"
        except Exception as exc:
            self._dx = None
            self.dxgi_init_error = f"{type(exc).__name__}: {exc}"

    def _ensure_size(self, w: int, h: int):
        if self.w == w and self.h == h and self.hbmp:
            return
        self._release_bmp()
        bmi = BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.biWidth = w
        bmi.biHeight = -h  # top-down DIB
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = 0
        bits = ctypes.c_void_p()
        self.hbmp = gdi32.CreateDIBSection(
            self.hdc_mem,
            ctypes.byref(bmi),
            DIB_RGB_COLORS,
            ctypes.byref(bits),
            None,
            0,
        )
        if not self.hbmp or not bits.value:
            raise RuntimeError("CreateDIBSection failed")
        self.old_obj = gdi32.SelectObject(self.hdc_mem, self.hbmp)
        buf = (ctypes.c_ubyte * (w * h * 4)).from_address(bits.value)
        self.arr = np.ctypeslib.as_array(buf).reshape((h, w, 4))
        self.w = w
        self.h = h

    @staticmethod
    def _compute_clamped_dxgi_region(
        x: int,
        y: int,
        w: int,
        h: int,
        max_w: int,
        max_h: int,
    ) -> Optional[Tuple[Tuple[int, int, int, int], Tuple[int, int]]]:
        """Clamp capture rect to primary DXGI desktop if >= 50% visible; return ((ix0, iy0, ix1, iy1), (ox, oy))."""
        if w <= 0 or h <= 0 or max_w <= 0 or max_h <= 0:
            return None
        ix0 = max(0, int(x))
        iy0 = max(0, int(y))
        ix1 = min(int(max_w), int(x + w))
        iy1 = min(int(max_h), int(y + h))
        if ix1 <= ix0 or iy1 <= iy0:
            return None
        visible_ratio = float((ix1 - ix0) * (iy1 - iy0)) / float(w * h)
        if visible_ratio < 0.50:
            return None
        return (ix0, iy0, ix1, iy1), (ix0 - int(x), iy0 - int(y))

    def _in_primary_bounds(self, x: int, y: int, w: int, h: int) -> bool:
        max_w = int(getattr(self._dx, "width", self.screen_w)) if self._dx is not None else self.screen_w
        max_h = int(getattr(self._dx, "height", self.screen_h)) if self._dx is not None else self.screen_h
        return x >= 0 and y >= 0 and w > 0 and h > 0 and (x + w) <= max_w and (y + h) <= max_h

    def grab_bitblt(self, x: int, y: int, w: int, h: int) -> Optional[np.ndarray]:
        if w <= 0 or h <= 0:
            return None
        try:
            self._ensure_size(int(w), int(h))
            ok = gdi32.BitBlt(
                self.hdc_mem, 0, 0, int(w), int(h), self.hdc_screen, int(x), int(y), SRCCOPY
            )
            if not ok:
                return None
            return self.arr[:, :, :3]
        except Exception:
            return None

    def _grab_dxgi_clamped(self, x: int, y: int, w: int, h: int) -> Tuple[bool, Optional[np.ndarray]]:
        """Attempt DXGI grab clamped to primary output. Returns (dxgi_eligible, frame_or_None)."""
        if self._dx is None:
            return False, None
        max_w = int(getattr(self._dx, "width", self.screen_w))
        max_h = int(getattr(self._dx, "height", self.screen_h))
        clamped = self._compute_clamped_dxgi_region(x, y, w, h, max_w, max_h)
        if clamped is None:
            return False, None
        region, (ox, oy) = clamped
        try:
            frame = self._dx.grab(region=region)
        except Exception:
            return False, None
        if frame is None:
            return True, None
        if ox == 0 and oy == 0 and frame.shape[1] == w and frame.shape[0] == h:
            return True, frame
        canvas = np.zeros((int(h), int(w), 3), dtype=np.uint8)
        fh, fw = frame.shape[:2]
        canvas[oy : oy + fh, ox : ox + fw] = frame
        return True, canvas

    def grab_client(self, x: int, y: int, w: int, h: int) -> Tuple[Optional[np.ndarray], str]:
        """Single-shot non-blocking grab. Under DXGI returns None immediately when screen hasn't changed."""
        dx_ok, frame = self._grab_dxgi_clamped(x, y, w, h)
        if dx_ok:
            return frame, "DXGI"
        frame = self.grab_bitblt(x, y, w, h)
        return (frame.copy() if frame is not None else None), "BitBlt"

    def grab_sync(self, x: int, y: int, w: int, h: int, retries: int = 6) -> Tuple[Optional[np.ndarray], str]:
        """Synchronous grab guaranteed to return a frame when available (retries DXGI then BitBlt)."""
        for idx in range(max(1, retries)):
            dx_ok, frame = self._grab_dxgi_clamped(x, y, w, h)
            if not dx_ok:
                break
            if frame is not None:
                return np.ascontiguousarray(frame), "DXGI"
            if idx + 1 < retries:
                time.sleep(0.012)
        frame = self.grab_bitblt(x, y, w, h)
        return (frame.copy() if frame is not None else None), "BitBlt"

    def _release_bmp(self):
        if self.hbmp:
            if self.old_obj:
                gdi32.SelectObject(self.hdc_mem, self.old_obj)
                self.old_obj = None
            gdi32.DeleteObject(self.hbmp)
            self.hbmp = None
            self.arr = None

    def close(self):
        if self._dx is not None:
            try:
                self._dx.release()
            except Exception:
                pass
            try:
                del self._dx
            except Exception:
                pass
            self._dx = None
        self._release_bmp()
        if self.hdc_mem:
            gdi32.DeleteDC(self.hdc_mem)
            self.hdc_mem = None
        if self.hdc_screen:
            user32.ReleaseDC(0, self.hdc_screen)
            self.hdc_screen = None


# ---------------- Keyboard Simulation & Global Hotkeys ----------------

_SPECIAL_VKS = {
    "SPACE": 0x20,
    "TAB": 0x09,
    "PAGEUP": VK_PRIOR,
    "PGUP": VK_PRIOR,
    "PRIOR": VK_PRIOR,
    "PAGEDOWN": VK_NEXT,
    "PGDN": VK_NEXT,
    "NEXT": VK_NEXT,
    "END": VK_END,
}


def resolve_vk(key_name: str) -> Tuple[int, int]:
    """Resolve key name to (vk, scan_code)."""
    k = str(key_name).strip().upper()
    if len(k) == 1 and ("0" <= k <= "9" or "A" <= k <= "Z"):
        vk = ord(k)
    elif k in _SPECIAL_VKS:
        vk = _SPECIAL_VKS[k]
    elif k.startswith("F") and k[1:].isdigit():
        fn = int(k[1:])
        if not (1 <= fn <= 12):
            raise ValueError(f"Unsupported function key: {key_name!r}")
        vk = 0x70 + (fn - 1)
    else:
        raise ValueError(f"Unsupported key name: {key_name!r}")

    scan = int(user32.MapVirtualKeyW(vk, 0))
    return vk, scan


def send_key_tap(key_name: str, hold_ms: int = 45) -> Dict[str, Any]:
    """Send hardware scancode key press + release via Win32 SendInput without touching mouse."""
    vk, scan = resolve_vk(key_name)

    inp_down = INPUT(type=INPUT_KEYBOARD)
    inp_down.ki = KEYBDINPUT(vk, scan, KEYEVENTF_SCANCODE, 0, 0)
    ret_down = int(user32.SendInput(1, ctypes.byref(inp_down), ctypes.sizeof(INPUT)))

    time.sleep(max(1, int(hold_ms)) / 1000.0)

    inp_up = INPUT(type=INPUT_KEYBOARD)
    inp_up.ki = KEYBDINPUT(vk, scan, KEYEVENTF_SCANCODE | KEYEVENTF_KEYUP, 0, 0)
    ret_up = int(user32.SendInput(1, ctypes.byref(inp_up), ctypes.sizeof(INPUT)))

    return {
        "key": str(key_name).upper(),
        "vk": vk,
        "scan": scan,
        "ret_down": ret_down,
        "ret_up": ret_up,
    }


class HotkeyPoller:
    """Rising-edge poller over Win32 GetAsyncKeyState with debounce and modifier filtering."""

    def __init__(
        self,
        vk_map: Dict[str, int],
        debounce_s: float = 0.15,
        per_key_debounce: Optional[Dict[str, float]] = None,
        ignore_modifiers: bool = True,
        key_state_fn: Optional[Any] = None,
        clock_fn: Optional[Any] = None,
    ):
        self.vk_map = dict(vk_map)
        self.debounce_s = max(0.0, float(debounce_s))
        self.per_key_debounce = {k: max(0.0, float(v)) for k, v in (per_key_debounce or {}).items()}
        self.ignore_modifiers = bool(ignore_modifiers)
        self._key_state_fn = key_state_fn if key_state_fn is not None else user32.GetAsyncKeyState
        self._clock_fn = clock_fn if clock_fn is not None else time.perf_counter
        self.prev = {name: bool(self._key_state_fn(vk) & 0x8000) for name, vk in self.vk_map.items()}
        self.last_fire: Dict[str, float] = {}

    def _modifiers_down(self) -> bool:
        if not self.ignore_modifiers:
            return False
        return any(bool(self._key_state_fn(vk) & 0x8000) for vk in (VK_CONTROL, VK_MENU, VK_SHIFT))

    def poll(self) -> Dict[str, bool]:
        now = float(self._clock_fn())
        mod_down = self._modifiers_down()
        edges: Dict[str, bool] = {}
        for name, vk in self.vk_map.items():
            down = bool(self._key_state_fn(vk) & 0x8000)
            rising = down and not self.prev[name]
            self.prev[name] = down
            if rising and not mod_down:
                cd = self.per_key_debounce.get(name, self.debounce_s)
                if (now - self.last_fire.get(name, -1e9)) >= cd:
                    edges[name] = True
                    self.last_fire[name] = now
                    continue
            edges[name] = False
        return edges


def _find_window_by_title(title_hint: str) -> Optional[int]:
    hint_low = title_hint.lower()
    target_hwnd: List[int] = []

    @WNDENUMPROC
    def _enum_cb(hwnd, _lparam):
        if user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            if n > 0:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                t = buf.value
                if hint_low in t.lower() and "overlay" not in t.lower():
                    target_hwnd.append(int(hwnd))
                    return False
        return True

    user32.EnumWindows(_enum_cb, 0)
    return target_hwnd[0] if target_hwnd else None


def force_foreground_window(hwnd: int) -> bool:
    """Attach to foreground/target thread input queues to reliably raise window over elevated borderless games."""
    fg = get_foreground_hwnd()
    cur_tid = int(kernel32.GetCurrentThreadId())
    fg_tid = int(user32.GetWindowThreadProcessId(fg, None)) if fg else 0
    tgt_tid = int(user32.GetWindowThreadProcessId(hwnd, None))

    attached_fg = False
    attached_tgt = False
    try:
        if fg_tid and fg_tid != cur_tid:
            attached_fg = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
        if tgt_tid and tgt_tid != cur_tid and tgt_tid != fg_tid:
            attached_tgt = bool(user32.AttachThreadInput(cur_tid, tgt_tid, True))

        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        else:
            user32.ShowWindow(hwnd, 5)  # SW_SHOW

        swp_flags = 0x0002 | 0x0001 | 0x0040  # SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW
        user32.SetWindowPos(hwnd, ctypes.c_void_p(-1), 0, 0, 0, 0, swp_flags)  # HWND_TOPMOST pulse
        user32.SetWindowPos(hwnd, ctypes.c_void_p(-2), 0, 0, 0, 0, swp_flags)  # HWND_NOTOPMOST
        user32.BringWindowToTop(hwnd)
        ok = bool(user32.SetForegroundWindow(hwnd))
        return ok or (get_foreground_hwnd() == hwnd)
    finally:
        if attached_tgt:
            user32.AttachThreadInput(cur_tid, tgt_tid, False)
        if attached_fg:
            user32.AttachThreadInput(cur_tid, fg_tid, False)


def open_url_in_foreground(url: str, title_hint: str = "NIKKE 爆裂轴助手"):
    """Open URL via de-elevated explorer.exe and pull the matching browser window above borderless NIKKE."""

    def _worker():
        existing = _find_window_by_title(title_hint)
        if existing:
            force_foreground_window(existing)
            return

        try:
            user32.AllowSetForegroundWindow(0xFFFFFFFF)
        except Exception:
            pass

        try:
            subprocess.Popen(["explorer.exe", url])
        except Exception:
            try:
                os.startfile(url)
            except Exception:
                return

        time.sleep(0.25)
        for _ in range(20):
            hw = _find_window_by_title(title_hint)
            if hw:
                force_foreground_window(hw)
                return
            time.sleep(0.15)

    threading.Thread(target=_worker, daemon=True).start()


def show_update_dialog(title: str, message: str) -> int:
    """Show topmost Win32 Yes/No/Cancel dialog for version updates; returns IDYES/IDNO/IDCANCEL."""
    flags = MB_YESNOCANCEL | MB_ICONINFORMATION | MB_SETFOREGROUND | MB_TOPMOST
    return int(user32.MessageBoxW(None, str(message), str(title), flags))
