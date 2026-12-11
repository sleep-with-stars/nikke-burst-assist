import argparse
from collections import deque
import copy
import ctypes
import json
import sys
import threading
import time
import traceback
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import cv2
import numpy as np

from input_win32 import (
    INPUT,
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
    build_elevate_command,
    elevate_self,
    find_nikke_window,
    get_foreground_hwnd,
    is_admin,
    kernel32,
    open_url_in_foreground,
    resolve_vk,
    send_key_tap,
    set_dpi_aware,
    user32,
)
from overlay import BurstOverlayRenderer, LayeredOverlay
from state_machine import BurstRotationEngine
from vision import BurstCard, BurstVision, FrameAnalysis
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


def ensure_config_file(app_dir: Path, bundle_dir: Path) -> Path:
    """Ensure writable config.json exists next to executable by copying bundled default if missing."""
    cfg_path = app_dir / "config.json"
    if not cfg_path.exists():
        bundled = bundle_dir / "config.json"
        if bundled.exists() and bundled.resolve() != cfg_path.resolve():
            cfg_path.write_bytes(bundled.read_bytes())
    return cfg_path


def load_config(cfg_path: Path) -> Dict[str, Any]:
    return json.loads(cfg_path.read_text(encoding="utf-8"))


# ---------------- --check Mode ----------------

def run_check(app_dir: Path, bundle_dir: Optional[Path] = None) -> int:
    b_dir = bundle_dir if bundle_dir is not None else app_dir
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

    keys = {k: resolve_vk(k) for k in cfg.get("burst_keys", ["A", "S", "D", "F", "G"])}
    assert callable(open_url_in_foreground)
    assert user32.AllowSetForegroundWindow.argtypes == [ctypes.wintypes.DWORD]
    assert user32.SetForegroundWindow.argtypes == [ctypes.wintypes.HWND]
    assert user32.AttachThreadInput.argtypes == [ctypes.wintypes.DWORD, ctypes.wintypes.DWORD, ctypes.wintypes.BOOL]
    assert kernel32.GetCurrentThreadId.restype == ctypes.wintypes.DWORD

    # Synthetic BurstRotationEngine self-tests (zero screenshots required)
    test_cfg = copy.deepcopy(cfg)
    test_cfg["mode"] = "auto"
    test_cfg["active_preset_id"] = "crown_mast_rh"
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

    # WebPanelServer smoke test on ephemeral port 0
    srv = WebPanelServer(eng, cfg_path, port=0, reset_portraits_cb=None)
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
    finally:
        srv.stop()

    frozen_flag = bool(getattr(sys, "frozen", False))
    print(f"[自检通过] bits={ptr_bits} frozen={frozen_flag} sizeof(INPUT)={input_size} overlay=({w}x{h} at {x},{y}) keys={keys} web=OK engine=OK")
    return 0


# ---------------- Live Mode ----------------

def run_live(app_dir: Path, bundle_dir: Optional[Path] = None, open_ui: bool = False) -> int:
    b_dir = bundle_dir if bundle_dir is not None else app_dir
    set_dpi_aware()
    try:
        ctypes.windll.winmm.timeBeginPeriod(1)
    except Exception:
        pass

    cfg_path = ensure_config_file(app_dir, b_dir)
    cfg = load_config(cfg_path)
    engine = BurstRotationEngine(cfg)
    vision = BurstVision(resolve_asset_path(app_dir, b_dir, "assets/keycap_ring.png"))
    capturer = FastCapture()
    renderer = BurstOverlayRenderer()

    web_port = int(cfg.get("web_port", 18642))
    web_srv = WebPanelServer(engine, cfg_path, port=web_port, reset_portraits_cb=None)
    web_srv.start()

    win_info = find_nikke_window(cfg.get("window_keywords", ["胜利女神", "NIKKE"]))
    snap0 = engine.get_snapshot()
    ov_cfg0 = snap0["config"].get("overlay", {})
    gx, gy, gw, gh = renderer.compute_geometry(win_info["client_rect"], ov_cfg0, has_warn=False)
    overlay = LayeredOverlay(gx, gy, gw, gh)

    hotkeys = HotkeyPoller({
        "F8": VK_F8,
        "F7": VK_F7,
        "F6": VK_F6,
        "F9": VK_F9,
        "F10": VK_F10,
        "PGUP": VK_PRIOR,
        "PGDN": VK_NEXT,
        "END": VK_END,
    })

    print("=== NIKKE PC 爆裂助手已启动 ===")
    print(f"管理员权限 : {'是' if is_admin() else '否（若游戏提权运行，自动按键可能无效）'}")
    print(f"截屏后端   : {capturer.backend}")
    print(f"Web 配置面板: {web_srv.url}")
    print("热键说明   : F8 切换提醒/自动 | F7 切预设 | F6 归零第1轮 | PgUp/PgDn 调轮 | F9 抓诊断包 | F10 打开配置面板 | End 退出")
    print("建议与反馈 : QQ 2661540317 | 邮箱 2661540317@qq.com | https://github.com/sleep-with-stars/nikke-burst-assist/issues\n")

    if open_ui:
        open_url_in_foreground(web_srv.url)

    last_win_poll = 0.0
    last_overlay_ts = 0.0
    last_topmost_ts = 0.0
    last_thumb_ts = 0.0
    last_full_frame_ts = -10.0
    last_ov_sig = None
    blackbox = deque(maxlen=60)
    last_strip: Optional[np.ndarray] = None
    last_stall_dump_ts = -10.0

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
        while True:
            now = time.perf_counter()

            # 1. Global hotkeys
            edges = hotkeys.poll()
            if edges["END"]:
                print("[退出] 收到 End，正在安全关闭...")
                break
            if edges["F8"]:
                m = engine.toggle_mode()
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

            # 2. Refresh NIKKE window rect periodically (0.4s)
            if (now - last_win_poll) >= 0.40:
                last_win_poll = now
                kw = engine.config.get("window_keywords", ["胜利女神", "NIKKE"])
                win_info = find_nikke_window(kw)

            # 3. Handle pending portrait resets on main thread BEFORE capture
            if engine.consume_portrait_reset():
                vision.reset_portraits()
                last_full_frame_ts = -10.0

            # 120+ Hz DXGI right-strip hot-path capture & instant fire
            rx, ry, rw, rh = win_info["client_rect"]
            active_slots, burst_keys, key_hold_ms, beep_on = engine.get_hot_params()
            strip_x0, strip_y0, strip_w, strip_h = vision.get_right_strip_bounds(rw, rh)

            use_strip = (
                vision.slot_portraits
                and len(vision.slot_portraits) >= 5
                and engine.stage != "NONE"
                and ((now - last_full_frame_ts) < 1.5 or engine.stage in ("B1", "B2", "B3"))
            )

            t_vis0 = time.perf_counter()
            if use_strip:
                frame, backend = capturer.grab_client(rx + strip_x0, ry + strip_y0, strip_w, strip_h)
                if frame is not None:
                    last_strip = frame.copy()
                    analysis = vision.analyze_right_strip(frame, rw, rh, strip_x0, active_slots, burst_keys)
                    vis_ms = (time.perf_counter() - t_vis0) * 1000.0
                else:
                    analysis = engine.last_analysis
                    vis_ms = 0.0
            else:
                frame, backend = capturer.grab_client(rx, ry, rw, rh)
                if frame is not None:
                    last_full_frame_ts = now
                    last_strip = frame[:strip_h, strip_x0:].copy()
                    analysis = vision.analyze(frame, active_slots, burst_keys, now=now)
                    vis_ms = (time.perf_counter() - t_vis0) * 1000.0
                else:
                    analysis = engine.last_analysis if engine.last_analysis.in_combat else None
                    vis_ms = 0.0

            if analysis is not None:
                cmd = engine.step(analysis, now=now)
                fg_ok = bool(win_info["found"] and get_foreground_hwnd() == win_info["hwnd"])
                if cmd is not None and fg_ok:
                    send_key_tap(cmd["key"], hold_ms=key_hold_ms)
                    play_beep(beep_on, 1350, 50)
                    print(
                        f"[释放] 第{engine.round_num}轮 {cmd['stage']} -> 按 {cmd['key']} ({cmd['name']}) | "
                        f"视觉{vis_ms:.1f}ms 响应{cmd['response_ms']:.1f}ms"
                    )

                if frame is not None or cmd is not None:
                    cards_dbg = [
                        f"{c.key}(sc={c.score},slot={c.matched_slot},ms={c.match_score},cd={int(c.on_cd)},w={c.cd_white},p90={c.cd_p90})"
                        for c in analysis.cards
                    ]
                    blackbox.append(
                        f"t={now:.3f} st={analysis.stage} cnt={analysis.stage_counts} "
                        f"fired={engine.stage_fired_count} reason={engine.last_block_reason} fg={int(fg_ok)} "
                        f"gap={int(analysis.has_slide_gap)} cards=[{', '.join(cards_dbg)}]"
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
                    last_full_frame_ts = -10.0

            if (now - last_thumb_ts) >= 1.0:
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

            if frame is None:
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
