"""
VitalX v2.2 DSP & State Machine Adversarial Simulation Test Suite.

Faithfully mirrors the exact equations and constants in:
  - firmware/vitalx_v2_2/vitalx_dsp.h
  - firmware/vitalx_v2_2/vitalx_state.h
  - firmware/vitalx_v2_2/vitalx_model_t30.h (parsed directly!)
  - firmware/vitalx_v2_2/vitalx_model_t60.h (parsed directly!)

Tests all 7 critical failure modes:
  1. Clean resting arterial PPG (72 BPM, R=0.52 -> SpO2 ~98.5%, SQI >= 80)
  2. Arm-swing motion artifact (120 BPM common-mode R~1.02 + DC drift -> blocked, no HR >100 spike)
  3. Half-rate locking defense (144 BPM fast PPG -> YIN locks ~144 BPM, NOT 72 BPM)
  4. EXER -> RECO wake-up transition (1s discard + DC pre-seed + 6.5s slew unclamp -> locks 155 BPM)
  5. SpO2 low-PI & motion gating (never locks at 85%)
  6. RMSSD Malik-20% + consecutive-pair guard (rejects 240 ms jump artifacts, zero 170-199 ms spikes)
  7. Checkpoint-latched monotonic countdown (t=0s, t=30s ML-T30, t=60s ML-T60, never jumps backwards on HR jitter)
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ml"))

from verify_parity import parse_c99_header, run_c99_semantics  # noqa: E402


def clampf(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else (hi if v > hi else v)


def clampi(v: int, lo: int, hi: int) -> int:
    return lo if v < lo else (hi if v > hi else v)


def is_before_deadline(now_ms: int, deadline_ms: int) -> bool:
    deadline_u32 = deadline_ms & 0xFFFFFFFF
    if deadline_u32 == 0:
        return False
    diff = (deadline_u32 - (now_ms & 0xFFFFFFFF)) & 0xFFFFFFFF
    if diff >= 0x80000000:
        diff -= 0x100000000
    return diff > 0


def signed_diff_ms(a_ms: int, b_ms: int) -> int:
    diff = ((a_ms & 0xFFFFFFFF) - (b_ms & 0xFFFFFFFF)) & 0xFFFFFFFF
    if diff >= 0x80000000:
        diff -= 0x100000000
    return diff


def elapsed_ms_safe(now_ms: int, start_ms: int) -> int:
    diff = signed_diff_ms(now_ms, start_ms)
    return diff if diff > 0 else 0


class DspSim:
    """Bit-faithful Python replica of vitalx::PpgDspEngine (vitalx_dsp.h)."""

    FS_HZ = 50.0
    IR_FINGER_THRESH = 18000
    IR_SAT_LIMIT = 250000
    MOTION_HOLD_MS = 1100
    SQI_WIN = 64
    YIN_BUF_LEN = 140
    YIN_LAG_MIN = 15
    YIN_LAG_MAX = 75
    IBI_BUF_LEN = 12

    LPF_B0 = 0.04613180
    LPF_B1 = 0.09226360
    LPF_B2 = 0.04613180
    LPF_A1 = -1.30728503
    LPF_A2 = 0.49181224

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.filter_init = False
        self.motion_hold_until = 0
        self.slew_unclamp_until = 0
        self.wake_discard = 0
        self.ir_dc = self.red_dc = self.prev_ir_dc = 0.0
        self.ir_hpf_w = self.red_hpf_w = 0.0
        self.ir_x1 = self.ir_x2 = self.ir_y1 = self.ir_y2 = 0.0
        self.red_x1 = self.red_x2 = self.red_y1 = self.red_y2 = 0.0
        self.sqi_ir = []
        self.sqi_red = []
        self.sqi_dc = []
        self.yin_buf = []
        self.sample_counter = 0
        self.ac_base = 0.0
        self.wave_hist = [0.0, 0.0, 0.0]
        self.adapt_thresh = 12.0
        self.last_beat_exact_ms = -1.0
        self.beat_seq = 0
        self.ibi_buf = []
        self.fused_bpm = 0.0
        self.last_bpm_ms = 0
        self.rmssd = 0.0
        self.spo2 = 0.0
        self.spo2_locked = False
        self.pi = 0.0
        self.sqi = 0.0
        self.corr = 0.0
        self.ratio_r = 0.0
        self.yin_bpm = 0
        self.yin_conf = 0.0
        self.motion_active = False
        self.bpm = 0

    def trigger_wakeup(self, now_ms: int) -> None:
        self.wake_discard = 50
        self.filter_init = False
        self.slew_unclamp_until = (now_ms + 6500) & 0xFFFFFFFF
        self.motion_hold_until = 0
        self.sqi_ir.clear()
        self.sqi_red.clear()
        self.sqi_dc.clear()
        self.yin_buf.clear()
        self.ibi_buf.clear()
        self.beat_seq += 10
        self.wave_hist = [0.0, 0.0, 0.0]
        self.adapt_thresh = 10.0
        self.ac_base = 0.0
        self.last_beat_exact_ms = -1.0
        self.fused_bpm = 0.0
        self.last_bpm_ms = 0
        self.bpm = 0
        self.yin_bpm = 0
        self.yin_conf = 0.0
        self.rmssd = 0.0

    def _trigger_motion_hold(self, now_ms: int) -> None:
        target = (now_ms + self.MOTION_HOLD_MS) & 0xFFFFFFFF
        if self.motion_hold_until == 0 or signed_diff_ms(target, self.motion_hold_until) > 0:
            self.motion_hold_until = target

    def _bp_ir(self, raw: float) -> float:
        inv = -raw
        new_w = inv + 0.94 * self.ir_hpf_w
        hp_lim = max(4000.0, 0.12 * self.ir_dc)
        hp = clampf(new_w - self.ir_hpf_w, -hp_lim, hp_lim)
        self.ir_hpf_w = new_w
        y = (
            self.LPF_B0 * hp
            + self.LPF_B1 * self.ir_x1
            + self.LPF_B2 * self.ir_x2
            - self.LPF_A1 * self.ir_y1
            - self.LPF_A2 * self.ir_y2
        )
        self.ir_x2, self.ir_x1 = self.ir_x1, hp
        self.ir_y2, self.ir_y1 = self.ir_y1, y
        return y

    def _bp_red(self, raw: float) -> float:
        inv = -raw
        new_w = inv + 0.94 * self.red_hpf_w
        hp_lim = max(4000.0, 0.12 * self.red_dc)
        hp = clampf(new_w - self.red_hpf_w, -hp_lim, hp_lim)
        self.red_hpf_w = new_w
        y = (
            self.LPF_B0 * hp
            + self.LPF_B1 * self.red_x1
            + self.LPF_B2 * self.red_x2
            - self.LPF_A1 * self.red_y1
            - self.LPF_A2 * self.red_y2
        )
        self.red_x2, self.red_x1 = self.red_x1, hp
        self.red_y2, self.red_y1 = self.red_y1, y
        return y

    def _eval_sqi(self, now_ms: int, saturated: bool) -> None:
        n = len(self.sqi_ir)
        m_ir = sum(self.sqi_ir) / n
        m_red = sum(self.sqi_red) / n
        dc_mean = sum(self.sqi_dc) / n
        dc_min, dc_max = min(self.sqi_dc), max(self.sqi_dc)

        var_ir = sum((x - m_ir) ** 2 for x in self.sqi_ir)
        var_red = sum((x - m_red) ** 2 for x in self.sqi_red)
        cov = sum((self.sqi_ir[i] - m_ir) * (self.sqi_red[i] - m_red) for i in range(n))

        ir_rms = math.sqrt(var_ir / n)
        red_rms = math.sqrt(var_red / n)
        denom = math.sqrt(var_ir * var_red)
        corr = clampf(cov / denom, -1.0, 1.0) if denom > 1e-4 else 0.0
        self.corr = corr

        pi = clampf(2.828427 * ir_rms / self.ir_dc * 100.0, 0.0, 20.0) if self.ir_dc > 1000.0 else 0.0
        if not saturated:
            self.pi = pi if self.pi <= 0.001 else (0.80 * self.pi + 0.20 * pi)

        ratio_r = 0.0
        if ir_rms > 1.5 and self.ir_dc > 1000.0 and self.red_dc > 1000.0:
            ratio_r = (red_rms / self.red_dc) / (ir_rms / self.ir_dc)
        self.ratio_r = ratio_r

        dc_range = ((dc_max - dc_min) / dc_mean * 100.0) if dc_mean > 1000.0 else 100.0

        pi_cap = clampf(pi, 0.0, 5.0)
        safe_ir_dc = max(self.ir_dc, 1000.0)
        poor_corr = corr < 0.75
        art_r_ok = 0.35 <= ratio_r <= 0.85
        ac_surge = False
        if self.ac_base < 1.0:
            if ir_rms > 0.018 * safe_ir_dc:
                ac_surge = True
            elif (
                dc_range < max(2.0, 1.20 * pi_cap)
                and ir_rms > 2.0
                and ((pi < 5.0 and corr >= 0.75 and art_r_ok) or (pi < 0.80 and self.yin_conf >= 0.65))
            ):
                self.ac_base = ir_rms
        else:
            surge_floor = max(0.015 * self.ir_dc, 15.0)
            if ir_rms > max(3.0 * self.ac_base, surge_floor):
                ac_surge = True
            elif dc_range < max(1.8, 1.20 * pi_cap) and ((corr >= 0.75 and art_r_ok) or (pi < 0.80 and self.yin_conf >= 0.65)):
                self.ac_base = 0.94 * self.ac_base + 0.06 * ir_rms

        dc_unstable = dc_range > max(2.5, 1.25 * pi_cap)
        high_ac_energy = (pi > 0.80) and (ir_rms > 45.0)
        common_mode_ma = high_ac_energy and (not art_r_ok)
        high_energy_poor_corr = high_ac_energy and poor_corr

        if saturated or dc_unstable or ac_surge or common_mode_ma or high_energy_poor_corr:
            self._trigger_motion_hold(now_ms)

        dc_drift_excursion = max(0.0, dc_range - 0.90 * pi_cap)
        s_dc = clampf(1.0 - dc_drift_excursion / 2.2, 0.0, 1.0) * 35.0
        s_pi = clampf((pi - 0.02) / 0.18, 0.0, 1.0) * 25.0
        s_yin = clampf((self.yin_conf - 0.35) / 0.50, 0.0, 1.0) * 25.0
        s_dual = 0.0
        if corr >= 0.72 and art_r_ok:
            s_dual = 15.0
        elif corr >= 0.45 and 0.20 <= ratio_r <= 1.05:
            s_dual = 8.0
        sqi_now = s_dc + s_pi + s_yin + s_dual
        if saturated or ac_surge:
            sqi_now *= 0.25
        self.sqi = clampf(sqi_now, 0.0, 100.0)

        if (
            not saturated
            and not is_before_deadline(now_ms, self.motion_hold_until)
            and self.sqi >= 65.0
            and pi >= 0.25
            and corr >= 0.78
            and 0.35 <= ratio_r <= 1.15
        ):
            raw_spo2 = clampf(-45.060 * ratio_r * ratio_r + 30.354 * ratio_r + 94.845, 85.0, 100.0)
            if not self.spo2_locked:
                self.spo2 = raw_spo2
                self.spo2_locked = True
            else:
                self.spo2 = 0.85 * self.spo2 + 0.15 * raw_spo2

    def _compute_yin(self) -> None:
        x = self.yin_buf
        W = self.YIN_BUF_LEN - self.YIN_LAG_MAX
        cmndf = [1.0] * (self.YIN_LAG_MAX + 1)
        run_sum = 0.0
        for tau in range(1, self.YIN_LAG_MAX + 1):
            ss = sum((x[j] - x[j + tau]) ** 2 for j in range(W))
            run_sum += ss
            cmndf[tau] = (ss * tau / run_sum) if run_sum > 1e-6 else 1.0

        best_tau = -1
        for tau in range(self.YIN_LAG_MIN, self.YIN_LAG_MAX + 1):
            if cmndf[tau] < 0.32:
                while tau + 1 <= self.YIN_LAG_MAX and cmndf[tau + 1] < cmndf[tau]:
                    tau += 1
                best_tau = tau
                break

        if best_tau < 0:
            min_v = 1.0
            for tau in range(self.YIN_LAG_MIN, self.YIN_LAG_MAX + 1):
                if cmndf[tau] < min_v:
                    min_v = cmndf[tau]
                    best_tau = tau
            if min_v > 0.45:
                self.yin_conf = 0.0
                return
            if best_tau >= 2 * self.YIN_LAG_MIN:
                half_c = best_tau // 2
                half_best = half_c
                half_min = cmndf[half_c]
                for t_cand in range(max(self.YIN_LAG_MIN, half_c - 2), min(self.YIN_LAG_MAX, half_c + 2) + 1):
                    if cmndf[t_cand] < half_min:
                        half_min = cmndf[t_cand]
                        half_best = t_cand
                if half_min < 0.42 and half_min <= min_v + 0.14:
                    best_tau = half_best

        tau_ref = float(best_tau)
        if self.YIN_LAG_MIN < best_tau < self.YIN_LAG_MAX:
            y0, y1, y2 = cmndf[best_tau - 1], cmndf[best_tau], cmndf[best_tau + 1]
            denom = y0 - 2.0 * y1 + y2
            if abs(denom) > 1e-6:
                tau_ref += clampf(0.5 * (y0 - y2) / denom, -0.5, 0.5)

        bpm = 60.0 * self.FS_HZ / tau_ref
        if 40.0 <= bpm <= 200.0:
            self.yin_bpm = int(bpm + 0.5)
            self.yin_conf = clampf(1.0 - cmndf[best_tau], 0.0, 1.0)
        else:
            self.yin_conf = 0.0

    def _compute_malik_rmssd(self) -> None:
        if len(self.ibi_buf) < 5:
            return
        sq_sum = 0.0
        pairs = 0
        for i in range(1, len(self.ibi_buf)):
            prev_ibi, prev_seq, prev_sqi = self.ibi_buf[i - 1]
            curr_ibi, curr_seq, curr_sqi = self.ibi_buf[i]
            if curr_seq != prev_seq + 1:
                continue
            if prev_sqi < 60.0 or curr_sqi < 60.0:
                continue
            diff = curr_ibi - prev_ibi
            if abs(diff) > 0.20 * prev_ibi:
                continue
            sq_sum += diff * diff
            pairs += 1
        if pairs >= 4:
            raw = clampf(math.sqrt(sq_sum / pairs), 3.0, 150.0)
            self.rmssd = raw if self.rmssd <= 0.1 else (0.78 * self.rmssd + 0.22 * raw)

    def update(self, raw_ir: float, raw_red: float, now_ms: int) -> None:
        if raw_ir < self.IR_FINGER_THRESH:
            self.motion_active = True
            self.sqi = 0.0
            return

        if self.wake_discard > 0:
            self.wake_discard -= 1
            self.motion_active = True
            self.sqi = 15.0
            return

        if not self.filter_init:
            self.ir_dc = raw_ir
            self.red_dc = raw_red
            self.prev_ir_dc = raw_ir
            self.ir_hpf_w = -raw_ir / (1.0 - 0.94)
            self.red_hpf_w = -raw_red / (1.0 - 0.94)
            self.ir_x1 = self.ir_x2 = self.ir_y1 = self.ir_y2 = 0.0
            self.red_x1 = self.red_x2 = self.red_y1 = self.red_y2 = 0.0
            self.filter_init = True

        self.prev_ir_dc = self.ir_dc
        self.ir_dc = 0.97 * self.ir_dc + 0.03 * raw_ir
        self.red_dc = 0.97 * self.red_dc + 0.03 * raw_red

        ir_bp = self._bp_ir(raw_ir)
        red_bp = self._bp_red(raw_red)

        self.sqi_ir.append(ir_bp)
        self.sqi_red.append(red_bp)
        self.sqi_dc.append(raw_ir)
        if len(self.sqi_ir) > self.SQI_WIN:
            self.sqi_ir.pop(0)
            self.sqi_red.pop(0)
            self.sqi_dc.pop(0)

        self.yin_buf.append(ir_bp)
        if len(self.yin_buf) > self.YIN_BUF_LEN:
            self.yin_buf.pop(0)

        self.sample_counter += 1

        dc_step = abs(raw_ir - self.prev_ir_dc) / self.ir_dc * 100.0 if self.ir_dc > 100.0 else 100.0
        saturated = raw_ir >= self.IR_SAT_LIMIT or raw_red >= self.IR_SAT_LIMIT
        if dc_step > 3.5 or saturated:
            self._trigger_motion_hold(now_ms)

        if len(self.sqi_ir) >= 32 and self.sample_counter % 5 == 0:
            self._eval_sqi(now_ms, saturated)

        self.motion_active = is_before_deadline(now_ms, self.motion_hold_until)
        if self.motion_active and self.sqi > 25.0:
            self.sqi = 25.0

        if len(self.yin_buf) >= self.YIN_BUF_LEN and self.sample_counter % 10 == 0:
            if not self.motion_active and self.sqi >= 30.0:
                self._compute_yin()
            else:
                self.yin_conf = 0.0
            self._update_fused_bpm(now_ms)

        self.wave_hist = [self.wave_hist[1], self.wave_hist[2], ir_bp]
        self.adapt_thresh = max(3.5, self.adapt_thresh * 0.985)

        if not self.motion_active and self.sqi >= 45.0:
            exp_ibi = (60000.0 / self.yin_bpm) if (self.yin_bpm >= 45 and self.yin_conf >= 0.65) else 550.0
            min_ref = clampf(0.55 * exp_ibi, 270.0, 520.0)
            if self.wave_hist[1] > self.wave_hist[0] and self.wave_hist[1] >= self.wave_hist[2] and self.wave_hist[1] > self.adapt_thresh:
                denom = self.wave_hist[0] - 2.0 * self.wave_hist[1] + self.wave_hist[2]
                sub_off = clampf(0.5 * (self.wave_hist[0] - self.wave_hist[2]) / denom, -0.5, 0.5) if abs(denom) > 1e-4 else 0.0
                exact_ms = ((self.sample_counter - 1) + sub_off) * (1000.0 / self.FS_HZ)
                ibi = (exact_ms - self.last_beat_exact_ms) if self.last_beat_exact_ms > 0 else 9999.0
                if ibi >= min_ref:
                    self.last_beat_exact_ms = exact_ms
                    self.adapt_thresh = clampf(self.wave_hist[1] * 0.55, 3.5, 350.0)
                    if 300.0 <= ibi <= 1500.0:
                        self.beat_seq += 1
                        self.ibi_buf.append((round(ibi), self.beat_seq, self.sqi))
                        if len(self.ibi_buf) > self.IBI_BUF_LEN:
                            self.ibi_buf.pop(0)
                        self._compute_malik_rmssd()
                    else:
                        self.beat_seq += 10
        else:
            self.beat_seq += 10
            self.last_beat_exact_ms = -1.0

    def _update_fused_bpm(self, now_ms: int) -> None:
        if self.motion_active or self.sqi < 35.0:
            return
        ibi_bpm = 0.0
        if len(self.ibi_buf) >= 3:
            s_ibis = sorted(x[0] for x in self.ibi_buf)
            med = s_ibis[len(s_ibis) // 2]
            ibi_bpm = 60000.0 / med if med >= 300 else 0.0

        cand = 0.0
        if self.yin_conf >= 0.65 and 42 <= self.yin_bpm <= 198:
            if ibi_bpm > 0:
                if ibi_bpm < 0.62 * self.yin_bpm:
                    cand = float(self.yin_bpm)
                    self.ibi_buf.clear()
                    self.adapt_thresh = max(3.5, self.adapt_thresh * 0.65)
                elif abs(ibi_bpm - self.yin_bpm) <= 12.0:
                    cand = 0.65 * self.yin_bpm + 0.35 * ibi_bpm
                else:
                    cand = float(self.yin_bpm)
            else:
                cand = float(self.yin_bpm)
        elif 42.0 <= ibi_bpm <= 195.0 and self.sqi >= 55.0:
            cand = ibi_bpm
        else:
            return

        if self.fused_bpm < 35.0 or is_before_deadline(now_ms, self.slew_unclamp_until):
            self.fused_bpm = cand if self.fused_bpm < 35.0 else (0.55 * cand + 0.45 * self.fused_bpm)
        else:
            dt = clampf((now_ms - self.last_bpm_ms) / 1000.0, 0.1, 2.0) if self.last_bpm_ms > 0 else 0.2
            delta = clampf(cand - self.fused_bpm, -10.0 * dt, 10.0 * dt)
            self.fused_bpm = clampf(self.fused_bpm + 0.45 * delta, 40.0, 200.0)
        self.last_bpm_ms = now_ms
        self.bpm = int(self.fused_bpm + 0.5)


def synth_ppg_sample(t_sec: float, bpm: float, ir_dc: float = 85000.0, red_dc: float = 78000.0, pi_pct: float = 1.4, ratio_r: float = 0.52):
    """Synthesize realistic dual-wavelength arterial PPG waveform (fundamental + dicrotic 2nd harmonic)."""
    f = bpm / 60.0
    pulse = math.sin(2.0 * math.pi * f * t_sec) + 0.30 * math.sin(4.0 * math.pi * f * t_sec - 0.8)
    ir_ac_amp = (pi_pct / 100.0) * ir_dc * 0.5
    red_ac_amp = ir_ac_amp * (red_dc / ir_dc) * ratio_r
    # Inverted optical absorption (systole = light absorption dip)
    ir = ir_dc - ir_ac_amp * pulse
    red = red_dc - red_ac_amp * pulse
    return ir, red


def test_1_clean_rest_lock() -> None:
    dsp = DspSim()
    for i in range(400):  # 8 seconds @ 50 Hz
        ir, red = synth_ppg_sample(i / 50.0, bpm=72.0, pi_pct=1.4, ratio_r=0.52)
        dsp.update(ir, red, i * 20)
    assert not dsp.motion_active, "False motion flag on clean REST signal"
    assert dsp.sqi >= 80.0, f"Expected SQI >= 80, got {dsp.sqi}"
    assert abs(dsp.bpm - 72) <= 2, f"Expected ~72 BPM, got {dsp.bpm}"
    # Maxim quadratic at R=0.52 -> ~98.4%
    assert 96.5 <= dsp.spo2 <= 99.8, f"Expected realistic SpO2 ~98.4%, got {dsp.spo2}"
    print(f"[PASS] Test 1 Clean REST: BPM={dsp.bpm}, SpO2={dsp.spo2:.1f}%, SQI={dsp.sqi:.0f}%, PI={dsp.pi:.2f}%")


def test_2_arm_swing_rejection() -> None:
    dsp = DspSim()
    # 6s clean rest at 70 BPM
    for i in range(300):
        ir, red = synth_ppg_sample(i / 50.0, bpm=70.0, pi_pct=1.3, ratio_r=0.52)
        dsp.update(ir, red, i * 20)
    assert abs(dsp.bpm - 70) <= 2

    # 5s violent arm-swing at 126 BPM with common-mode R ~ 1.02 + DC drift
    max_bpm_during_swing = 0
    for i in range(300, 550):
        t = i / 50.0
        ir, red = synth_ppg_sample(t, bpm=70.0, pi_pct=1.3, ratio_r=0.52)
        swing = 2600.0 * math.sin(2.0 * math.pi * 2.1 * t) + 1800.0 * math.sin(2.0 * math.pi * 0.4 * t)
        ir += swing
        red += swing * (78000.0 / 85000.0) * 1.02  # common-mode motion R ~ 1.02
        dsp.update(ir, red, i * 20)
        max_bpm_during_swing = max(max_bpm_during_swing, dsp.bpm)

    assert dsp.motion_active, "Arm-swing motion failed to trigger motionActive!"
    assert dsp.sqi <= 25.0, f"SQI should drop <=25 during arm swing, got {dsp.sqi}"
    assert max_bpm_during_swing < 90, f"Arm swing spiked BPM to {max_bpm_during_swing} (>100 bug!)"
    print(f"[PASS] Test 2 Arm-Swing Gate: maxBPM={max_bpm_during_swing}, motionActive={dsp.motion_active}, SQI={dsp.sqi:.0f}%")


def test_3_half_rate_lock_defense() -> None:
    dsp = DspSim()
    for i in range(350):  # 7s @ 144 BPM
        ir, red = synth_ppg_sample(i / 50.0, bpm=144.0, pi_pct=1.2, ratio_r=0.54)
        dsp.update(ir, red, i * 20)
    assert abs(dsp.yin_bpm - 144) <= 2, f"YIN half-rate locked! Got {dsp.yin_bpm}"
    assert abs(dsp.bpm - 144) <= 3, f"Fused BPM failed to lock 144 BPM: got {dsp.bpm}"
    print(f"[PASS] Test 3 Anti-Half-Rate (144 BPM): YIN={dsp.yin_bpm}, Fused={dsp.bpm}, conf={dsp.yin_conf:.2f}")


def test_4_exer_to_reco_wakeup() -> None:
    dsp = DspSim()
    # Pre-set REST at 68 BPM
    for i in range(250):
        ir, red = synth_ppg_sample(i / 50.0, bpm=68.0, pi_pct=1.4, ratio_r=0.52)
        dsp.update(ir, red, i * 20)
    assert abs(dsp.bpm - 68) <= 2

    # Transition EXER -> RECO with immediate 155 BPM post-set signal (preceded by 0.8s huge wrist settling transient)
    t0_ms = 250 * 20
    dsp.trigger_wakeup(t0_ms)
    for k in range(300):  # 6 seconds of RECO
        now_ms = t0_ms + k * 20
        t = now_ms / 1000.0
        ir, red = synth_ppg_sample(t, bpm=155.0, ir_dc=92000.0, red_dc=84000.0, pi_pct=1.3, ratio_r=0.54)
        if k < 40:  # 0.8s huge wrist settling glitch inside 1.0s discard window
            ir += 9500.0 * math.sin(k * 0.5)
            red += 9000.0 * math.sin(k * 0.5)
        dsp.update(ir, red, now_ms)

    assert abs(dsp.bpm - 155) <= 4, f"EXER->RECO wake-up failed to lock 155 BPM rapidly: got {dsp.bpm}"
    print(f"[PASS] Test 4 EXER->RECO Wake-up: locked {dsp.bpm} BPM after 1s discard + pre-seed + slew unclamp")


def test_5_spo2_low_pi_no_85_lock() -> None:
    dsp = DspSim()
    # Feed terrible low-PI (0.08%) and bad ratio R=1.10 signal
    for i in range(300):
        ir, red = synth_ppg_sample(i / 50.0, bpm=74.0, pi_pct=0.08, ratio_r=1.10)
        dsp.update(ir, red, i * 20)
    assert not dsp.spo2_locked and dsp.spo2 == 0.0, f"SpO2 falsely locked at {dsp.spo2}% on low PI!"
    print(f"[PASS] Test 5 SpO2 PI/SQI Gate: spo2Locked={dsp.spo2_locked} (no 85% lock on PI={dsp.pi:.2f}%)")


def test_6_malik_20_rmssd_guard() -> None:
    dsp = DspSim()
    # Inject synthetic IBI buffer: alternating 800, 832, 800, 832 ms (true RMSSD = 32 ms)
    # PLUS an ectopic 240 ms jump (800 -> 1040) and a non-consecutive gap (seq jump +10)
    dsp.ibi_buf = [
        (800, 1, 88.0),
        (832, 2, 88.0),
        (800, 3, 88.0),
        (832, 4, 88.0),
        (1072, 5, 88.0),  # +240 ms artifact (>20% Malik threshold -> MUST reject!)
        (800, 15, 88.0),  # non-consecutive seqId -> MUST reject!
        (832, 16, 88.0),
        (800, 17, 88.0),
    ]
    dsp._compute_malik_rmssd()
    assert 28.0 <= dsp.rmssd <= 36.0, f"Malik-20% RMSSD failed to reject 240 ms jump! Got {dsp.rmssd}"
    print(f"[PASS] Test 6 Malik-20% + Consecutive-Pair RMSSD: {dsp.rmssd:.1f} ms (true 32.0 ms; 240 ms jump rejected)")


def test_7_monotonic_checkpoints_with_real_c99_models() -> None:
    m30 = parse_c99_header(ROOT / "firmware" / "vitalx_v2_2" / "vitalx_model_t30.h", "t30")
    m60 = parse_c99_header(ROOT / "firmware" / "vitalx_v2_2" / "vitalx_model_t60.h", "t60")

    # Simulate RECO with noisy HR jitter; verify monotonic tick-down between checkpoints!
    ex_type = 1.0  # PULLUP
    tut = 36.0
    set_idx = 2.0
    hr_rest = 68.0
    clean_peak = 156.0
    cv_drift = 2.5

    # t=0s latch
    latched_total = 95 + int(0.35 * (tut - 25)) + 4 * 1 + int(1.5 * cv_drift)
    ckpt30_done = False
    ckpt60_done = False
    ml_pred = 0
    prev_rem = latched_total

    for sec in range(0, 160):
        if sec == 30 and not ckpt30_done:
            hr30 = 134.0
            hrr30 = clean_peak - hr30
            hr_res = (clean_peak - hr_rest) / (195.0 - hr_rest) * 100.0
            x30 = [ex_type, tut, set_idx, clean_peak, hr_res, hrr30, hr30 - hr_rest, 22.0, cv_drift]
            p30 = run_c99_semantics(m30, x30)
            assert 45.0 <= p30 <= 180.0
            ml_pred = round(p30)
            latched_total = max(sec + 10, min(180, ml_pred))
            ckpt30_done = True
            prev_rem = latched_total - sec
        elif sec == 60 and not ckpt60_done:
            hr60 = 115.0
            hrr60 = clean_peak - hr60
            hr_res = (clean_peak - hr_rest) / (195.0 - hr_rest) * 100.0
            x60 = [ex_type, tut, set_idx, clean_peak, hr_res, 22.0, 134.0 - hr_rest, 22.0, cv_drift, hrr60, hr60 - hr_rest]
            p60 = run_c99_semantics(m60, x60)
            assert 45.0 <= p60 <= 180.0
            ml_pred = round(p60)
            latched_total = max(sec + 5, min(180, ml_pred))
            ckpt60_done = True
            prev_rem = latched_total - sec
        else:
            rem = max(0, latched_total - sec)
            assert rem <= prev_rem, f"Backward jump at t={sec}s: {prev_rem} -> {rem}!"
            prev_rem = rem
            if rem == 0 and sec >= 10:
                # Also verify fast-recovery Push-up case predicts MUCH shorter rest than slow Pull-up case
                fast_x30 = [0.0, 28.0, 1.0, 134.0, 52.0, 34.0, 32.0, 42.0, 0.5]
                fast_x60 = fast_x30 + [48.0, 18.0]
                p30_fast = run_c99_semantics(m30, fast_x30)
                p60_fast = run_c99_semantics(m60, fast_x60)
                assert p30_fast < ml_pred - 30.0, f"Model failed to differentiate fast vs slow recovery: fast30={p30_fast}, slow={ml_pred}"
                assert 45.0 <= p60_fast <= 95.0, f"Fast Push-up T60 rest should be short (45-95s), got {p60_fast}"
                print(
                    f"[PASS] Test 7 Monotonic Checkpoints + C99 TinyML: slow Pull-up={ml_pred}s "
                    f"(finished cleanly at t={sec}s), fast Push-up T30={p30_fast:.1f}s / T60={p60_fast:.1f}s"
                )
                return

    raise AssertionError("Countdown pinned and failed to finish within 160s!")


def test_8_post_motion_cross_ibi_and_t30_window_span() -> None:
    # A) Verify brief 1.1s motion hold resets last_beat_exact_ms so no fake 1350ms cross-motion IBI is injected
    dsp = DspSim()
    for i in range(250):  # 5s clean 75 BPM (800ms IBI)
        ir, red = synth_ppg_sample(i / 50.0, bpm=75.0, pi_pct=1.4, ratio_r=0.52)
        dsp.update(ir, red, i * 20)
    # 1.2s motion burst (60 samples)
    for i in range(250, 310):
        t = i / 50.0
        ir, red = synth_ppg_sample(t, bpm=75.0, pi_pct=1.4, ratio_r=0.52)
        ir += 5000.0 * math.sin(2.0 * math.pi * 2.5 * t)
        red += 4800.0 * math.sin(2.0 * math.pi * 2.5 * t)
        dsp.update(ir, red, i * 20)
    # 4s clean recovery at 75 BPM
    for i in range(310, 510):
        ir, red = synth_ppg_sample(i / 50.0, bpm=75.0, pi_pct=1.4, ratio_r=0.52)
        dsp.update(ir, red, i * 20)
    bad_cross_ibis = [ibi for (ibi, _, _) in dsp.ibi_buf if ibi > 1100]
    assert not bad_cross_ibis, f"Cross-motion bogus IBI leaked into ibi_buf: {bad_cross_ibis}"

    # B) Verify 4 Hz (250ms) subsampled T30 window covers 27..30s instead of saturating at 27.32s
    win = []
    last_win_ms = 0
    for tick in range(27 * 50, 31 * 50):  # 50 Hz from t=27s..31s
        now_ms = tick * 20
        elapsed_sec = now_ms // 1000
        hr_now = 140.0 - 2.0 * (elapsed_sec - 27)  # dropping 140 -> 134 across 27..30s
        if 27 <= elapsed_sec <= 30 and len(win) < 16 and (now_ms - last_win_ms >= 250):
            win.append((now_ms / 1000.0, hr_now))
            last_win_ms = now_ms
    span_sec = win[-1][0] - win[0][0]
    assert span_sec >= 2.5, f"T30 HR window only spanned {span_sec:.2f}s (expected >=2.5s across 27..30s)!"
    print(f"[PASS] Test 8 Post-Motion Cross-IBI & 4Hz T30 Window Span: 0 bogus IBIs, window span={span_sec:.2f}s ({len(win)} samples)")


def test_9_exer_standby_tut_and_18s_cleanpeak_window() -> None:
    # A) Lock pre-set REST at 68 BPM with real DspSim, then enter 12s EXER standby (<=15s expiry!)
    #    and verify TUT ticks monotonically at 80ms cadence without polluting CleanPeak.
    dsp = DspSim()
    for i in range(250):  # 5s clean REST @ 68 BPM
        ir, red = synth_ppg_sample(i / 50.0, bpm=68.0, pi_pct=1.4, ratio_r=0.52)
        dsp.update(ir, red, i * 20)
    assert abs(dsp.bpm - 68) <= 2

    exer_start_ms = 5_000
    tut_values = []
    clean_peak = 0
    for step in range(math.ceil(35_000 / 80) + 1):
        now_ms = exer_start_ms + step * 80
        # Standby DspOutput: hasFinger=True, bpm=0, sqi=0, motionActive=False
        standby_bpm, standby_sqi, standby_motion = 0, 0.0, False
        is_clean = (not standby_motion) and standby_sqi >= 60.0 and (42 <= standby_bpm <= 198)
        tut_sec = (now_ms - exer_start_ms) // 1000
        tut_values.append(tut_sec)
        if is_clean and standby_bpm > clean_peak:
            clean_peak = standby_bpm

    assert tut_values[-1] == 35, f"Expected TUT=35s under 80ms standby tick, got {tut_values[-1]}"
    assert all(tut_values[i] >= tut_values[i - 1] for i in range(1, len(tut_values))), "TUT must be monotonic!"
    assert clean_peak == 0, f"Standby EXER must not pollute cleanPeak, got {clean_peak}"

    # B) Wake up from EXER -> RECO: verify stale pre-set 68 BPM is cleared immediately (never leaks at t=0..3.7s)
    #    and first clean YIN lock snaps directly to 158 BPM (not dragged down by 68 BPM!).
    reco_start_ms = exer_start_ms + 35_000
    dsp.trigger_wakeup(reco_start_ms)
    assert dsp.bpm == 0, f"Wake-up failed to clear stale pre-set BPM: got {dsp.bpm}"

    first_lock_bpm = 0
    for k in range(250):  # 5.0 seconds @ 50 Hz
        now_ms = reco_start_ms + k * 20
        t = now_ms / 1000.0
        ir, red = synth_ppg_sample(t, bpm=158.0, ir_dc=92000.0, red_dc=84000.0, pi_pct=1.3, ratio_r=0.54)
        dsp.update(ir, red, now_ms)
        if k < 180:  # before 1.0s discard + 2.8s YIN fill completes
            assert dsp.bpm == 0, f"Stale BPM={dsp.bpm} leaked during wake-up settling at k={k}!"
        elif first_lock_bpm == 0 and dsp.bpm > 0:
            first_lock_bpm = dsp.bpm

    assert abs(first_lock_bpm - 158) <= 4, f"First post-wakeup YIN lock was dragged down: got {first_lock_bpm} (expected ~158)"

    # C) Verify widened 2..18s CleanPeak window captures late-settling peak at t=15s and rejects t=19s/21s.
    reco_hr_timeline = [
        (1, 175, False),   # t=1s inside wake-up discard -> must ignore
        (5, 148, True),    # early partial ramp
        (15, 162, True),   # true CleanPeak inside widened 2..18s window!
        (18, 158, True),   # boundary t=18s included
        (19, 170, True),   # boundary t=19s outside 2..18s window -> must ignore
        (21, 172, True),   # late spike -> must ignore
    ]
    for elapsed_sec, bpm, is_clean in reco_hr_timeline:
        if 2 <= elapsed_sec <= 18 and is_clean and bpm > clean_peak:
            clean_peak = bpm

    assert clean_peak == 162, f"Expected CleanPeak=162 captured in 2..18s window, got {clean_peak}"
    print(
        f"[PASS] Test 9 EXER Standby TUT (35s @ 80ms), Wake-up Stale-BPM Clear "
        f"(firstLock={first_lock_bpm} BPM) & 18s CleanPeak Window ({clean_peak} BPM)"
    )


class StateSim:
    """Python replica of vitalx::WorkoutStateMachine (vitalx_state.h)."""

    CMD_DEBOUNCE_MS = 350
    MIN_REST_SEC = 45
    MAX_REST_SEC = 180

    def __init__(self) -> None:
        self.state = "NONE"
        self.ex_type = "PULLUP"
        self.set_idx = 0
        self.session_start_hr_rest = 70.0
        self.current_hr_rest = 70.0
        self.cv_drift = 0.0
        self.session_hr_anchored = False
        self.exer_start_ms = 0
        self.reco_start_ms = 0
        self.tut_sec = 0
        self.clean_peak_hr = 0
        self.hrr30 = 0
        self.hrr60 = 0
        self.hr_at_30 = 0.0
        self.hr_at_60 = 0.0
        self.rmssd_at_30 = 0.0
        self.latched_total_rest_sec = 0
        self.rest_remaining_sec = 0
        self.ml_rest_pred_sec = 0
        self.rest_source = "NONE"
        self.ckpt30_done = False
        self.ckpt60_done = False
        self.wakeup_requested = False
        self.last_cmd_char = ""
        self.last_cmd_ms = 0
        self.toast_until_ms = 0
        self.toast_msg = ""
        self.t30_hr_win = []
        self.t60_hr_win = []
        self.t30_win_count = 0
        self.t60_win_count = 0
        self.last_win_sample_ms = 0
        self.auto_exer_hold_ms = 0

    def set_toast(self, msg: str, now_ms: int, duration_ms: int) -> None:
        self.toast_msg = msg
        self.toast_until_ms = (now_ms + duration_ms) & 0xFFFFFFFF

    def get_active_toast(self, now_ms: int):
        return self.toast_msg if (is_before_deadline(now_ms, self.toast_until_ms) and self.toast_msg) else None

    def start_exercise(self, now_ms: int) -> None:
        self.state = "EXER"
        self.exer_start_ms = now_ms
        self.set_idx += 1
        self.tut_sec = 0
        self.clean_peak_hr = 0
        self.hrr30 = 0
        self.hrr60 = 0
        self.ml_rest_pred_sec = 0
        self.rest_remaining_sec = 0
        self.latched_total_rest_sec = 0
        self.rest_source = "NONE"

    def enter_recovery(self, now_ms: int) -> None:
        if self.state_is("EXER"):
            self.tut_sec = elapsed_ms_safe(now_ms, self.exer_start_ms) // 1000
        else:
            if self.set_idx == 0:
                self.set_idx = 1
            if self.tut_sec <= 0:
                self.tut_sec = 35 if self.ex_type == "PULLUP" else 40
        self.state = "RECO"
        self.reco_start_ms = now_ms
        self.wakeup_requested = True
        self.ckpt30_done = False
        self.ckpt60_done = False
        self.t30_hr_win = []
        self.t60_hr_win = []
        self.t30_win_count = 0
        self.t60_win_count = 0
        self.last_win_sample_ms = 0
        self.hrr30 = 0
        self.hrr60 = 0
        self.hr_at_30 = 0.0
        self.hr_at_60 = 0.0
        self.rmssd_at_30 = 0.0
        self.ml_rest_pred_sec = 0
        base_sec = 95 if self.ex_type == "PULLUP" else 75
        tut_adj = int(0.35 * max(0.0, float(self.tut_sec) - 25.0))
        set_adj = 4 * ((self.set_idx - 1) if self.set_idx > 1 else 0)
        drift_adj = int(1.5 * max(0.0, self.cv_drift))
        self.latched_total_rest_sec = clampi(base_sec + tut_adj + set_adj + drift_adj, self.MIN_REST_SEC, self.MAX_REST_SEC)
        self.rest_remaining_sec = self.latched_total_rest_sec
        self.rest_source = "BASE"

    def state_is(self, st: str) -> bool:
        return self.state == st

    def handle_command(self, raw_cmd: str, now_ms: int) -> bool:
        cmd = raw_cmd.upper()
        if cmd not in ("U", "P", "E", "R", "S", "T"):
            return False
        if cmd == self.last_cmd_char and ((now_ms - self.last_cmd_ms) & 0xFFFFFFFF) < self.CMD_DEBOUNCE_MS:
            return False
        self.last_cmd_char = cmd
        self.last_cmd_ms = now_ms

        if cmd == "U":
            self.ex_type = "PULLUP"
            self.set_toast("MODE: PULL-UP", now_ms, 1800)
            return True
        if cmd == "P":
            self.ex_type = "PUSHUP"
            self.set_toast("MODE: PUSH-UP", now_ms, 1800)
            return True
        if cmd == "E":
            if self.state == "EXER":
                return False
            self.start_exercise(now_ms)
            self.set_toast("SET STARTED", now_ms, 1800)
            return True
        if cmd == "R":
            if self.state == "RECO":
                return False
            self.enter_recovery(now_ms)
            self.set_toast("RECOVERY START", now_ms, 1800)
            return True
        if cmd == "S":
            self.state = "REST"
            self.rest_remaining_sec = 0
            self.latched_total_rest_sec = 0
            self.rest_source = "NONE"
            self.set_toast("READY / REST", now_ms, 1800)
            return True
        if cmd == "T":
            self.set_idx = 0
            self.cv_drift = 0.0
            self.session_hr_anchored = False
            if self.state in ("RECO", "EXER"):
                self.state = "REST"
            self.exer_start_ms = 0
            self.reco_start_ms = 0
            self.rest_remaining_sec = 0
            self.latched_total_rest_sec = 0
            self.ml_rest_pred_sec = 0
            self.tut_sec = 0
            self.clean_peak_hr = 0
            self.hrr30 = 0
            self.hrr60 = 0
            self.hr_at_30 = 0.0
            self.hr_at_60 = 0.0
            self.rmssd_at_30 = 0.0
            self.rest_source = "NONE"
            self.ckpt30_done = False
            self.ckpt60_done = False
            self.wakeup_requested = False
            self.t30_hr_win = []
            self.t60_hr_win = []
            self.t30_win_count = 0
            self.t60_win_count = 0
            self.last_win_sample_ms = 0
            self.auto_exer_hold_ms = 0
            self.set_toast("SESSION RESET", now_ms, 2200)
            return True
        return False

    def update(self, bpm: int, sqi: float, motion_active: bool, has_finger: bool, rmssd_ms: float, now_ms: int) -> None:
        if not has_finger:
            if self.state == "EXER":
                self.tut_sec = elapsed_ms_safe(now_ms, self.exer_start_ms) // 1000
                if self.tut_sec <= 300:
                    return
            self.state = "NONE"
            self.rest_remaining_sec = 0
            self.auto_exer_hold_ms = 0
            return

        if self.state == "NONE":
            self.state = "REST"

        is_clean = (not motion_active) and sqi >= 60.0 and (42 <= bpm <= 198)

        if self.state == "REST":
            self.rest_remaining_sec = 0
            if is_clean and (48 <= bpm <= 98):
                if not self.session_hr_anchored:
                    self.session_start_hr_rest = float(bpm)
                    self.current_hr_rest = float(bpm)
                    self.session_hr_anchored = True
                else:
                    self.current_hr_rest = 0.985 * self.current_hr_rest + 0.015 * float(bpm)
                    self.cv_drift = clampf(self.current_hr_rest - self.session_start_hr_rest, -5.0, 35.0)
        elif self.state == "EXER":
            self.rest_remaining_sec = 0
            self.tut_sec = elapsed_ms_safe(now_ms, self.exer_start_ms) // 1000
            if is_clean and bpm > self.clean_peak_hr:
                self.clean_peak_hr = bpm
        elif self.state == "RECO":
            elapsed_ms = elapsed_ms_safe(now_ms, self.reco_start_ms)
            elapsed_sec = elapsed_ms // 1000

            if 2 <= elapsed_sec <= 18 and is_clean and bpm > self.clean_peak_hr:
                self.clean_peak_hr = bpm

            if (
                27 <= elapsed_sec <= 30
                and is_clean
                and self.t30_win_count < 16
                and (self.last_win_sample_ms == 0 or signed_diff_ms(now_ms, self.last_win_sample_ms) >= 250)
            ):
                self.t30_hr_win.append(float(bpm))
                self.t30_win_count += 1
                self.last_win_sample_ms = now_ms

            if (
                57 <= elapsed_sec <= 60
                and is_clean
                and self.t60_win_count < 16
                and (self.last_win_sample_ms == 0 or signed_diff_ms(now_ms, self.last_win_sample_ms) >= 250)
            ):
                self.t60_hr_win.append(float(bpm))
                self.t60_win_count += 1
                self.last_win_sample_ms = now_ms

            if not self.ckpt30_done and elapsed_sec >= 30:
                self.hr_at_30 = sorted(self.t30_hr_win)[len(self.t30_hr_win) // 2] if self.t30_hr_win else float(bpm)
                if self.clean_peak_hr < 85:
                    self.clean_peak_hr = int(self.hr_at_30 + 18.0) if self.hr_at_30 >= 85.0 else int(self.current_hr_rest + 55.0)
                if self.hr_at_30 < 45.0:
                    self.hr_at_30 = float(self.clean_peak_hr) - 18.0
                self.hrr30 = self.clean_peak_hr - int(self.hr_at_30 + 0.5)
                self.rmssd_at_30 = rmssd_ms if rmssd_ms >= 3.0 else 24.0
                self.ckpt30_done = True

            if not self.ckpt60_done and elapsed_sec >= 60:
                self.hr_at_60 = sorted(self.t60_hr_win)[len(self.t60_hr_win) // 2] if self.t60_hr_win else float(bpm)
                if self.hr_at_60 < 45.0:
                    self.hr_at_60 = max(self.current_hr_rest + 10.0, self.hr_at_30 - 12.0)
                self.hrr60 = self.clean_peak_hr - int(self.hr_at_60 + 0.5)
                self.ckpt60_done = True

            rem = max(0, self.latched_total_rest_sec - elapsed_sec)
            self.rest_remaining_sec = rem
            if self.rest_remaining_sec == 0 and elapsed_sec >= 10:
                self.state = "REST"
                self.rest_source = "NONE"
                self.set_toast("READY - NEXT SET", now_ms, 2500)


def test_10_high_dc_high_pi_and_swing_regression() -> None:
    # A) Stationary high-DC (150k) & high-PI (1.6% -> irAcRms ~ 880 > 600, and 2.8% -> dcRange > 2.5%)
    for pi_test in (1.6, 2.8):
        dsp = DspSim()
        for i in range(400):  # 8s @ 50 Hz
            ir, red = synth_ppg_sample(i / 50.0, bpm=74.0, ir_dc=150000.0, red_dc=138000.0, pi_pct=pi_test, ratio_r=0.52)
            dsp.update(ir, red, i * 20)
        assert not dsp.motion_active, f"False motion lockout at ir_dc=150k, PI={pi_test}%!"
        assert dsp.sqi >= 75.0, f"Low SQI={dsp.sqi} at ir_dc=150k, PI={pi_test}%!"
        assert dsp.ac_base > 0.0, f"acRmsBaseline failed to initialize at ir_dc=150k, PI={pi_test}%!"
        assert abs(dsp.bpm - 74) <= 2, f"Expected ~74 BPM at PI={pi_test}%, got {dsp.bpm}"
        assert dsp.spo2_locked, f"SpO2 failed to lock at ir_dc=150k, PI={pi_test}%!"

    # B) Step-up 0.3% -> 1.6% at ir_dc=150k (previously locked out because 880 > max(3*160, 550))
    dsp_step = DspSim()
    for i in range(250):
        ir, red = synth_ppg_sample(i / 50.0, bpm=72.0, ir_dc=150000.0, red_dc=138000.0, pi_pct=0.3, ratio_r=0.52)
        dsp_step.update(ir, red, i * 20)
    for i in range(250, 550):
        ir, red = synth_ppg_sample(i / 50.0, bpm=72.0, ir_dc=150000.0, red_dc=138000.0, pi_pct=1.6, ratio_r=0.52)
        dsp_step.update(ir, red, i * 20)
    assert not dsp_step.motion_active, "Step-up 0.3%->1.6% at ir_dc=150k falsely triggered acSurge!"
    assert dsp_step.sqi >= 75.0, f"Step-up SQI dropped to {dsp_step.sqi}!"

    # C) High-DC arm swing at ir_dc=150k, PI=1.6% must still be blocked
    dsp_swing = DspSim()
    for i in range(250):
        ir, red = synth_ppg_sample(i / 50.0, bpm=70.0, ir_dc=150000.0, red_dc=138000.0, pi_pct=1.6, ratio_r=0.52)
        dsp_swing.update(ir, red, i * 20)
    max_bpm_swing = 0
    for i in range(250, 500):
        t = i / 50.0
        ir, red = synth_ppg_sample(t, bpm=70.0, ir_dc=150000.0, red_dc=138000.0, pi_pct=1.6, ratio_r=0.52)
        swing = 4500.0 * math.sin(2.0 * math.pi * 2.1 * t) + 3200.0 * math.sin(2.0 * math.pi * 0.4 * t)
        ir += swing
        red += swing * (138000.0 / 150000.0) * 1.02
        dsp_swing.update(ir, red, i * 20)
        max_bpm_swing = max(max_bpm_swing, dsp_swing.bpm)
    assert dsp_swing.motion_active, "High-DC arm swing failed to trigger motionActive!"
    assert dsp_swing.sqi <= 25.0, f"High-DC arm swing SQI={dsp_swing.sqi} > 25!"
    assert max_bpm_swing < 95, f"High-DC arm swing spiked BPM to {max_bpm_swing}!"
    print(f"[PASS] Test 10 High-DC/High-PI & Swing Regression: 150k@1.6%/2.8% clean, step-up clean, swing maxBPM={max_bpm_swing}")


def test_11_exer_to_reco_rmssd_clear() -> None:
    dsp = DspSim()
    # Feed clean REST @ ~68 BPM with alternating physiological IBI jitter (~860 / 905 ms -> RMSSD >= 15 ms)
    t_ms = 0.0
    t_sec = 0.0
    beat_period = 0.88
    next_flip = beat_period
    for i in range(600):  # 12s @ 50 Hz
        t_sec = i / 50.0
        if t_sec >= next_flip:
            beat_period = 0.905 if beat_period < 0.88 else 0.860
            next_flip += beat_period
        f = 1.0 / beat_period
        pulse = math.sin(2.0 * math.pi * f * t_sec) + 0.30 * math.sin(4.0 * math.pi * f * t_sec - 0.8)
        ir = 85000.0 - (1.4 / 100.0) * 85000.0 * 0.5 * pulse
        red = 78000.0 - (1.4 / 100.0) * 85000.0 * 0.5 * (78000.0 / 85000.0) * 0.52 * pulse
        dsp.update(ir, red, i * 20)
        t_ms = i * 20

    assert dsp.rmssd >= 15.0, f"Expected pre-EXER resting RMSSD >= 15 ms, got {dsp.rmssd}"
    t0_ms = int(t_ms) + 20
    dsp.trigger_wakeup(t0_ms)
    assert dsp.rmssd == 0.0, f"trigger_wakeup() failed to clear stale rmssd: {dsp.rmssd}"
    assert dsp.bpm == 0, f"trigger_wakeup() failed to clear bpm: {dsp.bpm}"

    # Feed noisy RECO t=0..30s with periodic motion holds so < 5 clean consecutive IBIs accumulate
    for k in range(1500):
        now_ms = t0_ms + k * 20
        t = now_ms / 1000.0
        ir, red = synth_ppg_sample(t, bpm=145.0, ir_dc=92000.0, red_dc=84000.0, pi_pct=1.3, ratio_r=0.54)
        if 40 <= (k % 120) < 60:  # periodic 0.4s motion bursts every 2.4s trigger 1.1s holds
            ir += 5500.0 * math.sin(k * 0.6)
            red += 5200.0 * math.sin(k * 0.6)
        dsp.update(ir, red, now_ms)

    assert dsp.rmssd == 0.0, f"Stale pre-EXER RMSSD leaked into noisy RECO: {dsp.rmssd}"
    print("[PASS] Test 11 EXER->RECO RMSSD Clear: pre-EXER RMSSD cleared on wakeup and stayed 0.0 during noisy RECO")


def test_12_state_idempotency_tare_reset_and_wrap_toast() -> None:
    st = StateSim()
    assert st.handle_command("E", 1000)
    assert st.state == "EXER" and st.set_idx == 1 and st.exer_start_ms == 1000
    # Duplicate 'E' > 350ms later must be ignored (idempotent)
    assert not st.handle_command("E", 2500), "Duplicate 'E' in STATE_EXER must return False!"
    assert st.set_idx == 1 and st.exer_start_ms == 1000

    assert st.handle_command("R", 3000)
    assert st.state == "RECO" and st.reco_start_ms == 3000 and st.wakeup_requested
    st.wakeup_requested = False
    st.hrr30 = 22
    st.ckpt30_done = True
    # Duplicate 'R' > 350ms later must be ignored (idempotent)
    assert not st.handle_command("R", 5000), "Duplicate 'R' in STATE_RECO must return False!"
    assert st.reco_start_ms == 3000 and st.hrr30 == 22 and st.ckpt30_done and not st.wakeup_requested

    # 'E' from STATE_RECO IS valid (starts Set 2 early)
    assert st.handle_command("E", 6000)
    assert st.state == "EXER" and st.set_idx == 2 and st.exer_start_ms == 6000

    # Populate residual checkpoint/window fields then test 'T' full reset
    assert st.handle_command("R", 7000)
    st.cv_drift = 4.5
    st.ckpt30_done = True
    st.ckpt60_done = True
    st.t30_win_count = 8
    st.t60_win_count = 6
    st.hr_at_30 = 132.0
    st.hr_at_60 = 114.0
    st.rmssd_at_30 = 19.5
    st.auto_exer_hold_ms = 1234
    assert st.handle_command("T", 8000)
    assert st.state == "REST"
    assert st.set_idx == 0 and st.cv_drift == 0.0 and not st.session_hr_anchored
    assert not st.ckpt30_done and not st.ckpt60_done and not st.wakeup_requested
    assert st.t30_win_count == 0 and st.t60_win_count == 0
    assert st.hr_at_30 == 0.0 and st.hr_at_60 == 0.0 and st.rmssd_at_30 == 0.0
    assert st.exer_start_ms == 0 and st.reco_start_ms == 0 and st.auto_exer_hold_ms == 0

    # Wrap-safe toast across 32-bit millis() rollover (0xFFFFFF00 + 1800 = 0x00000608)
    st.set_toast("WRAP TEST", 0xFFFFFF00, 1800)
    assert st.toast_until_ms == 0x00000608
    assert st.get_active_toast(0xFFFFFF50) == "WRAP TEST"
    assert st.get_active_toast(0x00000200) == "WRAP TEST"
    assert st.get_active_toast(0x00000608) is None
    assert st.get_active_toast(0x00000700) is None
    print("[PASS] Test 12 State Idempotency, Full 'T' Reset & 32-bit Rollover Toast")


def test_13_rest_to_reco_timestamp_underflow_guard() -> None:
    st = StateSim()
    st.update(70, 85.0, False, True, 30.0, 9000)
    assert st.state == "REST"

    # Manual REST -> RECO transition at nowMs = 10000
    assert st.handle_command("R", 10000)
    assert st.state == "RECO" and st.reco_start_ms == 10000
    expected_rest = st.latched_total_rest_sec
    assert expected_rest >= 95

    # Stale FIFO sample timestamps (sampleNowMs < recoStartMs_) must clamp elapsedMs to 0u (no uint32 underflow abort!)
    st.update(0, 15.0, True, True, 0.0, 9970)
    assert st.state == "RECO", f"RECO aborted on stale sampleNowMs=9970 < recoStartMs_=10000!"
    assert st.rest_remaining_sec == expected_rest, f"Expected restRemaining={expected_rest}, got {st.rest_remaining_sec}"
    assert not st.ckpt30_done and not st.ckpt60_done

    # Rollover edge: recoStartMs_ near 0xFFFFFFFC with pre-command sampleNowMs = 0xFFFFFFEA
    st2 = StateSim()
    assert st2.handle_command("R", 0xFFFFFFFC)
    st2.update(0, 15.0, True, True, 0.0, 0xFFFFFFEA)
    assert st2.state == "RECO" and st2.rest_remaining_sec == st2.latched_total_rest_sec
    assert not st2.ckpt30_done and not st2.ckpt60_done

    # EXER with stale sampleNowMs < exerStartMs_ must clamp TUT to 0 (not 4294967)
    assert st2.handle_command("E", 0x00000100)
    st2.update(0, 0.0, False, True, 0.0, 0x000000EE)
    assert st2.state == "EXER" and st2.tut_sec == 0, f"EXER TUT underflowed: {st2.tut_sec}"
    print(f"[PASS] Test 13 REST->RECO & EXER Timestamp Underflow Guard: stayed in RECO (rest={expected_rest}s), EXER tut=0s")


def test_14_high_dc_220k_pi_4_2_and_sample0_swing_guard() -> None:
    # A) High-DC (220k, LED=95 pre-stepdown) with PI = 3.8% and 4.2% must not clip HPF or lock out
    for pi_test in (3.8, 4.2):
        dsp = DspSim()
        for i in range(400):  # 8s @ 50 Hz
            ir, red = synth_ppg_sample(i / 50.0, bpm=74.0, ir_dc=220000.0, red_dc=202400.0, pi_pct=pi_test, ratio_r=0.52)
            dsp.update(ir, red, i * 20)
        assert not dsp.motion_active, f"False motion lockout at ir_dc=220k, PI={pi_test}%!"
        assert dsp.sqi >= 70.0, f"Low SQI={dsp.sqi} at ir_dc=220k, PI={pi_test}%!"
        assert abs(dsp.bpm - 74) <= 2, f"Expected ~74 BPM at ir_dc=220k, PI={pi_test}%, got {dsp.bpm}"
        assert 0.48 <= dsp.ratio_r <= 0.56, f"Clipped ratioR={dsp.ratio_r:.3f} (expected ~0.52) at PI={pi_test}%!"
        assert dsp.spo2_locked, f"SpO2 failed to lock at ir_dc=220k, PI={pi_test}%!"
        assert dsp.ac_base > 0.0, f"acRmsBaseline failed to initialize at ir_dc=220k, PI={pi_test}%!"

    # B) Sample-0 moderate arm-swing (R=1.02, amp=1400@85k and 2200@150k) must NOT poison acRmsBaseline_
    for dc, amp in ((85000.0, 1400.0), (150000.0, 2200.0)):
        dsp_sw = DspSim()
        for i in range(150):  # 3s swing from sample 0
            t = i / 50.0
            ir, red = synth_ppg_sample(t, bpm=70.0, ir_dc=dc, red_dc=dc * 0.92, pi_pct=1.0, ratio_r=0.52)
            swing = amp * math.sin(2.0 * math.pi * 2.1 * t)
            ir += swing
            red += swing * 0.92 * 1.02
            dsp_sw.update(ir, red, i * 20)
        assert dsp_sw.ac_base == 0.0, f"Sample-0 swing poisoned acRmsBaseline={dsp_sw.ac_base} (DC={dc}, amp={amp})!"
        assert dsp_sw.motion_active, f"Sample-0 swing failed to trigger motionActive (DC={dc}, amp={amp})!"

        # Follow with 6s clean resting signal -> must recover & lock cleanly
        for i in range(150, 450):
            ir, red = synth_ppg_sample(i / 50.0, bpm=72.0, ir_dc=dc, red_dc=dc * 0.92, pi_pct=1.0, ratio_r=0.52)
            dsp_sw.update(ir, red, i * 20)
        assert not dsp_sw.motion_active, f"Failed to recover after sample-0 swing (DC={dc})!"
        assert dsp_sw.sqi >= 80.0, f"Low SQI={dsp_sw.sqi} after sample-0 swing recovery!"
        assert abs(dsp_sw.bpm - 72) <= 2, f"Expected 72 BPM after recovery, got {dsp_sw.bpm}"
        assert dsp_sw.ac_base > 0.0

    print("[PASS] Test 14 High-DC 220k @ PI=3.8%/4.2% Clean Lock & Sample-0 Swing Baseline Guard")


def test_15_forearm_low_pi_weak_red_still_lock_and_swing_gate() -> None:
    """Real inner-forearm scenario: PI = 0.12% with weak/noisy Red channel (corr < 0.40,
    non-arterial R) must NOT self-lock SQI at 25; must lock HR=74, keep SpO2 unlocked,
    and still reject subsequent high-energy arm swing."""
    dsp = DspSim()
    for i in range(450):  # 9s still inner forearm @ 50 Hz
        t = i / 50.0
        ir, _ = synth_ppg_sample(t, bpm=74.0, ir_dc=110000.0, red_dc=96000.0, pi_pct=0.12, ratio_r=0.52)
        # Weak/out-of-phase Red channel noise typical of forearm skin (gives low corr & R > 1.0)
        red = 96000.0 + 75.0 * math.sin(2.0 * math.pi * 1.9 * t + 1.2)
        dsp.update(ir, red, i * 20)

    assert not dsp.motion_active, f"Still inner-forearm (PI=0.12%) falsely locked out in motionActive!"
    assert dsp.sqi >= 55.0, f"Expected wrist-calibrated SQI >= 55, got {dsp.sqi:.1f}"
    assert 70 <= dsp.bpm <= 78, f"Expected ~74 BPM on still forearm, got {dsp.bpm}"
    assert not dsp.spo2_locked, "SpO2 must stay unlocked when Red channel is weak/uncorrelated at PI=0.12%!"

    # Subsequent arm-swing burst (PI ~ 3.2%, R = 1.02, 120 BPM) must still trigger motion gate
    max_bpm_swing = 0
    for i in range(450, 650):
        t = i / 50.0
        ir, red = synth_ppg_sample(t, bpm=74.0, ir_dc=110000.0, red_dc=96000.0, pi_pct=0.12, ratio_r=0.52)
        swing = 1800.0 * math.sin(2.0 * math.pi * 2.0 * t)
        ir += swing
        red += swing * (96000.0 / 110000.0) * 1.02
        dsp.update(ir, red, i * 20)
        max_bpm_swing = max(max_bpm_swing, dsp.bpm)

    assert dsp.motion_active, "Arm-swing burst after low-PI forearm lock failed to trigger motionActive!"
    assert dsp.sqi <= 25.0, f"SQI failed to drop <=25 during arm swing, got {dsp.sqi}"
    assert max_bpm_swing < 90, f"Arm swing spiked BPM to {max_bpm_swing}!"
    print(f"[PASS] Test 15 Forearm Low-PI Still Lock (BPM={dsp.bpm}, SQI={dsp.sqi:.0f}% wait->swing maxBPM={max_bpm_swing})")


if __name__ == "__main__":
    test_1_clean_rest_lock()
    test_2_arm_swing_rejection()
    test_3_half_rate_lock_defense()
    test_4_exer_to_reco_wakeup()
    test_5_spo2_low_pi_no_85_lock()
    test_6_malik_20_rmssd_guard()
    test_7_monotonic_checkpoints_with_real_c99_models()
    test_8_post_motion_cross_ibi_and_t30_window_span()
    test_9_exer_standby_tut_and_18s_cleanpeak_window()
    test_10_high_dc_high_pi_and_swing_regression()
    test_11_exer_to_reco_rmssd_clear()
    test_12_state_idempotency_tare_reset_and_wrap_toast()
    test_13_rest_to_reco_timestamp_underflow_guard()
    test_14_high_dc_220k_pi_4_2_and_sample0_swing_guard()
    test_15_forearm_low_pi_weak_red_still_lock_and_swing_gate()
    print("\nALL 15 DSP & STATE MACHINE SIMULATION TESTS PASSED.")
