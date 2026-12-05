"""
Preprocessing & Non-Circular Empirical Ground-Truth Labeling for VitalX v2.2.

Supports:
  - Per-set summary CSVs exported directly by the VitalX Companion Web App
    (`vitalx_sets_*.csv`) or `bootstrap_sets.csv`, which record `t_phys_sec`
    alongside HRR30/HRR60/HRV/CVDrift features and subsequent-set outcomes.
  - Raw 2 Hz telemetry stream CSVs (`vitalx_telemetry_*.csv`) are NOT training
    inputs and are cleanly skipped/rejected with a warning.

Why non-circular?
  The target label `optimal_rest_sec` NEVER uses `ml_rest_pred` or the firmware's
  exponential-decay prediction. Instead, it combines:
    (A) Empirical physiological recovery time (`t_phys_sec`) recorded in the set CSV
    (B) Subsequent-set human performance outcome (`rep_retention_pct`, `rpe_1_10`, `next_set_ready`)
        relative to the actual `rest_given_sec` taken before that next set.
"""

from __future__ import annotations

import csv
import math
import warnings
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

STREAM_SIGNAL_COLUMNS = {"timestamp_iso", "elapsed_s", "BPM", "State", "RestSec", "CleanPeak"}
REQUIRED_SET_COLUMNS = {
    "tut_sec",
    "hrr30",
    "hrr60",
    "cv_drift",
    "sqi_mean",
    "rest_given_sec",
    "rep_retention_pct",
    "rpe_1_10",
}

FEATURES_T30: List[str] = [
    "ex_type",
    "tut_sec",
    "set_idx",
    "clean_peak_hr",
    "hr_reserve_pct",
    "hrr30",
    "hr_above_rest_30",
    "rmssd_at_30s",
    "cv_drift",
]

FEATURES_T60: List[str] = FEATURES_T30 + [
    "hrr60",
    "hr_above_rest_60",
]


def _f(row: Dict[str, str], key: str, default: float = 0.0) -> float:
    raw = row.get(key, "")
    if raw is None or str(raw).strip() == "":
        return default
    try:
        v = float(raw)
        return v if math.isfinite(v) else default
    except ValueError:
        return default


def clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def compute_empirical_optimal_rest(row: Dict[str, float]) -> float:
    """
    Compute non-circular empirical ground-truth optimal rest time y* (seconds) in [45, 180].

    Logic:
      - Start from observed physiological readiness time `t_phys_sec` (if recorded),
        otherwise fall back to `rest_given_sec`.
      - Evaluate subsequent-set performance:
          * rep_retention < 88% indicates insufficient recovery during `rest_given_sec`:
            add empirical recovery deficit proportional to rep drop (+2.5s per 1% below 90%,
            plus +10s if RPE >= 9 and not ready).
          * rep_retention >= 95% and RPE <= 7 and next_set_ready == 1 indicates full recovery:
            pull target toward min(rest_given_sec, t_phys_sec) to avoid over-resting.
          * Otherwise blend physiological readiness and observed effective rest.
    """
    t_phys = row.get("t_phys_sec", 0.0)
    rest_given = row.get("rest_given_sec", 90.0)
    retention = row.get("rep_retention_pct", 92.0)
    rpe = row.get("rpe_1_10", 7.5)
    ready = row.get("next_set_ready", 1.0)

    if t_phys <= 10.0:
        t_phys = rest_given

    if retention < 88.0 or (ready < 0.5 and rpe >= 9.0):
        # Under-rested: true needed rest exceeds what was taken
        deficit_sec = max(0.0, 90.0 - retention) * 2.4 + (10.0 if rpe >= 9.0 else 0.0)
        emp_needed = max(t_phys, rest_given + deficit_sec)
        y_star = 0.45 * t_phys + 0.55 * emp_needed
    elif retention >= 95.0 and rpe <= 7.0 and ready >= 0.5:
        # Fully recovered / possibly over-rested
        y_star = 0.65 * min(t_phys, rest_given) + 0.35 * t_phys
    else:
        # Near-optimal window: gently nudge by small retention deviation from 92%
        nudge = (92.0 - retention) * 1.4
        y_star = 0.55 * t_phys + 0.45 * (rest_given + nudge)

    return round(clamp(y_star, 45.0, 180.0), 2)


def _validate_set_header(fieldnames: Optional[Sequence[str]], filename: str = "") -> Tuple[bool, str]:
    cols = {c.strip() for c in (fieldnames or []) if c and c.strip()}
    if not cols:
        return False, "empty or missing CSV header"
    if filename.startswith("vitalx_telemetry_") or len(cols & STREAM_SIGNAL_COLUMNS) >= 2:
        return False, "detected 2 Hz telemetry stream header instead of per-set summary schema"

    missing = sorted(REQUIRED_SET_COLUMNS - cols)
    if "clean_peak_hr" not in cols and "clean_peak" not in cols:
        missing.append("clean_peak_hr|clean_peak")
    if "rmssd_at_30s" not in cols and "hrv_30s" not in cols:
        missing.append("rmssd_at_30s|hrv_30s")
    if "ex_type" not in cols and "ex_type_str" not in cols:
        missing.append("ex_type|ex_type_str")
    if missing:
        return False, f"missing required set-summary column(s): {', '.join(missing)}"
    return True, ""


def discover_set_csvs(real_dir: Path) -> List[Path]:
    """Discover valid per-set summary CSVs in `real_dir`, skipping stream/non-set CSVs with warnings."""
    real_dir = Path(real_dir)
    if not real_dir.is_dir():
        raise FileNotFoundError(f"Real data directory not found: {real_dir}")

    all_csvs = sorted(real_dir.glob("*.csv"))
    if not all_csvs:
        raise FileNotFoundError(
            f"No CSV files found in {real_dir}. Export per-set summaries (vitalx_sets_*.csv) "
            f"via 'Export Sets CSV' in the Companion Web App."
        )

    valid_csvs: List[Path] = []
    for p in all_csvs:
        if p.name.startswith("vitalx_telemetry_"):
            warnings.warn(
                f"Skipping stream CSV '{p.name}' in {real_dir}: ML training requires "
                f"per-set summary CSVs (vitalx_sets_*.csv from 'Export Sets CSV'), not 'Export Stream CSV'.",
                UserWarning,
                stacklevel=2,
            )
            continue
        with p.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            ok, reason = _validate_set_header(reader.fieldnames, p.name)
        if not ok:
            warnings.warn(
                f"Skipping non-set CSV '{p.name}' in {real_dir}: {reason}. "
                f"Use 'Export Sets CSV' (vitalx_sets_*.csv), not 'Export Stream CSV'.",
                UserWarning,
                stacklevel=2,
            )
            continue
        valid_csvs.append(p)

    if not valid_csvs:
        raise ValueError(
            f"No valid per-set summary CSVs (vitalx_sets_*.csv) found in {real_dir}. "
            f"Found {len(all_csvs)} non-set/stream CSV(s). Please export using 'Export Sets CSV', "
            f"not 'Export Stream CSV' (vitalx_telemetry_*.csv)."
        )
    return valid_csvs


def load_set_csvs(
    paths: Sequence[Path],
    min_sqi: float = 55.0,
    allow_replay: bool = False,
) -> List[Dict[str, object]]:
    """Load, schema-validate, quality-filter, feature-engineer, and non-circularly label set records."""
    records: List[Dict[str, object]] = []
    for path_item in paths:
        p = Path(path_item)
        if p.name.startswith("vitalx_telemetry_"):
            warnings.warn(
                f"Skipping stream CSV '{p}': expected per-set summary schema (vitalx_sets_*.csv), "
                f"not 2 Hz telemetry stream.",
                UserWarning,
                stacklevel=2,
            )
            continue

        with p.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            ok, reason = _validate_set_header(reader.fieldnames, p.name)
            if not ok:
                warnings.warn(
                    f"Skipping non-set CSV '{p}': {reason}",
                    UserWarning,
                    stacklevel=2,
                )
                continue

            warned_replay = False
            for raw in reader:
                origin = (raw.get("data_origin") or "").strip() or "real_user_session"
                if not allow_replay and origin.lower() in ("replay_demo", "demo_replay"):
                    if not warned_replay:
                        warnings.warn(
                            f"Skipping demo replay rows in '{p.name}' (data_origin={origin}); "
                            f"demo replay data cannot contaminate real-user training.",
                            UserWarning,
                            stacklevel=2,
                        )
                        warned_replay = True
                    continue

                sqi = _f(raw, "sqi_mean", 0.0)
                if sqi < min_sqi:
                    continue

                ex_str = ((raw.get("ex_type_str") or "").strip() or (raw.get("ex_type") or "").strip()).upper()
                if ex_str in ("1", "1.0", "PULLUP", "PULL"):
                    ex_type = 1.0
                elif ex_str in ("0", "0.0", "PUSHUP", "PUSH"):
                    ex_type = 0.0
                else:
                    continue

                hr_rest = _f(raw, "hr_rest", 70.0)
                clean_peak = _f(raw, "clean_peak_hr", _f(raw, "clean_peak", 0.0))
                if clean_peak < 85.0 or clean_peak > 210.0:
                    continue

                hr_at_30s = _f(raw, "hr_at_30s", clean_peak - _f(raw, "hrr30", 20.0))
                hrr30 = _f(raw, "hrr30", clean_peak - hr_at_30s)
                hr_at_60s = _f(raw, "hr_at_60s", clean_peak - _f(raw, "hrr60", 35.0))
                hrr60 = _f(raw, "hrr60", clean_peak - hr_at_60s)
                tut_sec = clamp(_f(raw, "tut_sec", 35.0), 5.0, 180.0)
                set_idx = clamp(_f(raw, "set_idx", 1.0), 1.0, 20.0)
                rmssd_at_30s = clamp(_f(raw, "rmssd_at_30s", _f(raw, "hrv_30s", 24.0)), 3.0, 150.0)
                cv_drift = clamp(_f(raw, "cv_drift", 0.0), -5.0, 35.0)
                hr_reserve_pct = _f(
                    raw,
                    "hr_reserve_pct",
                    clamp((clean_peak - hr_rest) / max(10.0, 195.0 - hr_rest) * 100.0, 5.0, 100.0),
                )

                rec: Dict[str, object] = {
                    "session_day": (raw.get("session_day") or "").strip() or p.stem,
                    "data_origin": origin,
                    "ex_type": ex_type,
                    "tut_sec": tut_sec,
                    "set_idx": set_idx,
                    "hr_rest": hr_rest,
                    "clean_peak_hr": clean_peak,
                    "hr_reserve_pct": hr_reserve_pct,
                    "hr_at_30s": hr_at_30s,
                    "hr_above_rest_30": round(hr_at_30s - hr_rest, 2),
                    "hrr30": hrr30,
                    "rmssd_at_30s": rmssd_at_30s,
                    "hr_at_60s": hr_at_60s,
                    "hr_above_rest_60": round(hr_at_60s - hr_rest, 2),
                    "hrr60": hrr60,
                    "cv_drift": cv_drift,
                    "t_phys_sec": _f(raw, "t_phys_sec", 0.0),
                    "rest_given_sec": _f(raw, "rest_given_sec", 90.0),
                    "rep_retention_pct": _f(raw, "rep_retention_pct", 92.0),
                    "rpe_1_10": _f(raw, "rpe_1_10", 7.5),
                    "next_set_ready": _f(raw, "next_set_ready", 1.0),
                    "sqi_mean": sqi,
                }
                rec["optimal_rest_sec"] = compute_empirical_optimal_rest(rec)  # type: ignore[arg-type]
                records.append(rec)

    return records


def extract_xy_groups(
    records: Sequence[Dict[str, object]],
    feature_names: Sequence[str],
) -> Tuple[List[List[float]], List[float], List[str]]:
    X: List[List[float]] = []
    y: List[float] = []
    groups: List[str] = []
    for rec in records:
        X.append([float(rec[f]) for f in feature_names])
        y.append(float(rec["optimal_rest_sec"]))
        groups.append(str(rec["session_day"]))
    return X, y, groups


def baseline_exponential_decay_predict(rec: Dict[str, object], checkpoint: str = "t30") -> float:
    """
    Reference mono-exponential decay baseline (upgraded version of code_on_dinh1.ino)
    for honest ablation comparison against TinyML models.
    """
    hr_rest = float(rec["hr_rest"])
    hr_peak = float(rec["clean_peak_hr"])
    hr_now = float(rec["hr_at_30s"]) if checkpoint == "t30" else float(rec["hr_at_60s"])
    elapsed = 30.0 if checkpoint == "t30" else 60.0
    rmssd = float(rec["rmssd_at_30s"])
    hr_target = hr_rest + 14.0

    if hr_now <= hr_target:
        return clamp(elapsed + 10.0, 45.0, 180.0)

    tau = 65.0
    if hr_peak > hr_now + 2.0 and hr_now > hr_rest + 1.0:
        ratio = (hr_peak - hr_rest) / (hr_now - hr_rest)
        if ratio > 1.05:
            obs_tau = clamp(elapsed / math.log(ratio), 25.0, 160.0)
            tau = 0.50 * 65.0 + 0.50 * obs_tau

    if 1.0 < rmssd < 25.0:
        tau *= 1.0 + ((25.0 - rmssd) / 25.0) * 0.20

    rem = tau * math.log(max(1.0, hr_now - hr_rest) / max(1.0, hr_target - hr_rest))
    return clamp(elapsed + rem, 45.0, 180.0)
