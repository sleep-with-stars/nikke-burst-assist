import copy
import threading
from collections import deque
from datetime import datetime
from typing import Any, Deque, Dict, List, Optional, Tuple

from vision import BurstCard, FrameAnalysis, compare_timer_patches, timer_patch_zero_flags

STAGES = ("B1", "B2", "B3")


class BurstRotationEngine:
    """Thread-safe burst rotation state machine driven by live visual frame analysis."""

    def __init__(self, config: Dict[str, Any]):
        self._lock = threading.RLock()
        self.config: Dict[str, Any] = copy.deepcopy(config)
        self.mode: str = str(self.config.get("mode", "remind"))
        if self.mode not in ("remind", "auto"):
            self.mode = "remind"

        self.round_num: int = 1
        self.stage: str = "NONE"
        self.stage_enter_ts: float = 0.0
        self.stable_card_count: int = 0
        self.stable_frames: int = 0

        self.in_full_burst_latched: bool = False
        self.fb_enter_ts: Optional[float] = None
        self.fb_exit_ts: Optional[float] = None
        self.non_combat_since: Optional[float] = None
        self._combat_reset_done: bool = True

        self.stage_fired_count: int = 0
        self.stage_last_fire_ts: float = 0.0
        self.stage_locked: bool = False
        self.cd_wait_since: Optional[float] = None
        self.missing_wait_since: Optional[float] = None
        self._target_was_cd: bool = False
        self._slow_retry_logged: bool = False
        self._empty_since: Optional[float] = None
        self.last_block_reason: str = ""

        self.last_analysis: FrameAnalysis = FrameAnalysis()
        self.last_action_text: str = "等待进入战斗"
        self.event_log: Deque[Dict[str, Any]] = deque(maxlen=25)
        self._portrait_reset_pending: bool = False
        self._thumbnails: Dict[str, str] = {}
        self._window_status: Dict[str, Any] = {
            "found": False,
            "title": None,
            "rect": None,
            "occluded": False,
            "backend": "",
            "vis_ms": 0.0,
        }
        self._update_info: Dict[str, Any] = {}

        # Battle session tracking for pause/resume vs restart/new-battle detection
        self._battle_active: bool = False
        self._battle_elapsed_s: float = 0.0
        self._last_combat_ts: Optional[float] = None
        self._battle_start_patches: List[Any] = []
        self._session_start_patches: List[Any] = []
        self._recent_timer_patches: Deque[Any] = deque(maxlen=4)
        self._awaiting_resume_check: bool = False
        self._gap_duration_s: float = 0.0
        self._resume_enter_ts: Optional[float] = None
        self._resume_first_patch: Any = None
        self._resume_first_patch_ts: float = 0.0
        self._non_combat_logged: bool = False
        self._last_client_size: Optional[Tuple[int, int]] = None

    def _log(self, kind: str, text: str):
        self.last_action_text = text
        self.event_log.appendleft({
            "time": datetime.now().strftime("%H:%M:%S"),
            "kind": kind,
            "text": text,
        })

    def get_active_preset(self) -> Dict[str, Any]:
        with self._lock:
            presets = self.config.get("presets", [])
            active_id = self.config.get("active_preset_id")
            for p in presets:
                if p.get("id") == active_id:
                    return p
            if presets:
                self.config["active_preset_id"] = presets[0].get("id")
                return presets[0]
            return {
                "id": "default",
                "name": "默认配队",
                "slots": {str(i): {"name": f"{i}号位", "stages": []} for i in range(1, 6)},
                "rotations": {"B1": [0], "B2": [0], "B3": [0]},
            }

    def get_active_slots(self) -> Dict[str, dict]:
        with self._lock:
            preset = self.get_active_preset()
            return copy.deepcopy(preset.get("slots", {}))

    def get_hot_params(self) -> tuple:
        with self._lock:
            preset = self.get_active_preset()
            slots = preset.get("slots", {})
            keys = self.config.get("burst_keys", ["A", "S", "D", "F", "G"])
            hold_ms = int(self.config.get("key_hold_ms", 20))
            beep = bool(self.config.get("beep", False))
            return slots, keys, hold_ms, beep

    def _get_target_slot_locked(self, preset: Dict[str, Any], round_num: int, stage: str) -> int:
        seq = preset.get("rotations", {}).get(stage, [])
        if not seq:
            return 0
        idx = (max(1, int(round_num)) - 1) % len(seq)
        try:
            return int(seq[idx])
        except Exception:
            return 0

    def _slot_display_name_locked(self, preset: Dict[str, Any], slot_num: int) -> str:
        if slot_num == 0:
            return "任意可用"
        if slot_num == -1:
            return "手动/跳过"
        slot_info = preset.get("slots", {}).get(str(slot_num), {})
        return str(slot_info.get("name") or f"{slot_num}号位")

    def _invalidate_portraits_locked(self):
        self._portrait_reset_pending = True
        self._thumbnails.clear()
        self.last_analysis.portraits_ready = False
        self.last_analysis.portraits_verified = False

    def request_portrait_reset(self):
        with self._lock:
            self._invalidate_portraits_locked()

    def consume_portrait_reset(self) -> bool:
        with self._lock:
            pending = self._portrait_reset_pending
            self._portrait_reset_pending = False
            return pending

    def update_thumbnails(self, thumbs: Dict[str, str]):
        with self._lock:
            self._thumbnails = dict(thumbs)

    def update_window_status(
        self,
        found: bool,
        title: Optional[str],
        rect: Optional[tuple],
        occluded: bool = False,
        backend: str = "",
        vis_ms: float = 0.0,
    ):
        with self._lock:
            if rect and len(rect) >= 4:
                cur_size = (int(rect[2]), int(rect[3]))
                if cur_size != self._last_client_size:
                    self._last_client_size = cur_size
                    self._session_start_patches.clear()
            self._window_status = {
                "found": bool(found),
                "title": title,
                "rect": list(rect) if rect else None,
                "occluded": bool(occluded),
                "backend": str(backend or ""),
                "vis_ms": round(float(vis_ms), 1),
            }

    def _clear_battle_session_locked(
        self,
        clear_recent: bool = True,
        clear_starts: bool = True,
    ):
        self.round_num = 1
        self.in_full_burst_latched = False
        self.fb_enter_ts = None
        self.fb_exit_ts = None
        self.stage_locked = False
        self._awaiting_resume_check = False
        self._resume_enter_ts = None
        self._resume_first_patch = None
        self._resume_first_patch_ts = 0.0
        if clear_recent:
            self._battle_active = False
            self._battle_elapsed_s = 0.0
            self._last_combat_ts = None
            self._recent_timer_patches.clear()
        if clear_starts:
            self._battle_start_patches.clear()

    def _reset_battle_state_locked(
        self,
        invalidate_portraits: bool,
        reason: str,
        log_kind: str = "reset",
    ):
        self._clear_battle_session_locked(clear_recent=True, clear_starts=True)
        self._combat_reset_done = True
        if invalidate_portraits:
            self._invalidate_portraits_locked()
        self._log(log_kind, reason)

    def _record_timer_patch_locked(self, patch: Any, now: float):
        if patch is None or self._awaiting_resume_check:
            return
        if not self._recent_timer_patches or compare_timer_patches(self._recent_timer_patches[-1][1], patch)["full"] < 0.90:
            self._recent_timer_patches.append((now, patch))
        else:
            self._recent_timer_patches[-1] = (now, patch)
        if (
            self.round_num == 1
            and not self.in_full_burst_latched
            and self._battle_elapsed_s <= 4.5
            and len(self._battle_start_patches) < 5
        ):
            if not self._battle_start_patches or compare_timer_patches(self._battle_start_patches[-1], patch)["full"] < 0.90:
                self._battle_start_patches.append(patch)
                if len(self._battle_start_patches) <= 2 and len(self._session_start_patches) < 8:
                    if not any(compare_timer_patches(sp, patch)["full"] >= 0.88 for sp in self._session_start_patches):
                        self._session_start_patches.append(patch)

    def _evaluate_resume_patch_locked(self, patch: Any) -> Tuple[str, str]:
        if not self._recent_timer_patches:
            return ("resume", "无历史计时基线")

        latest_ts, latest_patch = self._recent_timer_patches[-1]
        near_recent = [p for (t, p) in self._recent_timer_patches if (latest_ts - t) <= 2.5]
        if not near_recent:
            near_recent = [latest_patch]

        recent_scores = [compare_timer_patches(rp, patch) for rp in near_recent]
        recent_full = max(sc["full"] for sc in recent_scores)
        recent_prefix3 = max(sc["prefix3"] for sc in recent_scores)
        recent_m2 = max(sc["m2"] for sc in recent_scores)

        starts = self._battle_start_patches + self._session_start_patches
        best_start_full = max((compare_timer_patches(sp, patch)["full"] for sp in starts), default=0.0)

        prev_s1_z, prev_s2_z = timer_patch_zero_flags(latest_patch)
        now_s1_z, now_s2_z = timer_patch_zero_flags(patch)
        prev_is_00 = prev_s1_z and prev_s2_z
        now_is_00 = now_s1_z and now_s2_z

        if recent_full >= 0.85:
            return ("resume", f"计时一致({recent_full:.2f})")
        if best_start_full >= 0.85 and recent_full < 0.80:
            return ("reset", f"匹配开局时间({best_start_full:.2f})")
        if recent_prefix3 >= 0.85:
            return ("resume", f"跨秒续战({recent_prefix3:.2f})")
        if recent_m2 >= 0.82 and ((prev_s2_z and not now_s2_z) or self._gap_duration_s <= 10.0):
            return ("resume", f"同分钟续战(m2={recent_m2:.2f})")
        if prev_is_00 and not now_is_00:
            return ("resume", "整分钟边界续战(:00->:59)")
        return ("reset", f"计时跳变(full={recent_full:.2f}, m2={recent_m2:.2f})")

    def update_release_info(self, info: Dict[str, Any]):
        with self._lock:
            self._update_info = dict(info or {})

    def set_ignored_update_version(self, ver: str):
        with self._lock:
            v = str(ver or "").strip()
            self.config["ignored_update_version"] = v
            if self._update_info:
                self._update_info["ignored_version"] = v

    def _build_plan_rows_locked(self, preset: Dict[str, Any], round_num: int) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        for st in STAGES:
            target_slot = self._get_target_slot_locked(preset, round_num, st)
            rows.append({
                "stage": st,
                "target_slot": target_slot,
                "target_name": self._slot_display_name_locked(preset, target_slot),
            })
        return rows

    def step(self, analysis: FrameAnalysis, now: float) -> Optional[Dict[str, Any]]:
        with self._lock:
            self.last_analysis = analysis
            preset = self.get_active_preset()
            auto_reset_s = float(self.config.get("auto_reset_combat_s", 2.5))

            if not analysis.in_combat:
                self.stage = "NONE"
                self.stable_frames = 0
                self.stable_card_count = 0
                self.stage_fired_count = 0
                self.stage_locked = False
                self.cd_wait_since = None
                self.missing_wait_since = None
                self._target_was_cd = False
                self._slow_retry_logged = False
                self._empty_since = None
                self.fb_enter_ts = None
                self.fb_exit_ts = None
                self.last_block_reason = "not_combat"

                if self.non_combat_since is None:
                    self.non_combat_since = now
                    self._non_combat_logged = False
                    if self._battle_active:
                        self._awaiting_resume_check = True
                        self._resume_enter_ts = None
                        self._resume_first_patch = None
                        self._resume_first_patch_ts = 0.0

                if not self._recent_timer_patches:
                    if not self._combat_reset_done and auto_reset_s > 0 and (now - self.non_combat_since) >= auto_reset_s:
                        self._reset_battle_state_locked(
                            invalidate_portraits=True,
                            reason="脱战归零至第 1 轮",
                        )
                elif self._battle_active and (now - self.non_combat_since) >= 0.8:
                    self.last_action_text = f"暂停/脱战中（保留第 {self.round_num} 轮，继续不归零，重开自动归零）"
                    if not self._non_combat_logged:
                        self._non_combat_logged = True
                        self._log("pause", f"暂停/暂离战斗（保留第 {self.round_num} 轮）")
                return None

            if self.non_combat_since is not None:
                self._gap_duration_s = max(0.0, now - self.non_combat_since)
                self.non_combat_since = None
                self._non_combat_logged = False
                self._resume_enter_ts = now
                self._resume_first_patch = None
                self._resume_first_patch_ts = 0.0
                if self._gap_duration_s < 0.8:
                    self._awaiting_resume_check = False

            if self._awaiting_resume_check:
                if analysis.stage in ("B1", "B2", "B3", "FULL_BURST"):
                    self._awaiting_resume_check = False
                    self._log("resume", f"检测到爆裂阶段({analysis.stage})，继续战斗保留第 {self.round_num} 轮")
                elif analysis.portraits_changed:
                    self._reset_battle_state_locked(
                        invalidate_portraits=True,
                        reason="检测到阵容变更/新战斗，归零至第 1 轮",
                    )
                elif analysis.timer_patch is not None:
                    if self._resume_first_patch is None:
                        self._resume_first_patch = analysis.timer_patch
                        self._resume_first_patch_ts = now
                    elif (now - self._resume_first_patch_ts) >= 0.08:
                        pair_sc = compare_timer_patches(self._resume_first_patch, analysis.timer_patch)
                        if pair_sc["prefix3"] >= 0.80:
                            decision, reason_txt = self._evaluate_resume_patch_locked(analysis.timer_patch)
                            if decision == "reset":
                                self._reset_battle_state_locked(
                                    invalidate_portraits=True,
                                    reason=f"检测到重开/新战斗（{reason_txt}），自动归零至第 1 轮",
                                )
                                self._record_timer_patch_locked(analysis.timer_patch, now)
                            else:
                                self._awaiting_resume_check = False
                                self._log(
                                    "resume",
                                    f"继续战斗，保留第 {self.round_num} 轮（暂离 {self._gap_duration_s:.1f}s，{reason_txt}）",
                                )
                                self._record_timer_patch_locked(analysis.timer_patch, now)
                        else:
                            self._resume_first_patch = analysis.timer_patch
                            self._resume_first_patch_ts = now
                elif self._resume_enter_ts is not None and (now - self._resume_enter_ts) >= 6.0:
                    if self._gap_duration_s >= 8.0:
                        self._reset_battle_state_locked(
                            invalidate_portraits=True,
                            reason=f"脱战 {self._gap_duration_s:.1f}s 后重进战斗（计时读数超时），自动归零至第 1 轮",
                        )
                    else:
                        self._awaiting_resume_check = False
                        self._log("resume", f"恢复战斗（计时读数超时，保留第 {self.round_num} 轮）")

            if not self._awaiting_resume_check:
                if self._last_combat_ts is not None:
                    self._battle_elapsed_s += min(0.5, max(0.0, now - self._last_combat_ts))
                self._last_combat_ts = now
                if self.round_num > 1 or self.in_full_burst_latched or self._battle_elapsed_s >= 3.0:
                    self._battle_active = True
                self._combat_reset_done = False
                self._record_timer_patch_locked(analysis.timer_patch, now)
            else:
                self._last_combat_ts = now

            # Full burst round counter latch
            if analysis.stage == "FULL_BURST":
                self.fb_exit_ts = None
                if self.fb_enter_ts is None:
                    self.fb_enter_ts = now
                if not self.in_full_burst_latched and (now - self.fb_enter_ts) >= 0.15:
                    self.in_full_burst_latched = True
                    self.round_num += 1
                    self._battle_active = True
                    self._log("round", f"进入全爆裂，轮次推进到第 {self.round_num} 轮")
            else:
                self.fb_enter_ts = None
                if self.in_full_burst_latched:
                    if analysis.stage in STAGES:
                        self.in_full_burst_latched = False
                        self.fb_exit_ts = None
                    else:
                        if self.fb_exit_ts is None:
                            self.fb_exit_ts = now
                        if (now - self.fb_exit_ts) >= 4.0:
                            self.in_full_burst_latched = False
                            self.fb_exit_ts = None

            # Stage transitions
            if analysis.stage != self.stage:
                self.stage = analysis.stage
                self.stage_enter_ts = now
                self.stage_fired_count = 0
                self.stage_last_fire_ts = 0.0
                self.stage_locked = False
                self.cd_wait_since = None
                self.missing_wait_since = None
                self._target_was_cd = False
                self._slow_retry_logged = False
                self._empty_since = None
                self.last_block_reason = ""
                self.stable_card_count = len(analysis.cards)
                self.stable_frames = 1 if analysis.cards else 0
            else:
                if analysis.cards and len(analysis.cards) == self.stable_card_count:
                    self.stable_frames += 1
                else:
                    self.stable_card_count = len(analysis.cards)
                    self.stable_frames = 1 if analysis.cards else 0

            if self.mode != "auto":
                self.last_block_reason = "not_auto"
                return None
            if analysis.stage not in STAGES:
                self.last_block_reason = f"stage_{analysis.stage}"
                return None
            if self.stage_locked:
                self.last_block_reason = "locked"
                return None
            if not analysis.cards:
                if self.stage_fired_count > 0 and self._empty_since is None:
                    self._empty_since = now
                self.last_block_reason = "no_cards"
                return None

            if self._empty_since is not None:
                if (now - self._empty_since) < 0.15:
                    self.last_block_reason = "reappear_grace"
                    return None
                self._empty_since = None
                self.stage_fired_count = 0
                self._slow_retry_logged = False

            settle_ms = float(self.config.get("stage_settle_ms", 0))
            if (now - self.stage_enter_ts) * 1000.0 < settle_ms:
                self.last_block_reason = "settle"
                return None

            max_retries = max(1, int(self.config.get("max_retries", 6)))
            retry_ms = float(self.config.get("retry_ms", 100))
            eff_retry_ms = min(retry_ms, 80.0) if analysis.stage == "B3" else retry_ms
            if self.stage_fired_count > 0:
                if self.stage_fired_count < max_retries:
                    wait_ms = eff_retry_ms
                else:
                    if not self._slow_retry_logged:
                        self._slow_retry_logged = True
                        self._log("warn", f"{analysis.stage} 持续亮起，转为 220ms 温和补按")
                    wait_ms = 220.0
                if (now - self.stage_last_fire_ts) * 1000.0 < wait_ms:
                    self.last_block_reason = "retry_wait"
                    return None

            target_slot = self._get_target_slot_locked(preset, self.round_num, analysis.stage)
            if target_slot == -1:
                self.stage_locked = True
                self.last_block_reason = "manual_skip"
                self._log("skip", f"第 {self.round_num} 轮 {analysis.stage} 设为手动/跳过")
                return None

            chosen: Optional[BurstCard] = None
            is_fallback = False

            if target_slot == 0:
                if analysis.has_slide_gap:
                    self.last_block_reason = "slide_gap"
                    return None
                avail_cards = [c for c in analysis.cards if not c.on_cd]
                if not avail_cards:
                    self._target_was_cd = True
                    self.last_block_reason = "all_cd"
                    return None
                if self._target_was_cd:
                    self._target_was_cd = False
                    self.stage_fired_count = 0
                    self.stage_locked = False
                    self._slow_retry_logged = False
                if self.stage_fired_count >= 3 and len(avail_cards) >= 2:
                    pick_idx = ((self.stage_fired_count - 3) // 2 + 1) % len(avail_cards)
                    chosen = avail_cards[pick_idx]
                    is_fallback = pick_idx != 0
                else:
                    chosen = avail_cards[0]
            else:
                matched = next((c for c in analysis.cards if c.matched_slot == target_slot), None)
                if matched is not None:
                    self.missing_wait_since = None
                    if not matched.on_cd:
                        if self._target_was_cd:
                            self._target_was_cd = False
                            self.cd_wait_since = None
                            self.stage_fired_count = 0
                            self.stage_locked = False
                            self._slow_retry_logged = False
                        if (
                            self.stage_fired_count >= 5
                            and bool(self.config.get("fallback_if_unavailable", True))
                        ):
                            alt_cards = [c for c in analysis.cards if not c.on_cd and c.key != matched.key]
                            if alt_cards:
                                alt_idx = ((self.stage_fired_count - 5) // 2) % (len(alt_cards) + 1)
                                if alt_idx < len(alt_cards):
                                    chosen = alt_cards[alt_idx]
                                    is_fallback = True
                                else:
                                    chosen = matched
                            else:
                                chosen = matched
                        else:
                            chosen = matched
                    elif analysis.has_slide_gap:
                        self._target_was_cd = True
                        self.last_block_reason = "slide_gap"
                        return None
                    else:
                        self._target_was_cd = True
                        if self.cd_wait_since is None:
                            self.cd_wait_since = now
                        cd_wait_max = float(self.config.get("cd_wait_max_s", 2.0))
                        if bool(self.config.get("fallback_if_unavailable", True)) and (now - self.cd_wait_since) >= cd_wait_max:
                            cand_fb = next((c for c in analysis.cards if not c.on_cd), None)
                            if cand_fb is not None:
                                chosen = cand_fb
                                is_fallback = True
                        if chosen is None:
                            self.last_block_reason = "target_cd"
                            return None
                elif analysis.has_slide_gap:
                    self.last_block_reason = "slide_gap"
                    return None
                else:
                    if self.missing_wait_since is None:
                        self.missing_wait_since = now
                    missing_wait = float(self.config.get("missing_wait_s", 0.35))
                    if bool(self.config.get("fallback_if_unavailable", True)) and (now - self.missing_wait_since) >= missing_wait:
                        cand_fb = next((c for c in analysis.cards if not c.on_cd), None)
                        if cand_fb is not None:
                            chosen = cand_fb
                            is_fallback = True
                    if chosen is None:
                        self.last_block_reason = "target_missing"
                        return None

            self.stage_fired_count += 1
            self.stage_last_fire_ts = now
            self.last_block_reason = "fired"
            response_ms = round((now - self.stage_enter_ts) * 1000.0, 1)
            slot_num = chosen.matched_slot if chosen.matched_slot is not None else target_slot
            slot_name = self._slot_display_name_locked(preset, slot_num)
            tag = "兜底释放" if is_fallback else "按轴释放"
            self._log(
                "fire",
                f"第{self.round_num}轮 {analysis.stage} {tag}: {slot_name}(#{slot_num}) 按 {chosen.key} ({response_ms:.1f}ms)"
                + (f" [重试#{self.stage_fired_count}]" if self.stage_fired_count > 1 else ""),
            )
            return {
                "key": chosen.key,
                "stage": analysis.stage,
                "slot": chosen.matched_slot,
                "name": slot_name,
                "fallback": is_fallback,
                "retry": self.stage_fired_count,
                "response_ms": response_ms,
            }

    def get_snapshot(self) -> Dict[str, Any]:
        with self._lock:
            preset = self.get_active_preset()
            an = self.last_analysis
            cur_rows = self._build_plan_rows_locked(preset, self.round_num)
            next_rows = self._build_plan_rows_locked(preset, self.round_num + 1)
            live_cards = [
                {
                    "index": c.index,
                    "key": c.key,
                    "on_cd": c.on_cd,
                    "matched_slot": c.matched_slot,
                    "matched_name": self._slot_display_name_locked(preset, c.matched_slot)
                    if c.matched_slot is not None
                    else "?",
                    "match_score": c.match_score,
                }
                for c in an.cards
            ]
            return {
                "mode": self.mode,
                "round_num": self.round_num,
                "stage": an.stage,
                "block_reason": self.last_block_reason,
                "in_combat": an.in_combat,
                "paused_preserve": bool((not an.in_combat) and self._battle_active and self._awaiting_resume_check),
                "game_auto_burst_on": an.game_auto_burst_on,
                "fb_ratio": an.fb_ratio,
                "has_slide_gap": an.has_slide_gap,
                "portraits_ready": an.portraits_ready,
                "portraits_verified": an.portraits_verified,
                "window_status": copy.deepcopy(self._window_status),
                "update_info": copy.deepcopy(self._update_info),
                "live_cards": live_cards,
                "current_plan": cur_rows,
                "next_plan": next_rows,
                "active_preset": copy.deepcopy(preset),
                "presets": [{"id": p.get("id"), "name": p.get("name")} for p in self.config.get("presets", [])],
                "config": copy.deepcopy(self.config),
                "last_action_text": self.last_action_text,
                "event_log": list(self.event_log),
                "thumbnails": dict(self._thumbnails),
            }

    def apply_config(self, new_cfg: Dict[str, Any], allow_mode_change: bool = False) -> Dict[str, Any]:
        with self._lock:
            old_preset_id = self.config.get("active_preset_id")
            merged = copy.deepcopy(self.config)
            merged.update(new_cfg)
            if allow_mode_change and "mode" in new_cfg:
                mode = str(merged.get("mode", self.mode))
                if mode not in ("remind", "auto"):
                    mode = "remind"
            else:
                mode = self.mode if self.mode in ("remind", "auto") else "remind"
            merged["mode"] = mode
            self.config = merged
            self.mode = mode
            if merged.get("active_preset_id") != old_preset_id:
                self._clear_battle_session_locked(clear_recent=True, clear_starts=True)
                self._invalidate_portraits_locked()
                self._log("preset", f"切换配队: {self.get_active_preset().get('name')}")
            else:
                self.stage_locked = False
                self._log("config", "配置已更新并热生效")
            return copy.deepcopy(self.config)

    def set_mode(self, mode: str, source: str = "") -> str:
        with self._lock:
            m = "auto" if mode == "auto" else "remind"
            self.mode = m
            self.config["mode"] = m
            self.stage_locked = False
            src_tag = f" ({source})" if source else ""
            self._log("mode", ("切换为：自动按轴释放" if m == "auto" else "切换为：纯侧边提醒") + src_tag)
            return m

    def toggle_mode(self, source: str = "") -> str:
        with self._lock:
            return self.set_mode("remind" if self.mode == "auto" else "auto", source=source)

    def adjust_round(self, delta: int) -> int:
        with self._lock:
            self.round_num = max(1, self.round_num + int(delta))
            self.stage_locked = False
            self._log("round", f"手动调整轮次 -> 第 {self.round_num} 轮")
            return self.round_num

    def reset_round(self) -> int:
        with self._lock:
            out_of_combat = not self.last_analysis.in_combat
            self._clear_battle_session_locked(clear_recent=out_of_combat, clear_starts=out_of_combat)
            self._log("reset", "手动归零 -> 第 1 轮")
            return self.round_num

    def select_preset(self, preset_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            for p in self.config.get("presets", []):
                if p.get("id") == preset_id:
                    self.config["active_preset_id"] = preset_id
                    self._clear_battle_session_locked(clear_recent=True, clear_starts=True)
                    self._invalidate_portraits_locked()
                    self._log("preset", f"切换配队: {p.get('name')}")
                    return p
            return None

    def cycle_preset(self) -> Dict[str, Any]:
        with self._lock:
            presets = self.config.get("presets", [])
            if not presets:
                return self.get_active_preset()
            cur_id = self.config.get("active_preset_id")
            idx = 0
            for i, p in enumerate(presets):
                if p.get("id") == cur_id:
                    idx = (i + 1) % len(presets)
                    break
            nxt = presets[idx]
            self.config["active_preset_id"] = nxt.get("id")
            self._clear_battle_session_locked(clear_recent=True, clear_starts=True)
            self._invalidate_portraits_locked()
            self._log("preset", f"切换配队: {nxt.get('name')}")
            return nxt
