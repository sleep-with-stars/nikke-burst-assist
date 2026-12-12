import base64
from dataclasses import dataclass, field
from itertools import combinations
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

REF_H = 1440.0

# Default bottom 5 portrait x-bounds relative to client center cx = cw / 2 at 1440p height
DEFAULT_BOT_X_OFFSETS: List[Tuple[int, int]] = [
    (-393, -258),
    (-233, -98),
    (-57, 78),
    (120, 255),
    (280, 415),
]

DEFAULT_BURST_KEYS = ["A", "S", "D", "F", "G"]


@dataclass
class BurstCard:
    index: int
    key: str
    score: float
    on_cd: bool
    matched_slot: Optional[int] = None
    match_score: float = 0.0
    cd_white: float = 0.0
    cd_p90: float = 0.0


@dataclass
class FrameAnalysis:
    in_combat: bool = False
    game_auto_burst_on: bool = False
    stage: str = "NONE"  # NONE | IDLE | B1 | B2 | B3 | FULL_BURST
    fb_ratio: float = 0.0
    cards: List[BurstCard] = field(default_factory=list)
    has_slide_gap: bool = False
    portraits_ready: bool = False
    portraits_verified: bool = False
    stage_counts: Dict[str, int] = field(default_factory=dict)


def _clamp(v: int, lo: int, hi: int) -> int:
    return max(lo, min(hi, v))


def _crop_norm(frame: np.ndarray, x0: float, y0: float, x1: float, y1: float) -> np.ndarray:
    h, w = frame.shape[:2]
    ix0 = _clamp(int(round(x0)), 0, w)
    ix1 = _clamp(int(round(x1)), ix0, w)
    iy0 = _clamp(int(round(y0)), 0, h)
    iy1 = _clamp(int(round(y1)), iy0, h)
    return frame[iy0:iy1, ix0:ix1]


class BurstVision:
    """High-speed ROI visual recognizer for NIKKE PC Burst HUD and squad portraits."""

    def __init__(self, keycap_ring_path: Path):
        self.keycap_base, self.keycap_mask_base = self._load_keycap_ring(keycap_ring_path)
        self._scaled_ring_key: Optional[int] = None
        self._scaled_ring: Optional[np.ndarray] = None
        self._scaled_mask: Optional[np.ndarray] = None

        self._pause_base = np.zeros((48, 50), dtype=np.uint8)
        self._pause_base[10:38, 16:21] = 180
        self._pause_base[10:38, 28:33] = 180
        self._scaled_pause_key: Optional[int] = None
        self._scaled_pause: Optional[Tuple[np.ndarray, bool]] = None

        self.slot_portraits: Dict[int, np.ndarray] = {}
        self._portrait_quality: Dict[int, float] = {}
        self._pb_small: Dict[int, np.ndarray] = {}
        self._pb_hist: Dict[int, Optional[np.ndarray]] = {}
        self._last_portrait_update: float = -10.0
        self.portraits_verified: bool = False
        self._combat_enter_ts: Optional[float] = None
        self.portrait_revision: int = 0
        self.last_game_auto_burst_on: bool = False

    @staticmethod
    def _load_keycap_ring(path: Path) -> Tuple[np.ndarray, np.ndarray]:
        if path.exists():
            arr = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_GRAYSCALE)
            if arr is not None and arr.size > 0:
                mask = np.ones_like(arr, dtype=np.uint8) * 255
                h, w = arr.shape[:2]
                mask[
                    int(round(h * 9 / 38)) : int(round(h * 29 / 38)),
                    int(round(w * 9 / 36)) : int(round(w * 27 / 36)),
                ] = 0
                return arr, mask

        arr = np.full((38, 36), 36, dtype=np.uint8)
        cv2.rectangle(arr, (1, 1), (34, 36), 230, 2)
        mask = np.ones_like(arr, dtype=np.uint8) * 255
        mask[9:29, 9:27] = 0
        return arr, mask

    def _get_scaled_keycap(self, ch: int) -> Tuple[np.ndarray, np.ndarray]:
        if self._scaled_ring_key != ch or self._scaled_ring is None:
            s = ch / REF_H
            tw = max(14, int(round(self.keycap_base.shape[1] * s)))
            th = max(14, int(round(self.keycap_base.shape[0] * s)))
            self._scaled_ring = cv2.resize(self.keycap_base, (tw, th), interpolation=cv2.INTER_AREA)
            mask = cv2.resize(self.keycap_mask_base, (tw, th), interpolation=cv2.INTER_NEAREST)
            self._scaled_mask = np.where(mask > 127, np.uint8(255), np.uint8(0))
            self._scaled_ring_key = ch
        return self._scaled_ring, self._scaled_mask

    def _get_scaled_pause(self, ch: int) -> Tuple[np.ndarray, bool]:
        if self._scaled_pause_key != ch or self._scaled_pause is None:
            s = ch / REF_H
            downsample_2x = ch >= 900
            if downsample_2x:
                tw = max(10, int(round(25 * s)))
                th = max(10, int(round(24 * s)))
            else:
                tw = max(12, int(round(50 * s)))
                th = max(12, int(round(48 * s)))
            tmpl = cv2.resize(self._pause_base, (tw, th), interpolation=cv2.INTER_AREA)
            self._scaled_pause = (tmpl, downsample_2x)
            self._scaled_pause_key = ch
        return self._scaled_pause

    @staticmethod
    def get_right_strip_bounds(cw: int, ch: int) -> Tuple[int, int, int, int]:
        """Return (x0, y0, w, h) covering pause pill, stage hex, bar, and all 5 burst cards."""
        s = ch / REF_H
        strip_x0 = max(0, int(round(cw - 256 * s)))
        strip_w = max(1, cw - strip_x0)
        strip_h = min(ch, max(1, int(round(1280 * s))))
        return strip_x0, 0, strip_w, strip_h

    def reset_portraits(self):
        self.slot_portraits.clear()
        self._portrait_quality.clear()
        self._pb_small.clear()
        self._pb_hist.clear()
        self._last_portrait_update = -10.0
        self.portraits_verified = False
        self._combat_enter_ts = None
        self.portrait_revision += 1

    def _detect_hp_segments(self, frame_bgr: np.ndarray, s: float) -> Dict[int, Tuple[int, int, int]]:
        """Locate bottom squad HP bars and map them by expected slot center."""
        ch, cw = frame_bgr.shape[:2]
        band_x0 = _clamp(int(round(cw * 0.5 - 450 * s)), 0, cw)
        band_x1 = _clamp(int(round(cw * 0.5 + 450 * s)), band_x0, cw)
        hy0 = _clamp(int(round(1370 * s)), 0, ch)
        hy1 = _clamp(int(round(1388 * s)), hy0, ch)
        sub = frame_bgr[hy0:hy1, band_x0:band_x1]
        if sub.size == 0:
            return {}

        wmask = (sub[:, :, 0] > 205) & (sub[:, :, 1] > 205) & (sub[:, :, 2] > 205)
        col_mask = wmask.mean(axis=0) >= 0.25
        min_w = max(12, int(round(35 * s)))
        max_w = max(30, int(round(170 * s)))

        runs: List[Tuple[int, int]] = []
        in_seg = False
        st = 0
        for i, val in enumerate(col_mask):
            if val and not in_seg:
                st = i
                in_seg = True
            elif not val and in_seg:
                run_w = i - st
                if min_w <= run_w <= max_w:
                    runs.append((band_x0 + st, band_x0 + i))
                in_seg = False
        if in_seg:
            run_w = len(col_mask) - st
            if min_w <= run_w <= max_w:
                runs.append((band_x0 + st, band_x0 + len(col_mask)))

        cx_mid = cw * 0.5
        exp_centers = {idx: cx_mid + 0.5 * (off0 + off1) * s for idx, (off0, off1) in enumerate(DEFAULT_BOT_X_OFFSETS, 1)}
        max_dist = 65.0 * s
        y_hp = int(round(1375 * s))

        hp_map: Dict[int, Tuple[int, int, int]] = {}
        best_dists: Dict[int, float] = {}
        for sx0, sx1 in runs:
            run_cx = 0.5 * (sx0 + sx1)
            best_idx = None
            best_d = max_dist + 1.0
            for idx, exp_cx in exp_centers.items():
                d = abs(run_cx - exp_cx)
                if d <= max_dist and d < best_d:
                    best_d = d
                    best_idx = idx
            if best_idx is not None:
                if best_idx not in best_dists or best_d < best_dists[best_idx]:
                    best_dists[best_idx] = best_d
                    hp_map[best_idx] = (sx0, sx1, y_hp)

        return hp_map

    def update_portraits(
        self,
        frame_bgr: np.ndarray,
        stage: str = "IDLE",
        now: float = 0.0,
        allow_update: bool = True,
    ):
        """Learn or refresh bottom 5 squad portraits with HP-bar verification and quality hierarchy."""
        if not allow_update:
            return

        need_any = len(self.slot_portraits) < 5
        need_verify = not self.portraits_verified
        if not need_any:
            if stage not in ("IDLE", "FULL_BURST", "B1"):
                return
            min_interval = 0.5 if need_verify else 0.8
            if (now - self._last_portrait_update) < min_interval:
                return
        self._last_portrait_update = now

        ch, cw = frame_bgr.shape[:2]
        s = ch / REF_H
        cx_mid = cw * 0.5
        hp_map = self._detect_hp_segments(frame_bgr, s)
        hp_count = len(hp_map)
        combat_elapsed = 0.0 if self._combat_enter_ts is None else max(0.0, now - self._combat_enter_ts)

        if hp_count < 3:
            if self.portraits_verified:
                if hp_count == 0:
                    return
            elif combat_elapsed < 1.2:
                return

        changed = False
        for idx in range(1, 6):
            if idx in hp_map:
                sx0, sx1, _ = hp_map[idx]
                x0 = sx0 - 8 * s
                x1 = sx1 + 8 * s
                base_quality = 2.0
                white_penalty = 0.15
            elif self.portraits_verified and hp_count < 3:
                continue
            elif hp_count >= 3:
                off0, off1 = DEFAULT_BOT_X_OFFSETS[idx - 1]
                x0 = cx_mid + off0 * s
                x1 = cx_mid + off1 * s
                base_quality = 1.0
                white_penalty = 0.15
            else:
                off0, off1 = DEFAULT_BOT_X_OFFSETS[idx - 1]
                x0 = cx_mid + off0 * s
                x1 = cx_mid + off1 * s
                base_quality = 0.5
                white_penalty = 0.10

            crop = _crop_norm(frame_bgr, x0, 1175 * s, x1, 1365 * s)
            if crop.shape[0] < 40 or crop.shape[1] < 30:
                continue

            pb_ref = cv2.resize(crop, (135, 190), interpolation=cv2.INTER_AREA)
            spc_patch = pb_ref[145:185, 35:100]
            spc_white = float(
                ((spc_patch[:, :, 0] > 220) & (spc_patch[:, :, 1] > 220) & (spc_patch[:, :, 2] > 220)).mean()
            )
            quality = base_quality - (white_penalty if spc_white > 0.30 else 0.0)

            prev_q = self._portrait_quality.get(idx, -1.0)
            if idx not in self.slot_portraits or quality >= prev_q:
                self.slot_portraits[idx] = pb_ref
                self._portrait_quality[idx] = quality

                ps = cv2.resize(pb_ref, (68, 95), interpolation=cv2.INTER_AREA)
                self._pb_small[idx] = ps
                phsv = cv2.cvtColor(ps[10:78, 6:-6], cv2.COLOR_BGR2HSV)
                pmask = ((phsv[:, :, 1] > 35) & (phsv[:, :, 2] > 35)).astype(np.uint8) * 255
                h = cv2.calcHist([phsv], [0, 1], pmask, [24, 8], [0, 180, 35, 256])
                if float(h.sum()) > 0:
                    cv2.normalize(h, h)
                    self._pb_hist[idx] = h
                else:
                    self._pb_hist[idx] = None
                changed = True

        if hp_count >= 3:
            self.portraits_verified = True
        if changed:
            self.portrait_revision += 1

    def get_portrait_thumbnails_b64(self) -> Dict[str, str]:
        thumbs: Dict[str, str] = {}
        for idx in range(1, 6):
            pb = self.slot_portraits.get(idx)
            if pb is None:
                continue
            small = cv2.resize(pb, (64, 84), interpolation=cv2.INTER_AREA)
            ok, buf = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 82])
            if ok:
                thumbs[str(idx)] = "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode("ascii")
        return thumbs

    @staticmethod
    def _prep_card_features(card_bgr: np.ndarray) -> Tuple[List[np.ndarray], Optional[np.ndarray]]:
        cs = cv2.resize(card_bgr, (64, 63), interpolation=cv2.INTER_AREA)
        core = cs[7:43, 8:56]  # 36x48 face region
        tmpls = [
            cv2.resize(
                core,
                (int(round(core.shape[1] * sc)), int(round(core.shape[0] * sc))),
                interpolation=cv2.INTER_AREA,
            )
            for sc in (0.78, 0.88, 0.98)
        ]
        chsv = cv2.cvtColor(cs[8:50, 9:55], cv2.COLOR_BGR2HSV)
        cmask = ((chsv[:, :, 1] > 35) & (chsv[:, :, 2] > 35)).astype(np.uint8) * 255
        h1 = cv2.calcHist([chsv], [0, 1], cmask, [24, 8], [0, 180, 35, 256])
        if float(h1.sum()) > 0:
            cv2.normalize(h1, h1)
        else:
            h1 = None
        return tmpls, h1

    def _score_card_feats(self, tmpls: List[np.ndarray], h1: Optional[np.ndarray], slot_idx: int) -> float:
        ps = self._pb_small.get(slot_idx)
        if ps is None:
            return -1.0

        best_tm = -1.0
        for tmpl in tmpls:
            if tmpl.shape[1] >= ps.shape[1] or tmpl.shape[0] >= ps.shape[0]:
                continue
            v = float(cv2.matchTemplate(ps, tmpl, cv2.TM_CCOEFF_NORMED).max())
            if v > best_tm:
                best_tm = v

        ph = self._pb_hist.get(slot_idx)
        hcorr = float(cv2.compareHist(h1, ph, cv2.HISTCMP_CORREL)) if (h1 is not None and ph is not None) else 0.0
        return 0.65 * best_tm + 0.35 * hcorr

    def _match_cards_to_slots(
        self,
        strip_bgr: np.ndarray,
        cards: List[BurstCard],
        has_slide_gap: bool,
        stage: str,
        preset_slots: Dict[str, dict],
        s: float,
        full_cw: int,
        strip_x0: int,
    ):
        if not cards:
            return

        cands = [
            int(k)
            for k in sorted(preset_slots.keys(), key=lambda x: int(x))
            if stage in preset_slots[k].get("stages", [])
        ]
        if len(cands) < len(cards):
            cands = [1, 2, 3, 4, 5]
        if len(cands) < len(cards):
            return

        # Fast path A: exact candidate count & contiguous -> O(1) deterministic map (0 ms)
        if (not has_slide_gap) and len(cands) == len(cards):
            for j, card in enumerate(cards):
                card.matched_slot = cands[j]
                card.match_score = 1.0
            return

        if len(self._pb_small) < 5:
            return

        lx0 = full_cw - 176 * s - strip_x0
        lx1 = full_cw - 48 * s - strip_x0
        card_crops: List[np.ndarray] = []
        for card in cards:
            y0 = (617 + 133 * card.index) * s
            y1 = y0 + 126 * s
            crop = _crop_norm(strip_bgr, lx0, y0, lx1, y1)
            if crop.size == 0:
                return
            card_crops.append(crop)

        card_feats = [self._prep_card_features(crop) for crop in card_crops]

        # Fast path B: contiguous subset -> monotonic combinations DP
        if not has_slide_gap:
            score_mat: Dict[Tuple[int, int], float] = {}
            for ci, (tmpls, h1) in enumerate(card_feats):
                for slot_idx in cands:
                    score_mat[(ci, slot_idx)] = self._score_card_feats(tmpls, h1, slot_idx)

            best_comb = max(
                combinations(cands, len(cards)),
                key=lambda cb: sum(score_mat[(ci, cb[ci])] for ci in range(len(cards))),
            )
            for ci, card in enumerate(cards):
                slot_idx = best_comb[ci]
                card.matched_slot = slot_idx
                card.match_score = round(score_mat[(ci, slot_idx)], 3)
            return

        # Fast path C: mid-slide gap -> independent high-confidence match per landed card
        for ci, card in enumerate(cards):
            tmpls, h1 = card_feats[ci]
            scores = {sl: self._score_card_feats(tmpls, h1, sl) for sl in cands}
            ranked = sorted(scores.items(), key=lambda x: x[1], reverse=True)
            best_sl, best_v = ranked[0]
            second_v = ranked[1][1] if len(ranked) > 1 else 0.0
            if best_v >= 0.42 and (best_v - second_v) >= 0.08:
                card.matched_slot = best_sl
                card.match_score = round(best_v, 3)

    def _check_in_combat_strip(self, strip_bgr: np.ndarray, full_cw: int, full_ch: int, strip_x0: int) -> bool:
        s = full_ch / REF_H
        pause_roi = _crop_norm(
            strip_bgr,
            full_cw - 105 * s - strip_x0,
            8 * s,
            full_cw - 2 * s - strip_x0,
            98 * s,
        )
        if pause_roi.size == 0:
            return False
        pause_tmpl, downsample_2x = self._get_scaled_pause(full_ch)
        th, tw = pause_tmpl.shape[:2]
        roi_src = pause_roi[::2, ::2] if downsample_2x else pause_roi
        p_gray = cv2.cvtColor(roi_src, cv2.COLOR_BGR2GRAY)
        if p_gray.shape[0] < th or p_gray.shape[1] < tw:
            return False

        res = cv2.matchTemplate(p_gray, pause_tmpl, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(res)
        if max_val < 0.65:
            return False
        px, py = max_loc
        patch = p_gray[py : py + th, px : px + tw]
        p_min = float(patch.min())
        p_max = float(patch.max())
        contrast = p_max - p_min
        if contrast < 45.0:
            return False
        median_v = float(np.median(patch))
        if median_v >= 115.0:
            return False
        dark_frac = float((patch < (p_min + 0.42 * contrast)).mean())
        bright_frac = float((patch > (p_min + 0.50 * contrast)).mean())
        return bool(dark_frac >= 0.55 and 0.03 <= bright_frac <= 0.38)

    def _analyze_right_region(
        self,
        strip_bgr: np.ndarray,
        full_cw: int,
        full_ch: int,
        strip_x0: int,
        preset_slots: Dict[str, dict],
        burst_keys: Sequence[str],
        game_auto_burst_on: bool,
        portraits_ready: bool,
    ) -> FrameAnalysis:
        s = full_ch / REF_H
        s2 = s * s

        if not self._check_in_combat_strip(strip_bgr, full_cw, full_ch, strip_x0):
            return FrameAnalysis(
                in_combat=False,
                stage="NONE",
                portraits_ready=portraits_ready,
                portraits_verified=self.portraits_verified,
            )

        # 1. Check Full Burst magenta bar FIRST
        bar_roi = _crop_norm(
            strip_bgr,
            full_cw - 200 * s - strip_x0,
            565 * s,
            full_cw - 10 * s - strip_x0,
            605 * s,
        )
        fb_cnt = 0
        bhsv = None
        if bar_roi.size > 0:
            bhsv = cv2.cvtColor(bar_roi, cv2.COLOR_BGR2HSV)
            fb_cnt = int(
                ((bhsv[:, :, 0] >= 150) & (bhsv[:, :, 0] <= 174) & (bhsv[:, :, 1] > 140) & (bhsv[:, :, 2] > 160)).sum()
            )

        if fb_cnt >= 140.0 * s2:
            fb_ratio = min(1.0, max(0.0, fb_cnt / (1710.0 * s2)))
            return FrameAnalysis(
                in_combat=True,
                game_auto_burst_on=game_auto_burst_on,
                stage="FULL_BURST",
                fb_ratio=round(fb_ratio, 3),
                cards=[],
                has_slide_gap=False,
                portraits_ready=portraits_ready,
                portraits_verified=self.portraits_verified,
                stage_counts={"B1": 0, "B2": 0, "B3": 0, "FB": fb_cnt},
            )

        # 2. Always scan all 5 burst card keycap rings first (~0.2ms)
        ring_tmpl, ring_mask = self._get_scaled_keycap(full_ch)
        th, tw = ring_tmpl.shape[:2]
        present: List[Tuple[int, float, float]] = []
        kx0 = full_cw - 206 * s - strip_x0
        kx1 = full_cw - 162 * s - strip_x0
        for i in range(5):
            y0 = (617 + 133 * i) * s
            kroi = _crop_norm(strip_bgr, kx0, y0 + 42 * s, kx1, y0 + 88 * s)
            if kroi.shape[0] < th or kroi.shape[1] < tw:
                continue
            kgray = cv2.cvtColor(kroi, cv2.COLOR_BGR2GRAY)
            score = float(cv2.matchTemplate(kgray, ring_tmpl, cv2.TM_CCOEFF_NORMED, mask=ring_mask).max())
            if score >= 0.40:
                present.append((i, y0, score))

        # 3. Hexagon badge color counts
        badge_roi = _crop_norm(
            strip_bgr,
            full_cw - 240 * s - strip_x0,
            540 * s,
            full_cw - 150 * s - strip_x0,
            630 * s,
        )
        hex_g = hex_y = hex_r = 0
        if badge_roi.size > 0:
            shsv = cv2.cvtColor(badge_roi, cv2.COLOR_BGR2HSV)
            hex_g = int(((shsv[:, :, 0] >= 45) & (shsv[:, :, 0] <= 85) & (shsv[:, :, 1] > 120) & (shsv[:, :, 2] > 120)).sum())
            hex_y = int(((shsv[:, :, 0] >= 15) & (shsv[:, :, 0] <= 35) & (shsv[:, :, 1] > 140) & (shsv[:, :, 2] > 150)).sum())
            hex_r = int((((shsv[:, :, 0] <= 8) | (shsv[:, :, 0] >= 172)) & (shsv[:, :, 1] > 150) & (shsv[:, :, 2] > 120)).sum())

        if not present:
            best_hex = max(hex_g, hex_y, hex_r)
            if best_hex < 600.0 * s2:
                stage = "IDLE"
            elif hex_g == best_hex:
                stage = "B1"
            elif hex_y == best_hex:
                stage = "B2"
            else:
                stage = "B3"
            return FrameAnalysis(
                in_combat=True,
                game_auto_burst_on=game_auto_burst_on,
                stage=stage,
                fb_ratio=0.0,
                cards=[],
                has_slide_gap=False,
                portraits_ready=portraits_ready,
                portraits_verified=self.portraits_verified,
                stage_counts={"B1": hex_g, "B2": hex_y, "B3": hex_r, "FB": fb_cnt},
            )

        # 4. White-flash-proof stage classification: combine hex + bar + card bottom-left numeral colors
        bar_g = bar_y = bar_r = 0
        if bhsv is not None:
            bar_g = int(((bhsv[:, :, 0] >= 45) & (bhsv[:, :, 0] <= 85) & (bhsv[:, :, 1] > 120) & (bhsv[:, :, 2] > 120)).sum())
            bar_y = int(((bhsv[:, :, 0] >= 15) & (bhsv[:, :, 0] <= 35) & (bhsv[:, :, 1] > 140) & (bhsv[:, :, 2] > 150)).sum())
            bar_r = int((((bhsv[:, :, 0] <= 8) | (bhsv[:, :, 0] >= 172)) & (bhsv[:, :, 1] > 150) & (bhsv[:, :, 2] > 120)).sum())

        max_cg = max_cy = max_cr = 0
        cx0 = full_cw - 178 * s - strip_x0
        cx1 = full_cw - 136 * s - strip_x0
        red_cap = int(round(600.0 * s2))
        for _, y0, _ in present:
            num_roi = _crop_norm(strip_bgr, cx0, y0 + 84 * s, cx1, y0 + 125 * s)
            if num_roi.size == 0:
                continue
            chsv = cv2.cvtColor(num_roi, cv2.COLOR_BGR2HSV)
            cg = int(((chsv[:, :, 0] >= 42) & (chsv[:, :, 0] <= 88) & (chsv[:, :, 1] > 120) & (chsv[:, :, 2] > 100)).sum())
            cy = int(((chsv[:, :, 0] >= 14) & (chsv[:, :, 0] <= 36) & (chsv[:, :, 1] > 130) & (chsv[:, :, 2] > 130)).sum())
            cr = min(red_cap, int((((chsv[:, :, 0] <= 10) | (chsv[:, :, 0] >= 170)) & (chsv[:, :, 1] > 140) & (chsv[:, :, 2] > 100)).sum()))
            if cg > max_cg:
                max_cg = cg
            if cy > max_cy:
                max_cy = cy
            if cr > max_cr:
                max_cr = cr

        s1 = hex_g + 0.5 * bar_g + 4.0 * max_cg
        s2_sc = hex_y + 0.5 * bar_y + 4.0 * max_cy
        s3 = hex_r + 0.5 * bar_r + 4.0 * max_cr
        if s1 >= s2_sc and s1 >= s3:
            stage = "B1"
        elif s2_sc >= s3:
            stage = "B2"
        else:
            stage = "B3"

        # 5. Build BurstCard objects + CD detection
        cards: List[BurstCard] = []
        cd_x0 = full_cw - 165 * s - strip_x0
        cd_x1 = full_cw - 60 * s - strip_x0
        ctr_x0 = full_cw - 158 * s - strip_x0
        ctr_x1 = full_cw - 65 * s - strip_x0
        for i, y0, sc in present:
            card_inner = _crop_norm(strip_bgr, cd_x0, y0 + 15 * s, cd_x1, y0 + 110 * s)
            on_cd = False
            ctr_pw = 0.0
            p90_v = 0.0
            if card_inner.size > 0:
                ci = card_inner[::2, ::2]
                pw_mask = (ci[:, :, 0] > 245) & (ci[:, :, 1] > 245) & (ci[:, :, 2] > 245)
                non_pw_v = ci.max(axis=2)[~pw_mask]
                if non_pw_v.size > 0:
                    hist = np.bincount(non_pw_v, minlength=256)
                    p90_v = float(np.searchsorted(np.cumsum(hist), int(non_pw_v.size * 0.9)))
                else:
                    p90_v = 0.0
                ctr = _crop_norm(strip_bgr, ctr_x0, y0 + 34 * s, ctr_x1, y0 + 90 * s)
                ctr_s = ctr[::2, ::2]
                ctr_pw = (
                    float(((ctr_s[:, :, 0] > 245) & (ctr_s[:, :, 1] > 245) & (ctr_s[:, :, 2] > 245)).mean())
                    if ctr_s.size > 0
                    else 0.0
                )
                on_cd = bool(ctr_pw > 0.025 and p90_v < 158.0)
            key_label = str(burst_keys[i]).upper() if i < len(burst_keys) else chr(65 + i)
            cards.append(
                BurstCard(
                    index=i,
                    key=key_label,
                    score=round(sc, 3),
                    on_cd=on_cd,
                    cd_white=round(ctr_pw, 3),
                    cd_p90=round(p90_v, 1),
                )
            )

        present_indices = [p[0] for p in present]
        has_slide_gap = bool(present_indices and present_indices != list(range(len(present_indices))))

        self._match_cards_to_slots(strip_bgr, cards, has_slide_gap, stage, preset_slots, s, full_cw, strip_x0)

        return FrameAnalysis(
            in_combat=True,
            game_auto_burst_on=game_auto_burst_on,
            stage=stage,
            fb_ratio=0.0,
            cards=cards,
            has_slide_gap=has_slide_gap,
            portraits_ready=portraits_ready,
            portraits_verified=self.portraits_verified,
            stage_counts={"B1": hex_g, "B2": hex_y, "B3": hex_r, "FB": fb_cnt},
        )

    def analyze(
        self,
        frame_bgr: np.ndarray,
        preset_slots: Dict[str, dict],
        burst_keys: Optional[Sequence[str]] = None,
        now: float = 0.0,
        allow_portrait_update: bool = True,
    ) -> FrameAnalysis:
        ch, cw = frame_bgr.shape[:2]
        s = ch / REF_H
        keys = list(burst_keys) if burst_keys else DEFAULT_BURST_KEYS
        strip_x0, _, _, strip_h = self.get_right_strip_bounds(cw, ch)
        strip_bgr = frame_bgr[:strip_h, strip_x0:]

        if not self._check_in_combat_strip(strip_bgr, cw, ch, strip_x0):
            self._combat_enter_ts = None
            return FrameAnalysis(
                in_combat=False,
                stage="NONE",
                portraits_ready=len(self.slot_portraits) >= 5,
                portraits_verified=self.portraits_verified,
            )

        if self._combat_enter_ts is None:
            self._combat_enter_ts = now

        auto_roi = _crop_norm(frame_bgr, 95 * s, 18 * s, 235 * s, 76 * s)
        game_auto_burst_on = False
        if auto_roi.size > 0:
            ahsv = cv2.cvtColor(auto_roi, cv2.COLOR_BGR2HSV)
            auto_orange = int(
                ((ahsv[:, :, 0] >= 8) & (ahsv[:, :, 0] <= 26) & (ahsv[:, :, 1] > 140) & (ahsv[:, :, 2] > 140)).sum()
            )
            game_auto_burst_on = auto_orange >= int(round(150 * s * s))
        self.last_game_auto_burst_on = game_auto_burst_on

        if len(self.slot_portraits) < 5:
            self.update_portraits(frame_bgr, stage="IDLE", now=now, allow_update=allow_portrait_update)

        an = self._analyze_right_region(
            strip_bgr=strip_bgr,
            full_cw=cw,
            full_ch=ch,
            strip_x0=strip_x0,
            preset_slots=preset_slots,
            burst_keys=keys,
            game_auto_burst_on=game_auto_burst_on,
            portraits_ready=len(self.slot_portraits) >= 5,
        )
        if an.stage in ("IDLE", "FULL_BURST", "B1"):
            self.update_portraits(frame_bgr, stage=an.stage, now=now, allow_update=allow_portrait_update)
            an.portraits_ready = len(self.slot_portraits) >= 5
            an.portraits_verified = self.portraits_verified
        return an

    def analyze_right_strip(
        self,
        strip_bgr: np.ndarray,
        full_cw: int,
        full_ch: int,
        strip_x0: int,
        preset_slots: Dict[str, dict],
        burst_keys: Optional[Sequence[str]] = None,
    ) -> FrameAnalysis:
        keys = list(burst_keys) if burst_keys else DEFAULT_BURST_KEYS
        return self._analyze_right_region(
            strip_bgr=strip_bgr,
            full_cw=full_cw,
            full_ch=full_ch,
            strip_x0=strip_x0,
            preset_slots=preset_slots,
            burst_keys=keys,
            game_auto_burst_on=self.last_game_auto_burst_on,
            portraits_ready=len(self.slot_portraits) >= 5,
        )
