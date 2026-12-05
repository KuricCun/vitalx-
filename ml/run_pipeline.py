"""
1-Command End-to-End TinyML Pipeline Orchestrator for VitalX v2.2.

Usage:
  # Bootstrap mode (generates synthetic bootstrap dataset, trains, exports C99, verifies parity):
  python ml/run_pipeline.py
  python -m ml.run_pipeline

  # Real single-subject mode (trains on valid vitalx_sets_*.csv files in ml/data/real/):
  python ml/run_pipeline.py --real-dir ml/data/real

  # Hybrid mode (combines real sessions + bootstrap prior while collecting early days):
  python ml/run_pipeline.py --real-dir ml/data/real --include-bootstrap
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import List

try:
    from .generate_bootstrap_data import generate_bootstrap_dataset
    from .preprocess import discover_set_csvs
    from .train_and_eval import train_and_export_all
    from .verify_parity import verify_all
except ImportError:
    from generate_bootstrap_data import generate_bootstrap_dataset
    from preprocess import discover_set_csvs
    from train_and_eval import train_and_export_all
    from verify_parity import verify_all


def main() -> None:
    root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description="VitalX v2.2 TinyML Pipeline")
    parser.add_argument("--real-dir", type=Path, default=None, help="Directory with real vitalx_sets_*.csv files")
    parser.add_argument("--include-bootstrap", action="store_true", help="Include bootstrap_sets.csv alongside real data")
    parser.add_argument(
        "--firmware-dir",
        type=Path,
        default=root / "firmware" / "vitalx_v2_2",
        help="Output directory for generated C99 headers (default: firmware/vitalx_v2_2)",
    )
    parser.add_argument(
        "--artifacts-dir",
        type=Path,
        default=root / "ml" / "artifacts",
        help="Output directory for evaluation_report.json (default: ml/artifacts)",
    )
    parser.add_argument(
        "--bootstrap-csv",
        type=Path,
        default=root / "ml" / "data" / "bootstrap_sets.csv",
        help="Path to bootstrap_sets.csv (default: ml/data/bootstrap_sets.csv)",
    )
    args = parser.parse_args()

    bootstrap_csv: Path = args.bootstrap_csv
    firmware_dir: Path = args.firmware_dir
    artifacts_dir: Path = args.artifacts_dir

    csv_paths: List[Path] = []
    if args.real_dir is not None:
        real_csvs = discover_set_csvs(args.real_dir)
        csv_paths.extend(real_csvs)
        if args.include_bootstrap:
            if not bootstrap_csv.exists():
                generate_bootstrap_dataset(bootstrap_csv)
            csv_paths.append(bootstrap_csv)
    else:
        generate_bootstrap_dataset(bootstrap_csv)
        csv_paths.append(bootstrap_csv)

    print(f"[1/3] Training & GroupKFold CV on {len(csv_paths)} CSV file(s)...")
    report = train_and_export_all(csv_paths, firmware_dir=firmware_dir, artifacts_dir=artifacts_dir)

    selected = {
        ckpt: report["checkpoints"][ckpt]["selected_model"]
        for ckpt in ("t30", "t60")
    }
    print("[2/3] Verifying C99 header parity vs Python...")
    parity = verify_all(csv_paths, firmware_dir=firmware_dir, selected_models=selected)
    report["parity"] = parity

    report_path = artifacts_dir / "evaluation_report.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    print("[3/3] Done! Summary:")
    for ckpt in ("t30", "t60"):
        info = report["checkpoints"][ckpt]
        sel = info["selected_model"]
        base_mae = info["cv_scores"]["Baseline_ExpDecay"]["mae"]
        sel_mae = info["cv_scores"][sel]["mae"]
        sel_r2 = info["cv_scores"][sel]["r2"]
        flash_b = info["export"]["flash_bytes"]
        max_diff = parity[ckpt]["max_abs_diff_sec"]
        print(
            f"  - {ckpt.upper()}: Selected {sel} | GroupKFold MAE={sel_mae:.2f}s "
            f"(Baseline={base_mae:.2f}s) | R2={sel_r2:.4f} | Flash={flash_b} B | "
            f"C99 Parity max_diff={max_diff:.6f}s"
        )


if __name__ == "__main__":
    main()
