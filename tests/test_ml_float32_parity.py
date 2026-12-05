"""Regression test for the M3 challenger HIGH bug (teamwork_challenger_m3_r1):

RandomForest split thresholds were computed in float64 (e.g. 0.5*(52.0+52.2) =
52.099999999999994) while the ESP32-S3 C99 header compares in float32, so a
feature value of 52.1 took different branches in Python vs firmware
(max_diff 0.92 s on bootstrap data, 16.7 s on a crafted real-dir dataset,
crashing `run_pipeline.py --real-dir`).

This test exports RandomForest AND GradientBoosting to a temp firmware dir and
asserts bit-level C99-vs-Python parity (< 1e-3 s), including the crafted
52.0 / 52.1 / 52.2 boundary dataset from the challenger report.

Run: python tests/test_ml_float32_parity.py
"""
from __future__ import annotations

import csv
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ml"))

from export_c99 import export_model_to_c99  # noqa: E402
from preprocess import FEATURES_T30, FEATURES_T60, extract_xy_groups, load_set_csvs  # noqa: E402
from train_and_eval import build_candidates  # noqa: E402
from verify_parity import verify_all  # noqa: E402

BOOT_CSV = ROOT / "ml" / "data" / "bootstrap_sets.csv"


def _export(model_name: str, csv_paths, fw_dir: Path) -> None:
    records = load_set_csvs(csv_paths)
    candidates = build_candidates()
    for ckpt, feats in (("t30", FEATURES_T30), ("t60", FEATURES_T60)):
        X, y, _ = extract_xy_groups(records, feats)
        model = candidates[model_name]()
        model.fit(X, y)
        export_model_to_c99(
            model=model,
            out_path=fw_dir / f"vitalx_model_{ckpt}.h",
            model_id=ckpt,
            feature_names=feats,
            model_kind=f"{model_name} (regression-test)",
            data_origin="regression_test",
            cv_mae=0.0,
            cv_rmse=0.0,
            cv_r2=0.0,
        )


def _write_boundary_csv(path: Path) -> None:
    """Bootstrap rows with hr_above_rest_30 pushed onto 52.0 / 52.1 / 52.2 boundaries."""
    with BOOT_CSV.open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        fields = reader.fieldnames
        rows = list(reader)
    assert fields is not None
    key = "hr_above_rest_30" if "hr_above_rest_30" in fields else None
    boundary = [52.0, 52.1, 52.2]
    out_rows = []
    for i, row in enumerate(rows):
        row = dict(row)
        if key is not None:
            row[key] = f"{boundary[i % 3]:.1f}"
        else:
            # Fall back to the raw HR column that feeds hr_above_rest_30
            for cand in ("hr_at_30s", "hr_at_30"):
                if cand in row and row.get("hr_rest"):
                    row[cand] = f"{float(row['hr_rest']) + boundary[i % 3]:.1f}"
                    break
        out_rows.append(row)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(out_rows)


class TestFloat32Parity(unittest.TestCase):
    def _check(self, model_name: str, csv_paths) -> None:
        with tempfile.TemporaryDirectory() as td:
            fw = Path(td)
            _export(model_name, csv_paths, fw)
            summary = verify_all(csv_paths, firmware_dir=fw,
                                 selected_models={"t30": model_name, "t60": model_name})
            for ckpt in ("t30", "t60"):
                self.assertLess(summary[ckpt]["max_abs_diff_sec"], 1e-3,
                                f"{model_name} {ckpt} parity drift")

    def test_random_forest_parity_bootstrap(self):
        self._check("RandomForest", [BOOT_CSV])

    def test_gradient_boosting_parity_bootstrap(self):
        self._check("GradientBoosting", [BOOT_CSV])

    def test_random_forest_parity_float32_boundaries(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "vitalx_sets_boundary.csv"
            _write_boundary_csv(p)
            self._check("RandomForest", [p])


if __name__ == "__main__":
    unittest.main(verbosity=2)
