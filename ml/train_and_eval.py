"""
TinyML Model Training, GroupKFold Evaluation, Ablation Study & C99 Export for VitalX v2.2.

Features:
  - Strict GroupKFold (Leave-Days-Out) CV grouped by `session_day` so sets from the
    same workout day NEVER leak between train and validation folds.
  - Compares 5 families:
      1. Baseline Mono-Exponential Decay Heuristic (from firmware physics)
      2. Ridge Regression (linear baseline)
      3. RandomForestRegressor (compact, flash-bounded)
      4. ExtraTreesRegressor (compact, flash-bounded)
      5. GradientBoostingRegressor (compact, shallow trees)
  - Uses scikit-learn automatically when installed; falls back cleanly to
    `models_pure.py` with identical C99 export format when sklearn is unavailable.
  - Performs Feature Ablation Study (removing HRV, CVDrift, HRR, or Exercise/TUT).
  - Exports winning T30 and T60 models directly to:
      firmware/vitalx_v2_2/vitalx_model_t30.h
      firmware/vitalx_v2_2/vitalx_model_t60.h
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable, Dict, List, Sequence, Tuple

try:
    from .export_c99 import export_model_to_c99
    from .models_pure import (
        PureForestRegressor,
        PureGBRRegressor,
        PureRidgeRegressor,
        compute_metrics,
    )
    from .preprocess import (
        FEATURES_T30,
        FEATURES_T60,
        baseline_exponential_decay_predict,
        extract_xy_groups,
        load_set_csvs,
    )
except ImportError:
    from export_c99 import export_model_to_c99
    from models_pure import (
        PureForestRegressor,
        PureGBRRegressor,
        PureRidgeRegressor,
        compute_metrics,
    )
    from preprocess import (
        FEATURES_T30,
        FEATURES_T60,
        baseline_exponential_decay_predict,
        extract_xy_groups,
        load_set_csvs,
    )

MAX_FLASH_BYTES_PER_MODEL = 20480

try:
    from sklearn.ensemble import (
        ExtraTreesRegressor as SkExtraTrees,
        GradientBoostingRegressor as SkGBR,
        RandomForestRegressor as SkRandomForest,
    )
    from sklearn.linear_model import Ridge as SkRidge

    HAS_SKLEARN = True
except ImportError:
    HAS_SKLEARN = False


def make_group_folds(groups: Sequence[str], n_splits: int = 5) -> List[Tuple[List[int], List[int]]]:
    """Deterministic GroupKFold splitting unique session_days across folds."""
    unique_days = sorted(set(groups))
    k = min(n_splits, len(unique_days))
    if k < 2:
        # Single-day fallback: split chronologically 80/20
        n = len(groups)
        split = max(1, int(0.8 * n))
        return [(list(range(split)), list(range(split, n)))]

    day_to_fold = {d: idx % k for idx, d in enumerate(unique_days)}
    folds: List[Tuple[List[int], List[int]]] = []
    for fold_id in range(k):
        val_idx = [i for i, g in enumerate(groups) if day_to_fold[g] == fold_id]
        tr_idx = [i for i, g in enumerate(groups) if day_to_fold[g] != fold_id]
        if tr_idx and val_idx:
            folds.append((tr_idx, val_idx))
    return folds


def build_candidates() -> Dict[str, Callable[[], object]]:
    """Build compact ESP32-friendly model factories (keeping flash < 25 KB per model)."""
    if HAS_SKLEARN:
        return {
            "Ridge": lambda: SkRidge(alpha=5.0),
            "RandomForest": lambda: SkRandomForest(
                n_estimators=24, max_depth=6, min_samples_leaf=3, max_features=0.80, random_state=42
            ),
            "ExtraTrees": lambda: SkExtraTrees(
                n_estimators=28, max_depth=6, min_samples_leaf=3, max_features=0.80, random_state=42
            ),
            "GradientBoosting": lambda: SkGBR(
                n_estimators=40, learning_rate=0.08, max_depth=3, min_samples_leaf=4, random_state=42
            ),
        }

    return {
        "Ridge": lambda: PureRidgeRegressor(alpha=5.0),
        "RandomForest": lambda: PureForestRegressor(
            n_estimators=24, max_depth=6, min_samples_leaf=3, max_features_ratio=0.80,
            extra_random=False, bootstrap=True, seed=42
        ),
        "ExtraTrees": lambda: PureForestRegressor(
            n_estimators=28, max_depth=6, min_samples_leaf=3, max_features_ratio=0.80,
            extra_random=True, bootstrap=False, seed=42
        ),
        "GradientBoosting": lambda: PureGBRRegressor(
            n_estimators=40, learning_rate=0.08, max_depth=3, min_samples_leaf=4, seed=42
        ),
    }


def evaluate_group_cv(
    factory: Callable[[], object],
    X: Sequence[Sequence[float]],
    y: Sequence[float],
    folds: Sequence[Tuple[List[int], List[int]]],
) -> Tuple[dict, List[float]]:
    oof_preds: List[float] = [float("nan")] * len(y)
    eval_y: List[float] = []
    eval_pred: List[float] = []
    for tr_idx, val_idx in folds:
        X_tr = [X[i] for i in tr_idx]
        y_tr = [y[i] for i in tr_idx]
        X_val = [X[i] for i in val_idx]
        model = factory()
        model.fit(X_tr, y_tr)
        preds = model.predict(X_val)
        for j, idx in enumerate(val_idx):
            p = float(preds[j])
            oof_preds[idx] = p
            eval_y.append(float(y[idx]))
            eval_pred.append(p)
    return compute_metrics(eval_y, eval_pred), oof_preds


def run_ablation(
    best_factory: Callable[[], object],
    records: Sequence[Dict[str, object]],
    full_features: Sequence[str],
    folds: Sequence[Tuple[List[int], List[int]]],
) -> Dict[str, dict]:
    ablation_groups = {
        "Full Features": list(full_features),
        "No HRV (drop rmssd_at_30s)": [f for f in full_features if f != "rmssd_at_30s"],
        "No CVDrift (drop cv_drift, set_idx)": [f for f in full_features if f not in ("cv_drift", "set_idx")],
        "No Exercise/TUT (drop ex_type, tut_sec)": [f for f in full_features if f not in ("ex_type", "tut_sec")],
        "HR-Only (peak + hrr + hr_at_t)": [f for f in full_features if "hr" in f],
    }
    results: Dict[str, dict] = {}
    for label, feats in ablation_groups.items():
        if not feats:
            continue
        X_ab, y_ab, _ = extract_xy_groups(records, feats)
        metrics, _ = evaluate_group_cv(best_factory, X_ab, y_ab, folds)
        results[label] = metrics
    return results


def train_and_export_all(
    csv_paths: Sequence[Path],
    firmware_dir: Path,
    artifacts_dir: Path,
) -> dict:
    records = load_set_csvs(csv_paths)
    if len(records) < 12:
        raise ValueError(f"Need at least 12 quality-filtered sets to train; found {len(records)}.")

    origins = sorted(set(str(r["data_origin"]) for r in records))
    data_origin = "+".join(origins)
    candidates = build_candidates()
    backend = "scikit-learn" if HAS_SKLEARN else "pure-python-cart"

    report: Dict[str, object] = {
        "backend": backend,
        "n_records": len(records),
        "n_days": len(set(str(r["session_day"]) for r in records)),
        "data_origin": data_origin,
        "checkpoints": {},
    }

    for ckpt, feat_list in (("t30", FEATURES_T30), ("t60", FEATURES_T60)):
        X, y, groups = extract_xy_groups(records, feat_list)
        folds = make_group_folds(groups, n_splits=5)

        # 1. Baseline physics heuristic (evaluated on exact same validation indices as CV folds)
        eval_indices = [idx for _, val_idx in folds for idx in val_idx]
        base_y = [y[i] for i in eval_indices]
        base_preds = [baseline_exponential_decay_predict(records[i], ckpt) for i in eval_indices]
        model_scores: Dict[str, dict] = {
            "Baseline_ExpDecay": compute_metrics(base_y, base_preds),
        }

        # 2. Evaluate ML candidates with GroupKFold CV
        for name, factory in candidates.items():
            metrics, _ = evaluate_group_cv(factory, X, y, folds)
            model_scores[name] = metrics

        # Pick best tree ensemble (C99-exportable) by lowest GroupKFold MAE
        tree_names = ["RandomForest", "ExtraTrees", "GradientBoosting"]
        best_name = min(tree_names, key=lambda n: (model_scores[n]["mae"], model_scores[n]["rmse"]))
        best_metrics = model_scores[best_name]

        # 3. Ablation study on winning architecture
        ablation = run_ablation(candidates[best_name], records, feat_list, folds)

        # 4. Fit winning model on full dataset and export C99 header
        final_model = candidates[best_name]()
        final_model.fit(X, y)

        out_header = firmware_dir / f"vitalx_model_{ckpt}.h"
        export_info = export_model_to_c99(
            model=final_model,
            out_path=out_header,
            model_id=ckpt,
            feature_names=feat_list,
            model_kind=f"{best_name} ({backend})",
            data_origin=data_origin,
            cv_mae=best_metrics["mae"],
            cv_rmse=best_metrics["rmse"],
            cv_r2=best_metrics["r2"],
        )
        if int(export_info["flash_bytes"]) > MAX_FLASH_BYTES_PER_MODEL:
            raise AssertionError(
                f"{ckpt} model flash footprint {export_info['flash_bytes']} B exceeds "
                f"budget {MAX_FLASH_BYTES_PER_MODEL} B"
            )

        report["checkpoints"][ckpt] = {
            "selected_model": best_name,
            "cv_scores": model_scores,
            "ablation": ablation,
            "export": export_info,
            "features": feat_list,
        }

    artifacts_dir.mkdir(parents=True, exist_ok=True)
    report_path = artifacts_dir / "evaluation_report.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


if __name__ == "__main__":
    root = Path(__file__).resolve().parent.parent
    bootstrap = root / "ml" / "data" / "bootstrap_sets.csv"
    rep = train_and_export_all(
        [bootstrap],
        firmware_dir=root / "firmware" / "vitalx_v2_2",
        artifacts_dir=root / "ml" / "artifacts",
    )
    print(json.dumps(rep, indent=2))
