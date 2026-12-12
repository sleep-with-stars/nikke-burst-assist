import ctypes
from ctypes import wintypes
from typing import Any, Dict, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from input_win32 import BITMAPINFOHEADER, POINT, gdi32, kernel32, user32

WS_POPUP = 0x80000000
WS_VISIBLE = 0x10000000
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000

HWND_TOPMOST = ctypes.c_void_p(-1)
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001

DIB_RGB_COLORS = 0
ULW_ALPHA = 0x00000002
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
WDA_EXCLUDEFROMCAPTURE = 0x00000011
PM_REMOVE = 0x0001

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class SIZE(ctypes.Structure):
    _fields_ = [("cx", wintypes.LONG), ("cy", wintypes.LONG)]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_byte),
        ("BlendFlags", ctypes.c_byte),
        ("SourceConstantAlpha", ctypes.c_byte),
        ("AlphaFormat", ctypes.c_byte),
    ]


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HICON),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    ]


user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
user32.RegisterClassExW.restype = wintypes.ATOM
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.DWORD,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.HWND,
    wintypes.HMENU,
    wintypes.HINSTANCE,
    wintypes.LPVOID,
]
user32.CreateWindowExW.restype = wintypes.HWND
user32.UpdateLayeredWindow.argtypes = [
    wintypes.HWND,
    wintypes.HDC,
    ctypes.POINTER(POINT),
    ctypes.POINTER(SIZE),
    wintypes.HDC,
    ctypes.POINTER(POINT),
    wintypes.COLORREF,
    ctypes.POINTER(BLENDFUNCTION),
    wintypes.DWORD,
]
user32.UpdateLayeredWindow.restype = wintypes.BOOL
user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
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
user32.DestroyWindow.argtypes = [wintypes.HWND]
user32.DestroyWindow.restype = wintypes.BOOL
user32.PeekMessageW.argtypes = [
    ctypes.POINTER(wintypes.MSG),
    wintypes.HWND,
    wintypes.UINT,
    wintypes.UINT,
    wintypes.UINT,
]
user32.PeekMessageW.restype = wintypes.BOOL
user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.TranslateMessage.restype = wintypes.BOOL
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.restype = LRESULT
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE


class LayeredOverlay:
    """Click-through, non-activating per-pixel alpha Win32 overlay window."""

    CLASS_NAME = "NikkeBurstAssistOverlay"

    def __init__(self, x: int, y: int, w: int, h: int):
        self.x, self.y, self.w, self.h = int(x), int(y), max(1, int(w)), max(1, int(h))
        self._wndproc = WNDPROC(self._proc)
        hinst = kernel32.GetModuleHandleW(None)

        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = hinst
        wc.lpszClassName = self.CLASS_NAME
        user32.RegisterClassExW(ctypes.byref(wc))

        ex_style = WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        self.hwnd = user32.CreateWindowExW(
            ex_style,
            self.CLASS_NAME,
            "NIKKE Burst Assist Overlay",
            WS_POPUP | WS_VISIBLE,
            self.x,
            self.y,
            self.w,
            self.h,
            None,
            None,
            hinst,
            None,
        )
        user32.SetWindowDisplayAffinity(self.hwnd, WDA_EXCLUDEFROMCAPTURE)

        self.hdc_screen = user32.GetDC(0)
        self.hdc_mem = gdi32.CreateCompatibleDC(self.hdc_screen)
        self.hbmp = None
        self.old_obj = None
        self.dib_arr = None
        self._alloc_surface(self.w, self.h)

    @staticmethod
    def _proc(hwnd, msg, wparam, lparam):
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _alloc_surface(self, w: int, h: int):
        if self.hbmp:
            gdi32.SelectObject(self.hdc_mem, self.old_obj)
            gdi32.DeleteObject(self.hbmp)
        bmi = BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.biWidth = w
        bmi.biHeight = -h
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = 0
        bits = ctypes.c_void_p()
        self.hbmp = gdi32.CreateDIBSection(
            self.hdc_mem, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits), None, 0
        )
        if not self.hbmp or not bits.value:
            raise RuntimeError("CreateDIBSection failed")
        self.old_obj = gdi32.SelectObject(self.hdc_mem, self.hbmp)
        buf = (ctypes.c_ubyte * (w * h * 4)).from_address(bits.value)
        self.dib_arr = np.ctypeslib.as_array(buf).reshape((h, w, 4))
        self.w, self.h = w, h

    def keep_topmost(self):
        if self.hwnd:
            user32.SetWindowPos(
                self.hwnd,
                HWND_TOPMOST,
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW,
            )

    def reposition(self, x: int, y: int, w: int, h: int):
        x, y, w, h = int(x), int(y), max(1, int(w)), max(1, int(h))
        if (x, y, w, h) == (self.x, self.y, self.w, self.h):
            return
        self.x, self.y = x, y
        if w != self.w or h != self.h:
            self._alloc_surface(w, h)
        if self.hwnd:
            user32.SetWindowPos(self.hwnd, HWND_TOPMOST, x, y, w, h, SWP_NOACTIVATE | SWP_SHOWWINDOW)

    def present(self, bgra_premul: np.ndarray):
        if not self.hwnd or bgra_premul.shape[:2] != (self.h, self.w):
            return
        np.copyto(self.dib_arr, bgra_premul)
        pt_dst = POINT(self.x, self.y)
        sz = SIZE(self.w, self.h)
        pt_src = POINT(0, 0)
        blend = BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
        user32.UpdateLayeredWindow(
            self.hwnd,
            self.hdc_screen,
            ctypes.byref(pt_dst),
            ctypes.byref(sz),
            self.hdc_mem,
            ctypes.byref(pt_src),
            0,
            ctypes.byref(blend),
            ULW_ALPHA,
        )

    def pump_messages(self):
        msg = wintypes.MSG()
        while user32.PeekMessageW(ctypes.byref(msg), self.hwnd, 0, 0, PM_REMOVE):
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def close(self):
        if self.hbmp:
            gdi32.SelectObject(self.hdc_mem, self.old_obj)
            gdi32.DeleteObject(self.hbmp)
            self.hbmp = None
        if self.hdc_mem:
            gdi32.DeleteDC(self.hdc_mem)
            self.hdc_mem = None
        if self.hdc_screen:
            user32.ReleaseDC(0, self.hdc_screen)
            self.hdc_screen = None
        if self.hwnd:
            user32.DestroyWindow(self.hwnd)
            self.hwnd = None


class BurstOverlayRenderer:
    """Translucent glass HUD renderer outputting RGBA or premultiplied BGRA for Win32 layered window."""

    STAGE_COLORS = {
        "B1": (74, 222, 128),    # emerald green
        "B2": (250, 204, 21),    # amber gold
        "B3": (248, 113, 113),   # coral red
    }
    STAGE_LABELS = {"B1": "I", "B2": "II", "B3": "III"}

    def __init__(self):
        self._fonts: Dict[Tuple[int, bool], Any] = {}

    def _font(self, size: int, bold: bool = False):
        key = (max(9, int(size)), bold)
        if key not in self._fonts:
            paths = (
                ("C:/Windows/Fonts/msyhbd.ttc", "C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simhei.ttf")
                if bold
                else ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/msyhbd.ttc", "C:/Windows/Fonts/simhei.ttf")
            )
            loaded = None
            for p in paths:
                try:
                    loaded = ImageFont.truetype(p, key[0])
                    break
                except Exception:
                    continue
            self._fonts[key] = loaded if loaded is not None else ImageFont.load_default()
        return self._fonts[key]

    @staticmethod
    def compute_geometry(client_rect: Tuple[int, int, int, int], ov_cfg: Dict[str, Any], has_warn: bool = False) -> Tuple[int, int, int, int]:
        cx, cy, cw, ch = client_rect
        sc = max(0.75, min(1.8, float(ov_cfg.get("scale", 1.0))))
        w = max(240, int(round(float(ov_cfg.get("width", 310)) * sc)))
        h = int(round((224 if has_warn else 196) * sc))
        x = cx + int(round(cw * float(ov_cfg.get("x_norm", 0.785))))
        y = cy + int(round(ch * float(ov_cfg.get("y_norm", 0.145))))
        x = max(cx + 8, min(cx + cw - w - 8, x))
        y = max(cy + 8, min(cy + ch - h - 8, y))
        return x, y, w, h

    def render_rgba(self, snapshot: Dict[str, Any], ov_cfg: Dict[str, Any], width: int, height: int) -> np.ndarray:
        if not bool(ov_cfg.get("enabled", True)):
            return np.zeros((height, width, 4), dtype=np.uint8)

        op = max(0.20, min(1.0, float(ov_cfg.get("opacity", 0.80))))
        sc = max(0.75, min(1.8, float(ov_cfg.get("scale", 1.0))))
        px = lambda v: int(round(v * sc))

        img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img, "RGBA")

        # Translucent dark glass card
        bg_alpha = int(round(212 * op))
        border_alpha = int(round(62 * op))
        draw.rounded_rectangle(
            (0, 0, width - 1, height - 1),
            radius=px(12),
            fill=(16, 22, 34, bg_alpha),
            outline=(255, 255, 255, border_alpha),
            width=1,
        )

        pad = px(12)
        f_title = self._font(px(13), bold=True)
        f_pill = self._font(px(11), bold=True)
        f_row = self._font(px(13), bold=True)
        f_sub = self._font(px(11), bold=False)
        f_tiny = self._font(px(10), bold=False)

        preset_name = str(snapshot.get("active_preset", {}).get("name", "爆裂轴"))
        if len(preset_name) > 12:
            preset_name = preset_name[:11] + "…"
        mode = snapshot.get("mode", "remind")
        in_combat = bool(snapshot.get("in_combat", False))
        round_num = int(snapshot.get("round_num", 1))
        active_stage = str(snapshot.get("stage", "NONE"))

        # Header
        draw.text((pad, px(10)), preset_name, font=f_title, fill=(236, 242, 250, int(248 * op)))

        # Mode pill
        if not in_combat:
            if bool(snapshot.get("paused_preserve", False)):
                m_txt, m_col = "暂停", (251, 191, 36)
            else:
                m_txt, m_col = "待机", (148, 163, 184)
        elif mode == "auto":
            m_txt, m_col = "自动", (52, 211, 153)
        else:
            m_txt, m_col = "提醒", (56, 189, 248)

        r_txt = f"第{round_num}轮"
        r_w = px(48)
        m_w = px(40)
        rx1 = width - pad
        rx0 = rx1 - r_w
        mx1 = rx0 - px(6)
        mx0 = mx1 - m_w

        draw.rounded_rectangle((mx0, px(8), mx1, px(28)), radius=px(6), fill=(*m_col, int(46 * op)), outline=(*m_col, int(170 * op)))
        draw.text((mx0 + px(8), px(10)), m_txt, font=f_pill, fill=(*m_col, int(250 * op)))

        draw.rounded_rectangle((rx0, px(8), rx1, px(28)), radius=px(6), fill=(255, 255, 255, int(26 * op)), outline=(255, 255, 255, int(70 * op)))
        draw.text((rx0 + px(8), px(10)), r_txt, font=f_pill, fill=(248, 250, 252, int(250 * op)))

        # Full burst bar or subtle divider
        y_cursor = px(35)
        if active_stage == "FULL_BURST":
            fb_ratio = float(snapshot.get("fb_ratio", 0.0))
            bar_w = width - pad * 2
            draw.rounded_rectangle((pad, y_cursor, pad + bar_w, y_cursor + px(6)), radius=px(3), fill=(255, 255, 255, int(28 * op)))
            fill_w = max(px(8), int(round(bar_w * fb_ratio)))
            draw.rounded_rectangle((pad, y_cursor, pad + fill_w, y_cursor + px(6)), radius=px(3), fill=(236, 72, 153, int(225 * op)))
            y_cursor += px(11)
        else:
            draw.line((pad, y_cursor + px(2), width - pad, y_cursor + px(2)), fill=(255, 255, 255, int(26 * op)), width=1)
            y_cursor += px(8)

        # Stage rows I / II / III
        live_by_slot = {}
        for c in snapshot.get("live_cards", []):
            if c.get("matched_slot") is not None:
                live_by_slot[int(c["matched_slot"])] = c

        row_h = px(34)
        row_gap = px(5)
        for row in snapshot.get("current_plan", []):
            st = row["stage"]
            st_col = self.STAGE_COLORS.get(st, (148, 163, 184))
            is_active = (st == active_stage)
            slot_num = int(row.get("target_slot", 0))
            t_name = str(row.get("target_name", "-"))

            row_fill = (*st_col, int((44 if is_active else 14) * op))
            row_outline = (*st_col, int((195 if is_active else 38) * op))
            draw.rounded_rectangle(
                (pad, y_cursor, width - pad, y_cursor + row_h),
                radius=px(8),
                fill=row_fill,
                outline=row_outline,
                width=px(1) if not is_active else max(1, px(2)),
            )

            # Stage Roman dot
            dot_x = pad + px(8)
            dot_y = y_cursor + px(7)
            draw.rounded_rectangle((dot_x, dot_y, dot_x + px(22), dot_y + px(20)), radius=px(5), fill=(*st_col, int(210 * op)))
            lbl = self.STAGE_LABELS.get(st, st)
            draw.text((dot_x + px(7 if len(lbl) == 1 else (5 if len(lbl) == 2 else 3)), dot_y + px(2)), lbl, font=f_pill, fill=(15, 23, 42, 255))

            slot_tag = f"#{slot_num}" if slot_num > 0 else ("任选" if slot_num == 0 else "手操")
            main_txt = f"{t_name}  [{slot_tag}]"
            draw.text((dot_x + px(30), y_cursor + px(8)), main_txt, font=f_row, fill=(244, 248, 255, int(250 * op)))

            # Live popped-up key badge & CD state when this stage is active
            if is_active and slot_num in live_by_slot:
                card_info = live_by_slot[slot_num]
                badge_txt = f"[{card_info['key']}]" + (" CD" if card_info.get("on_cd") else "")
                b_col = (251, 146, 60) if card_info.get("on_cd") else (52, 211, 153)
                bx1 = width - pad - px(8)
                bx0 = bx1 - px(52 if card_info.get("on_cd") else 34)
                draw.rounded_rectangle((bx0, y_cursor + px(7), bx1, y_cursor + px(27)), radius=px(5), fill=(*b_col, int(55 * op)), outline=(*b_col, int(190 * op)))
                draw.text((bx0 + px(7), y_cursor + px(9)), badge_txt, font=f_pill, fill=(*b_col, int(250 * op)))

            y_cursor += row_h + row_gap

        # Optional warning when auto mode is active and game's own AUTO burst is ON
        if mode == "auto" and bool(snapshot.get("game_auto_burst_on", False)):
            draw.rounded_rectangle(
                (pad, y_cursor, width - pad, y_cursor + px(22)),
                radius=px(6),
                fill=(245, 158, 11, int(45 * op)),
                outline=(245, 158, 11, int(185 * op)),
            )
            draw.text((pad + px(8), y_cursor + px(3)), "游戏自带自动爆裂已开，建议按 TAB 关闭", font=f_sub, fill=(253, 224, 71, int(245 * op)))
            y_cursor += px(26)

        # Next round preview + hotkey hint
        next_rows = {r["stage"]: r for r in snapshot.get("next_plan", [])}
        b2_n = next_rows.get("B2", {}).get("target_name", "-")
        b3_n = next_rows.get("B3", {}).get("target_name", "-")
        draw.text((pad, y_cursor + px(2)), f"下轮预告  II:{b2_n}  III:{b3_n}", font=f_sub, fill=(186, 200, 218, int(225 * op)))
        draw.text((pad, y_cursor + px(19)), "F8切模式  F6归零  PgUp/Dn调轮  F10配置", font=f_tiny, fill=(148, 163, 184, int(195 * op)))

        return np.array(img, dtype=np.uint8)

    def render_bgra_premul(self, snapshot: Dict[str, Any], ov_cfg: Dict[str, Any], width: int, height: int) -> np.ndarray:
        rgba = self.render_rgba(snapshot, ov_cfg, width, height)
        rgb = rgba[:, :, :3].astype(np.float32)
        alpha = rgba[:, :, 3:4].astype(np.float32) / 255.0
        bgra = np.empty_like(rgba)
        bgra[:, :, 0] = np.clip(rgb[:, :, 2] * alpha[:, :, 0], 0, 255).astype(np.uint8)
        bgra[:, :, 1] = np.clip(rgb[:, :, 1] * alpha[:, :, 0], 0, 255).astype(np.uint8)
        bgra[:, :, 2] = np.clip(rgb[:, :, 0] * alpha[:, :, 0], 0, 255).astype(np.uint8)
        bgra[:, :, 3] = rgba[:, :, 3]
        return bgra
