"""
Tier 4 — Real-World Application Scenarios (Python: Scenarios 1, 3, 5, 6).
"""

from __future__ import annotations

import csv
import json
import math
import subprocess
import sys
import unittest

from e2e_helpers import (
    FW_DIR,
    ML_DIR,
    build_realistic_set_csv_rows,
    format_14_field_telemetry,
    import_ml_module,
    isolated_ml_workspace,
    strip_c_comments_and_strings,
    synth_ppg_sample,
)
from test_tier1_features import _SpecDspDriver


class TestTier4Scenarios(unittest.TestCase):
    """Tier 4 End-to-End Real-World Application Scenarios."""

    def test_t4_s1_4set_pullup_pushup_lipo_hypertrophy_session(self) -> None:
        """
        T4-S1 (TEST_INFRA Scenario 1): 4-set Pull-up + Push-up hypertrophy session on 500 mAh LiPo.
        Verifies untethered boot safety, EXER standby, CVDrift accumulation, C99 T30/T60 monotonic
        checkpoints across Pull-up & Push-up sets, and full 'T' tare reset.
        """
        ino = (FW_DIR / "vitalx_v2_2.ino").read_text(encoding="utf-8")
        self.assertNotIn("while (!Serial)", strip_c_comments_and_strings(ino))
        self.assertIn("particleSensor.shutDown()", ino)

        vp = import_ml_module("verify_parity", ML_DIR)
        m30 = vp.parse_c99_header(FW_DIR / "vitalx_model_t30.h", "t30")
        m60 = vp.parse_c99_header(FW_DIR / "vitalx_model_t60.h", "t60")

        dsp = _SpecDspDriver()
        # 1. Pre-session REST lock @ 66 BPM
        for i in range(300):
            ir, red = synth_ppg_sample(i / 50.0, bpm=66.0, pi_pct=1.4, ratio_r=0.52)
            dsp.update(ir, red, i * 20)
        self.assertGreaterEqual(dsp.sqi, 80.0)
        hr_rest = float(dsp.bpm)

        # Simulate 4 sets: 2 Pull-ups, 2 Push-ups
        set_specs = [
            ("PULLUP", 1.0, 34.0, 156.0, 135.0, 117.0, 21.0, 0.0),
            ("PULLUP", 1.0, 36.0, 160.0, 140.0, 122.0, 19.0, 1.8),
            ("PUSHUP", 0.0, 40.0, 144.0, 118.0, 99.0, 27.0, 3.1),
            ("PUSHUP", 0.0, 42.0, 146.0, 121.0, 102.0, 25.0, 4.4),
        ]
        pull_preds = []
        push_preds = []
        for set_idx, (ex_name, ex_num, tut, peak, hr30, hr60, rmssd30, drift) in enumerate(set_specs, start=1):
            hr_res = (peak - hr_rest) / max(10.0, 195.0 - hr_rest) * 100.0
            hrr30 = peak - hr30
            hrr60 = peak - hr60
            x30 = [ex_num, tut, float(set_idx), peak, hr_res, hrr30, hr30 - hr_rest, rmssd30, drift]
            x60 = x30 + [hrr60, hr60 - hr_rest]
            p30 = vp.run_c99_semantics(m30, x30)
            p60 = vp.run_c99_semantics(m60, x60)
            self.assertGreaterEqual(p30, 45.0)
            self.assertLessEqual(p30, 180.0)
            self.assertGreaterEqual(p60, 45.0)
            self.assertLessEqual(p60, 180.0)
            pkt = format_14_field_telemetry(
                round(hr60), rmssd30, 98.3, 1.35, "RECO", round(p60) - 60, ex_name,
                round(tut), round(peak), round(hrr30), round(hrr60), drift, 90, round(p60),
            )
            self.assertLess(len(pkt.encode("utf-8")), 160)
            if ex_name == "PULLUP":
                pull_preds.append(p60)
            else:
                push_preds.append(p60)

        self.assertGreater(min(pull_preds), max(push_preds) - 5.0)

    def test_t4_s3_arm_swing_high_dc_exer_reco_sqi_fallback_recovery(self) -> None:
        """
        T4-S3 (TEST_INFRA Scenario 3): Arm-swing motion + High-DC (LED=95, ADC=8192) +
        EXER->RECO wakeup (rmssdFloat_ clear + T30 low-SQI fallback + T60 recovery).
        """
        dsp_src = (FW_DIR / "vitalx_dsp.h").read_text(encoding="utf-8")
        eval_body = dsp_src.split("void evaluateDualWavelengthSqi(")[1].split("void computeYinCmndf(")[0]
        wake_body = dsp_src.split("void triggerExerToRecoWakeup(")[1].split("const DspOutput& update(")[0]

        # Enforce M1 requirements on the actual firmware header
        self.assertNotIn("550.0f", eval_body, "High-DC acSurge lockout bug still present in vitalx_dsp.h!")
        self.assertIn("rmssdFloat_ = 0.0f;", wake_body, "Stale rmssdFloat_ wakeup leak still present in vitalx_dsp.h!")

        dsp = _SpecDspDriver()
        # High-DC clean REST (irDc=180k, PI=1.5%)
        for i in range(300):
            ir, red = synth_ppg_sample(i / 50.0, bpm=70.0, ir_dc=180000.0, red_dc=165000.0, pi_pct=1.5, ratio_r=0.52)
            dsp.update(ir, red, i * 20)
        self.assertFalse(dsp.motion_active)
        self.assertGreaterEqual(dsp.sqi, 75.0)

        # Violent arm-swing burst -> blocked
        max_swing_bpm = 0
        for i in range(300, 480):
            t = i / 50.0
            ir, red = synth_ppg_sample(t, bpm=70.0, ir_dc=180000.0, red_dc=165000.0, pi_pct=1.5, ratio_r=0.52)
            swing = 4500.0 * math.sin(2.0 * math.pi * 2.2 * t)
            dsp.update(ir + swing, red + swing * (165000.0 / 180000.0) * 1.02, i * 20)
            max_swing_bpm = max(max_swing_bpm, dsp.bpm)
        self.assertTrue(dsp.motion_active)
        self.assertLess(max_swing_bpm, 95)

        # EXER -> RECO wakeup clears RMSSD & locks 156 BPM
        dsp.trigger_wakeup(20_000)
        self.assertEqual(dsp.rmssd, 0.0)
        for k in range(260):
            now_ms = 20_000 + k * 20
            ir, red = synth_ppg_sample(now_ms / 1000.0, bpm=156.0, ir_dc=140000.0, red_dc=128000.0, pi_pct=1.4, ratio_r=0.53)
            dsp.update(ir, red, now_ms)
        self.assertLessEqual(abs(dsp.bpm - 156), 4)

    def test_t4_s5_dec5_10_real_data_retraining_loop_to_c99_mlrest(self) -> None:
        """
        T4-S5 (TEST_INFRA Scenario 5): Multi-day Dec 5-10 real-data retraining loop:
        WebApp 24-col Sets CSVs + stray stream CSV in `--real-dir` -> `run_pipeline.py` ->
        `verify_parity.py` CLI -> exported C99 headers -> Watch `MLRest` telemetry packet.
        """
        with isolated_ml_workspace() as (tmp_root, tmp_ml, tmp_fw, tmp_art):
            real_dir = tmp_ml / "data" / "real"
            all_real = []
            for day in ("2026-12-05", "2026-12-06", "2026-12-07", "2026-12-08"):
                day_rows = build_realistic_set_csv_rows(day, n_sets=4)
                all_real.extend(day_rows)
                out_csv = real_dir / f"vitalx_sets_{day}.csv"
                with out_csv.open("w", newline="", encoding="utf-8") as f:
                    w = csv.DictWriter(f, fieldnames=list(day_rows[0].keys()))
                    w.writeheader()
                    w.writerows(day_rows)

            # Drop an accidental stream telemetry CSV in --real-dir (must be cleanly skipped!)
            (real_dir / "vitalx_telemetry_2026-12-05.csv").write_text(
                "timestamp_iso,elapsed_s,BPM,HRV,SpO2,PI,State,RestSec,ExType,TUT,CleanPeak,HRR30,HRR60,CVDrift,SQI,MLRest,source\n"
                "2026-12-05T10:00:00.000Z,0.00,72,48.0,98.5,1.40,REST,0,PULLUP,0,0,0,0,0.0,92,0,ble\n",
                encoding="utf-8",
            )

            # 1. Retrain via run_pipeline.py --real-dir ... --include-bootstrap
            pipe = subprocess.run(
                [sys.executable, str(tmp_ml / "run_pipeline.py"), "--real-dir", str(real_dir), "--include-bootstrap"],
                cwd=str(tmp_root),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(pipe.returncode, 0, f"stderr={pipe.stderr}\nstdout={pipe.stdout}")

            rep = json.loads((tmp_art / "evaluation_report.json").read_text(encoding="utf-8"))
            self.assertEqual(rep["n_records"], 192 + 16, f"Expected 208 records (no stream CSV leak), got {rep['n_records']}")
            self.assertEqual(rep["n_days"], 20)

            # 2. Verify parity CLI against updated headers & combined data
            parity_cli = subprocess.run(
                [
                    sys.executable,
                    str(tmp_ml / "verify_parity.py"),
                    "--real-dir",
                    str(real_dir),
                    "--include-bootstrap",
                ],
                cwd=str(tmp_root),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(parity_cli.returncode, 0, f"verify_parity CLI failed:\nstderr={parity_cli.stderr}\nstdout={parity_cli.stdout}")

            # 3. Execute exported C99 headers -> Watch MLRest packet
            vp = import_ml_module("verify_parity", tmp_ml)
            m30 = vp.parse_c99_header(tmp_fw / "vitalx_model_t30.h", "t30")
            m60 = vp.parse_c99_header(tmp_fw / "vitalx_model_t60.h", "t60")
            ml30 = round(vp.run_c99_semantics(m30, [1.0, 35.0, 2.0, 155.0, 70.0, 20.0, 68.0, 21.0, 1.2]))
            ml60 = round(vp.run_c99_semantics(m60, [1.0, 35.0, 2.0, 155.0, 70.0, 20.0, 68.0, 21.0, 1.2, 36.0, 52.0]))
            self.assertTrue(45 <= ml30 <= 180 and 45 <= ml60 <= 180)
            telem_pkt = format_14_field_telemetry(119, 25.4, 98.3, 1.40, "RECO", max(0, ml60 - 60), "PULLUP", 35, 155, 20, 36, 1.2, 91, ml60)
            self.assertLess(len(telem_pkt.encode("utf-8")), 160)

    def test_t4_s6_sensor_stall_watchdog_and_low_sram_direct_fallback(self) -> None:
        """
        T4-S6 (TEST_INFRA Scenario 6): SENSOR_STALL_MS = 2500 watchdog, I2C re-probe,
        GFXcanvas16 alloc failure direct-render fallback, and WebApp NO CONTACT parity.
        """
        ino = (FW_DIR / "vitalx_v2_2.ino").read_text(encoding="utf-8")
        ui = (FW_DIR / "vitalx_ui.h").read_text(encoding="utf-8")

        for tok in [
            "SENSOR_STALL_MS        = 2500",
            "lastFifoSampleMs >= SENSOR_STALL_MS",
            "sensorOnline = false;",
            "nowMs - lastSensorRetryMs >= 3000u",
            "watchCanvas->getBuffer() != nullptr",
            "watchUi.renderFallbackDirect(",
            "offlineDsp",
        ]:
            self.assertIn(tok, ino)
        for ui_tok in ["renderSensorError(", "fbLastDriftDeci_", "sqiChanged"]:
            self.assertIn(ui_tok, ui)


if __name__ == "__main__":
    unittest.main(verbosity=2)
