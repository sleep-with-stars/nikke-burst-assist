import argparse
from collections import deque
import copy
import ctypes
import json
import os
import socket
import sys
import threading
import time
import traceback
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np

from input_win32 import (
    INPUT,
    IDCANCEL,
    IDYES,
    VK_END,
    VK_F6,
    VK_F7,
    VK_F8,
    VK_F9,
    VK_F10,
    VK_NEXT,
    VK_PRIOR,
    FastCapture,
    HotkeyPoller,
    _classify_nikke_candidate,
    build_elevate_command,
    elevate_self,
    find_existing_assist_pids,
    find_nikke_window,
    get_foreground_hwnd,
    is_admin,
    is_process_alive,
    is_region_occluded_above,
    kernel32,
    open_url_in_foreground,
    resolve_vk,
    send_key_tap,
    set_dpi_aware,
    show_update_dialog,
    terminate_assist_pid,
    user32,
)
from overlay import BurstOverlayRenderer, LayeredOverlay
from state_machine import BurstRotationEngine
from updater import (
    UpdateManager,
    build_self_update_bat,
    get_current_version,
    is_newer_version,
    locate_extracted_app_root,
    parse_sha256_sums,
    parse_version,
    summarize_release_notes,
)
from vision import BurstCard, BurstVision, FrameAnalysis, compare_timer_patches, timer_patch_zero_flags
from web_panel import WebPanelServer, render_panel_html, save_config_atomic

try:
    import winsound
except ImportError:
    winsound = None


def play_beep(enabled: bool, freq: int, dur_ms: int = 65):
    if not enabled or winsound is None:
        return

    def _run():
        try:
            winsound.Beep(int(freq), int(dur_ms))
        except Exception:
            pass

    threading.Thread(target=_run, daemon=True).start()


def get_runtime_dirs() -> Tuple[Path, Path]:
    """Return (writable_app_dir, bundled_resource_dir) for both source and frozen exe runs."""
    if getattr(sys, "frozen", False):
        app_dir = Path(sys.executable).resolve().parent
        bundle_dir = Path(getattr(sys, "_MEIPASS", app_dir)).resolve()
        return app_dir, bundle_dir
    src_dir = Path(__file__).resolve().parent
    return src_dir, src_dir


def resolve_asset_path(app_dir: Path, bundle_dir: Path, rel_path: str) -> Path:
    """Prefer external file next to executable/script, falling back to bundled PyInstaller resource."""
    ext = app_dir / rel_path
    if ext.exists():
        return ext
    return bundle_dir / rel_path


def ensure_config_file(
    app_dir: Path,
    bundle_dir: Path,
    frozen: Optional[bool] = None,
    appdata_root: Optional[Path] = None,
) -> Path:
    """Resolve config.json path. Frozen builds persist in %APPDATA% and migrate legacy local config.json."""
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else bool(frozen)
    local_cfg = app_dir / "config.json"
    bundled = bundle_dir / "config.json"

    if not is_frozen:
        if not local_cfg.exists() and bundled.exists() and bundled.resolve() != local_cfg.resolve():
            local_cfg.parent.mkdir(parents=True, exist_ok=True)
            local_cfg.write_bytes(bundled.read_bytes())
        return local_cfg

    base_dir = appdata_root if appdata_root is not None else Path(
        os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming")
    )
    user_cfg = base_dir / "NIKKE-Burst-Assist" / "config.json"
    if not user_cfg.exists():
        user_cfg.parent.mkdir(parents=True, exist_ok=True)
        if local_cfg.exists():
            user_cfg.write_bytes(local_cfg.read_bytes())
            print(f"[配置] 已保留并迁移原有预设至: {user_cfg}")
        elif bundled.exists():
            user_cfg.write_bytes(bundled.read_bytes())
    return user_cfg


def load_config(cfg_path: Path) -> Dict[str, Any]:
    return json.loads(cfg_path.read_text(encoding="utf-8"))


def _update_game_auto_exit_state(
    enabled: bool,
    seen_pid: Optional[int],
    game_alive: bool,
    closed_since: Optional[float],
    now: float,
    delay_s: float = 5.0,
) -> Tuple[Optional[float], bool]:
    """Track continuous game-closed duration after game PID was seen; return (closed_since, should_exit)."""
    if not seen_pid or game_alive:
        return None, False
    since = now if closed_since is None else closed_since
    if not enabled:
        return since, False
    return since, bool((now - since) >= max(0.5, float(delay_s)))


def _is_local_port_open(port: int, timeout: float = 0.15) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def _close_existing_instances(web_port: int) -> List[int]:
    """Gracefully shut down newer instance on web_port and clean up any legacy assist PIDs."""
    closed_pids: List[int] = []
    if _is_local_port_open(web_port, timeout=0.15):
        try:
            req_bye = urllib.request.Request(
                f"http://127.0.0.1:{web_port}/api/action",
                data=json.dumps({"action": "shutdown"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            urllib.request.urlopen(req_bye, timeout=0.4).close()
        except Exception:
            pass
        deadline = time.perf_counter() + 0.8
        while time.perf_counter() < deadline:
            if not _is_local_port_open(web_port, timeout=0.10):
                break
            time.sleep(0.05)

    for pid in find_existing_assist_pids(os.getpid()):
        if is_process_alive(pid) and terminate_assist_pid(pid, timeout_ms=1500):
            closed_pids.append(pid)

    if closed_pids:
        print(f"[自清理] 已自动关闭旧版后台实例 (PID: {', '.join(str(p) for p in closed_pids)})")
        time.sleep(0.15)

    if _is_local_port_open(web_port, timeout=0.15):
        print(
            f"[警告] 检测到旧版爆裂助手仍在端口 {web_port} 后台运行，"
            "双开会争抢 DXGI 与热键导致明显变慢！请先切回旧窗口按 End 关闭。"
        )
    return closed_pids


# ---------------- --check Mode ----------------

def run_check(app_dir: Path, bundle_dir: Optional[Path] = None) -> int:
    b_dir = bundle_dir if bundle_dir is not None else app_dir
    cv2.setNumThreads(1)
    set_dpi_aware()
    ptr_bits = ctypes.sizeof(ctypes.c_void_p) * 8
    input_size = ctypes.sizeof(INPUT)
    expected = 40 if ptr_bits == 64 else 28
    if input_size != expected:
        raise AssertionError(f"Unexpected sizeof(INPUT)={input_size}, expected {expected}")

    keycap_path = resolve_asset_path(app_dir, b_dir, "assets/keycap_ring.png")
    if not keycap_path.exists():
        raise FileNotFoundError(f"Missing asset: {keycap_path}")

    import dxcam
    assert hasattr(dxcam, "create"), "dxcam.create missing"

    exe_s, p_s, _ = build_elevate_command(
        script_path=Path("C:/t/app.py"),
        extra_args="--open-ui",
        frozen=False,
        executable="C:/py/python.exe",
    )
    assert exe_s == "C:/py/python.exe" and "app.py" in p_s and "--no-admin --open-ui" in p_s
    exe_f, p_f, _ = build_elevate_command(
        script_path=None,
        extra_args="--open-ui",
        frozen=True,
        executable="C:/t/NIKKE-Burst-Assist.exe",
    )
    assert exe_f.lower().endswith("nikke-burst-assist.exe") and p_f == "--no-admin --open-ui"

    cfg_path = ensure_config_file(app_dir, b_dir)
    cfg = load_config(cfg_path)
    engine = BurstRotationEngine(cfg)
    renderer = BurstOverlayRenderer()
    snap = engine.get_snapshot()
    ov_cfg = snap["config"]["overlay"]
    x, y, w, h = renderer.compute_geometry((0, 0, 2560, 1440), ov_cfg, has_warn=False)
    rgba = renderer.render_rgba(snap, ov_cfg, w, h)
    if rgba.shape != (h, w, 4):
        raise AssertionError(f"Unexpected overlay shape {rgba.shape}")
    bgra = renderer.render_bgra_premul(snap, ov_cfg, w, h)
    ov = LayeredOverlay(x, y, w, h)
    try:
        ov.present(bgra)
        ov.pump_messages()
        ov.keep_topmost()
    finally:
        ov.close()

    html = render_panel_html()
    if "NIKKE 爆裂轴助手" not in html:
        raise AssertionError("Panel HTML missing expected title")
    if "2661540317" not in html or "2661540317@qq.com" not in html:
        raise AssertionError("Panel HTML missing author contact info")
    assert "autoExitToggle" in html and "退出助手" in html
    assert "checkUpdatesToggle" in html and "检查更新" in html and "updateBanner" in html

    # Process lifecycle, updater version comparison & game auto-exit regression tests
    assert user32.MessageBoxW.argtypes == [
        ctypes.wintypes.HWND,
        ctypes.wintypes.LPCWSTR,
        ctypes.wintypes.LPCWSTR,
        ctypes.wintypes.UINT,
    ]
    assert parse_version("v1.0.2") == ((1, 0, 2), 1, "")
    assert is_newer_version("v1.0.2", "v1.0.1") is True
    assert is_newer_version("v1.0.10", "v1.0.9") is True
    assert is_newer_version("v1.0.1", "v1.0.1") is False
    assert is_newer_version("v1.0.0", "v1.0.1") is False
    assert is_newer_version("v1.0.1", "v1.0.1-beta1") is True
    assert is_newer_version("dev", "v1.0.1") is False
    summary = summarize_release_notes("## 更新日志\n\n- 修复窗口化抓头像\n- 新增自动退出", max_lines=2, max_chars=13)
    assert "修复窗口化" in summary and "新增自动退出" not in summary and "#" not in summary and summary.endswith("…")
    um_test = UpdateManager("v1.0.1", can_self_update=True)
    um_title, um_msg = um_test.build_popup_text({
        "current_version": "v1.0.1",
        "latest_version": "v1.0.2",
        "notes": "• 测试更新",
        "can_self_update": True,
        "download_url": "https://example.com/nikke-burst-assist-v1.0.2-win64.zip",
    })
    assert "v1.0.2" in um_title and "v1.0.1" in um_msg and "自动下载更新并重启" in um_msg
    um_test.ignore_version("v1.0.2")
    assert um_test.get_status()["ignored_version"] == "v1.0.2"
    assert parse_sha256_sums("deadbeef" * 8 + "  nikke-burst-assist-v1.0.4-win64.zip\n", "nikke-burst-assist-v1.0.4-win64.zip") == "deadbeef" * 8
    import tempfile, shutil
    tmp_upd = Path(tempfile.mkdtemp(prefix="nba_chk_"))
    try:
        app_d = tmp_upd / "app"
        bun_d = tmp_upd / "bun"
        ad_d = tmp_upd / "appdata"
        app_d.mkdir()
        bun_d.mkdir()
        ad_d.mkdir()
        (app_d / "config.json").write_text('{"mode":"auto","custom":1}', encoding="utf-8")
        (bun_d / "config.json").write_text('{"mode":"remind"}', encoding="utf-8")
        migrated = ensure_config_file(app_d, bun_d, frozen=True, appdata_root=ad_d)
        assert migrated == ad_d / "NIKKE-Burst-Assist" / "config.json"
        assert json.loads(migrated.read_text(encoding="utf-8")).get("custom") == 1
        ext_d = tmp_upd / "ext" / "NIKKE-Burst-Assist"
        ext_d.mkdir(parents=True)
        (ext_d / "NIKKE-Burst-Assist.exe").write_bytes(b"MZ")
        assert locate_extracted_app_root(tmp_upd / "ext") == ext_d
        bat_txt = build_self_update_bat(ext_d, app_d, 12345)
        assert "/XF config.json" in bat_txt and "robocopy" in bat_txt and "12345" in bat_txt
    finally:
        shutil.rmtree(tmp_upd, ignore_errors=True)
    assert is_process_alive(os.getpid()) is True
    assert is_process_alive(999999) is False
    assert os.getpid() not in find_existing_assist_pids(os.getpid())
    assert terminate_assist_pid(os.getpid()) is False
    assert _update_game_auto_exit_state(True, None, False, None, 10.0, 5.0) == (None, False)
    assert _update_game_auto_exit_state(True, 1234, True, 8.0, 10.0, 5.0) == (None, False)
    assert _update_game_auto_exit_state(True, 1234, False, None, 10.0, 5.0) == (10.0, False)
    assert _update_game_auto_exit_state(True, 1234, False, 10.0, 12.0, 5.0) == (10.0, False)
    assert _update_game_auto_exit_state(True, 1234, False, 10.0, 15.1, 5.0) == (10.0, True)
    assert _update_game_auto_exit_state(False, 1234, False, 10.0, 15.1, 5.0) == (10.0, False)

    keys = {k: resolve_vk(k) for k in cfg.get("burst_keys", ["A", "S", "D", "F", "G"])}
    assert callable(open_url_in_foreground)
    assert user32.AllowSetForegroundWindow.argtypes == [ctypes.wintypes.DWORD]
    assert user32.SetForegroundWindow.argtypes == [ctypes.wintypes.HWND]
    assert user32.AttachThreadInput.argtypes == [ctypes.wintypes.DWORD, ctypes.wintypes.DWORD, ctypes.wintypes.BOOL]
    assert kernel32.GetCurrentThreadId.restype == ctypes.wintypes.DWORD

    # Window candidate classification regression tests (browser/photo/launcher isolation)
    kw_list = ["胜利女神", "NIKKE"]
    assert _classify_nikke_candidate("胜利女神：新的希望", "UnityWndClass", "nikke.exe", 1234, kw_list, own_pid=9999) == 3
    assert _classify_nikke_candidate("NIKKE 爆裂轴助手 · 配置面板 - Google Chrome", "Chrome_WidgetWin_1", "chrome.exe", 2001, kw_list, own_pid=9999) == 0
    assert _classify_nikke_candidate("NIKKE Photos", "Chrome_WidgetWin_1", "NIKKE Photos.exe", 2002, kw_list, own_pid=9999) == 0
    assert _classify_nikke_candidate("NIKKE Launcher", "Qt5152QWindowIcon", "nikke_launcher.exe", 2003, kw_list, own_pid=9999) == 0
    assert _classify_nikke_candidate("胜利女神：新的希望", "UnityWndClass", "nikke.exe", 9999, kw_list, own_pid=9999) == 0

    # Vision pause-icon combat gating & portrait quality hierarchy tests
    from vision import DEFAULT_BOT_X_OFFSETS
    tv = BurstVision(keycap_path)
    sx0, _, sw_s, sh_s = tv.get_right_strip_bounds(2560, 1440)
    pos_strip = np.full((sh_s, sw_s, 3), 120, dtype=np.uint8)
    pos_strip[22:72, (2560 - 66 - sx0):(2560 - 16 - sx0)] = (10, 10, 10)
    pos_strip[32:60, (2560 - 50 - sx0):(2560 - 45 - sx0)] = (180, 180, 180)
    pos_strip[32:60, (2560 - 38 - sx0):(2560 - 33 - sx0)] = (180, 180, 180)
    assert tv._check_in_combat_strip(pos_strip, 2560, 1440, sx0) is True
    assert tv._check_in_combat_strip((pos_strip * 0.5).astype(np.uint8), 2560, 1440, sx0) is True
    assert tv._check_in_combat_strip(np.clip(pos_strip.astype(np.int32) + 40, 0, 255).astype(np.uint8), 2560, 1440, sx0) is True

    sx0_1080, _, sw_1080, sh_1080 = tv.get_right_strip_bounds(1920, 1080)
    pos_1080 = cv2.resize(pos_strip, (sw_1080, sh_1080), interpolation=cv2.INTER_AREA)
    assert tv._check_in_combat_strip(pos_1080, 1920, 1080, sx0_1080) is True

    # Clamped DXGI bounds regression tests (Windowed 2K overhanging border/titlebar vs off-monitor)
    assert FastCapture._compute_clamped_dxgi_region(0, 0, 2560, 1440, 2560, 1440) == ((0, 0, 2560, 1440), (0, 0))
    assert FastCapture._compute_clamped_dxgi_region(8, 31, 2560, 1440, 2560, 1440) == ((8, 31, 2560, 1440), (0, 0))
    assert FastCapture._compute_clamped_dxgi_region(2312, 31, 256, 1280, 2560, 1440) == ((2312, 31, 2560, 1311), (0, 0))
    assert FastCapture._compute_clamped_dxgi_region(-8, -4, 256, 1280, 2560, 1440) == ((0, 0, 248, 1276), (8, 4))
    assert FastCapture._compute_clamped_dxgi_region(2560, 0, 1920, 1080, 2560, 1440) is None

    assert tv._check_in_combat_strip(np.zeros((sh_s, sw_s, 3), dtype=np.uint8), 2560, 1440, sx0) is False
    assert tv._check_in_combat_strip(np.full((sh_s, sw_s, 3), (27, 16, 11), dtype=np.uint8), 2560, 1440, sx0) is False
    grid4_strip = np.zeros((sh_s, sw_s, 3), dtype=np.uint8)
    grid4_strip[30:43, (2560 - 50 - sx0):(2560 - 37 - sx0)] = 200
    grid4_strip[30:43, (2560 - 33 - sx0):(2560 - 20 - sx0)] = 200
    grid4_strip[47:60, (2560 - 50 - sx0):(2560 - 37 - sx0)] = 200
    grid4_strip[47:60, (2560 - 33 - sx0):(2560 - 20 - sx0)] = 200
    assert tv._check_in_combat_strip(grid4_strip, 2560, 1440, sx0) is False

    # Menu frame must never populate portraits
    menu_frame = np.full((720, 1280, 3), (27, 16, 11), dtype=np.uint8)
    an_menu = tv.analyze(menu_frame, cfg["presets"][0]["slots"], now=1.0)
    assert an_menu.in_combat is False and len(tv.slot_portraits) == 0

    # Combat frame without HP bars: deferred before 1.2s, fallback at >= 1.2s
    combat_no_hp = np.full((720, 1280, 3), 90, dtype=np.uint8)
    combat_no_hp[11:36, 1280 - 33:1280 - 8] = (10, 10, 10)
    combat_no_hp[16:30, 1280 - 25:1280 - 22] = (180, 180, 180)
    combat_no_hp[16:30, 1280 - 19:1280 - 16] = (180, 180, 180)
    tv.analyze(combat_no_hp, cfg["presets"][0]["slots"], now=2.0)
    assert len(tv.slot_portraits) == 0
    tv.analyze(combat_no_hp, cfg["presets"][0]["slots"], now=3.3)
    assert len(tv.slot_portraits) == 5 and tv.portraits_verified is False

    # Combat frame with 5 HP bars (including bright-white Slot 2 Crown): must overwrite all 5 fallback crops
    combat_hp = combat_no_hp.copy()
    s_720 = 720.0 / 1440.0
    for idx_s, (o0, o1) in enumerate(DEFAULT_BOT_X_OFFSETS, 1):
        bx0 = int(round(640 + (o0 + 10) * s_720))
        bx1 = int(round(640 + (o1 - 10) * s_720))
        fy0 = int(round(1180 * s_720))
        fy1 = int(round(1360 * s_720))
        color = (245, 245, 245) if idx_s == 2 else (40 * idx_s, 180, 80)
        combat_hp[fy0:fy1, bx0:bx1] = color
        combat_hp[int(round(1372 * s_720)):int(round(1384 * s_720)), bx0:bx1] = (240, 240, 240)
    an_hp = tv.analyze(combat_hp, cfg["presets"][0]["slots"], now=4.0)
    assert an_hp.portraits_verified is True and len(tv.slot_portraits) == 5
    assert float(tv.slot_portraits[2].mean()) > 210.0
    prev_slot2_mean = float(tv.slot_portraits[2].mean())

    # Occlusion guard must prevent overwriting verified portraits
    combat_dark = combat_hp.copy()
    combat_dark[int(round(1175 * s_720)):int(round(1365 * s_720)), :] = 20
    tv.analyze(combat_dark, cfg["presets"][0]["slots"], now=5.0, allow_portrait_update=False)
    assert abs(float(tv.slot_portraits[2].mean()) - prev_slot2_mean) < 1e-3

    # Timer extraction, self-zero detection, and squad-change vision tests
    from PIL import Image, ImageDraw, ImageFont

    def _synth_timer_frame(cw: int, ch: int, time_str: str, fg_bgr=(220, 220, 220), dim_scale: float = 1.0):
        s_f = ch / 1440.0
        fr = np.full((ch, cw, 3), 90, dtype=np.uint8)
        px0 = int(round(cw - 60 * s_f))
        py0 = int(round(23 * s_f))
        fr[py0:py0 + int(round(48 * s_f)), px0:px0 + int(round(50 * s_f))] = (10, 10, 10)
        fr[py0 + int(round(10 * s_f)):py0 + int(round(38 * s_f)), px0 + int(round(16 * s_f)):px0 + int(round(21 * s_f))] = (180, 180, 180)
        fr[py0 + int(round(10 * s_f)):py0 + int(round(38 * s_f)), px0 + int(round(28 * s_f)):px0 + int(round(33 * s_f))] = (180, 180, 180)
        bg_box_x0 = int(round(cw - 144 * s_f))
        bg_box_x1 = int(round(cw - 72 * s_f))
        bg_box_y0 = int(round(30 * s_f))
        bg_box_y1 = int(round(65 * s_f))
        fr[bg_box_y0:bg_box_y1, bg_box_x0:bg_box_x1] = (42, 42, 42)
        im_pil = Image.new("RGB", (int(round(76 * s_f)), int(round(34 * s_f))), (42, 42, 42))
        dr = ImageDraw.Draw(im_pil)
        try:
            fnt = ImageFont.truetype("C:/Windows/Fonts/arialbd.ttf", max(11, int(round(21 * s_f))))
        except Exception:
            fnt = ImageFont.load_default()
        fg_rgb = (fg_bgr[2], fg_bgr[1], fg_bgr[0])
        dr.text((int(round(4 * s_f)), int(round(5 * s_f))), time_str, fill=fg_rgb, font=fnt)
        txt_arr = cv2.cvtColor(np.array(im_pil, dtype=np.uint8), cv2.COLOR_RGB2BGR)
        tx_dst0 = int(round(cw - 141 * s_f))
        ty_dst0 = int(round(31 * s_f))
        th_d, tw_d = txt_arr.shape[:2]
        fr[ty_dst0:ty_dst0 + th_d, tx_dst0:tx_dst0 + tw_d] = txt_arr
        if dim_scale != 1.0:
            fr = np.clip(fr.astype(np.float32) * dim_scale, 0, 255).astype(np.uint8)
        sx0_f, _, _, sh_f = tv.get_right_strip_bounds(cw, ch)
        return fr[:sh_f, sx0_f:], sx0_f

    tv_tmr = BurstVision(keycap_path)
    st_1440_a, sx_1440 = _synth_timer_frame(2560, 1440, "01:24")
    st_1440_a_dim, _ = _synth_timer_frame(2560, 1440, "01:24", dim_scale=0.55)
    st_1440_red, _ = _synth_timer_frame(2560, 1440, "01:23", fg_bgr=(45, 50, 235))
    st_1440_b, _ = _synth_timer_frame(2560, 1440, "03:00")
    st_1080_a, sx_1080 = _synth_timer_frame(1920, 1080, "01:24")
    p1440_a = tv_tmr.analyze_right_strip(st_1440_a, 2560, 1440, sx_1440, cfg["presets"][0]["slots"], now=1.0).timer_patch
    p1440_dim = tv_tmr.analyze_right_strip(st_1440_a_dim, 2560, 1440, sx_1440, cfg["presets"][0]["slots"], now=2.0).timer_patch
    p1440_red = tv_tmr.analyze_right_strip(st_1440_red, 2560, 1440, sx_1440, cfg["presets"][0]["slots"], now=3.0).timer_patch
    p1440_b = tv_tmr.analyze_right_strip(st_1440_b, 2560, 1440, sx_1440, cfg["presets"][0]["slots"], now=4.0).timer_patch
    p1080_a = tv_tmr.analyze_right_strip(st_1080_a, 1920, 1080, sx_1080, cfg["presets"][0]["slots"], now=5.0).timer_patch
    assert p1440_a is not None and p1440_a.shape == (24, 52)
    assert p1440_dim is not None and p1440_red is not None and p1440_b is not None and p1080_a is not None
    assert compare_timer_patches(p1440_a, p1440_dim)["full"] >= 0.90
    assert compare_timer_patches(p1440_a, p1440_red)["prefix3"] >= 0.90
    assert compare_timer_patches(p1440_a, p1440_b)["m2"] < 0.70
    assert compare_timer_patches(p1440_a, p1080_a)["full"] >= 0.85
    assert timer_patch_zero_flags(p1440_b) == (True, True)
    assert timer_patch_zero_flags(p1440_a) == (False, False)

    # Squad portrait change detection: same squad=False, 1 dead gray=False, 2 swapped=True
    assert tv._detect_portraits_changed(combat_hp, s_720) is False
    combat_1dead = combat_hp.copy()
    o0_d, o1_d = DEFAULT_BOT_X_OFFSETS[2]
    combat_1dead[int(round(1180 * s_720)):int(round(1360 * s_720)), int(round(640 + (o0_d + 10) * s_720)):int(round(640 + (o1_d - 10) * s_720))] = (95, 95, 95)
    assert tv._detect_portraits_changed(combat_1dead, s_720) is False
    combat_swap = combat_hp.copy()
    for idx_sw, new_col in ((1, (20, 40, 230)), (3, (235, 220, 30)), (5, (230, 30, 220))):
        o0_s, o1_s = DEFAULT_BOT_X_OFFSETS[idx_sw - 1]
        bx0_s = int(round(640 + (o0_s + 10) * s_720))
        bx1_s = int(round(640 + (o1_s - 10) * s_720))
        fy0_s = int(round(1180 * s_720))
        fy1_s = int(round(1360 * s_720))
        # Draw a diagonal split pattern so both histogram and template correlation drop cleanly
        combat_swap[fy0_s:fy1_s, bx0_s:bx1_s] = new_col
        combat_swap[fy0_s:(fy0_s + fy1_s) // 2, bx0_s:bx1_s] = (20, 20, 220) if idx_sw != 1 else (220, 220, 30)
    assert tv._detect_portraits_changed(combat_swap, s_720) is True

    # Continuous Battle UI Size slider (MIN=1.0 -> MAX=1.38) geometry & bar self-calibration check
    tv_u = BurstVision(keycap_path)
    sx0_u, _, sw_u, sh_u = tv_u.get_right_strip_bounds(2560, 1440)
    assert sw_u >= 340 and sh_u >= 1340
    g_min = tv_u._right_ui_geom(2560, 1440, sx0_u, 1.0)
    g_max = tv_u._right_ui_geom(2560, 1440, sx0_u, 1.378)
    assert abs((g_min["bar_y0"] + g_min["bar_y1"]) * 0.5 - 588.0) < 3.0
    assert abs((g_max["bar_y0"] + g_max["bar_y1"]) * 0.5 - 401.0) < 3.0
    max_bar_strip = np.full((sh_u, sw_u, 3), 40, dtype=np.uint8)
    max_bar_strip[400:411, (2560 - 170 - sx0_u):(2560 - 18 - sx0_u)] = (35, 195, 45)
    est_u_max = tv_u._estimate_ui_scale_from_bar_strip(max_bar_strip, 2560, 1440, sx0_u)
    assert est_u_max is not None and abs(est_u_max - 1.378) < 0.03

    # Synthetic BurstRotationEngine self-tests (zero screenshots required)
    test_cfg = copy.deepcopy(cfg)
    test_cfg["mode"] = "auto"
    test_cfg["active_preset_id"] = "crown_mast_std"
    test_cfg["stage_settle_ms"] = 0

    b2_cards = [
        BurstCard(index=0, key="A", score=0.9, on_cd=False, matched_slot=2, match_score=0.95),
        BurstCard(index=1, key="S", score=0.9, on_cd=False, matched_slot=4, match_score=0.95),
        BurstCard(index=2, key="D", score=0.9, on_cd=False, matched_slot=5, match_score=0.95),
    ]
    an_b2 = FrameAnalysis(in_combat=True, stage="B2", cards=b2_cards, portraits_ready=True)
    an_fb = FrameAnalysis(in_combat=True, stage="FULL_BURST", fb_ratio=0.9, portraits_ready=True)
    an_idle = FrameAnalysis(in_combat=True, stage="IDLE", portraits_ready=True)

    # Multi-round B2 rotation [2, 2, 5] + Full Burst latch
    eng = BurstRotationEngine(test_cfg)
    cmd_r1 = eng.step(an_b2, now=1.0)
    assert cmd_r1 is not None and cmd_r1["key"] == "A" and cmd_r1["slot"] == 2
    assert eng.step(an_fb, now=2.0) is None
    assert eng.step(an_fb, now=2.2) is None
    assert eng.round_num == 2
    assert eng.step(an_idle, now=3.0) is None
    assert eng.step(an_idle, now=3.5) is None  # unlatch FB after 0.4s
    cmd_r2 = eng.step(an_b2, now=4.0)
    assert cmd_r2 is not None and cmd_r2["key"] == "A" and cmd_r2["slot"] == 2
    eng.round_num = 3
    eng.stage = "IDLE"
    cmd_r3 = eng.step(an_b2, now=5.0)
    assert cmd_r3 is not None and cmd_r3["key"] == "D" and cmd_r3["slot"] == 5

    # Long ESC pause (e.g. 5 min) preserves round when timer matches, while >=8s lobby re-entry timeout (>=2.5s) resets
    eng_rst = BurstRotationEngine(test_cfg)
    eng_rst.round_num = 4
    eng_rst._battle_active = True
    t_patch = np.zeros((24, 52), dtype=np.uint8)
    t_patch[4:20, 6:12] = 220
    t_patch[4:20, 16:22] = 220
    t_patch[4:20, 28:34] = 220
    t_patch[4:20, 40:46] = 220
    eng_rst._recent_timer_patches.append((10.0, t_patch))
    an_out = FrameAnalysis(in_combat=False, stage="NONE")
    eng_rst.step(an_out, now=20.0)
    eng_rst.step(an_out, now=320.0)  # 5-minute ESC pause -> still preserved!
    assert eng_rst.round_num == 4
    an_idle_t = FrameAnalysis(in_combat=True, stage="IDLE", portraits_ready=True, timer_patch=t_patch)
    eng_rst.step(an_idle_t, now=320.1)
    eng_rst.step(an_idle_t, now=320.25)  # same timer -> resume round 4
    assert eng_rst.round_num == 4

    eng_rst2 = BurstRotationEngine(test_cfg)
    eng_rst2.round_num = 5
    eng_rst2._battle_active = True
    eng_rst2._recent_timer_patches.append((10.0, t_patch))
    eng_rst2.step(an_out, now=100.0)
    eng_rst2.step(an_out, now=112.0)
    eng_rst2.step(an_idle, now=112.1)  # re-enter with unreadable timer
    eng_rst2.step(an_idle, now=118.2)  # >=6.0s timeout after >=8s gap -> reset to round 1
    assert eng_rst2.round_num == 1

    # Unresponsive first card auto-rotation (e.g. boss red light hiding CD on card A)
    cfg_any = copy.deepcopy(test_cfg)
    cfg_any["presets"][0]["rotations"]["B3"] = []
    eng_rot = BurstRotationEngine(cfg_any)
    b3_red = [
        BurstCard(index=0, key="A", score=0.7, on_cd=False, matched_slot=3, match_score=1.0),
        BurstCard(index=1, key="S", score=0.75, on_cd=False, matched_slot=4, match_score=1.0),
    ]
    an_b3_red = FrameAnalysis(in_combat=True, stage="B3", cards=b3_red, portraits_ready=True)
    keys_fired = []
    for k_i in range(4):
        c_hit = eng_rot.step(an_b3_red, now=1.0 + k_i * 0.10)
        assert c_hit is not None
        keys_fired.append(c_hit["key"])
    assert keys_fired == ["A", "A", "A", "S"], f"Expected ['A','A','A','S'], got {keys_fired}"

    # CD wait > 3s -> instant Frame-1 wake-up fire
    an_cd = FrameAnalysis(
        in_combat=True,
        stage="B1",
        cards=[BurstCard(index=0, key="A", score=0.8, on_cd=True, matched_slot=1, match_score=0.9)],
        portraits_ready=True,
    )
    an_ready = FrameAnalysis(
        in_combat=True,
        stage="B1",
        cards=[BurstCard(index=0, key="A", score=0.8, on_cd=False, matched_slot=1, match_score=0.9)],
        portraits_ready=True,
    )
    eng_cd = BurstRotationEngine(test_cfg)
    for i in range(31):
        assert eng_cd.step(an_cd, now=i * 0.1) is None
    assert eng_cd.stage_locked is False
    cmd_wake = eng_cd.step(an_ready, now=3.05)
    assert cmd_wake is not None and cmd_wake["key"] == "A" and cmd_wake["slot"] == 1

    # Slow recovery beyond max_retries + empty-card cut-in wait + 0.15s reappear grace recovery
    eng_rec = BurstRotationEngine(test_cfg)
    fires = [c for i in range(13) if (c := eng_rec.step(an_ready, now=round(i * 0.1, 2))) is not None]
    assert len(fires) > int(test_cfg["max_retries"]) and eng_rec.stage_locked is False
    an_empty = FrameAnalysis(in_combat=True, stage="B1", cards=[], portraits_ready=True)
    assert eng_rec.step(an_empty, now=1.30) is None and eng_rec.last_block_reason == "no_cards"
    assert eng_rec.step(an_ready, now=1.35) is None and eng_rec.last_block_reason == "reappear_grace"
    cmd_rec = eng_rec.step(an_ready, now=1.50)
    assert cmd_rec is not None and cmd_rec["key"] == "A"

    # Immediate thumbnail clear on reset_portraits / preset switch
    eng_thumb = BurstRotationEngine(test_cfg)
    eng_thumb.update_thumbnails({"1": "data:image/jpeg;base64,abc"})
    assert eng_thumb.get_snapshot()["thumbnails"].get("1") == "data:image/jpeg;base64,abc"
    eng_thumb.request_portrait_reset()
    assert eng_thumb.get_snapshot()["thumbnails"] == {}
    eng_thumb.update_thumbnails({"1": "data:image/jpeg;base64,def"})
    eng_thumb.select_preset("crown_mast_std")
    assert eng_thumb.get_snapshot()["thumbnails"] == {}

    # ESC pause / resume vs restart / new-battle self-tests using synthetic timer patches
    def _synth_patch(time_str: str):
        im_p = Image.new("L", (52, 24), 0)
        dr_p = ImageDraw.Draw(im_p)
        try:
            fnt_p = ImageFont.truetype("C:/Windows/Fonts/arialbd.ttf", 17)
        except Exception:
            fnt_p = ImageFont.load_default()
        dr_p.text((4, 3), time_str, fill=240, font=fnt_p)
        return np.array(im_p, dtype=np.uint8)

    p_0300 = _synth_patch("03:00")
    p_0225 = _synth_patch("02:25")
    p_0220 = _synth_patch("02:20")
    p_0200 = _synth_patch("02:00")
    p_0159 = _synth_patch("01:59")
    p_0145 = _synth_patch("01:45")
    p_0130 = _synth_patch("01:30")
    p_0124 = _synth_patch("01:24")
    p_0123 = _synth_patch("01:23")
    p_0120 = _synth_patch("01:20")
    p_0119 = _synth_patch("01:19")
    an_none = FrameAnalysis(in_combat=False, stage="NONE", portraits_ready=True)

    def _run_idle(eng_x, patch, t_start, frames=3):
        for k in range(frames):
            eng_x.step(FrameAnalysis(in_combat=True, stage="IDLE", timer_patch=patch, portraits_ready=True), now=t_start + k * 0.1)

    # 1 & 2. ESC pause 5s / 300s (01:24 -> 01:24 and cross-second 01:24 -> 01:23): preserve round & FB latch & portraits
    eng_p = BurstRotationEngine(test_cfg)
    _run_idle(eng_p, p_0300, 1.0, frames=3)
    eng_p.step(FrameAnalysis(in_combat=True, stage="FULL_BURST", fb_ratio=0.9, timer_patch=p_0124, portraits_ready=True), now=6.0)
    eng_p.step(FrameAnalysis(in_combat=True, stage="FULL_BURST", fb_ratio=0.8, timer_patch=p_0124, portraits_ready=True), now=6.2)
    assert eng_p.round_num == 2 and eng_p.in_full_burst_latched is True
    eng_p.step(an_none, now=7.0)
    eng_p.step(an_none, now=307.0)  # paused for 300s
    assert eng_p.get_snapshot()["paused_preserve"] is True
    assert eng_p.round_num == 2 and eng_p.in_full_burst_latched is True and eng_p.consume_portrait_reset() is False
    _run_idle(eng_p, p_0123, 307.5, frames=3)
    assert eng_p.round_num == 2 and eng_p.in_full_burst_latched is True

    # 3 & 4. 10-second boundary (01:20 -> 01:19) and minute boundary (02:00 -> 01:59) after 60s pause: preserve
    eng_bnd = BurstRotationEngine(test_cfg)
    _run_idle(eng_bnd, p_0300, 1.0, frames=3)
    eng_bnd.round_num = 3
    _run_idle(eng_bnd, p_0120, 6.0, frames=2)
    eng_bnd.step(an_none, now=7.0)
    eng_bnd.step(an_none, now=67.0)
    _run_idle(eng_bnd, p_0119, 67.5, frames=3)
    assert eng_bnd.round_num == 3
    _run_idle(eng_bnd, p_0200, 70.0, frames=2)
    eng_bnd.step(an_none, now=71.0)
    eng_bnd.step(an_none, now=131.0)
    _run_idle(eng_bnd, p_0159, 131.5, frames=3)
    assert eng_bnd.round_num == 3

    # 5. Pause during active B2 stage -> immediate frame-0 fire on resume without waiting 2-frame timer confirm
    eng_act = BurstRotationEngine(test_cfg)
    _run_idle(eng_act, p_0300, 1.0, frames=2)
    eng_act.round_num = 3
    _run_idle(eng_act, p_0124, 6.0, frames=2)
    eng_act.step(an_none, now=7.0)
    eng_act.step(an_none, now=15.0)
    cmd_im = eng_act.step(an_b2, now=15.2)
    assert cmd_im is not None and cmd_im["slot"] == 5 and eng_act.round_num == 3

    # 6 & 7. Unpaused <=10s cutscene (02:25 -> 02:20) and <0.8s glitch: preserve
    eng_cut = BurstRotationEngine(test_cfg)
    _run_idle(eng_cut, p_0300, 1.0, frames=2)
    eng_cut.round_num = 4
    _run_idle(eng_cut, p_0225, 6.0, frames=2)
    eng_cut.step(an_none, now=7.0)
    eng_cut.step(an_none, now=12.0)
    _run_idle(eng_cut, p_0220, 12.2, frames=3)
    assert eng_cut.round_num == 4
    eng_cut.step(an_none, now=13.0)
    _run_idle(eng_cut, p_0130, 13.5, frames=2)  # <0.8s brief glitch -> preserve
    assert eng_cut.round_num == 4

    # 8. ESC pause -> Retry same stage (01:24 -> 03:00 after 3s): reset to Round 1 & invalidate portraits
    eng_rst = BurstRotationEngine(test_cfg)
    _run_idle(eng_rst, p_0300, 1.0, frames=2)
    eng_rst.round_num = 3
    eng_rst.in_full_burst_latched = True
    _run_idle(eng_rst, p_0124, 6.0, frames=2)
    eng_rst.step(an_none, now=7.0)
    eng_rst.step(an_none, now=10.0)
    _run_idle(eng_rst, p_0300, 10.2, frames=3)
    assert eng_rst.round_num == 1 and eng_rst.in_full_burst_latched is False and eng_rst.consume_portrait_reset() is True

    # 9. Mid-fight launch (never saw 03:00) -> Retry to 03:00: reset to Round 1
    eng_mid = BurstRotationEngine(test_cfg)
    _run_idle(eng_mid, p_0120, 1.0, frames=2)
    eng_mid.round_num = 3
    _run_idle(eng_mid, p_0120, 5.0, frames=2)
    eng_mid.step(an_none, now=6.0)
    eng_mid.step(an_none, now=10.0)
    _run_idle(eng_mid, p_0300, 10.2, frames=3)
    assert eng_mid.round_num == 1

    # 10. ESC pause during FULL_BURST with brief IDLE fade frames: must NOT double-increment round_num
    eng_fb_esc = BurstRotationEngine(test_cfg)
    _run_idle(eng_fb_esc, p_0300, 1.0, frames=2)
    eng_fb_esc.step(FrameAnalysis(in_combat=True, stage="FULL_BURST", fb_ratio=0.9, timer_patch=p_0124, portraits_ready=True), now=2.0)
    eng_fb_esc.step(FrameAnalysis(in_combat=True, stage="FULL_BURST", fb_ratio=0.8, timer_patch=p_0124, portraits_ready=True), now=2.2)
    assert eng_fb_esc.round_num == 2 and eng_fb_esc.in_full_burst_latched is True
    eng_fb_esc.step(FrameAnalysis(in_combat=True, stage="IDLE", timer_patch=p_0124, portraits_ready=True), now=2.3)
    eng_fb_esc.step(an_none, now=2.4)
    eng_fb_esc.step(an_none, now=5.4)
    eng_fb_esc.step(FrameAnalysis(in_combat=True, stage="IDLE", timer_patch=p_0123, portraits_ready=True), now=5.5)
    eng_fb_esc.step(FrameAnalysis(in_combat=True, stage="FULL_BURST", fb_ratio=0.8, timer_patch=p_0123, portraits_ready=True), now=5.6)
    eng_fb_esc.step(FrameAnalysis(in_combat=True, stage="FULL_BURST", fb_ratio=0.8, timer_patch=p_0123, portraits_ready=True), now=5.8)
    assert eng_fb_esc.round_num == 2
    eng_fb_esc.step(FrameAnalysis(in_combat=True, stage="B2", cards=b2_cards, timer_patch=p_0120, portraits_ready=True), now=6.0)
    eng_fb_esc.step(FrameAnalysis(in_combat=True, stage="FULL_BURST", fb_ratio=0.9, timer_patch=p_0119, portraits_ready=True), now=6.2)
    eng_fb_esc.step(FrameAnalysis(in_combat=True, stage="FULL_BURST", fb_ratio=0.8, timer_patch=p_0119, portraits_ready=True), now=6.4)
    assert eng_fb_esc.round_num == 3

    # 10. Mode switch 03:00 -> 01:30 & same-minute long exit (01:45 -> 20s out -> 01:30): reset to Round 1
    eng_sw = BurstRotationEngine(test_cfg)
    _run_idle(eng_sw, p_0300, 1.0, frames=2)
    eng_sw.round_num = 3
    _run_idle(eng_sw, p_0220, 6.0, frames=2)
    eng_sw.step(an_none, now=7.0)
    eng_sw.step(an_none, now=15.0)
    _run_idle(eng_sw, p_0130, 15.2, frames=3)
    assert eng_sw.round_num == 1
    eng_sw.round_num = 2
    _run_idle(eng_sw, p_0145, 20.0, frames=2)
    eng_sw.step(an_none, now=21.0)
    eng_sw.step(an_none, now=41.0)
    _run_idle(eng_sw, p_0130, 41.2, frames=3)
    assert eng_sw.round_num == 1

    # 11. Squad swap (portraits_changed=True): immediate reset to Round 1
    eng_sq = BurstRotationEngine(test_cfg)
    _run_idle(eng_sq, p_0124, 1.0, frames=2)
    eng_sq.round_num = 3
    _run_idle(eng_sq, p_0124, 5.0, frames=2)
    eng_sq.step(an_none, now=6.0)
    eng_sq.step(an_none, now=10.0)
    eng_sq.step(FrameAnalysis(in_combat=True, stage="IDLE", portraits_changed=True, portraits_ready=True), now=10.2)
    assert eng_sq.round_num == 1

    # 12. Fallback when no timer_patch was ever captured: auto_reset_combat_s resets as before
    eng_fb = BurstRotationEngine(test_cfg)
    eng_fb.step(FrameAnalysis(in_combat=True, stage="IDLE", portraits_ready=True), now=1.0)
    eng_fb.round_num = 3
    eng_fb.step(an_none, now=2.0)
    eng_fb.step(an_none, now=5.0)
    assert eng_fb.round_num == 1

    # WebPanelServer smoke test on ephemeral port 0 (use temp config file so --check never mutates repo config.json)
    shutdown_called = threading.Event()
    _tmp_web_dir = tempfile.TemporaryDirectory()
    _tmp_web_cfg = Path(_tmp_web_dir.name) / "config.json"
    srv = WebPanelServer(eng, _tmp_web_cfg, port=0, reset_portraits_cb=None, shutdown_cb=shutdown_called.set)
    srv.start()
    try:
        with urllib.request.urlopen(srv.url, timeout=3) as resp:
            body = resp.read().decode("utf-8")
            assert resp.status == 200 and "NIKKE 爆裂轴助手" in body and "2661540317" in body
        with urllib.request.urlopen(srv.url + "api/state", timeout=3) as resp:
            st = json.loads(resp.read().decode("utf-8"))
            assert resp.status == 200 and "panel_version" in st
        req_next = urllib.request.Request(
            srv.url + "api/action",
            data=json.dumps({"action": "next_round"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_next, timeout=3) as resp:
            assert resp.status == 200
        assert eng.round_num == 4
        req_rst = urllib.request.Request(
            srv.url + "api/action",
            data=json.dumps({"action": "reset_round"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_rst, timeout=3) as resp:
            assert resp.status == 200
        assert eng.round_num == 1
        req_shut = urllib.request.Request(
            srv.url + "api/action",
            data=json.dumps({"action": "shutdown"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_shut, timeout=3) as resp:
            assert resp.status == 200
        assert shutdown_called.is_set()

        # Regression: saving stale config payload must NOT revert live auto mode back to remind
        eng.set_mode("auto", source="F8")
        assert eng.mode == "auto" and "(F8)" in eng.get_snapshot()["event_log"][0]["text"]
        stale_payload = copy.deepcopy(eng.get_snapshot()["config"])
        stale_payload["mode"] = "remind"
        req_cfg = urllib.request.Request(
            srv.url + "api/config",
            data=json.dumps(stale_payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_cfg, timeout=3) as resp:
            cfg_resp = json.loads(resp.read().decode("utf-8"))
            assert resp.status == 200 and cfg_resp["ok"] is True
            assert cfg_resp["config"]["mode"] == "auto" and eng.mode == "auto"
    finally:
        srv.stop()
        _tmp_web_dir.cleanup()

    # Regression: HotkeyPoller debounce & modifier filtering
    fake_keys: Dict[int, bool] = {}
    fake_now = [10.0]
    hp_test = HotkeyPoller(
        {"F8": VK_F8},
        debounce_s=0.15,
        per_key_debounce={"F8": 0.30},
        ignore_modifiers=True,
        key_state_fn=lambda vk: 0x8000 if fake_keys.get(vk, False) else 0,
        clock_fn=lambda: fake_now[0],
    )
    fake_keys[VK_F8] = True
    assert hp_test.poll()["F8"] is True
    fake_keys[VK_F8] = False
    assert hp_test.poll()["F8"] is False
    # Chatter within 300ms must be suppressed
    fake_now[0] = 10.10
    fake_keys[VK_F8] = True
    assert hp_test.poll()["F8"] is False
    fake_keys[VK_F8] = False
    assert hp_test.poll()["F8"] is False
    # After 300ms with Ctrl held must be ignored
    fake_now[0] = 10.50
    fake_keys[0x11] = True  # VK_CONTROL
    fake_keys[VK_F8] = True
    assert hp_test.poll()["F8"] is False
    fake_keys[0x11] = False
    fake_keys[VK_F8] = False
    assert hp_test.poll()["F8"] is False
    # Clean press after 300ms succeeds
    fake_now[0] = 10.60
    fake_keys[VK_F8] = True
    assert hp_test.poll()["F8"] is True

    frozen_flag = bool(getattr(sys, "frozen", False))
    print(f"[自检通过] bits={ptr_bits} frozen={frozen_flag} sizeof(INPUT)={input_size} overlay=({w}x{h} at {x},{y}) keys={keys} web=OK engine=OK")
    return 0


# ---------------- Live Mode ----------------

def run_live(app_dir: Path, bundle_dir: Optional[Path] = None, open_ui: bool = False) -> int:
    b_dir = bundle_dir if bundle_dir is not None else app_dir
    cv2.setNumThreads(1)
    set_dpi_aware()
    try:
        ctypes.windll.winmm.timeBeginPeriod(1)
    except Exception:
        pass

    cfg_path = ensure_config_file(app_dir, b_dir)
    cfg = load_config(cfg_path)
    cur_ver = get_current_version(app_dir, b_dir)
    engine = BurstRotationEngine(cfg)
    updater = UpdateManager(
        cur_ver,
        ignored_version=str(cfg.get("ignored_update_version", "")),
        can_self_update=bool(getattr(sys, "frozen", False)),
    )
    engine.update_release_info(updater.get_status())
    vision = BurstVision(resolve_asset_path(app_dir, b_dir, "assets/keycap_ring.png"))
    capturer = FastCapture()
    renderer = BurstOverlayRenderer()

    web_port = int(cfg.get("web_port", 18642))
    _close_existing_instances(web_port)

    shutdown_event = threading.Event()

    def _on_self_update_error(err_msg: str, rel_url: str):
        print(f"[自动更新失败] {err_msg}，可前往 {rel_url} 手动下载")
        if not engine.last_analysis.in_combat and not shutdown_event.is_set():
            ans = show_update_dialog(
                "NIKKE 爆裂轴助手 · 自动更新失败",
                f"下载或校验更新包失败：{err_msg}\n\n点击「是」前往 GitHub 手动下载，点「否/取消」稍后再试。",
            )
            if ans == IDYES:
                open_url_in_foreground(rel_url)

    def _start_self_update():
        st_cur = updater.get_status()
        rel_url = str(st_cur.get("release_url") or "")
        if st_cur.get("can_self_update") and st_cur.get("download_url"):
            updater.apply_update_async(
                app_dir=app_dir,
                on_status=engine.update_release_info,
                on_ready_restart=shutdown_event.set,
                on_error=_on_self_update_error,
            )
        elif rel_url:
            open_url_in_foreground(rel_url)

    def _handle_update_found(status: Dict[str, Any]):
        latest = str(status.get("latest_version") or "")
        rel_url = str(status.get("release_url") or "")
        print(f"[更新提醒] 发现新版本 {latest}（当前 {cur_ver}）：{rel_url}")
        engine.update_release_info(updater.get_status())

        def _popup_worker():
            # Wait up to 60s while player is actively in combat so popup never steals mid-fight focus
            for _ in range(60):
                if shutdown_event.is_set():
                    return
                if not engine.last_analysis.in_combat:
                    break
                time.sleep(1.0)
            if shutdown_event.is_set():
                return
            title, msg = updater.build_popup_text(status)
            choice = show_update_dialog(title, msg)
            if choice == IDYES:
                _start_self_update()
            elif choice == IDCANCEL:
                updater.ignore_version(latest)
                engine.set_ignored_update_version(latest)
                try:
                    save_config_atomic(cfg_path, engine.get_snapshot()["config"])
                except Exception:
                    pass
                engine.update_release_info(updater.get_status())

        threading.Thread(target=_popup_worker, daemon=True).start()

    def _trigger_manual_update():
        updater.check_async(
            manual=True,
            on_status=engine.update_release_info,
            on_update=_handle_update_found,
        )

    def _ignore_update(ver: str):
        updater.ignore_version(ver)
        engine.set_ignored_update_version(ver)
        try:
            save_config_atomic(cfg_path, engine.get_snapshot()["config"])
        except Exception:
            pass
        engine.update_release_info(updater.get_status())

    web_srv = WebPanelServer(
        engine,
        cfg_path,
        port=web_port,
        reset_portraits_cb=None,
        shutdown_cb=shutdown_event.set,
        check_update_cb=_trigger_manual_update,
        ignore_update_cb=_ignore_update,
        start_update_cb=_start_self_update,
    )
    web_srv.start()

    win_info = find_nikke_window(cfg.get("window_keywords", ["胜利女神", "NIKKE"]))
    snap0 = engine.get_snapshot()
    ov_cfg0 = snap0["config"].get("overlay", {})
    gx, gy, gw, gh = renderer.compute_geometry(win_info["client_rect"], ov_cfg0, has_warn=False)
    overlay = LayeredOverlay(gx, gy, gw, gh)

    hotkeys = HotkeyPoller(
        {
            "F8": VK_F8,
            "F7": VK_F7,
            "F6": VK_F6,
            "F9": VK_F9,
            "F10": VK_F10,
            "PGUP": VK_PRIOR,
            "PGDN": VK_NEXT,
            "END": VK_END,
        },
        debounce_s=0.15,
        per_key_debounce={"F8": 0.30, "F7": 0.25, "F6": 0.25},
        ignore_modifiers=True,
    )

    print("=== NIKKE PC 爆裂助手已启动 ===")
    print(f"当前版本   : {cur_ver}")
    print(f"管理员权限 : {'是' if is_admin() else '否（若游戏提权运行，自动按键可能无效）'}")
    print(f"截屏后端   : {capturer.backend}")
    print(f"Web 配置面板: {web_srv.url}")
    print("自动关闭   : 启动自动清理旧实例 | 关游戏后自动退出（可在配置面板开关）")
    print("热键说明   : F8 切换提醒/自动 | F7 切预设 | F6 归零第1轮 | PgUp/PgDn 调轮 | F9 抓诊断包 | F10 打开配置面板 | End 退出")
    print("建议与反馈 : QQ 2661540317 | 邮箱 2661540317@qq.com | https://github.com/sleep-with-stars/nikke-burst-assist/issues\n")

    if open_ui:
        open_url_in_foreground(web_srv.url)

    last_update_check_ts = time.perf_counter()
    if bool(cfg.get("check_updates", True)):
        updater.check_async(
            manual=False,
            on_status=engine.update_release_info,
            on_update=_handle_update_found,
            delay_s=1.5,
        )

    last_win_poll = 0.0
    last_overlay_ts = 0.0
    last_topmost_ts = 0.0
    last_thumb_ts = 0.0
    last_full_frame_ts = -10.0
    last_auto_roi_ts = -10.0
    last_dxgi_frame_ts = time.perf_counter()
    last_portrait_rev = -1
    prev_win_hwnd = win_info.get("hwnd")
    prev_win_rect = win_info.get("client_rect")
    tracked_game_pid: Optional[int] = int(win_info["pid"]) if (win_info.get("found") and win_info.get("pid")) else None
    game_closed_since: Optional[float] = None
    portrait_occluded = False
    need_resume_full_check = False
    was_in_combat_loop = False
    last_backend = capturer.backend
    last_vis_ms = 0.0
    last_ov_sig = None
    blackbox = deque(maxlen=60)
    last_strip: Optional[np.ndarray] = None
    last_stall_dump_ts = -10.0

    def _compute_portrait_occluded(w_info: Dict[str, Any]) -> bool:
        if not w_info.get("found") or not w_info.get("hwnd"):
            return False
        wx, wy, ww, wh = w_info["client_rect"]
        s_w = (wh / 1440.0) * vision.ui_scale
        p_rect = (
            int(round(wx + ww * 0.5 - 420 * s_w)),
            int(round(wy + wh - 270 * s_w)),
            int(round(wx + ww * 0.5 + 420 * s_w)),
            int(round(wy + wh - 75 * s_w)),
        )
        return is_region_occluded_above(w_info["hwnd"], p_rect, ignore_hwnds=(overlay.hwnd,))

    portrait_occluded = _compute_portrait_occluded(win_info)
    engine.update_window_status(
        win_info["found"],
        win_info.get("title"),
        win_info["client_rect"],
        portrait_occluded,
        backend=last_backend,
        vis_ms=last_vis_ms,
    )

    def dump_stall_blackbox(reason: str, strip_bgr: Optional[np.ndarray]):
        snap_dbg = engine.get_snapshot()
        preset_dbg = snap_dbg.get("active_preset", {})
        cfg_dbg = snap_dbg.get("config", {})
        lines = [
            f"=== NIKKE Burst Assist Stall Blackbox ({reason}) ===",
            f"time={time.strftime('%Y-%m-%d %H:%M:%S')} mode={snap_dbg.get('mode')} round={snap_dbg.get('round_num')} "
            f"stage={snap_dbg.get('stage')} block_reason={snap_dbg.get('block_reason')}",
            f"preset={preset_dbg.get('id')} ({preset_dbg.get('name')}) rotations={preset_dbg.get('rotations')}",
            f"timings: settle_ms={cfg_dbg.get('stage_settle_ms')} retry_ms={cfg_dbg.get('retry_ms')} "
            f"max_retries={cfg_dbg.get('max_retries')} cd_wait_max_s={cfg_dbg.get('cd_wait_max_s')} "
            f"fallback={cfg_dbg.get('fallback_if_unavailable')}",
            "--- recent 60 frames ---",
        ]
        for row in blackbox:
            lines.append(row)
        (app_dir / "debug_stall.log").write_text("\n".join(lines), encoding="utf-8")
        if strip_bgr is not None and strip_bgr.size > 0:
            ok, buf = cv2.imencode(".png", strip_bgr)
            if ok:
                (app_dir / "debug_stall_strip.png").write_bytes(buf.tobytes())
        print(f"[诊断黑匣子] 已保存 debug_stall.log ({reason})，反馈 Bug 时可附带此文件与 debug_stall_strip.png")

    try:
        while not shutdown_event.is_set():
            now = time.perf_counter()

            # 1. Global hotkeys
            edges = hotkeys.poll()
            if edges["END"]:
                print("[退出] 收到 End，正在安全关闭...")
                break
            if edges["F8"]:
                m = engine.toggle_mode(source="F8")
                snap_cur = engine.get_snapshot()
                save_config_atomic(cfg_path, snap_cur["config"])
                play_beep(bool(snap_cur["config"].get("beep", False)), 1200 if m == "auto" else 880)
                print(f"[模式] {'自动按轴释放' if m == 'auto' else '纯侧边提醒'}")
            if edges["F7"]:
                nxt = engine.cycle_preset()
                vision.reset_portraits()
                last_full_frame_ts = -10.0
                snap_cur = engine.get_snapshot()
                save_config_atomic(cfg_path, snap_cur["config"])
                play_beep(bool(snap_cur["config"].get("beep", False)), 1050)
                print(f"[配队] {nxt.get('name')}")
            if edges["F6"]:
                engine.reset_round()
                _, _, _, beep_on = engine.get_hot_params()
                play_beep(beep_on, 950)
                print("[轮次] 已手动归零至第 1 轮")
            if edges["PGUP"]:
                rnd = engine.adjust_round(-1)
                print(f"[轮次] 第 {rnd} 轮")
            if edges["PGDN"]:
                rnd = engine.adjust_round(1)
                print(f"[轮次] 第 {rnd} 轮")
            if edges["F9"]:
                dump_stall_blackbox("manual_F9", last_strip)
            if edges["F10"]:
                _, _, _, beep_on = engine.get_hot_params()
                play_beep(beep_on, 1100, 50)
                print(f"[面板] 正在打开配置面板: {web_srv.url}")
                open_url_in_foreground(web_srv.url)

            # 2. Refresh NIKKE window rect periodically (0.4s) & periodic 4h update re-check
            if (now - last_update_check_ts) >= 14400.0:
                last_update_check_ts = now
                if bool(engine.config.get("check_updates", True)):
                    updater.check_async(
                        manual=False,
                        on_status=engine.update_release_info,
                        on_update=_handle_update_found,
                    )
            if (now - last_win_poll) >= 0.40:
                last_win_poll = now
                kw = engine.config.get("window_keywords", ["胜利女神", "NIKKE"])
                win_info = find_nikke_window(kw)
                cur_hwnd = win_info.get("hwnd")
                cur_rect = win_info.get("client_rect")
                if win_info.get("found") and win_info.get("pid"):
                    tracked_game_pid = int(win_info["pid"])
                    game_closed_since = None
                elif tracked_game_pid is not None:
                    alive = is_process_alive(tracked_game_pid)
                    auto_exit_on = bool(engine.config.get("auto_exit_with_game", True))
                    auto_exit_delay = float(engine.config.get("auto_exit_delay_s", 5.0))
                    game_closed_since, should_exit = _update_game_auto_exit_state(
                        auto_exit_on,
                        tracked_game_pid,
                        alive,
                        game_closed_since,
                        now,
                        auto_exit_delay,
                    )
                    if should_exit:
                        print("[自动退出] 检测到游戏已关闭，正在安全保存配置并退出...")
                        shutdown_event.set()
                        break
                if cur_hwnd != prev_win_hwnd:
                    prev_win_hwnd = cur_hwnd
                    prev_win_rect = cur_rect
                    vision.reset_portraits()
                    engine.update_thumbnails({})
                    last_full_frame_ts = -10.0
                elif cur_rect != prev_win_rect:
                    prev_win_rect = cur_rect
                    last_full_frame_ts = -10.0
                portrait_occluded = _compute_portrait_occluded(win_info)
                engine.update_window_status(
                    win_info["found"],
                    win_info.get("title"),
                    win_info["client_rect"],
                    portrait_occluded,
                    backend=last_backend,
                    vis_ms=last_vis_ms,
                )

            # 3. Handle pending portrait resets on main thread BEFORE capture
            if engine.consume_portrait_reset():
                vision.reset_portraits()
                engine.update_thumbnails({})
                last_full_frame_ts = -10.0

            # 120+ Hz DXGI right-strip hot-path capture & instant fire
            rx, ry, rw, rh = win_info["client_rect"]
            active_slots, burst_keys, key_hold_ms, beep_on = engine.get_hot_params()
            strip_x0, strip_y0, strip_w, strip_h = vision.get_right_strip_bounds(rw, rh)

            if not win_info["found"]:
                frame = None
                backend = "NONE"
                analysis = FrameAnalysis(
                    in_combat=False,
                    stage="NONE",
                    portraits_ready=len(vision.slot_portraits) >= 5,
                    portraits_verified=vision.portraits_verified,
                )
                engine.step(analysis, now=now)
                if engine.consume_portrait_reset():
                    vision.reset_portraits()
                    engine.update_thumbnails({})
                    last_full_frame_ts = -10.0
                    need_resume_full_check = True
                if vision.portrait_revision != last_portrait_rev or (now - last_thumb_ts) >= 1.5:
                    last_portrait_rev = vision.portrait_revision
                    last_thumb_ts = now
                    engine.update_thumbnails(vision.get_portrait_thumbnails_b64())
                if (now - last_overlay_ts) >= 0.05:
                    last_overlay_ts = now
                    overlay.pump_messages()
                    snap = engine.get_snapshot()
                    ov_cfg = snap["config"].get("overlay", {})
                    ov_sig = (
                        snap["mode"],
                        snap["round_num"],
                        snap["stage"],
                        snap["in_combat"],
                        snap.get("paused_preserve", False),
                        snap["game_auto_burst_on"],
                        int(snap.get("fb_ratio", 0.0) * 20),
                        tuple((c["key"], c["matched_slot"], c["on_cd"]) for c in snap.get("live_cards", [])),
                        snap["active_preset"].get("id"),
                        tuple(sorted(ov_cfg.items())),
                        win_info["client_rect"],
                    )
                    if ov_sig != last_ov_sig:
                        last_ov_sig = ov_sig
                        has_warn = snap["mode"] == "auto" and bool(snap.get("game_auto_burst_on", False))
                        nx, ny, nw, nh = renderer.compute_geometry(win_info["client_rect"], ov_cfg, has_warn=has_warn)
                        overlay.reposition(nx, ny, nw, nh)
                        bgra = renderer.render_bgra_premul(snap, ov_cfg, nw, nh)
                        overlay.present(bgra)
                if (now - last_topmost_ts) >= 0.50:
                    last_topmost_ts = now
                    overlay.keep_topmost()
                time.sleep(0.05)
                continue

            if not was_in_combat_loop:
                t_vis0 = time.perf_counter()
                frame, backend = capturer.grab_client(rx + strip_x0, ry + strip_y0, strip_w, strip_h)
                if frame is None and backend == "DXGI" and (now - last_dxgi_frame_ts) >= 0.5:
                    bb = capturer.grab_bitblt(rx + strip_x0, ry + strip_y0, strip_w, strip_h)
                    if bb is not None:
                        frame = bb.copy()
                        backend = "BitBlt"
                last_backend = backend
                if frame is not None:
                    last_dxgi_frame_ts = now
                    last_strip = frame
                    analysis = vision.analyze_right_strip(frame, rw, rh, strip_x0, active_slots, burst_keys, now=now)
                    vis_ms = (time.perf_counter() - t_vis0) * 1000.0
                    last_vis_ms = vis_ms
                    if analysis.in_combat:
                        was_in_combat_loop = True
                        if (
                            analysis.stage == "IDLE"
                            or not vision.portraits_verified
                            or len(vision.slot_portraits) < 5
                        ):
                            need_resume_full_check = True
                else:
                    analysis = None
                    vis_ms = 0.0
                use_strip = True
            else:
                need_full_frame = (
                    engine.stage not in ("B1", "B2", "B3")
                    and (
                        need_resume_full_check
                        or (
                            (len(vision.slot_portraits) < 5 or not vision.portraits_verified)
                            and (now - last_full_frame_ts) >= 1.0
                        )
                    )
                )
                use_strip = not need_full_frame

                t_vis0 = time.perf_counter()
                if use_strip:
                    frame, backend = capturer.grab_client(rx + strip_x0, ry + strip_y0, strip_w, strip_h)
                    last_backend = backend
                    if frame is not None:
                        last_dxgi_frame_ts = now
                        last_strip = frame
                        analysis = vision.analyze_right_strip(frame, rw, rh, strip_x0, active_slots, burst_keys, now=now)
                        if (
                            analysis.in_combat
                            and analysis.stage in ("IDLE", "FULL_BURST")
                            and vision.portraits_verified
                            and len(vision.slot_portraits) >= 5
                            and (now - last_auto_roi_ts) >= 2.0
                        ):
                            ax, ay, aw, ah = vision.get_auto_burst_roi_bounds(rw, rh, vision.ui_scale)
                            aframe, _ = capturer.grab_client(rx + ax, ry + ay, aw, ah)
                            if aframe is not None:
                                vision.update_auto_burst_from_roi(aframe, rh)
                                analysis.game_auto_burst_on = vision.last_game_auto_burst_on
                            last_auto_roi_ts = now
                        vis_ms = (time.perf_counter() - t_vis0) * 1000.0
                        last_vis_ms = vis_ms
                    else:
                        analysis = engine.last_analysis
                        vis_ms = 0.0
                else:
                    frame, backend = capturer.grab_client(rx, ry, rw, rh)
                    if frame is None and backend == "DXGI" and (now - last_dxgi_frame_ts) >= 0.5:
                        bb = capturer.grab_bitblt(rx, ry, rw, rh)
                        if bb is not None:
                            frame = bb.copy()
                            backend = "BitBlt"
                    last_backend = backend
                    if frame is not None:
                        last_dxgi_frame_ts = now
                        last_full_frame_ts = now
                        need_resume_full_check = False
                        last_auto_roi_ts = now
                        last_strip = frame[:strip_h, strip_x0:]
                        analysis = vision.analyze(
                            frame,
                            active_slots,
                            burst_keys,
                            now=now,
                            allow_portrait_update=not portrait_occluded,
                        )
                        vis_ms = (time.perf_counter() - t_vis0) * 1000.0
                        last_vis_ms = vis_ms
                        engine.update_window_status(
                            win_info["found"],
                            win_info.get("title"),
                            win_info["client_rect"],
                            portrait_occluded,
                            backend=last_backend,
                            vis_ms=last_vis_ms,
                        )
                    else:
                        analysis = engine.last_analysis if engine.last_analysis.in_combat else None
                        vis_ms = 0.0

                if analysis is not None and not analysis.in_combat:
                    was_in_combat_loop = False
                    need_resume_full_check = False

            if analysis is not None:
                cmd = engine.step(analysis, now=now)
                fg_ok = bool(win_info["found"] and get_foreground_hwnd() == win_info["hwnd"])
                if cmd is not None and fg_ok:
                    send_key_tap(cmd["key"], hold_ms=key_hold_ms)
                    play_beep(beep_on, 1350, 50)
                    print(
                        f"[释放] 第{engine.round_num}轮 {cmd['stage']} -> 按 {cmd['key']} ({cmd['name']}) | "
                        f"{backend}/{'strip' if use_strip else 'full'} 视觉{vis_ms:.1f}ms 响应{cmd['response_ms']:.1f}ms"
                    )

                if frame is not None or cmd is not None:
                    cards_dbg = [
                        f"{c.key}(sc={c.score},slot={c.matched_slot},ms={c.match_score},cd={int(c.on_cd)},w={c.cd_white},p90={c.cd_p90})"
                        for c in analysis.cards
                    ]
                    blackbox.append(
                        f"t={now:.3f} st={analysis.stage} cnt={analysis.stage_counts} "
                        f"fired={engine.stage_fired_count} reason={engine.last_block_reason} fg={int(fg_ok)} "
                        f"gap={int(analysis.has_slide_gap)} tmr={int(analysis.timer_patch is not None)} "
                        f"pend={int(engine._awaiting_resume_check)} cards=[{', '.join(cards_dbg)}]"
                    )

                if (
                    engine.mode == "auto"
                    and analysis.in_combat
                    and analysis.stage in ("B1", "B2", "B3")
                    and engine.last_block_reason not in ("target_cd", "all_cd")
                    and (now - engine.stage_enter_ts) >= 1.5
                    and (now - last_stall_dump_ts) >= 8.0
                ):
                    last_stall_dump_ts = now
                    dump_stall_blackbox("auto_stall_1.5s", last_strip)

                if engine.consume_portrait_reset():
                    vision.reset_portraits()
                    engine.update_thumbnails({})
                    last_full_frame_ts = -10.0
                    need_resume_full_check = True

            if vision.portrait_revision != last_portrait_rev or (now - last_thumb_ts) >= 1.5:
                last_portrait_rev = vision.portrait_revision
                last_thumb_ts = now
                engine.update_thumbnails(vision.get_portrait_thumbnails_b64())

            # 4. Dirty-checked translucent overlay update (~20Hz max)
            if (now - last_overlay_ts) >= 0.05:
                last_overlay_ts = now
                overlay.pump_messages()
                snap = engine.get_snapshot()
                ov_cfg = snap["config"].get("overlay", {})
                ov_sig = (
                    snap["mode"],
                    snap["round_num"],
                    snap["stage"],
                    snap["in_combat"],
                    snap.get("paused_preserve", False),
                    snap["game_auto_burst_on"],
                    int(snap.get("fb_ratio", 0.0) * 20),
                    tuple((c["key"], c["matched_slot"], c["on_cd"]) for c in snap.get("live_cards", [])),
                    snap["active_preset"].get("id"),
                    tuple(sorted(ov_cfg.items())),
                    win_info["client_rect"],
                )
                if ov_sig != last_ov_sig:
                    last_ov_sig = ov_sig
                    has_warn = snap["mode"] == "auto" and bool(snap.get("game_auto_burst_on", False))
                    nx, ny, nw, nh = renderer.compute_geometry(win_info["client_rect"], ov_cfg, has_warn=has_warn)
                    overlay.reposition(nx, ny, nw, nh)
                    bgra = renderer.render_bgra_premul(snap, ov_cfg, nw, nh)
                    overlay.present(bgra)

            if (now - last_topmost_ts) >= 0.50:
                last_topmost_ts = now
                overlay.keep_topmost()

            if not was_in_combat_loop:
                time.sleep(0.020)
            elif frame is None:
                time.sleep(0.001 if backend == "DXGI" else 0.008)

    except KeyboardInterrupt:
        print("\n[中断] 正在关闭...")
    finally:
        overlay.close()
        capturer.close()
        web_srv.stop()
        try:
            save_config_atomic(cfg_path, engine.get_snapshot()["config"])
        except Exception:
            pass
        try:
            ctypes.windll.winmm.timeEndPeriod(1)
        except Exception:
            pass
        print("[已关闭] 配置已保存。")
    return 0


def main() -> int:
    for _stream in (sys.stdout, sys.stderr):
        if _stream is not None and not _stream.isatty() and hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

    app_dir, bundle_dir = get_runtime_dirs()
    parser = argparse.ArgumentParser(description="NIKKE PC 爆裂轴助手")
    parser.add_argument("--check", action="store_true", help="运行结构与渲染自检后退出")
    parser.add_argument("--no-admin", action="store_true", help="跳过自动管理员提权")
    parser.add_argument("--open-ui", action="store_true", help="启动后自动打开本地配置网页")
    args = parser.parse_args()

    if args.check:
        return run_check(app_dir, bundle_dir)

    if not args.no_admin and not is_admin():
        extra = "--open-ui" if args.open_ui else ""
        script_target = None if getattr(sys, "frozen", False) else Path(__file__).resolve()
        if elevate_self(script_target, extra_args=extra):
            return 0
        print("[警告] 未获得管理员权限，提权运行的 NIKKE 可能会拦截模拟按键！")

    try:
        return run_live(app_dir, bundle_dir, open_ui=args.open_ui)
    except Exception:
        traceback.print_exc()
        input("\n[出错] 按回车键关闭窗口...")
        return 1


if __name__ == "__main__":
    sys.exit(main())
