"""
Physiologically Grounded Synthetic Bootstrap Dataset Generator for VitalX v2.2.

IMPORTANT TRANSPARENCY NOTE:
This script generates a clearly marked BOOTSTRAP dataset (`data_origin = bootstrap_synthetic_v1`)
modeling a single athlete performing Pull-up and Push-up training sets across 16 distinct days.
It exists so Firmware v2.2 ships with verified C99 TinyML headers BEFORE multi-day real data
collection completes. Once real sets are collected via the Companion Web App and placed in
`ml/data/real/`, run `python ml/run_pipeline.py --real-dir ml/data/real` to replace bootstrap
weights with real single-subject models.

Ground-truth recovery dynamics use a NON-CIRCULAR bi-exponential autonomic + neuromuscular
fatigue model (fast vagal reactivation + slow sympathetic/metabolic clearance + local
muscular fatigue by exercise & set number) coupled with empirical rep-retention outcomes.
"""

from __future__ import annotations

import csv
import math
import random
from pathlib import Path
from typing import Dict, List


def clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def generate_bootstrap_dataset(
    out_csv: Path,
    n_days: int = 16,
    sets_per_day: int = 12,
    seed: int = 20261204,
) -> List[Dict[str, object]]:
    rng = random.Random(seed)
    rows: List[Dict[str, object]] = []

    for day in range(1, n_days + 1):
        day_id = f"2026-11-{day:02d}"
        # Day-to-day readiness variation (sleep/stress/recovery state)
        day_fatigue = rng.gauss(0.0, 0.14)  # >0 = more fatigued day
        hr_rest_base = clamp(66.0 + 4.5 * day_fatigue + rng.gauss(0.0, 2.2), 56.0, 82.0)
        rmssd_rest_base = clamp(56.0 - 11.0 * day_fatigue + rng.gauss(0.0, 6.0), 28.0, 92.0)

        # Alternate blocks of Pull-ups and Push-ups within each training day
        exercises = ["PULLUP"] * (sets_per_day // 2) + ["PUSHUP"] * (sets_per_day - sets_per_day // 2)
        if day % 2 == 0:
            exercises.reverse()

        set1_reps: Dict[str, int] = {}
        cv_drift = 0.0

        for idx_in_day, ex_name in enumerate(exercises, start=1):
            ex_type = 1.0 if ex_name == "PULLUP" else 0.0
            set_idx = idx_in_day

            # Realistic TUT & baseline rep count for Pull-up vs Push-up
            if ex_name == "PULLUP":
                base_reps = int(round(clamp(10.0 - 1.5 * day_fatigue + rng.gauss(0.0, 1.0), 6, 14)))
                tut_sec = clamp(rng.gauss(34.0 + 2.2 * (set_idx - 1) * 0.3, 6.5), 16.0, 62.0)
                peak_delta = rng.gauss(78.0, 7.5) + 0.42 * tut_sec + 1.8 * (set_idx - 1)
                neuro_tau = 72.0 + 18.0 * day_fatigue + 4.8 * (set_idx - 1) + 0.35 * tut_sec
            else:
                base_reps = int(round(clamp(24.0 - 3.0 * day_fatigue + rng.gauss(0.0, 2.0), 14, 34)))
                tut_sec = clamp(rng.gauss(42.0 + 2.5 * (set_idx - 1) * 0.25, 8.0), 20.0, 78.0)
                peak_delta = rng.gauss(64.0, 6.8) + 0.35 * tut_sec + 1.5 * (set_idx - 1)
                neuro_tau = 56.0 + 14.0 * day_fatigue + 3.6 * (set_idx - 1) + 0.28 * tut_sec

            if ex_name not in set1_reps:
                set1_reps[ex_name] = base_reps

            # Cardiovascular drift accumulates nonlinearly over the session
            cv_drift = clamp(cv_drift + rng.uniform(0.6, 1.9) + 0.25 * ex_type, 0.0, 22.0)
            hr_rest_eff = hr_rest_base + 0.65 * cv_drift

            # Clean settled post-exercise peak HR
            clean_peak_hr = clamp(hr_rest_eff + peak_delta + rng.gauss(0.0, 3.0), 112.0, 188.0)
            amp = max(25.0, clean_peak_hr - hr_rest_eff)

            # Bi-exponential HR recovery:
            # fast vagal component (tau_fast ~ 22-40s) + slow sympathetic/metabolic (tau_slow ~ 85-165s)
            vagal_frac = clamp(0.56 - 0.032 * (set_idx - 1) - 0.14 * day_fatigue - 0.05 * ex_type + rng.gauss(0.0, 0.04), 0.28, 0.72)
            tau_fast = clamp(24.0 + 6.5 * day_fatigue + 1.3 * (set_idx - 1) + 2.5 * ex_type + rng.gauss(0.0, 3.0), 15.0, 50.0)
            tau_slow = clamp(95.0 + 22.0 * day_fatigue + 6.5 * (set_idx - 1) + 12.0 * ex_type + 0.35 * tut_sec + rng.gauss(0.0, 10.0), 60.0, 210.0)

            def hr_at(t: float) -> float:
                decay = vagal_frac * math.exp(-t / tau_fast) + (1.0 - vagal_frac) * math.exp(-t / tau_slow)
                return hr_rest_eff + amp * decay

            # Simulated sensor readings at t=30s and t=60s (with realistic wearable noise)
            hr_30_true = hr_at(30.0)
            hr_60_true = hr_at(60.0)
            hr_at_30s = clamp(hr_30_true + rng.gauss(0.0, 1.8), 60.0, clean_peak_hr)
            hr_at_60s = clamp(hr_60_true + rng.gauss(0.0, 1.6), 58.0, hr_at_30s + 2.0)

            hrr30 = clean_peak_hr - hr_at_30s
            hrr60 = clean_peak_hr - hr_at_60s

            # Post-set RMSSD at t=30s (suppressed by sympathetic drive + fatigue)
            suppression = clamp(0.28 + 0.38 * math.exp(-0.025 * (clean_peak_hr - hr_rest_base)) - 0.02 * (set_idx - 1), 0.15, 0.75)
            rmssd_at_30s = clamp(rmssd_rest_base * suppression + rng.gauss(0.0, 3.8), 6.0, 85.0)

            # Empirical physiological readiness time t_phys:
            # First time t in [35..180] where HR drops <= hr_rest_eff + 16 BPM AND >= 70% amplitude recovered
            t_phys = 180.0
            hr_thresh = hr_rest_eff + 16.0
            for t_sec in range(35, 181):
                h_t = hr_at(float(t_sec))
                frac_rec = (clean_peak_hr - h_t) / amp
                if h_t <= hr_thresh and frac_rec >= 0.70:
                    t_phys = float(t_sec)
                    break

            # Blend autonomic readiness with local neuromuscular recovery (Pull-ups demand more CNS/grip rest)
            true_needed_rest = clamp(
                0.58 * t_phys + 0.42 * neuro_tau + (8.0 if rmssd_at_30s < 18.0 else 0.0) + rng.gauss(0.0, 4.5),
                45.0,
                180.0,
            )

            # Simulate the actual rest taken during data collection (randomized around 60..145s
            # to prevent circularity and span both under-rested and over-rested trials!)
            rest_given_sec = clamp(true_needed_rest + rng.gauss(0.0, 18.0), 45.0, 175.0)

            # Empirical subsequent-set performance outcome given rest_given_sec vs true_needed_rest
            rest_deficit = true_needed_rest - rest_given_sec  # >0 means under-rested
            if rest_deficit > 0:
                retention = clamp(0.96 - 0.0055 * rest_deficit - 0.012 * max(0, set_idx - 4) + rng.gauss(0.0, 0.025), 0.55, 1.02)
            else:
                retention = clamp(0.98 - 0.010 * max(0, set_idx - 5) + rng.gauss(0.0, 0.02), 0.78, 1.04)

            reps_next = max(2, int(round(set1_reps[ex_name] * retention)))
            rpe = int(round(clamp(6.8 + 0.06 * max(0.0, rest_deficit) + 0.22 * (set_idx - 1) + 0.5 * ex_type + rng.gauss(0.0, 0.5), 5.0, 10.0)))
            next_set_ready = 1 if (retention >= 0.88 and rpe <= 8) else 0

            hr_reserve_pct = clamp((clean_peak_hr - hr_rest_base) / max(10.0, 195.0 - hr_rest_base) * 100.0, 10.0, 100.0)

            rows.append({
                "session_day": day_id,
                "data_origin": "bootstrap_synthetic_v1",
                "ex_type_str": ex_name,
                "ex_type": round(ex_type, 1),
                "set_idx": set_idx,
                "tut_sec": round(tut_sec, 1),
                "hr_rest": round(hr_rest_base, 1),
                "clean_peak_hr": round(clean_peak_hr, 1),
                "hr_reserve_pct": round(hr_reserve_pct, 2),
                "hr_at_30s": round(hr_at_30s, 1),
                "hrr30": round(hrr30, 1),
                "rmssd_at_30s": round(rmssd_at_30s, 1),
                "hr_at_60s": round(hr_at_60s, 1),
                "hrr60": round(hrr60, 1),
                "cv_drift": round(cv_drift, 2),
                "t_phys_sec": round(t_phys, 1),
                "rest_given_sec": round(rest_given_sec, 1),
                "reps_set1": set1_reps[ex_name],
                "reps_next_set": reps_next,
                "rep_retention_pct": round(retention * 100.0, 1),
                "rpe_1_10": rpe,
                "next_set_ready": next_set_ready,
                "sqi_mean": round(clamp(rng.gauss(86.0, 6.0), 65.0, 99.0), 1),
            })

    out_csv.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = list(rows[0].keys())
    with out_csv.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    return rows


if __name__ == "__main__":
    default_out = Path(__file__).resolve().parent / "data" / "bootstrap_sets.csv"
    data = generate_bootstrap_dataset(default_out)
    print(f"Generated {len(data)} synthetic bootstrap sets -> {default_out}")
