"""
Automated Test Suite for VitalX v2.2 TinyML Pipeline, Cross-Stack CSV Schema & Parity CLI.

Tests:
  (a) End-to-end pipeline inside TemporaryDirectory (API + CLI script & -m module)
  (b) Cross-stack Sets CSV schema: Node.js buildSetsCsv() -> ml.preprocess.load_set_csvs()
  (c) Adversarial rejection of vitalx_telemetry_*.csv stream CSVs & malformed CSVs
  (d) Non-circularity invariance of compute_empirical_optimal_rest() & load_set_csvs() to ml_rest_pred
  (e) ml/verify_parity.py CLI exit 0, PASS summary & failure detection on tampered C99 headers
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ml.generate_bootstrap_data import generate_bootstrap_dataset
from ml.preprocess import (
    FEATURES_T30,
    FEATURES_T60,
    compute_empirical_optimal_rest,
    discover_set_csvs,
    extract_xy_groups,
    load_set_csvs,
)
from ml.train_and_eval import MAX_FLASH_BYTES_PER_MODEL, train_and_export_all
from ml.verify_parity import verify_all


EXPECTED_ABLATION_KEYS = {
    "Full Features",
    "No HRV (drop rmssd_at_30s)",
    "No CVDrift (drop cv_drift, set_idx)",
    "No Exercise/TUT (drop ex_type, tut_sec)",
    "HR-Only (peak + hrr + hr_at_t)",
}


class TestMlPipeline(unittest.TestCase):
    def test_a_end_to_end_pipeline_in_temp_dir(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            csv_path = tmp / "bootstrap_sets.csv"
            fw_dir = tmp / "firmware"
            art_dir = tmp / "artifacts"

            rows = generate_bootstrap_dataset(csv_path)
            self.assertEqual(len(rows), 192)

            report = train_and_export_all([csv_path], firmware_dir=fw_dir, artifacts_dir=art_dir)
            selected = {ckpt: report["checkpoints"][ckpt]["selected_model"] for ckpt in ("t30", "t60")}
            parity = verify_all([csv_path], firmware_dir=fw_dir, selected_models=selected)

            self.assertTrue((fw_dir / "vitalx_model_t30.h").exists())
            self.assertTrue((fw_dir / "vitalx_model_t60.h").exists())
            self.assertTrue((art_dir / "evaluation_report.json").exists())

            for ckpt in ("t30", "t60"):
                info = report["checkpoints"][ckpt]
                sel = info["selected_model"]
                self.assertLessEqual(info["export"]["flash_bytes"], MAX_FLASH_BYTES_PER_MODEL)
                self.assertLess(
                    info["cv_scores"][sel]["mae"],
                    info["cv_scores"]["Baseline_ExpDecay"]["mae"],
                )
                self.assertEqual(set(info["ablation"].keys()), EXPECTED_ABLATION_KEYS)
                self.assertLess(parity[ckpt]["max_abs_diff_sec"], 1e-3)
                self.assertTrue(parity[ckpt]["nan_guard_ok"])
                self.assertTrue(parity[ckpt]["inf_guard_ok"])
                self.assertTrue(parity[ckpt]["bounds_clamp_ok"])

            # Verify CLI execution in temp dirs (both script and -m module forms)
            cli_fw = tmp / "cli_fw"
            cli_art = tmp / "cli_art"
            cli_csv = tmp / "cli_bootstrap.csv"
            res_script = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "ml" / "run_pipeline.py"),
                    "--firmware-dir",
                    str(cli_fw),
                    "--artifacts-dir",
                    str(cli_art),
                    "--bootstrap-csv",
                    str(cli_csv),
                ],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res_script.returncode, 0, msg=res_script.stderr + res_script.stdout)
            self.assertTrue((cli_fw / "vitalx_model_t30.h").exists())
            self.assertTrue((cli_fw / "vitalx_model_t60.h").exists())
            cli_rep = json.loads((cli_art / "evaluation_report.json").read_text(encoding="utf-8"))
            self.assertIn("parity", cli_rep)
            self.assertLess(cli_rep["parity"]["t30"]["max_abs_diff_sec"], 1e-3)
            self.assertLess(cli_rep["parity"]["t60"]["max_abs_diff_sec"], 1e-3)

            mod_fw = tmp / "mod_fw"
            mod_art = tmp / "mod_art"
            res_mod = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "ml.run_pipeline",
                    "--firmware-dir",
                    str(mod_fw),
                    "--artifacts-dir",
                    str(mod_art),
                    "--bootstrap-csv",
                    str(cli_csv),
                ],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res_mod.returncode, 0, msg=res_mod.stderr + res_mod.stdout)
            self.assertTrue((mod_art / "evaluation_report.json").exists())

    def test_b_cross_stack_sets_csv_schema_and_filtering(self) -> None:
        telemetry_js = (ROOT / "webapp" / "telemetry_core.js").as_uri()
        node_script = f"""
import {{ buildSetsCsv }} from {json.dumps(telemetry_js)};
const csv = buildSetsCsv([
  {{
    sessionDay: '2026-12-05',
    exType: 'PULLUP',
    setIdx: 1,
    tut: 36,
    hrRest: 68,
    cleanPeak: 158,
    hrAt30: 135,
    hrr30: 23,
    rmssdAt30: 21.5,
    hrAt60: 117,
    hrr60: 41,
    cvDrift: 1.8,
    tPhysSec: 96,
    restGivenSec: 100,
    repsSet1: 10,
    repsNextSet: 9,
    repRetentionPct: 90.0,
    rpe: 8,
    nextSetReady: true,
    sqiMean: 88.0,
    mlRest: 105
  }},
  {{
    sessionDay: '2026-12-05',
    exType: 'PUSHUP',
    setIdx: 2,
    tut: 42,
    hrRest: 68,
    cleanPeak: 144,
    hrAt30: 118,
    hrr30: 26,
    rmssdAt30: 27.4,
    hrAt60: 100,
    hrr60: 44,
    cvDrift: 2.6,
    tPhysSec: 78,
    restGivenSec: 80,
    repsSet1: 24,
    repsNextSet: 23,
    repRetentionPct: 95.8,
    rpe: 6,
    nextSetReady: true,
    sqiMean: 91.2,
    mlRest: 79
  }},
  {{
    sessionDay: '2026-12-05',
    exType: 'PULLUP',
    setIdx: 3,
    tut: 34,
    hrRest: 68,
    cleanPeak: 152,
    hrAt30: 132,
    hrr30: 20,
    rmssdAt30: 19.0,
    hrAt60: 116,
    hrr60: 36,
    cvDrift: 3.1,
    tPhysSec: 102,
    restGivenSec: 95,
    repsSet1: 10,
    repsNextSet: 9,
    repRetentionPct: 90.0,
    rpe: 8,
    nextSetReady: true,
    sqiMean: 35.0,
    mlRest: 110
  }}
]);
process.stdout.write(csv);
"""
        node_res = subprocess.run(
            ["node", "--input-type=module", "-e", node_script],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=True,
        )

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            sets_csv = tmp / "vitalx_sets_webapp.csv"
            sets_csv.write_text(node_res.stdout, encoding="utf-8")

            records = load_set_csvs([sets_csv], min_sqi=55.0)
            self.assertEqual(len(records), 2)
            self.assertEqual(records[0]["ex_type"], 1.0)
            self.assertEqual(records[1]["ex_type"], 0.0)
            self.assertAlmostEqual(float(records[0]["clean_peak_hr"]), 158.0)
            self.assertAlmostEqual(float(records[0]["hrr30"]), 23.0)
            self.assertAlmostEqual(float(records[0]["hrr60"]), 41.0)
            self.assertAlmostEqual(float(records[0]["rmssd_at_30s"]), 21.5)
            self.assertAlmostEqual(float(records[0]["cv_drift"]), 1.8)
            self.assertAlmostEqual(float(records[0]["hr_above_rest_30"]), 67.0)
            self.assertAlmostEqual(float(records[0]["hr_above_rest_60"]), 49.0)

            for rec in records:
                self.assertGreaterEqual(float(rec["optimal_rest_sec"]), 45.0)
                self.assertLessEqual(float(rec["optimal_rest_sec"]), 180.0)

            X30, y30, g30 = extract_xy_groups(records, FEATURES_T30)
            X60, y60, g60 = extract_xy_groups(records, FEATURES_T60)
            self.assertEqual((len(X30), len(X30[0])), (2, 9))
            self.assertEqual((len(X60), len(X60[0])), (2, 11))
            self.assertEqual(len(y30), 2)
            self.assertEqual(len(y60), 2)
            self.assertEqual(g30, ["2026-12-05", "2026-12-05"])
            self.assertEqual(g60, ["2026-12-05", "2026-12-05"])

            # Verify replay_demo rows are filtered out by default with a warning
            replay_csv = tmp / "vitalx_sets_replay.csv"
            replay_csv.write_text(
                node_res.stdout.replace("real_user_session", "replay_demo"),
                encoding="utf-8",
            )
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                replay_filtered = load_set_csvs([replay_csv], min_sqi=55.0)
            self.assertEqual(replay_filtered, [])
            self.assertTrue(any("replay" in str(w.message).lower() for w in caught))
            replay_allowed = load_set_csvs([replay_csv], min_sqi=55.0, allow_replay=True)
            self.assertEqual(len(replay_allowed), 2)

    def test_c_adversarial_stream_and_malformed_csv_rejection(self) -> None:
        telemetry_js = (ROOT / "webapp" / "telemetry_core.js").as_uri()
        node_script = f"""
import {{ buildTelemetryCsv }} from {json.dumps(telemetry_js)};
const csv = buildTelemetryCsv([
  {{ ts: 1733400000000, bpm: 78, hrv: 42.1, spo2: 98.5, pi: 1.4, state: 'REST', restSec: 0, exType: 'PULLUP', tut: 0, cleanPeak: 0, hrr30: 0, hrr60: 0, cvDrift: 0.0, sqi: 91, mlRest: 0, source: 'ble' }},
  {{ ts: 1733400000500, bpm: 132, hrv: 24.0, spo2: 98.1, pi: 1.2, state: 'RECO', restSec: 75, exType: 'PULLUP', tut: 34, cleanPeak: 155, hrr30: 23, hrr60: 0, cvDrift: 1.5, sqi: 86, mlRest: 98, source: 'ble' }},
]);
process.stdout.write(csv);
"""
        stream_text = subprocess.run(
            ["node", "--input-type=module", "-e", node_script],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=True,
        ).stdout

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            stream_dir = tmp / "stream_only"
            stream_dir.mkdir()
            stream_csv = stream_dir / "vitalx_telemetry_20261205.csv"
            stream_csv.write_text(stream_text, encoding="utf-8")

            # Stream header under an arbitrary filename must ALSO be rejected
            renamed_stream = tmp / "renamed_packets.csv"
            renamed_stream.write_text(stream_text, encoding="utf-8")

            malformed_csv = tmp / "malformed.csv"
            malformed_csv.write_text("foo,bar\n1,2\n3,4\n", encoding="utf-8")

            with warnings.catch_warnings(record=True) as w_stream:
                warnings.simplefilter("always")
                self.assertEqual(load_set_csvs([stream_csv]), [])
            self.assertGreaterEqual(len(w_stream), 1)

            with warnings.catch_warnings(record=True) as w_renamed:
                warnings.simplefilter("always")
                self.assertEqual(load_set_csvs([renamed_stream]), [])
            self.assertGreaterEqual(len(w_renamed), 1)

            with warnings.catch_warnings(record=True) as w_mal:
                warnings.simplefilter("always")
                self.assertEqual(load_set_csvs([malformed_csv]), [])
            self.assertGreaterEqual(len(w_mal), 1)

            # Valid CSV + corrupt blank row: blank row must NOT fabricate clean_peak_hr=145.0
            valid_csv = tmp / "valid_sets.csv"
            generate_bootstrap_dataset(valid_csv, n_days=1, sets_per_day=4)
            with valid_csv.open("a", encoding="utf-8") as f:
                f.write("2026-11-99,real_user_session,PUSHUP,0.0,1,30.0,70.0,,,,,,,,,,,,,,,,\n")

            with warnings.catch_warnings(record=True):
                warnings.simplefilter("always")
                mixed_records = load_set_csvs([valid_csv, stream_csv, malformed_csv])
            self.assertEqual(len(mixed_records), 4)

            # discover_set_csvs and run_pipeline.py --real-dir must reject stream-only dir
            with warnings.catch_warnings(record=True):
                warnings.simplefilter("always")
                with self.assertRaises(ValueError):
                    discover_set_csvs(stream_dir)

            res = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "ml" / "run_pipeline.py"),
                    "--real-dir",
                    str(stream_dir),
                    "--firmware-dir",
                    str(tmp / "fw"),
                    "--artifacts-dir",
                    str(tmp / "art"),
                ],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(res.returncode, 0)

    def test_d_non_circularity_invariant_to_ml_rest_pred(self) -> None:
        regimes = [
            {"t_phys_sec": 92.0, "rest_given_sec": 75.0, "rep_retention_pct": 78.0, "rpe_1_10": 9.0, "next_set_ready": 0.0},
            {"t_phys_sec": 88.0, "rest_given_sec": 100.0, "rep_retention_pct": 98.0, "rpe_1_10": 6.0, "next_set_ready": 1.0},
            {"t_phys_sec": 95.0, "rest_given_sec": 90.0, "rep_retention_pct": 91.0, "rpe_1_10": 7.5, "next_set_ready": 1.0},
        ]
        for base_row in regimes:
            y_omit = compute_empirical_optimal_rest(dict(base_row))
            y_45 = compute_empirical_optimal_rest({**base_row, "ml_rest_pred": 45.0})
            y_180 = compute_empirical_optimal_rest({**base_row, "ml_rest_pred": 180.0})
            self.assertEqual(y_omit, y_45)
            self.assertEqual(y_omit, y_180)

        # End-to-end load_set_csvs invariance across ml_rest_pred=45 vs 180
        header = (
            "session_day,data_origin,ex_type_str,ex_type,set_idx,tut_sec,hr_rest,"
            "clean_peak_hr,hr_reserve_pct,hr_at_30s,hrr30,rmssd_at_30s,hr_at_60s,"
            "hrr60,cv_drift,t_phys_sec,rest_given_sec,reps_set1,reps_next_set,"
            "rep_retention_pct,rpe_1_10,next_set_ready,sqi_mean,ml_rest_pred\n"
        )
        row_tpl = (
            "2026-12-05,real_user_session,PULLUP,1.0,2,36,68.0,156.0,69.29,"
            "134.0,22,22.0,116.0,40,2.10,96.0,85.0,10,8,80.0,9,0,89.0,{ml}\n"
        )
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            csv_low = tmp / "sets_low.csv"
            csv_high = tmp / "sets_high.csv"
            csv_low.write_text(header + row_tpl.format(ml="45"), encoding="utf-8")
            csv_high.write_text(header + row_tpl.format(ml="180"), encoding="utf-8")
            rec_low = load_set_csvs([csv_low])
            rec_high = load_set_csvs([csv_high])
            self.assertEqual(len(rec_low), 1)
            self.assertEqual(rec_low[0]["optimal_rest_sec"], rec_high[0]["optimal_rest_sec"])

    def test_e_verify_parity_cli_and_tamper_detection(self) -> None:
        # 1. Default invocation
        res_default = subprocess.run(
            [sys.executable, str(ROOT / "ml" / "verify_parity.py")],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res_default.returncode, 0, msg=res_default.stderr + res_default.stdout)
        self.assertIn("[PASS] T30", res_default.stdout)
        self.assertIn("[PASS] T60", res_default.stdout)
        self.assertIn("<1e-3s", res_default.stdout)

        # 2. Module invocation with explicit --csv and --report
        res_mod = subprocess.run(
            [
                sys.executable,
                "-m",
                "ml.verify_parity",
                "--csv",
                str(ROOT / "ml" / "data" / "bootstrap_sets.csv"),
                "--report",
                str(ROOT / "ml" / "artifacts" / "evaluation_report.json"),
            ],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res_mod.returncode, 0, msg=res_mod.stderr + res_mod.stdout)
        self.assertIn("[PASS]", res_mod.stdout)

        # 3. Tampered C99 headers in temp dir must cause non-zero exit (even under python -O!)
        with tempfile.TemporaryDirectory() as td:
            tmp_fw = Path(td) / "fw"
            tmp_fw.mkdir()
            for fn in ("vitalx_model_t30.h", "vitalx_model_t60.h"):
                shutil.copy2(ROOT / "firmware" / "vitalx_v2_2" / fn, tmp_fw / fn)

            # 3a. Tamper vitalx_t30_scale so parity error > 1e-3
            t30_path = tmp_fw / "vitalx_model_t30.h"
            t30_text = t30_path.read_text(encoding="utf-8")
            tampered_t30 = re.sub(
                r"(vitalx_t30_scale\s*=\s*)([-+0-9.eE]+f);",
                r"\g<1>0.5f;",
                t30_text,
                count=1,
            )
            self.assertNotEqual(tampered_t30, t30_text)
            t30_path.write_text(tampered_t30, encoding="utf-8")

            res_tamper = subprocess.run(
                [
                    sys.executable,
                    "-O",
                    str(ROOT / "ml" / "verify_parity.py"),
                    "--firmware-dir",
                    str(tmp_fw),
                ],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(res_tamper.returncode, 0)
            self.assertIn("[FAIL]", res_tamper.stdout)

            # 3b. Restore T30 and inject invalid `180f` literal into T60
            shutil.copy2(ROOT / "firmware" / "vitalx_v2_2" / "vitalx_model_t30.h", t30_path)
            t60_path = tmp_fw / "vitalx_model_t60.h"
            t60_text = t60_path.read_text(encoding="utf-8")
            t60_path.write_text(t60_text.replace("180.0f", "180f", 1), encoding="utf-8")

            res_bad_lit = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "ml" / "verify_parity.py"),
                    "--firmware-dir",
                    str(tmp_fw),
                ],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(res_bad_lit.returncode, 0)
            self.assertIn("[FAIL]", res_bad_lit.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
