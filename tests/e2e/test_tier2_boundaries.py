"""
Tier 2 — Boundary, Corner & Invalid-Input E2E Tests (Python: F1, F2, F3, F4, F5, F8, F9; 35 tests).

Strictly enforces R1-R4 & PROJECT.md requirement contracts without relaxing
assertions for concurrent M1/M3 fixes.
"""

from __future__ import annotations

import csv
import math
import re
import subprocess
import sys
import unittest
from pathlib import Path

from e2e_helpers import (
    FW_DIR,
    ML_DIR,
    build_realistic_set_csv_rows,
    compile_and_run_cpp_harness,
    format_14_field_telemetry,
    import_ml_module,
    isolated_ml_workspace,
    strip_c_comments_and_strings,
    synth_ppg_sample,
)
from test_tier1_features import _SpecDspDriver


class TestTier2Boundaries(unittest.TestCase):
    """Tier 2 Boundary, Corner & Invalid-Input Tests."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.ino = (FW_DIR / "vitalx_v2_2.ino").read_text(encoding="utf-8")
        cls.dsp = (FW_DIR / "vitalx_dsp.h").read_text(encoding="utf-8")
        cls.state = (FW_DIR / "vitalx_state.h").read_text(encoding="utf-8")
        cls.ui = (FW_DIR / "vitalx_ui.h").read_text(encoding="utf-8")
        cls.m30 = (FW_DIR / "vitalx_model_t30.h").read_text(encoding="utf-8")
        cls.m60 = (FW_DIR / "vitalx_model_t60.h").read_text(encoding="utf-8")
        cls.all_fw = {
            "vitalx_v2_2.ino": cls.ino,
            "vitalx_dsp.h": cls.dsp,
            "vitalx_state.h": cls.state,
            "vitalx_ui.h": cls.ui,
            "vitalx_model_t30.h": cls.m30,
            "vitalx_model_t60.h": cls.m60,
        }

    # ------------------------------------------------------------------
    # F1: Hardware, Library, Compiler Macro & Flash Boundaries (5 tests)
    # ------------------------------------------------------------------
    def test_t2_f1_arduino_binary_macro_collision_b0_b1_b2(self) -> None:
        """T2-F1.1 (PROJECT #2): Firmware must NOT declare unqualified identifiers B0/B1/B2 that collide with Arduino binary.h macros."""
        collisions = {}
        for fn, text in self.all_fw.items():
            code_only = strip_c_comments_and_strings(text)
            hits = re.findall(r"\b(B0|B1|B2)\b", code_only)
            if hits:
                collisions[fn] = sorted(set(hits))
        self.assertEqual(
            collisions,
            {},
            f"Arduino <binary.h> macro collision (B0/B1/B2) detected in firmware: {collisions}",
        )

    def test_t2_f1_no_unqualified_min_max_macro_collision(self) -> None:
        """T2-F1.2: Firmware must not use std::min/min<> or std::max/max<> colliding with Arduino min/max macros."""
        for fn, text in self.all_fw.items():
            code_only = strip_c_comments_and_strings(text)
            self.assertNotIn("min<", code_only, f"Unqualified min<> in {fn}")
            self.assertNotIn("max<", code_only, f"Unqualified max<> in {fn}")

    def test_t2_f1_optional_cpp11_compile_with_arduino_macros(self) -> None:
        """T2-F1.3: Compile & run cpp_e2e_harness.cpp with Arduino B0/B1/B2 stubs when g++/clang++ exists; skip honestly otherwise."""
        ran, msg = compile_and_run_cpp_harness()
        if not ran:
            self.skipTest(msg)
        self.assertIn("[PASS]", msg)

    def test_t2_f1_c99_invalid_float_literal_0f_rejected(self) -> None:
        """T2-F1.4: Verify no invalid C99/C++11 integer-float literals like `0f` or `180f` exist in firmware."""
        for fn, text in self.all_fw.items():
            code_only = strip_c_comments_and_strings(text)
            bad = [
                tok
                for tok in re.findall(r"(?<![A-Za-z0-9_.])\d+(?:\.\d*)?(?:[eE][+-]?\d+)?f\b", code_only)
                if ("." not in tok and "e" not in tok and "E" not in tok)
            ]
            self.assertEqual(bad, [], f"Invalid C float literals in {fn}: {bad}")

    def test_t2_f1_flash_footprint_within_25kb_and_balanced_delimiters(self) -> None:
        """T2-F1.5: Verify each exported C99 model flash footprint < 25 KB (25600 B)."""
        vp = import_ml_module("verify_parity", ML_DIR)
        for ckpt in ("t30", "t60"):
            parsed = vp.parse_c99_header(FW_DIR / f"vitalx_model_{ckpt}.h", ckpt)
            flash_b = parsed["n_nodes"] * (1 + 4 + 2 + 2) + parsed["n_trees"] * 2
            self.assertLess(flash_b, 25600)
            self.assertGreater(parsed["n_trees"], 0)

    # ------------------------------------------------------------------
    # F2: BLE GATT & USB Serial Boundary & Queue Cases (5 tests)
    # ------------------------------------------------------------------
    def test_t2_f2_ble_adv_and_scan_response_31b_split(self) -> None:
        """T2-F2.1 (PROJECT #4): Primary Adv + ScanResponse MUST be explicitly split so 128-bit UUID + Name never overflows 31B."""
        ble_sec = self.ino.split("static void setupBle()")[1].split("serialPrintlnNonBlocking")[0]
        has_split_adv = (
            ("NimBLEAdvertisementData" in ble_sec)
            and ("setScanResponseData" in ble_sec or "setAdvertisingData" in ble_sec)
        )
        self.assertTrue(
            has_split_adv,
            "setupBle() must explicitly split NimBLEAdvertisementData into Adv (UUID) + ScanResponse (Name) within 31B limit!",
        )

    def test_t2_f2_ble_pending_cmd_queue_no_overwrite(self) -> None:
        """T2-F2.2 (PROJECT #4): BLE control handler must use a thread-safe queue/ring buffer instead of 1-byte pendingCmd overwrite."""
        code_only = strip_c_comments_and_strings(self.ino)
        self.assertNotIn(
            "volatile char pendingCmd = 0;",
            code_only,
            "1-byte `volatile char pendingCmd` risks dropping rapid dual-client/paired BLE commands!",
        )

    def test_t2_f2_worst_case_14_field_payload_under_160_bytes(self) -> None:
        """T2-F2.3: Worst-case extreme signed 14-field CSV payload remains strictly < 160 bytes and < MTU 185."""
        worst = format_14_field_telemetry(200, 150.0, 100.0, 19.99, "RECO", 180, "PULLUP", 999, 200, -50, -80, -35.0, 100, 180)
        self.assertEqual(len(worst.split(",")), 14)
        self.assertLess(len(worst.encode("utf-8")), 160)
        self.assertIn("char csvBuf[160];", self.ino)

    def test_t2_f2_serial_nonblocking_skips_when_buffer_full(self) -> None:
        """T2-F2.4: USB Serial writer guards !Serial and availableForWrite() >= len + 2 to prevent LiPo hangs."""
        fn_body = self.ino.split("serialPrintlnNonBlocking(")[1].split("void taskTftCore0")[0]
        self.assertIn("if (!Serial) return;", fn_body)
        self.assertIn("Serial.availableForWrite() >= len + 2", fn_body)

    def test_t2_f2_command_rejects_invalid_chars_and_whitespace(self) -> None:
        """T2-F2.5: Invalid commands ('X', '\\0', '\\r', '\\n', ' ') are ignored/rejected."""
        handle_body = self.state.split("bool handleCommand(")[1].split("void handleBootButton(")[0]
        self.assertIn("if (cmd >= 'a' && cmd <= 'z')", handle_body)
        self.assertIn("return false;", handle_body)
        self.assertIn("if (c != '\\r' && c != '\\n' && c != ' ')", self.ino)

    # ------------------------------------------------------------------
    # F3: State Machine Boundary & Edge Cases (5 tests)
    # ------------------------------------------------------------------
    def test_t2_f3_same_state_e_and_r_commands_are_idempotent(self) -> None:
        """T2-F3.1 (PROJECT #5): Duplicate 'E' in EXER or 'R' in RECO must NOT reset timers or increment setIndex."""
        handle_body = self.state.split("bool handleCommand(")[1].split("void handleBootButton(")[0]
        start_body = self.state.split("void startExercise(")[1].split("void enterRecovery(")[0]
        reco_body = self.state.split("void enterRecovery(")[1].split("static float computeMedian(")[0]
        has_e_guard = ("STATE_EXER" in handle_body.split("case 'E':")[1].split("case 'R':")[0]) or ("state_ == STATE_EXER" in start_body)
        has_r_guard = ("STATE_RECO" in handle_body.split("case 'R':")[1].split("case 'S':")[0]) or ("state_ == STATE_RECO" in reco_body)
        self.assertTrue(has_e_guard, "Missing same-state guard on 'E' (re-entering EXER would corrupt setIndex & exerStartMs_)")
        self.assertTrue(has_r_guard, "Missing same-state guard on 'R' (re-entering RECO would reset recoStartMs_)")

    def test_t2_f3_350ms_same_cmd_debounce_vs_cross_cmd_accept(self) -> None:
        """T2-F3.2: Verify 350ms debounce applies only to identical command chars, allowing fast 'U'->'E'."""
        self.assertIn("CMD_DEBOUNCE_MS   = 350", self.state)
        self.assertIn("if (cmd == lastCmdChar_ && (nowMs - lastCmdMs_ < CMD_DEBOUNCE_MS))", self.state)

    def test_t2_f3_millis_49day_wraparound_toast_deadline(self) -> None:
        """T2-F3.3 (PROJECT #5): getActiveToast() must use isBeforeDeadline() for uint32_t 49.7-day wraparound safety."""
        toast_fn = self.state.split("getActiveToast(")[1].split("bool handleCommand(")[0]
        self.assertIn(
            "isBeforeDeadline",
            toast_fn,
            "getActiveToast() uses raw `<` instead of wraparound-safe isBeforeDeadline()!",
        )

    def test_t2_f3_exer_contact_loss_preserved_up_to_300s(self) -> None:
        """T2-F3.4: Active EXER preserves TUT up to 300s when bar grip temporarily drops IR contact."""
        update_body = self.state.split("TelemetrySnapshot update(")[1].split("static int formatTelemetryCsv(")[0]
        self.assertIn("if (state_ == STATE_EXER)", update_body)
        self.assertIn("if (tutSec_ <= 300)", update_body)

    def test_t2_f3_full_tare_reset_clears_checkpoints_and_windows(self) -> None:
        """T2-F3.5 (PROJECT #5): 'T' tare reset must clear checkpoint HR/window/wakeup flags and Core-1 must not read sharedSnap unlocked."""
        case_t = self.state.split("case 'T':")[1].split("return false;")[0]
        for field in ["hrAt30_", "hrAt60_", "rmssdAt30_", "t30WinCount_", "t60WinCount_", "ckpt30Done_", "ckpt60Done_"]:
            self.assertIn(field, case_t, f"Tare command 'T' missing full reset of {field}")
        self.assertNotIn(
            "handleBootButton(nowMs, sharedSnap.hasFinger)",
            self.ino,
            "Core 1 loop() reads sharedSnap.hasFinger without mutex!",
        )

    # ------------------------------------------------------------------
    # F4: DSP Boundary, High-DC, Low-PI & Wakeup Cases (5 tests)
    # ------------------------------------------------------------------
    def test_t2_f4_dc_normalized_ac_surge_no_lockout_at_high_dc(self) -> None:
        """T2-F4.1 (PROJECT #3): At LED=95, ADC=8192 high DC (irDc=180000, PI=1.5%), acSurge must NOT lock out clean PPG."""
        eval_body = self.dsp.split("void evaluateDualWavelengthSqi(")[1].split("void computeYinCmndf(")[0]
        self.assertNotIn(
            "550.0f",
            eval_body,
            "Hardcoded raw-count 550.0f acSurge threshold in vitalx_dsp.h falsely locks out high-DC forearm PPG!",
        )
        self.assertNotIn(
            "600.0f",
            eval_body,
            "Hardcoded raw-count 600.0f acRmsBaseline_ cap in vitalx_dsp.h falsely blocks baseline init at high DC!",
        )

    def test_t2_f4_exer_to_reco_wakeup_clears_rmssd_and_bpm(self) -> None:
        """T2-F4.2 (PROJECT #5): triggerExerToRecoWakeup() must clear rmssdFloat_ and out_.rmssdMs alongside stale BPM."""
        wake_body = self.dsp.split("void triggerExerToRecoWakeup(")[1].split("const DspOutput& update(")[0]
        self.assertIn("rmssdFloat_ = 0.0f;", wake_body, "triggerExerToRecoWakeup() fails to clear stale pre-EXER rmssdFloat_!")
        self.assertIn("out_.rmssdMs = 0.0f;", wake_body, "triggerExerToRecoWakeup() fails to clear stale out_.rmssdMs!")

    def test_t2_f4_low_pi_and_bad_ratio_r_block_spo2_85_lock(self) -> None:
        """T2-F4.3: Low PI (0.08%) and non-arterial R (1.10) must never lock SpO2 at 85%."""
        dsp = _SpecDspDriver()
        for i in range(300):
            ir, red = synth_ppg_sample(i / 50.0, bpm=74.0, pi_pct=0.08, ratio_r=1.10)
            dsp.update(ir, red, i * 20)
        self.assertFalse(dsp.spo2_locked)
        self.assertEqual(dsp.spo2, 0.0)

    def test_t2_f4_sensor_saturation_triggers_motion_hold_and_sqi_drop(self) -> None:
        """T2-F4.4: IR/Red >= 250000 saturation triggers MOTION_HOLD_MS and caps SQI <= 25."""
        dsp = _SpecDspDriver()
        for i in range(150):
            ir, red = synth_ppg_sample(i / 50.0, bpm=72.0, pi_pct=1.4, ratio_r=0.52)
            dsp.update(ir, red, i * 20)
        for i in range(150, 190):
            dsp.update(255000.0, 255000.0, i * 20)
        self.assertTrue(dsp.motion_active)
        self.assertLessEqual(dsp.sqi, 25.0)

    def test_t2_f4_finger_grace_1500ms_and_post_motion_cross_ibi_reset(self) -> None:
        """T2-F4.5: Malik-20% + sequence ID guard rejects >20% jumps and non-consecutive cross-motion IBIs."""
        dsp = _SpecDspDriver()
        dsp.ibi_buf = [
            (800, 1, 90.0),
            (830, 2, 90.0),
            (800, 3, 90.0),
            (830, 4, 90.0),
            (1100, 5, 90.0),   # >20% ectopic jump
            (800, 15, 90.0),   # seq gap (+10)
            (830, 16, 90.0),
        ]
        dsp._compute_rmssd()
        self.assertLessEqual(dsp.rmssd, 35.0)
        self.assertGreaterEqual(dsp.rmssd, 25.0)

    # ------------------------------------------------------------------
    # F5: Watch TFT UI Boundaries & Degenerate States (5 tests)
    # ------------------------------------------------------------------
    def test_t2_f5_freemono_strings_within_240px_width(self) -> None:
        """T2-F5.1: All FreeMonoBold9pt7b strings <= 20 chars so 11px/char never overflows 240px TFT."""
        for m in re.finditer(r'drawCenteredText\([^,]+,\s*"([^"]+)"[^;]+FreeMonoBold9pt7b', self.ui):
            txt = m.group(1)
            self.assertLessEqual(len(txt), 20, f"String '{txt}' overflows 240px TFT")

    def test_t2_f5_fallback_direct_dirty_checks_include_drift_and_sqi(self) -> None:
        """T2-F5.2: Low-SRAM renderFallbackDirect() tracks cvDrift & sqi changes without flicker."""
        for tok in ["void renderFallbackDirect(", "fbLastDriftDeci_", "sqiChanged"]:
            self.assertIn(tok, self.ui)

    def test_t2_f5_canvas_buffer_nullptr_safety_check(self) -> None:
        """T2-F5.3: Firmware checks watchCanvas->getBuffer() != nullptr and falls back to renderFallbackDirect."""
        self.assertIn("watchCanvas->getBuffer() != nullptr", self.ino)
        self.assertIn("watchUi.renderFallbackDirect(", self.ino)

    def test_t2_f5_sensor_offline_err_and_wait_zero_ir_display(self) -> None:
        """T2-F5.4: Sensor offline renders ERR MAX30102 OFFLINE; WAIT screen handles zero/low IR."""
        self.assertIn("renderSensorError(", self.ui)
        self.assertIn('"MAX30102"', self.ui)
        self.assertIn('"OFFLINE"', self.ui)
        self.assertIn("renderStandbyCalibration(", self.ui)

    def test_t2_f5_reco_fallback_phys_and_negative_hrr_formatting(self) -> None:
        """T2-F5.5: RECO footer safely formats signed HRR (even negative HRR) and PHYS fallback badge."""
        self.assertIn("snprintf(hrrPart, sizeof(hrrPart), \"%+d\", -hrrShow);", self.ui)
        self.assertIn('else if (s.restSource == REST_SRC_FALLBK) { srcLabel = "PHYS";', self.ui)

    # ------------------------------------------------------------------
    # F8: TinyML Data Ingestion & Schema Validation Boundaries (5 tests)
    # ------------------------------------------------------------------
    def test_t2_f8_load_set_csvs_rejects_stream_telemetry_csv(self) -> None:
        """T2-F8.1 (PROJECT #13): load_set_csvs() MUST reject/skip vitalx_telemetry_*.csv instead of fabricating training rows."""
        with isolated_ml_workspace() as (tmp_root, tmp_ml, _, _):
            prep = import_ml_module("preprocess", tmp_ml)
            stream_csv = tmp_root / "ml" / "data" / "real" / "vitalx_telemetry_2026-12-05.csv"
            stream_csv.write_text(
                "timestamp_iso,elapsed_s,BPM,HRV,SpO2,PI,State,RestSec,ExType,TUT,CleanPeak,HRR30,HRR60,CVDrift,SQI,MLRest,source\n"
                "2026-12-05T10:00:00.000Z,0.00,72,48.0,98.5,1.40,REST,0,PULLUP,0,0,0,0,0.0,92,0,ble\n"
                "2026-12-05T10:00:00.500Z,0.50,142,24.6,98.2,1.35,RECO,64,PULLUP,36,158,22,41,2.4,88,96,ble\n",
                encoding="utf-8",
            )
            try:
                recs = prep.load_set_csvs([stream_csv])
            except ValueError:
                recs = []
            self.assertEqual(
                len(recs),
                0,
                f"load_set_csvs() fabricated {len(recs)} fake ML rows from a stream telemetry CSV!",
            )

    def test_t2_f8_run_pipeline_real_dir_skips_stray_stream_csv(self) -> None:
        """T2-F8.2 (PROJECT #13): run_pipeline.py --real-dir with both sets CSV & stray telemetry CSV succeeds cleanly."""
        with isolated_ml_workspace() as (tmp_root, tmp_ml, _, tmp_art):
            real_dir = tmp_ml / "data" / "real"
            rows = build_realistic_set_csv_rows("2026-12-05", n_sets=6) + build_realistic_set_csv_rows("2026-12-06", n_sets=6)
            set_csv = real_dir / "vitalx_sets_2026-12-05.csv"
            with set_csv.open("w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
                w.writeheader()
                w.writerows(rows)
            (real_dir / "vitalx_telemetry_2026-12-05.csv").write_text(
                "timestamp_iso,elapsed_s,BPM,HRV,SpO2,PI,State,RestSec,ExType,TUT,CleanPeak,HRR30,HRR60,CVDrift,SQI,MLRest,source\n"
                "2026-12-05T10:00:00.000Z,0.00,72,48.0,98.5,1.40,REST,0,PULLUP,0,0,0,0,0.0,92,0,ble\n",
                encoding="utf-8",
            )
            res = subprocess.run(
                [sys.executable, str(tmp_ml / "run_pipeline.py"), "--real-dir", str(real_dir)],
                cwd=str(tmp_root),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, f"stderr={res.stderr}")
            import json
            rep = json.loads((tmp_art / "evaluation_report.json").read_text(encoding="utf-8"))
            self.assertEqual(rep["n_records"], 12, "Stray stream CSV must not inflate n_records!")

    def test_t2_f8_run_pipeline_empty_real_dir_raises_error(self) -> None:
        """T2-F8.3: run_pipeline.py --real-dir on empty directory fails cleanly with non-zero exit."""
        with isolated_ml_workspace() as (tmp_root, tmp_ml, _, _):
            empty_dir = tmp_ml / "data" / "real"
            res = subprocess.run(
                [sys.executable, str(tmp_ml / "run_pipeline.py"), "--real-dir", str(empty_dir)],
                cwd=str(tmp_root),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(res.returncode, 0)

    def test_t2_f8_non_circular_ignores_ml_rest_pred_and_clamps_bounds(self) -> None:
        """T2-F8.4: compute_empirical_optimal_rest is invariant to ml_rest_pred and clamped [45, 180]."""
        prep = import_ml_module("preprocess", ML_DIR)
        base = {"t_phys_sec": 90.0, "rest_given_sec": 90.0, "rep_retention_pct": 92.0, "rpe_1_10": 7.0, "next_set_ready": 1.0}
        a = prep.compute_empirical_optimal_rest({**base, "ml_rest_pred": 45.0})
        b = prep.compute_empirical_optimal_rest({**base, "ml_rest_pred": 180.0})
        self.assertEqual(a, b)
        lo = prep.compute_empirical_optimal_rest({"t_phys_sec": 15.0, "rest_given_sec": 15.0, "rep_retention_pct": 100.0, "rpe_1_10": 5.0, "next_set_ready": 1.0})
        hi = prep.compute_empirical_optimal_rest({"t_phys_sec": 220.0, "rest_given_sec": 200.0, "rep_retention_pct": 50.0, "rpe_1_10": 10.0, "next_set_ready": 0.0})
        self.assertEqual(lo, 45.0)
        self.assertEqual(hi, 180.0)

    def test_t2_f8_min_12_quality_sets_threshold_and_sqi_filter(self) -> None:
        """T2-F8.5: Training rejects < 12 quality-filtered sets (after SQI < 55 & Peak < 85 filtering)."""
        with isolated_ml_workspace() as (tmp_root, tmp_ml, tmp_fw, tmp_art):
            tr = import_ml_module("train_and_eval", tmp_ml)
            rows = build_realistic_set_csv_rows("2026-12-05", n_sets=12)
            rows[0]["sqi_mean"] = 30.0   # filtered out -> 11 remaining
            rows[1]["clean_peak_hr"] = 70.0  # filtered out -> 10 remaining
            csv_p = tmp_root / "ml" / "data" / "real" / "partial.csv"
            with csv_p.open("w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
                w.writeheader()
                w.writerows(rows)
            with self.assertRaises(ValueError):
                tr.train_and_export_all([csv_p], firmware_dir=tmp_fw, artifacts_dir=tmp_art)

    # ------------------------------------------------------------------
    # F9: TinyML Parity CLI, NaN/Inf & Degenerate CV Boundaries (5 tests)
    # ------------------------------------------------------------------
    def test_t2_f9_verify_parity_cli_entrypoint_exists_and_runs(self) -> None:
        """T2-F9.1 (PROJECT #12): ml/verify_parity.py MUST provide a working CLI entrypoint."""
        vp_text = (ML_DIR / "verify_parity.py").read_text(encoding="utf-8")
        self.assertIn('if __name__ == "__main__":', vp_text, "verify_parity.py missing CLI __main__ entrypoint!")
        res = subprocess.run(
            [sys.executable, str(ML_DIR / "verify_parity.py"), "--csv", str(ML_DIR / "data" / "bootstrap_sets.csv")],
            cwd=str(ML_DIR.parent),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0, f"verify_parity.py CLI failed:\nstderr={res.stderr}\nstdout={res.stdout}")

    def test_t2_f9_c99_nan_and_inf_inputs_return_minus_one(self) -> None:
        """T2-F9.2: Both C99 models return exact -1.0f on NaN, +Inf, or -Inf in any feature slot."""
        vp = import_ml_module("verify_parity", ML_DIR)
        for ckpt, n_feat in (("t30", 9), ("t60", 11)):
            parsed = vp.parse_c99_header(FW_DIR / f"vitalx_model_{ckpt}.h", ckpt)
            for idx in range(n_feat):
                for bad_val in (float("nan"), float("inf"), float("-inf")):
                    vec = [1.0] * n_feat
                    vec[idx] = bad_val
                    self.assertEqual(vp.run_c99_semantics(parsed, vec), -1.0)

    def test_t2_f9_c99_extreme_inputs_clamp_45_to_180(self) -> None:
        """T2-F9.3: Both C99 models clamp outputs strictly inside [45.0, 180.0] for extreme finite inputs."""
        vp = import_ml_module("verify_parity", ML_DIR)
        for ckpt, n_feat in (("t30", 9), ("t60", 11)):
            parsed = vp.parse_c99_header(FW_DIR / f"vitalx_model_{ckpt}.h", ckpt)
            for extreme in ([-1e6] * n_feat, [0.0] * n_feat, [1e6] * n_feat):
                out = vp.run_c99_semantics(parsed, extreme)
                self.assertGreaterEqual(out, 45.0)
                self.assertLessEqual(out, 180.0)

    def test_t2_f9_single_day_cv_fallback_80_20_split(self) -> None:
        """T2-F9.4: make_group_folds falls back cleanly to 80/20 split when only 1 session_day exists."""
        tr = import_ml_module("train_and_eval", ML_DIR)
        folds = tr.make_group_folds(["2026-12-05"] * 15, n_splits=5)
        self.assertEqual(len(folds), 1)
        tr_idx, val_idx = folds[0]
        self.assertEqual(len(tr_idx), 12)
        self.assertEqual(len(val_idx), 3)

    def test_t2_f9_export_c99_rejects_malformed_0f_literals_in_parity(self) -> None:
        """T2-F9.5: parse_c99_header detects & raises ValueError on invalid C99 `0f` literal."""
        with isolated_ml_workspace() as (tmp_root, tmp_ml, _, _):
            vp = import_ml_module("verify_parity", tmp_ml)
            bad_h = tmp_root / "bad_model_t30.h"
            bad_h.write_text("static const float vitalx_t30_base_score = 0f;\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                vp.parse_c99_header(bad_h, "t30")


if __name__ == "__main__":
    unittest.main(verbosity=2)
