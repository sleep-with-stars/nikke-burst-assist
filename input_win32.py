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

VK_PRIOR = 0x21  # PageUp
VK_NEXT = 0x22   # PageDown
VK_END = 0x23
VK_F6 = 0x75
VK_F7 = 0x76
VK_F8 = 0x77
VK_F9 = 0x78
VK_F10 = 0x79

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
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetSystemMetrics.restype = ctypes.c_int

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


def find_nikke_window(keywords: Sequence[str]) -> Dict[str, Any]:
    """Locate visible, non-iconic NIKKE window and return its geometry."""
    lowered = [str(k).lower() for k in keywords if str(k).strip()]
    matches: List[Tuple[int, Dict[str, Any]]] = []

    @WNDENUMPROC
    def enum_cb(hwnd, _lparam):
        if user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            if n > 0:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                title = buf.value
                t_low = title.lower()
                if any(k in t_low for k in lowered):
                    cr = wintypes.RECT()
                    if user32.GetClientRect(hwnd, ctypes.byref(cr)):
                        cw = int(cr.right - cr.left)
                        ch = int(cr.bottom - cr.top)
                        if cw >= 400 and ch >= 400:
                            pt = POINT(0, 0)
                            user32.ClientToScreen(hwnd, ctypes.byref(pt))
                            wr = wintypes.RECT()
                            user32.GetWindowRect(hwnd, ctypes.byref(wr))
                            pid = wintypes.DWORD(0)
                            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                            matches.append((
                                cw * ch,
                                {
                                    "found": True,
                                    "hwnd": int(hwnd),
                                    "pid": int(pid.value),
                                    "title": title,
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

    def _in_primary_bounds(self, x: int, y: int, w: int, h: int) -> bool:
        return x >= 0 and y >= 0 and w > 0 and h > 0 and (x + w) <= self.screen_w and (y + h) <= self.screen_h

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

    def grab_client(self, x: int, y: int, w: int, h: int) -> Tuple[Optional[np.ndarray], str]:
        """Single-shot non-blocking grab. Under DXGI returns None immediately when screen hasn't changed."""
        if self._dx is not None and self._in_primary_bounds(x, y, w, h):
            try:
                frame = self._dx.grab(region=(int(x), int(y), int(x + w), int(y + h)))
                return frame, "DXGI"
            except Exception:
                pass
        frame = self.grab_bitblt(x, y, w, h)
        return (frame.copy() if frame is not None else None), "BitBlt"

    def grab_sync(self, x: int, y: int, w: int, h: int, retries: int = 6) -> Tuple[Optional[np.ndarray], str]:
        """Synchronous grab guaranteed to return a frame when available (retries DXGI then BitBlt)."""
        if self._dx is not None and self._in_primary_bounds(x, y, w, h):
            region = (int(x), int(y), int(x + w), int(y + h))
            for idx in range(max(1, retries)):
                try:
                    frame = self._dx.grab(region=region)
                    if frame is not None:
                        return np.ascontiguousarray(frame), "DXGI"
                except Exception:
                    break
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
    """Rising-edge poller over Win32 GetAsyncKeyState."""

    def __init__(self, vk_map: Dict[str, int]):
        self.vk_map = dict(vk_map)
        self.prev = {name: bool(user32.GetAsyncKeyState(vk) & 0x8000) for name, vk in self.vk_map.items()}

    def poll(self) -> Dict[str, bool]:
        edges: Dict[str, bool] = {}
        for name, vk in self.vk_map.items():
            down = bool(user32.GetAsyncKeyState(vk) & 0x8000)
            edges[name] = down and not self.prev[name]
            self.prev[name] = down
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
