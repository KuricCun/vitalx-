"""
Tier 3 — Cross-Feature Pairwise Interaction E2E Tests (Python: 6 pairwise tests).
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
    synth_ppg_sample,
)
from test_tier1_features import _SpecDspDriver


class TestTier3CrossFeature(unittest.TestCase):
    """Tier 3 Pairwise Cross-Feature Interaction Tests."""

    def test_t3_pair_f1_f4_high_dc_led95_adc8192_ppg_pipeline(self) -> None:
        """T3-Pair (F1 x F4): LED=95 / ADC=8192 high-DC signal (180k) must stay clean without false acSurge lockout."""
        ino = (FW_DIR / "vitalx_v2_2.ino").read_text(encoding="utf-8")
        dsp_src = (FW_DIR / "vitalx_dsp.h").read_text(encoding="utf-8")
        self.assertIn("DEFAULT_LED_BRIGHTNESS = 95", ino)
        self.assertIn("particleSensor.setup(currentLedBrightness, 4, 2, 200, 411, 8192);", ino)

        # Verify firmware acSurge logic itself is DC-normalized (not raw 550f/600f)
        eval_body = dsp_src.split("void evaluateDualWavelengthSqi(")[1].split("void computeYinCmndf(")[0]
        self.assertNotIn("550.0f", eval_body, "Hardcoded raw 550.0f acSurge breaks F1(LED=95,ADC=8192) x F4 high-DC lock!")

        dsp = _SpecDspDriver()
        for i in range(400):
            ir, red = synth_ppg_sample(i / 50.0, bpm=74.0, ir_dc=180000.0, red_dc=165000.0, pi_pct=1.5, ratio_r=0.52)
            dsp.update(ir, red, i * 20)
        self.assertFalse(dsp.motion_active)
        self.assertGreaterEqual(dsp.sqi, 75.0)
        self.assertLessEqual(abs(dsp.bpm - 74), 2)

    def test_t3_pair_f2_f3_concurrent_ble_serial_commands_and_350ms_debounce(self) -> None:
        """T3-Pair (F2 x F3): Rapid BLE + Serial command queuing must not drop paired 'U'->'E' commands while debouncing identical chars."""
        ino = (FW_DIR / "vitalx_v2_2.ino").read_text(encoding="utf-8")
        st = (FW_DIR / "vitalx_state.h").read_text(encoding="utf-8")
        self.assertIn("CMD_DEBOUNCE_MS   = 350", st)
        self.assertNotIn(
            "volatile char pendingCmd = 0;",
            ino,
            "1-byte pendingCmd drops rapid BLE 'U' + 'E' sequence across F2 x F3!",
        )

    def test_t3_pair_f3_f4_exer_standby_to_reco_wakeup_cleanpeak_and_rmssd(self) -> None:
        """T3-Pair (F3 x F4): EXER standby -> RECO wakeup clears stale HR & RMSSD, locks 158 BPM, captures 2..18s CleanPeak."""
        dsp_src = (FW_DIR / "vitalx_dsp.h").read_text(encoding="utf-8")
        wake_body = dsp_src.split("void triggerExerToRecoWakeup(")[1].split("const DspOutput& update(")[0]
        self.assertIn("rmssdFloat_ = 0.0f;", wake_body, "Stale pre-EXER rmssdFloat_ leaks into RECO across F3 x F4!")

        dsp = _SpecDspDriver()
        # Pre-set REST at 68 BPM
        for i in range(250):
            ir, red = synth_ppg_sample(i / 50.0, bpm=68.0, pi_pct=1.4, ratio_r=0.52)
            dsp.update(ir, red, i * 20)
        self.assertLessEqual(abs(dsp.bpm - 68), 2)

        # Wakeup EXER -> RECO
        t0 = 40_000
        dsp.trigger_wakeup(t0)
        self.assertEqual(dsp.bpm, 0)
        self.assertEqual(dsp.rmssd, 0.0)
        for k in range(300):
            now_ms = t0 + k * 20
            ir, red = synth_ppg_sample(now_ms / 1000.0, bpm=158.0, ir_dc=92000.0, red_dc=84000.0, pi_pct=1.3, ratio_r=0.54)
            dsp.update(ir, red, now_ms)
            if k < 180:
                self.assertEqual(dsp.bpm, 0)
        self.assertLessEqual(abs(dsp.bpm - 158), 4)

    def test_t3_pair_f4_f9_noisy_t30_t60_fallback_phys_rest_vs_c99_ml(self) -> None:
        """T3-Pair (F4 x F9): Low-SQI T30 window bypasses C99 ML and uses physiological fallback, while clean T60 runs vitalx_predict_t60."""
        st = (FW_DIR / "vitalx_state.h").read_text(encoding="utf-8")
        self.assertIn("bool qualityOk = (t30WinCount_ >= 1 || dsp.sqi >= 50.0f);", st)
        self.assertIn("restSource_ = REST_SRC_FALLBK;", st)
        vp = import_ml_module("verify_parity", ML_DIR)
        m60 = vp.parse_c99_header(FW_DIR / "vitalx_model_t60.h", "t60")
        p60 = vp.run_c99_semantics(m60, [1.0, 35.0, 2.0, 156.0, 72.0, 22.0, 66.0, 22.0, 2.5, 41.0, 47.0])
        self.assertGreaterEqual(p60, 45.0)
        self.assertLessEqual(p60, 180.0)

    def test_t3_pair_f7_f8_webapp_sets_csv_schema_to_preprocess_and_train(self) -> None:
        """T3-Pair (F7 x F8): Sets CSV exported in WebApp format ingests cleanly into isolated ML pipeline."""
        with isolated_ml_workspace() as (tmp_root, tmp_ml, tmp_fw, tmp_art):
            rows = build_realistic_set_csv_rows("2026-12-05", n_sets=6) + build_realistic_set_csv_rows("2026-12-06", n_sets=6)
            csv_p = tmp_ml / "data" / "real" / "vitalx_sets_2026-12-05.csv"
            with csv_p.open("w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
                w.writeheader()
                w.writerows(rows)

            prep = import_ml_module("preprocess", tmp_ml)
            tr = import_ml_module("train_and_eval", tmp_ml)
            recs = prep.load_set_csvs([csv_p])
            self.assertEqual(len(recs), 12)
            rep = tr.train_and_export_all([csv_p], firmware_dir=tmp_fw, artifacts_dir=tmp_art)
            self.assertEqual(rep["n_records"], 12)
            self.assertEqual(rep["n_days"], 2)
            self.assertTrue((tmp_fw / "vitalx_model_t30.h").exists())

    def test_t3_pair_f8_f9_retrained_c99_headers_execute_with_state_machine_features(self) -> None:
        """T3-Pair (F8 x F9): Retrained temp C99 headers match Python models & evaluate state-machine feature vectors."""
        with isolated_ml_workspace() as (tmp_root, tmp_ml, tmp_fw, tmp_art):
            res = subprocess.run(
                [sys.executable, str(tmp_ml / "run_pipeline.py")],
                cwd=str(tmp_root),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, f"stderr={res.stderr}")
            vp = import_ml_module("verify_parity", tmp_ml)
            rep = json.loads((tmp_art / "evaluation_report.json").read_text(encoding="utf-8"))
            selected = {c: rep["checkpoints"][c]["selected_model"] for c in ("t30", "t60")}
            parity = vp.verify_all([tmp_root / "ml" / "data" / "bootstrap_sets.csv"], tmp_fw, selected)
            self.assertLess(parity["t30"]["max_abs_diff_sec"], 1e-3)
            self.assertLess(parity["t60"]["max_abs_diff_sec"], 1e-3)

            m30 = vp.parse_c99_header(tmp_fw / "vitalx_model_t30.h", "t30")
            ml_rest = round(vp.run_c99_semantics(m30, [1.0, 36.0, 2.0, 158.0, 72.0, 22.0, 68.0, 22.0, 2.4]))
            line = format_14_field_telemetry(134, 22.0, 98.1, 1.32, "RECO", ml_rest - 30, "PULLUP", 36, 158, 22, 0, 2.4, 88, ml_rest)
            self.assertLess(len(line.encode("utf-8")), 160)


if __name__ == "__main__":
    unittest.main(verbosity=2)
