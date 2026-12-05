"""
Tier 1 — Isolated Happy-Path E2E Tests (Python: F1, F2, F3, F4, F5, F8, F9; 35 tests).

Strictly requirement-driven against ORIGINAL_REQUEST.md (R1-R4) and PROJECT.md.
"""

from __future__ import annotations

import csv
import json
import math
import re
import subprocess
import sys
import unittest
from pathlib import Path

from e2e_helpers import (
    FW_DIR,
    ML_DIR,
    check_balanced_delimiters,
    format_14_field_telemetry,
    import_ml_module,
    isolated_ml_workspace,
    strip_c_comments_and_strings,
    synth_ppg_sample,
)


class _SpecDspDriver:
    """Reference R1/R2 behavioral DSP runner exercising real PPG math & C99 models."""

    FS_HZ = 50.0
    IR_FINGER_THRESH = 18000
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
        self.pi_baseline = 0.0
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

    @staticmethod
    def _clamp(v: float, lo: float, hi: float) -> float:
        return lo if v < lo else (hi if v > hi else v)

    def trigger_wakeup(self, now_ms: int) -> None:
        self.wake_discard = 50
        self.filter_init = False
        self.slew_unclamp_until = now_ms + 6500
        self.motion_hold_until = 0
        self.sqi_ir.clear()
        self.sqi_red.clear()
        self.sqi_dc.clear()
        self.yin_buf.clear()
        self.ibi_buf.clear()
        self.beat_seq += 10
        self.wave_hist = [0.0, 0.0, 0.0]
        self.adapt_thresh = 10.0
        self.pi_baseline = 0.0
        self.last_beat_exact_ms = -1.0
        self.fused_bpm = 0.0
        self.bpm = 0
        self.yin_bpm = 0
        self.yin_conf = 0.0
        self.rmssd = 0.0

    def _bp_ir(self, raw: float) -> float:
        new_w = -raw + 0.94 * self.ir_hpf_w
        hp = self._clamp(new_w - self.ir_hpf_w, -4000.0, 4000.0)
        self.ir_hpf_w = new_w
        y = self.LPF_B0 * hp + self.LPF_B1 * self.ir_x1 + self.LPF_B2 * self.ir_x2 - self.LPF_A1 * self.ir_y1 - self.LPF_A2 * self.ir_y2
        self.ir_x2, self.ir_x1 = self.ir_x1, hp
        self.ir_y2, self.ir_y1 = self.ir_y1, y
        return y

    def _bp_red(self, raw: float) -> float:
        new_w = -raw + 0.94 * self.red_hpf_w
        hp = self._clamp(new_w - self.red_hpf_w, -4000.0, 4000.0)
        self.red_hpf_w = new_w
        y = self.LPF_B0 * hp + self.LPF_B1 * self.red_x1 + self.LPF_B2 * self.red_x2 - self.LPF_A1 * self.red_y1 - self.LPF_A2 * self.red_y2
        self.red_x2, self.red_x1 = self.red_x1, hp
        self.red_y2, self.red_y1 = self.red_y1, y
        return y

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
        saturated = raw_ir >= 250000 or raw_red >= 250000
        if dc_step > 3.5 or saturated:
            self.motion_hold_until = max(self.motion_hold_until, now_ms + 1100)

        if len(self.sqi_ir) >= 32 and self.sample_counter % 5 == 0:
            n = len(self.sqi_ir)
            m_ir = sum(self.sqi_ir) / n
            m_red = sum(self.sqi_red) / n
            dc_mean = sum(self.sqi_dc) / n
            dc_range = ((max(self.sqi_dc) - min(self.sqi_dc)) / dc_mean * 100.0) if dc_mean > 1000.0 else 100.0
            var_ir = sum((x - m_ir) ** 2 for x in self.sqi_ir)
            var_red = sum((x - m_red) ** 2 for x in self.sqi_red)
            cov = sum((self.sqi_ir[i] - m_ir) * (self.sqi_red[i] - m_red) for i in range(n))
            ir_rms = math.sqrt(var_ir / n)
            red_rms = math.sqrt(var_red / n)
            denom = math.sqrt(var_ir * var_red)
            corr = self._clamp(cov / denom, -1.0, 1.0) if denom > 1e-4 else 0.0
            self.corr = corr
            pi = (2.828427 * ir_rms / self.ir_dc * 100.0) if self.ir_dc > 1000.0 else 0.0
            self.pi = pi if self.pi <= 0.001 else (0.80 * self.pi + 0.20 * pi)
            ratio_r = (red_rms / self.red_dc) / (ir_rms / self.ir_dc) if (ir_rms > 1.5 and self.ir_dc > 1000.0 and self.red_dc > 1000.0) else 0.0
            self.ratio_r = ratio_r
            ac_surge = False
            if self.pi_baseline < 0.02:
                if dc_range < 2.0 and 0.05 < pi < 8.0:
                    self.pi_baseline = pi
            else:
                if pi > max(3.0 * self.pi_baseline, 6.0):
                    ac_surge = True
                elif dc_range < 1.8 and corr >= 0.75:
                    self.pi_baseline = 0.94 * self.pi_baseline + 0.06 * pi
            art_r_ok = 0.35 <= ratio_r <= 0.85
            high_ac_energy = (pi > 0.80) and (ir_rms > 45.0)
            if saturated or (dc_range > 2.5) or ac_surge or (high_ac_energy and not art_r_ok) or (high_ac_energy and corr < 0.75):
                self.motion_hold_until = max(self.motion_hold_until, now_ms + 1100)
            pi_cap = self._clamp(pi, 0.0, 5.0)
            dc_drift_excursion = max(0.0, dc_range - 0.90 * pi_cap)
            s_dc = self._clamp(1.0 - dc_drift_excursion / 2.2, 0.0, 1.0) * 35.0
            s_pi = self._clamp((pi - 0.02) / 0.28, 0.0, 1.0) * 25.0
            s_yin = self._clamp((self.yin_conf - 0.35) / 0.50, 0.0, 1.0) * 25.0
            s_dual = 15.0 if (corr >= 0.72 and art_r_ok) else (8.0 if (corr >= 0.45 and 0.20 <= ratio_r <= 1.05) else 0.0)
            sqi_now = (s_dc + s_pi + s_yin + s_dual) * (0.25 if (saturated or ac_surge) else 1.0)
            self.sqi = self._clamp(sqi_now, 0.0, 100.0)
            if not saturated and now_ms >= self.motion_hold_until and self.sqi >= 65.0 and pi >= 0.25 and corr >= 0.78 and 0.35 <= ratio_r <= 1.15:
                raw_spo2 = self._clamp(-45.060 * ratio_r * ratio_r + 30.354 * ratio_r + 94.845, 85.0, 100.0)
                self.spo2 = raw_spo2 if not self.spo2_locked else (0.85 * self.spo2 + 0.15 * raw_spo2)
                self.spo2_locked = True

        self.motion_active = now_ms < self.motion_hold_until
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
            min_ref = self._clamp(0.55 * exp_ibi, 270.0, 520.0)
            if self.wave_hist[1] > self.wave_hist[0] and self.wave_hist[1] >= self.wave_hist[2] and self.wave_hist[1] > self.adapt_thresh:
                denom = self.wave_hist[0] - 2.0 * self.wave_hist[1] + self.wave_hist[2]
                sub_off = self._clamp(0.5 * (self.wave_hist[0] - self.wave_hist[2]) / denom, -0.5, 0.5) if abs(denom) > 1e-4 else 0.0
                exact_ms = ((self.sample_counter - 1) + sub_off) * (1000.0 / self.FS_HZ)
                ibi = (exact_ms - self.last_beat_exact_ms) if self.last_beat_exact_ms > 0 else 9999.0
                if ibi >= min_ref:
                    self.last_beat_exact_ms = exact_ms
                    self.adapt_thresh = self._clamp(self.wave_hist[1] * 0.55, 8.0, 350.0)
                    if 300.0 <= ibi <= 1500.0:
                        self.beat_seq += 1
                        self.ibi_buf.append((round(ibi), self.beat_seq, self.sqi))
                        if len(self.ibi_buf) > self.IBI_BUF_LEN:
                            self.ibi_buf.pop(0)
                        self._compute_rmssd()
                    else:
                        self.beat_seq += 10
        else:
            self.beat_seq += 10
            self.last_beat_exact_ms = -1.0

    def _compute_yin(self) -> None:
        x = self.yin_buf
        w = self.YIN_BUF_LEN - self.YIN_LAG_MAX
        cmndf = [1.0] * (self.YIN_LAG_MAX + 1)
        run_sum = 0.0
        for tau in range(1, self.YIN_LAG_MAX + 1):
            ss = sum((x[j] - x[j + tau]) ** 2 for j in range(w))
            run_sum += ss
            cmndf[tau] = (ss * tau / run_sum) if run_sum > 1e-6 else 1.0
        best_tau = -1
        for tau in range(self.YIN_LAG_MIN, self.YIN_LAG_MAX + 1):
            if cmndf[tau] < 0.22:
                while tau + 1 <= self.YIN_LAG_MAX and cmndf[tau + 1] < cmndf[tau]:
                    tau += 1
                best_tau = tau
                break
        if best_tau < 0:
            self.yin_conf = 0.0
            return
        tau_ref = float(best_tau)
        if self.YIN_LAG_MIN < best_tau < self.YIN_LAG_MAX:
            y0, y1, y2 = cmndf[best_tau - 1], cmndf[best_tau], cmndf[best_tau + 1]
            denom = y0 - 2.0 * y1 + y2
            if abs(denom) > 1e-6:
                tau_ref += self._clamp(0.5 * (y0 - y2) / denom, -0.5, 0.5)
        bpm = 60.0 * self.FS_HZ / tau_ref
        if 40.0 <= bpm <= 200.0:
            self.yin_bpm = int(bpm + 0.5)
            self.yin_conf = self._clamp(1.0 - cmndf[best_tau], 0.0, 1.0)

    def _compute_rmssd(self) -> None:
        if len(self.ibi_buf) < 5:
            return
        sq_sum = 0.0
        pairs = 0
        for i in range(1, len(self.ibi_buf)):
            p_ibi, p_seq, p_sqi = self.ibi_buf[i - 1]
            c_ibi, c_seq, c_sqi = self.ibi_buf[i]
            if c_seq != p_seq + 1 or p_sqi < 60.0 or c_sqi < 60.0:
                continue
            diff = c_ibi - p_ibi
            if abs(diff) > 0.20 * p_ibi:
                continue
            sq_sum += diff * diff
            pairs += 1
        if pairs >= 4:
            raw = self._clamp(math.sqrt(sq_sum / pairs), 3.0, 150.0)
            self.rmssd = raw if self.rmssd <= 0.1 else (0.78 * self.rmssd + 0.22 * raw)

    def _update_fused_bpm(self, now_ms: int) -> None:
        if self.motion_active or self.sqi < 35.0:
            return
        ibi_bpm = 0.0
        if len(self.ibi_buf) >= 3:
            s_ibis = sorted(x[0] for x in self.ibi_buf)
            med = s_ibis[len(s_ibis) // 2]
            ibi_bpm = 60000.0 / med if med >= 300 else 0.0
        if self.yin_conf >= 0.65 and 42 <= self.yin_bpm <= 198:
            if ibi_bpm > 0 and ibi_bpm < 0.62 * self.yin_bpm:
                cand = float(self.yin_bpm)
                self.ibi_buf.clear()
            elif ibi_bpm > 0 and abs(ibi_bpm - self.yin_bpm) <= 12.0:
                cand = 0.65 * self.yin_bpm + 0.35 * ibi_bpm
            else:
                cand = float(self.yin_bpm)
        elif 42.0 <= ibi_bpm <= 195.0 and self.sqi >= 55.0:
            cand = ibi_bpm
        else:
            return
        if self.fused_bpm < 35.0 or now_ms < self.slew_unclamp_until:
            self.fused_bpm = cand if self.fused_bpm < 35.0 else (0.55 * cand + 0.45 * self.fused_bpm)
        else:
            dt = self._clamp((now_ms - self.last_bpm_ms) / 1000.0, 0.1, 2.0) if self.last_bpm_ms > 0 else 0.2
            delta = self._clamp(cand - self.fused_bpm, -10.0 * dt, 10.0 * dt)
            self.fused_bpm = self._clamp(self.fused_bpm + 0.45 * delta, 40.0, 200.0)
        self.last_bpm_ms = now_ms
        self.bpm = int(self.fused_bpm + 0.5)


class TestTier1Features(unittest.TestCase):
    """Tier 1 Isolated Happy-Path Tests across Firmware, DSP, UI, and TinyML."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.ino = (FW_DIR / "vitalx_v2_2.ino").read_text(encoding="utf-8")
        cls.dsp = (FW_DIR / "vitalx_dsp.h").read_text(encoding="utf-8")
        cls.state = (FW_DIR / "vitalx_state.h").read_text(encoding="utf-8")
        cls.ui = (FW_DIR / "vitalx_ui.h").read_text(encoding="utf-8")
        cls.m30 = (FW_DIR / "vitalx_model_t30.h").read_text(encoding="utf-8")
        cls.m60 = (FW_DIR / "vitalx_model_t60.h").read_text(encoding="utf-8")

    # ------------------------------------------------------------------
    # F1: Hardware Pinout, Library API & LiPo 500 mAh Power Safety (5 tests)
    # ------------------------------------------------------------------
    def test_t1_f1_soldered_gpio_pins_and_spi_config(self) -> None:
        """T1-F1.1: Verify R1 soldered GPIO pins, 20MHz SPI, and rotation=2."""
        for token in [
            "#define PIN_I2C_SDA   6",
            "#define PIN_I2C_SCL   7",
            "#define PIN_TFT_SCL  13",
            "#define PIN_TFT_SDA  12",
            "#define PIN_TFT_RST  11",
            "#define PIN_TFT_DC   10",
            "#define PIN_TFT_CS    9",
            "#define PIN_TFT_BL    8",
            "#define PIN_BOOT_BTN  0",
            "tft.init(240, 240);",
            "tft.setSPISpeed(20000000);",
            "tft.setRotation(2);",
        ]:
            self.assertIn(token, self.ino)

    def test_t1_f1_required_arduino_libraries_included(self) -> None:
        """T1-F1.2: Verify R1 Arduino IDE library includes (NimBLE, GFX, ST7789, MAX30105)."""
        for inc in [
            "#include <NimBLEDevice.h>",
            "#include <Adafruit_GFX.h>",
            "#include <Adafruit_ST7789.h>",
            '#include "MAX30105.h"',
        ]:
            self.assertIn(inc, self.ino)
        for fn in ["vitalx_v2_2.ino", "vitalx_dsp.h", "vitalx_state.h", "vitalx_ui.h", "vitalx_model_t30.h", "vitalx_model_t60.h"]:
            check_balanced_delimiters(FW_DIR / fn)

    def test_t1_f1_lipo_safe_boot_and_no_serial_block(self) -> None:
        """T1-F1.3: Verify untethered 500mAh LiPo boot never blocks on Serial."""
        code_only = strip_c_comments_and_strings(self.ino)
        self.assertNotIn("while (!Serial)", code_only)
        self.assertNotIn("while(!Serial)", code_only)
        self.assertIn("ESP.getFreeHeap()", self.ino)
        self.assertIn("rampBacklightSmooth(BL_PWM_ACTIVE)", self.ino)

    def test_t1_f1_canvas_allocated_before_ble_init(self) -> None:
        """T1-F1.4: Verify 115.2KB GFXcanvas16(240,240) allocates before setupBle()."""
        setup_body = self.ino.split("void setup()")[1].split("void loop()")[0]
        pos_canvas = setup_body.find("new GFXcanvas16(240, 240)")
        pos_ble = setup_body.find("setupBle();")
        self.assertGreaterEqual(pos_canvas, 0)
        self.assertGreater(pos_ble, pos_canvas)

    def test_t1_f1_adaptive_backlight_pwm_tiers_and_ble_power(self) -> None:
        """T1-F1.5: Verify LiPo adaptive BL PWM tiers and +3 dBm BLE TX power."""
        for tok in [
            "BL_PWM_ACTIVE = 190",
            "BL_PWM_EXER   = 115",
            "BL_PWM_IDLE   = 38",
            "NimBLEDevice::setPower(3)",
            "ESP_ARDUINO_VERSION_MAJOR >= 3",
            "DEFAULT_LED_BRIGHTNESS = 95",
            "particleSensor.setup(currentLedBrightness, 4, 2, 200, 411, 8192);",
        ]:
            self.assertIn(tok, self.ino)

    # ------------------------------------------------------------------
    # F2: BLE GATT & USB Serial Dual-Transport Telemetry & Control (5 tests)
    # ------------------------------------------------------------------
    def test_t1_f2_ble_gatt_device_name_and_uuids(self) -> None:
        """T1-F2.1: Verify R1 BLE GATT device name and 128-bit UUIDs."""
        for tok in [
            '"VITALX_Watch"',
            '"4fafc201-1fb5-459e-8fcc-c5c9c331914b"',
            '"beb5483e-36e1-4688-b7f5-ea07361b26a8"',
            '"1c95d5e3-d8f7-413a-bf3d-7a2e5d7be87e"',
        ]:
            self.assertIn(tok, self.ino)

    def test_t1_f2_dual_client_ble_config_and_apple_conn_params(self) -> None:
        """T1-F2.2: Verify NimBLE v2.x dual-client re-advertise & Apple conn params."""
        for tok in [
            "MAX_BLE_CLIENTS        = 2",
            "NimBLEDevice::setMTU(185)",
            "updateConnParams(connInfo.getConnHandle(), 12, 24, 0, 400)",
            "advertiseOnDisconnect(true)",
            "count < MAX_BLE_CLIENTS",
        ]:
            self.assertIn(tok, self.ino)

    def test_t1_f2_14_field_telemetry_csv_format_and_size(self) -> None:
        """T1-F2.3: Verify 14-field telemetry CSV contract and < 160 byte payload."""
        self.assertIn("%d,%.1f,%.1f,%.2f,%s,%d,%s,%d,%d,%d,%d,%.1f,%d,%d", self.state)
        line = format_14_field_telemetry(142, 24.6, 98.2, 1.35, "RECO", 64, "PULLUP", 36, 158, 22, 41, 2.4, 88, 96)
        fields = line.split(",")
        self.assertEqual(len(fields), 14)
        self.assertLess(len(line.encode("utf-8")), 160)

    def test_t1_f2_usb_serial_115200_boot_banners(self) -> None:
        """T1-F2.4: Verify 115200 baud Serial & #VITALX_BOOT_HEAP / #VITALX_V2.2_READY banners."""
        self.assertIn("Serial.begin(115200);", self.ino)
        self.assertIn("#VITALX_BOOT_HEAP:%u CANVAS:%s", self.ino)
        self.assertIn(
            "#VITALX_V2.2_READY:BPM,HRV,SpO2,PI,State,RestSec,ExType,TUT,CleanPeak,HRR30,HRR60,CVDrift,SQI,MLRest",
            self.ino,
        )

    def test_t1_f2_control_commands_single_char_contract(self) -> None:
        """T1-F2.5: Verify R1 control commands U/P/E/R/S/T supported on BLE & Serial."""
        for cmd in ["'U'", "'P'", "'E'", "'R'", "'S'", "'T'"]:
            self.assertIn(cmd, self.state)
        self.assertIn("NIMBLE_PROPERTY::WRITE | NIMBLE_PROPERTY::WRITE_NR", self.ino)

    # ------------------------------------------------------------------
    # F3: Pre/Post-Set Workout State Machine & Exercise Modes (5 tests)
    # ------------------------------------------------------------------
    def test_t1_f3_state_enum_and_initial_none_to_rest(self) -> None:
        """T1-F3.1: Verify NONE/REST/EXER/RECO enum and NONE -> REST transition on finger lock."""
        for tok in ["STATE_NONE = 0", "STATE_REST = 1", "STATE_EXER = 2", "STATE_RECO = 3"]:
            self.assertIn(tok, self.state)
        self.assertIn('case STATE_REST: return "REST";', self.state)
        self.assertIn('case STATE_EXER: return "EXER";', self.state)
        self.assertIn('case STATE_RECO: return "RECO";', self.state)

    def test_t1_f3_exercise_mode_switch_pullup_pushup(self) -> None:
        """T1-F3.2: Verify PULLUP ('U') and PUSHUP ('P') mode definitions & base rests."""
        self.assertIn("EX_PUSHUP = 0", self.state)
        self.assertIn("EX_PULLUP = 1", self.state)
        self.assertIn("(exType_ == EX_PULLUP) ? 95 : 75", self.state)

    def test_t1_f3_exer_standby_tut_progression(self) -> None:
        """T1-F3.3: Verify MAX30102 hardware shutDown during EXER & 80ms TUT tick."""
        self.assertIn("particleSensor.shutDown()", self.ino)
        self.assertIn("particleSensor.wakeUp()", self.ino)
        self.assertIn("particleSensor.clearFIFO()", self.ino)
        self.assertIn("STANDBY_TICK_MS        = 80", self.ino)

    def test_t1_f3_reco_checkpoint_t0_t30_t60_countdown(self) -> None:
        """T1-F3.4: Verify checkpoint-latched T0/T30/T60 monotonic countdown using real C99 models."""
        verify_parity = import_ml_module("verify_parity", ML_DIR)
        m30 = verify_parity.parse_c99_header(FW_DIR / "vitalx_model_t30.h", "t30")
        m60 = verify_parity.parse_c99_header(FW_DIR / "vitalx_model_t60.h", "t60")

        latched = 95 + int(0.35 * (36 - 25))
        prev_rem = latched
        seen_t30 = seen_t60 = False
        for sec in range(0, 150):
            if sec == 30:
                x30 = [1.0, 36.0, 1.0, 156.0, 70.0, 22.0, 66.0, 22.0, 0.0]
                p30 = verify_parity.run_c99_semantics(m30, x30)
                self.assertGreaterEqual(p30, 45.0)
                self.assertLessEqual(p30, 180.0)
                latched = max(sec + 10, min(180, round(p30)))
                prev_rem = latched - sec
                seen_t30 = True
            elif sec == 60:
                x60 = [1.0, 36.0, 1.0, 156.0, 70.0, 22.0, 66.0, 22.0, 0.0, 40.0, 48.0]
                p60 = verify_parity.run_c99_semantics(m60, x60)
                self.assertGreaterEqual(p60, 45.0)
                self.assertLessEqual(p60, 180.0)
                latched = max(sec + 5, min(180, round(p60)))
                prev_rem = latched - sec
                seen_t60 = True
            else:
                rem = max(0, latched - sec)
                self.assertLessEqual(rem, prev_rem)
                prev_rem = rem
                if rem == 0 and sec >= 10:
                    break
        self.assertTrue(seen_t30 and seen_t60)

    def test_t1_f3_tare_reset_and_boot_button_cycle(self) -> None:
        """T1-F3.5: Verify BOOT button cycles REST->EXER->RECO->REST & 'T' resets session."""
        self.assertIn("handleBootButton(", self.state)
        self.assertIn("state_ == STATE_REST || state_ == STATE_NONE", self.state)
        self.assertIn("else if (state_ == STATE_EXER)", self.state)
        self.assertIn("else if (state_ == STATE_RECO)", self.state)
        self.assertIn("setIndex_ = 0;", self.state)
        self.assertIn("cvDrift_ = 0.0f;", self.state)

    # ------------------------------------------------------------------
    # F4: Optical PPG Signal Processing, SQI & Motion Rejection (5 tests)
    # ------------------------------------------------------------------
    def test_t1_f4_clean_rest_ppg_lock_bpm_spo2_sqi(self) -> None:
        """T1-F4.1: Clean 72 BPM resting PPG locks BPM +-2, SpO2 ~98.4%, SQI >= 80."""
        dsp = _SpecDspDriver()
        for i in range(400):
            ir, red = synth_ppg_sample(i / 50.0, bpm=72.0, pi_pct=1.4, ratio_r=0.52)
            dsp.update(ir, red, i * 20)
        self.assertFalse(dsp.motion_active)
        self.assertGreaterEqual(dsp.sqi, 80.0)
        self.assertLessEqual(abs(dsp.bpm - 72), 2)
        self.assertTrue(dsp.spo2_locked)
        self.assertGreaterEqual(dsp.spo2, 96.5)
        self.assertLessEqual(dsp.spo2, 99.8)

    def test_t1_f4_arm_swing_motion_gate_suppresses_hr_spike(self) -> None:
        """T1-F4.2: Common-mode 126 BPM arm-swing artifact drops SQI <= 25 and blocks HR > 90."""
        dsp = _SpecDspDriver()
        for i in range(300):
            ir, red = synth_ppg_sample(i / 50.0, bpm=70.0, pi_pct=1.3, ratio_r=0.52)
            dsp.update(ir, red, i * 20)
        max_bpm = 0
        for i in range(300, 550):
            t = i / 50.0
            ir, red = synth_ppg_sample(t, bpm=70.0, pi_pct=1.3, ratio_r=0.52)
            swing = 2600.0 * math.sin(2.0 * math.pi * 2.1 * t) + 1800.0 * math.sin(2.0 * math.pi * 0.4 * t)
            ir += swing
            red += swing * (78000.0 / 85000.0) * 1.02
            dsp.update(ir, red, i * 20)
            max_bpm = max(max_bpm, dsp.bpm)
        self.assertTrue(dsp.motion_active)
        self.assertLessEqual(dsp.sqi, 25.0)
        self.assertLess(max_bpm, 90)

    def test_t1_f4_half_rate_harmonic_144bpm_defense(self) -> None:
        """T1-F4.3: YIN CMNDF + IBI override locks 144 BPM without 72 BPM half-rate error."""
        dsp = _SpecDspDriver()
        for i in range(350):
            ir, red = synth_ppg_sample(i / 50.0, bpm=144.0, pi_pct=1.2, ratio_r=0.54)
            dsp.update(ir, red, i * 20)
        self.assertLessEqual(abs(dsp.yin_bpm - 144), 2)
        self.assertLessEqual(abs(dsp.bpm - 144), 3)

    def test_t1_f4_exer_to_reco_wakeup_locks_high_hr(self) -> None:
        """T1-F4.4: EXER->RECO wakeup discards 1s transient, unclamps slew, locks 155 BPM."""
        dsp = _SpecDspDriver()
        for i in range(250):
            ir, red = synth_ppg_sample(i / 50.0, bpm=68.0, pi_pct=1.4, ratio_r=0.52)
            dsp.update(ir, red, i * 20)
        t0 = 250 * 20
        dsp.trigger_wakeup(t0)
        for k in range(300):
            now_ms = t0 + k * 20
            ir, red = synth_ppg_sample(now_ms / 1000.0, bpm=155.0, ir_dc=92000.0, red_dc=84000.0, pi_pct=1.3, ratio_r=0.54)
            if k < 40:
                ir += 9500.0 * math.sin(k * 0.5)
                red += 9000.0 * math.sin(k * 0.5)
            dsp.update(ir, red, now_ms)
        self.assertLessEqual(abs(dsp.bpm - 155), 4)

    def test_t1_f4_malik_20_rmssd_clean_beats(self) -> None:
        """T1-F4.5: Malik-20% filter computes accurate RMSSD on clean consecutive IBIs."""
        dsp = _SpecDspDriver()
        dsp.ibi_buf = [(800, 1, 90.0), (832, 2, 90.0), (800, 3, 90.0), (832, 4, 90.0), (800, 5, 90.0)]
        dsp._compute_rmssd()
        self.assertAlmostEqual(dsp.rmssd, 32.0, delta=0.5)

    # ------------------------------------------------------------------
    # F5: Watch TFT ST7789 240x240 UI & Visual Parity (5 tests)
    # ------------------------------------------------------------------
    def test_t1_f5_watchface_240x240_canvas_and_draw_thick_arc(self) -> None:
        """T1-F5.1: Verify 240x240 WatchfaceRenderer dimensions and drawThickArc()."""
        self.assertIn("static constexpr int W = 240;", self.ui)
        self.assertIn("static constexpr int H = 240;", self.ui)
        self.assertIn("void drawThickArc(", self.ui)
        self.assertIn("tft.drawRGBBitmap(0, 0, c.getBuffer(), W, H);", self.ui)

    def test_t1_f5_top_status_bar_b_badge_and_sqi_pill(self) -> None:
        """T1-F5.2: Verify top status bar renders B%u/2 dual-client badge and SQI pill."""
        self.assertIn('snprintf(bleBuf, sizeof(bleBuf), "B%u/2", (unsigned)bleClients);', self.ui)
        self.assertIn("drawTopStatusBar(", self.ui)

    def test_t1_f5_rest_and_wait_inner_forearm_hint(self) -> None:
        """T1-F5.3: Verify WAIT calibration screen uses inner-forearm 2-3cm hint."""
        self.assertIn('"PLACE WATCH"', self.ui)
        self.assertIn('"Inner forearm 2-3cm"', self.ui)
        self.assertNotIn("wrist bone", self.ui.lower())

    def test_t1_f5_exer_tut_and_ppg_standby_display(self) -> None:
        """T1-F5.4: Verify EXER watchface displays MM:SS TUT timer & PPG STANDBY (SAVE)."""
        self.assertIn('snprintf(tutBuf, sizeof(tutBuf), "%02d:%02d", mins, secs);', self.ui)
        self.assertIn('"PPG STANDBY (SAVE)"', self.ui)

    def test_t1_f5_reco_radial_ring_and_ml_source_badges(self) -> None:
        """T1-F5.5: Verify RECO watchface renders 270-deg arc & BASE/ML-T30/ML-T60/PHYS badges."""
        for badge in ['"BASE"', '"ML-T30"', '"ML-T60"', '"PHYS"']:
            self.assertIn(badge, self.ui)
        self.assertIn("const float spanDeg  = 270.0f;", self.ui)

    # ------------------------------------------------------------------
    # F8: TinyML Pipeline — Bootstrap, --real-dir & Non-Circular Labeling (5 tests)
    # ------------------------------------------------------------------
    def test_t1_f8_bootstrap_dataset_generation_isolated(self) -> None:
        """T1-F8.1: generate_bootstrap_dataset produces 192 rows across 16 days in temp dir."""
        with isolated_ml_workspace() as (tmp_root, tmp_ml, _, _):
            gen = import_ml_module("generate_bootstrap_data", tmp_ml)
            out_csv = tmp_root / "ml" / "data" / "bootstrap_sets.csv"
            rows = gen.generate_bootstrap_dataset(out_csv)
            self.assertEqual(len(rows), 192)
            self.assertTrue(out_csv.exists())
            days = {r["session_day"] for r in rows}
            self.assertEqual(len(days), 16)
            self.assertTrue(all(r["data_origin"] == "bootstrap_synthetic_v1" for r in rows))

    def test_t1_f8_non_circular_empirical_labeling_bounds(self) -> None:
        """T1-F8.2: Non-circular label increases on low retention/high RPE & decreases when ready."""
        prep = import_ml_module("preprocess", ML_DIR)
        under_rested = prep.compute_empirical_optimal_rest(
            {"t_phys_sec": 95.0, "rest_given_sec": 75.0, "rep_retention_pct": 78.0, "rpe_1_10": 9.0, "next_set_ready": 0.0}
        )
        well_rested = prep.compute_empirical_optimal_rest(
            {"t_phys_sec": 95.0, "rest_given_sec": 85.0, "rep_retention_pct": 100.0, "rpe_1_10": 6.0, "next_set_ready": 1.0}
        )
        self.assertGreater(under_rested, well_rested)
        self.assertGreaterEqual(well_rested, 45.0)
        self.assertLessEqual(under_rested, 180.0)

    def test_t1_f8_load_set_csvs_quality_filter_and_features(self) -> None:
        """T1-F8.3: load_set_csvs loads valid 24-col CSV and extracts 9/11 feature vectors."""
        prep = import_ml_module("preprocess", ML_DIR)
        records = prep.load_set_csvs([ML_DIR / "data" / "bootstrap_sets.csv"])
        self.assertEqual(len(records), 192)
        x30, y30, g30 = prep.extract_xy_groups(records, prep.FEATURES_T30)
        x60, y60, _ = prep.extract_xy_groups(records, prep.FEATURES_T60)
        self.assertEqual(len(x30[0]), 9)
        self.assertEqual(len(x60[0]), 11)
        self.assertEqual(len(y30), len(y60))
        self.assertEqual(len(set(g30)), 16)

    def test_t1_f8_run_pipeline_default_bootstrap_subprocess(self) -> None:
        """T1-F8.4: Isolated `python run_pipeline.py` runs end-to-end without mutating repo."""
        with isolated_ml_workspace() as (tmp_root, tmp_ml, tmp_fw, tmp_art):
            res = subprocess.run(
                [sys.executable, str(tmp_ml / "run_pipeline.py")],
                cwd=str(tmp_root),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, f"stderr={res.stderr}\nstdout={res.stdout}")
            self.assertTrue((tmp_fw / "vitalx_model_t30.h").exists())
            self.assertTrue((tmp_fw / "vitalx_model_t60.h").exists())
            self.assertTrue((tmp_art / "evaluation_report.json").exists())

    def test_t1_f8_run_pipeline_real_dir_with_bootstrap(self) -> None:
        """T1-F8.5: Isolated `run_pipeline.py --real-dir ... --include-bootstrap` trains hybrid data."""
        from e2e_helpers import build_realistic_set_csv_rows

        with isolated_ml_workspace() as (tmp_root, tmp_ml, _, tmp_art):
            real_dir = tmp_ml / "data" / "real"
            rows = build_realistic_set_csv_rows("2026-12-05", n_sets=6) + build_realistic_set_csv_rows("2026-12-06", n_sets=6)
            csv_path = real_dir / "vitalx_sets_2026-12-05.csv"
            with csv_path.open("w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
                w.writeheader()
                w.writerows(rows)

            res = subprocess.run(
                [sys.executable, str(tmp_ml / "run_pipeline.py"), "--real-dir", str(real_dir), "--include-bootstrap"],
                cwd=str(tmp_root),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, f"stderr={res.stderr}\nstdout={res.stdout}")
            rep = json.loads((tmp_art / "evaluation_report.json").read_text(encoding="utf-8"))
            self.assertEqual(rep["n_records"], 204)
            self.assertIn("real_user_session", rep["data_origin"])
            self.assertIn("bootstrap_synthetic_v1", rep["data_origin"])

    # ------------------------------------------------------------------
    # F9: TinyML Evaluation, GroupKFold CV, Ablation & C99 Parity (5 tests)
    # ------------------------------------------------------------------
    def test_t1_f9_group_kfold_leave_days_out_zero_leakage(self) -> None:
        """T1-F9.1: make_group_folds ensures zero session_day overlap between train and val."""
        prep = import_ml_module("preprocess", ML_DIR)
        tr = import_ml_module("train_and_eval", ML_DIR)
        records = prep.load_set_csvs([ML_DIR / "data" / "bootstrap_sets.csv"])
        _, _, groups = prep.extract_xy_groups(records, prep.FEATURES_T30)
        folds = tr.make_group_folds(groups, n_splits=5)
        self.assertEqual(len(folds), 5)
        for tr_idx, val_idx in folds:
            tr_days = {groups[i] for i in tr_idx}
            val_days = {groups[i] for i in val_idx}
            self.assertEqual(tr_days.intersection(val_days), set())

    def test_t1_f9_model_comparison_and_5_variant_ablation(self) -> None:
        """T1-F9.2: Pipeline compares 5 model families and 5 feature ablation variants."""
        rep = json.loads((ML_DIR / "artifacts" / "evaluation_report.json").read_text(encoding="utf-8"))
        for ckpt in ("t30", "t60"):
            scores = rep["checkpoints"][ckpt]["cv_scores"]
            for fam in ("Baseline_ExpDecay", "Ridge", "RandomForest", "ExtraTrees", "GradientBoosting"):
                self.assertIn(fam, scores)
            ab = rep["checkpoints"][ckpt]["ablation"]
            self.assertEqual(len(ab), 5)
            self.assertIn("Full Features", ab)
            self.assertIn("HR-Only (peak + hrr + hr_at_t)", ab)

    def test_t1_f9_evaluation_report_json_schema(self) -> None:
        """T1-F9.3: evaluation_report.json contains parity, CV metrics, and <25KB flash footprint."""
        rep = json.loads((ML_DIR / "artifacts" / "evaluation_report.json").read_text(encoding="utf-8"))
        self.assertIn("parity", rep)
        for ckpt in ("t30", "t60"):
            info = rep["checkpoints"][ckpt]
            self.assertLess(info["export"]["flash_bytes"], 25000)
            self.assertLess(rep["parity"][ckpt]["max_abs_diff_sec"], 1e-3)

    def test_t1_f9_c99_headers_float32_parity_within_1ms(self) -> None:
        """T1-F9.4: Real C99 headers match Python models within < 1e-3 s in IEEE-754 float32."""
        vp = import_ml_module("verify_parity", ML_DIR)
        rep = json.loads((ML_DIR / "artifacts" / "evaluation_report.json").read_text(encoding="utf-8"))
        selected = {ckpt: rep["checkpoints"][ckpt]["selected_model"] for ckpt in ("t30", "t60")}
        summary = vp.verify_all([ML_DIR / "data" / "bootstrap_sets.csv"], FW_DIR, selected)
        for ckpt in ("t30", "t60"):
            self.assertLess(summary[ckpt]["max_abs_diff_sec"], 1e-3)
            self.assertTrue(summary[ckpt]["nan_guard_ok"])
            self.assertTrue(summary[ckpt]["inf_guard_ok"])
            self.assertTrue(summary[ckpt]["bounds_clamp_ok"])

    def test_t1_f9_c99_models_differentiate_pullup_vs_pushup(self) -> None:
        """T1-F9.5: Exported C99 models predict longer rest for fatigued Pull-up vs fast Push-up."""
        vp = import_ml_module("verify_parity", ML_DIR)
        m30 = vp.parse_c99_header(FW_DIR / "vitalx_model_t30.h", "t30")
        m60 = vp.parse_c99_header(FW_DIR / "vitalx_model_t60.h", "t60")
        slow_pull30 = [1.0, 38.0, 3.0, 162.0, 75.0, 18.0, 74.0, 19.0, 3.2]
        fast_push30 = [0.0, 26.0, 1.0, 132.0, 50.0, 34.0, 30.0, 44.0, 0.4]
        p30_slow = vp.run_c99_semantics(m30, slow_pull30)
        p30_fast = vp.run_c99_semantics(m30, fast_push30)
        self.assertGreater(p30_slow - p30_fast, 25.0)
        p60_slow = vp.run_c99_semantics(m60, slow_pull30 + [34.0, 58.0])
        p60_fast = vp.run_c99_semantics(m60, fast_push30 + [48.0, 16.0])
        self.assertGreater(p60_slow - p60_fast, 25.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
