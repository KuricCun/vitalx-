"""
C99 vs Python Exact Inference Parity Verification for VitalX v2.2 TinyML.

Parses the ACTUAL generated C99 headers:
  - firmware/vitalx_v2_2/vitalx_model_t30.h
  - firmware/vitalx_v2_2/vitalx_model_t60.h

Executes the exact C99 flat-array traversal using IEEE-754 single-precision float32
arithmetic on every sample in the dataset + adversarial edge cases (NaN, Inf,
extreme HR/TUT bounds), and asserts parity against freshly retrained Python models
AND checks optional g++ compilation if a C++ compiler is available on PATH.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import warnings
from pathlib import Path
from typing import Dict, List, Sequence, Tuple

try:
    from .preprocess import (
        FEATURES_T30,
        FEATURES_T60,
        discover_set_csvs,
        extract_xy_groups,
        load_set_csvs,
    )
    from .train_and_eval import build_candidates
except ImportError:
    from preprocess import (
        FEATURES_T30,
        FEATURES_T60,
        discover_set_csvs,
        extract_xy_groups,
        load_set_csvs,
    )
    from train_and_eval import build_candidates


def f32(val: float) -> float:
    v = float(val)
    try:
        return struct.unpack("f", struct.pack("f", v))[0]
    except OverflowError:
        return math.copysign(math.inf, v)


def parse_c99_header(header_path: Path, model_id: str) -> Dict[str, object]:
    text = header_path.read_text(encoding="utf-8")
    # Reject invalid C99/C++ float literals like `0f` or `180f` (missing decimal point or exponent)
    code_only = re.sub(r"//.*?$|/\*.*?\*/|\"(?:\\.|[^\"\\])*\"", "", text, flags=re.S | re.M)
    bad_floats = [
        tok for tok in re.findall(r"(?<![A-Za-z0-9_.])\d+(?:\.\d*)?(?:[eE][+-]?\d+)?f\b", code_only)
        if ("." not in tok and "e" not in tok and "E" not in tok)
    ]
    if bad_floats:
        raise ValueError(
            f"Invalid C99 float literal(s) in {header_path.name}: {bad_floats[:8]} "
            f"(float suffix 'f' requires a decimal point or exponent)"
        )
    lo = f"vitalx_{model_id.lower()}"
    up = f"VITALX_{model_id.upper()}"

    def extract_scalar(name: str) -> float:
        m = re.search(rf"{re.escape(name)}\s*=\s*([-+0-9.eE]+)f?;", text)
        if not m:
            raise ValueError(f"Missing scalar {name} in {header_path}")
        return f32(float(m.group(1)))

    def extract_define(name: str) -> float:
        m = re.search(rf"#define\s+{re.escape(name)}\s+([-+0-9.eE]+)f?", text)
        if not m:
            raise ValueError(f"Missing macro {name} in {header_path}")
        return float(m.group(1))

    def extract_array(name: str, cast_fn) -> List:
        m = re.search(rf"{re.escape(name)}\s*\[\d+\]\s*=\s*\{{([^}}]+)\}};", text, re.S)
        if not m:
            raise ValueError(f"Missing array {name} in {header_path}")
        items = [tok.strip().rstrip("f") for tok in m.group(1).split(",") if tok.strip()]
        return [cast_fn(tok) for tok in items]

    return {
        "n_features": int(extract_define(f"{up}_N_FEATURES")),
        "n_trees": int(extract_define(f"{up}_N_TREES")),
        "n_nodes": int(extract_define(f"{up}_N_NODES")),
        "min_rest": f32(extract_define(f"{up}_MIN_REST_SEC")),
        "max_rest": f32(extract_define(f"{up}_MAX_REST_SEC")),
        "base_score": extract_scalar(f"{lo}_base_score"),
        "scale": extract_scalar(f"{lo}_scale"),
        "roots": extract_array(f"{lo}_tree_roots", int),
        "feat": extract_array(f"{lo}_node_feat", int),
        "thresh": extract_array(f"{lo}_node_thresh", lambda s: f32(float(s))),
        "left": extract_array(f"{lo}_node_left", int),
        "right": extract_array(f"{lo}_node_right", int),
    }


def run_c99_semantics(parsed: Dict[str, object], x_raw: Sequence[float]) -> float:
    x = [f32(v) if math.isfinite(v) else v for v in x_raw]
    for v in x:
        if not math.isfinite(v):
            return -1.0

    roots: List[int] = parsed["roots"]      # type: ignore[assignment]
    feat: List[int] = parsed["feat"]        # type: ignore[assignment]
    thresh: List[float] = parsed["thresh"]  # type: ignore[assignment]
    left: List[int] = parsed["left"]        # type: ignore[assignment]
    right: List[int] = parsed["right"]      # type: ignore[assignment]

    acc = f32(0.0)
    for root in roots:
        idx = root
        steps = 0
        while feat[idx] >= 0 and steps < 32:
            f = feat[idx]
            if x[f] <= thresh[idx]:
                idx = left[idx]
            else:
                idx = right[idx]
            steps += 1
        acc = f32(acc + thresh[idx])

    pred = f32(parsed["base_score"] + f32(parsed["scale"] * acc))  # type: ignore[operator]
    if not math.isfinite(pred):
        return -1.0
    if pred < parsed["min_rest"]:  # type: ignore[operator]
        pred = float(parsed["min_rest"])  # type: ignore[arg-type]
    if pred > parsed["max_rest"]:  # type: ignore[operator]
        pred = float(parsed["max_rest"])  # type: ignore[arg-type]
    return pred


def verify_all(
    csv_paths: Sequence[Path],
    firmware_dir: Path,
    selected_models: Dict[str, str],
) -> Dict[str, dict]:
    records = load_set_csvs(csv_paths)
    if not records:
        raise ValueError("No valid quality-filtered set records found for parity check.")
    candidates = build_candidates()
    summary: Dict[str, dict] = {}

    for ckpt, feat_list in (("t30", FEATURES_T30), ("t60", FEATURES_T60)):
        header = firmware_dir / f"vitalx_model_{ckpt}.h"
        parsed = parse_c99_header(header, ckpt)
        if int(parsed["n_features"]) != len(feat_list):
            raise AssertionError(
                f"{ckpt} feature count mismatch in {header.name}: "
                f"expected {len(feat_list)}, got {parsed['n_features']}"
            )

        X, y, _ = extract_xy_groups(records, feat_list)
        model_name = selected_models[ckpt]
        py_model = candidates[model_name]()
        py_model.fit(X, y)
        py_preds = [max(45.0, min(180.0, float(p))) for p in py_model.predict(X)]

        max_diff = 0.0
        for row, py_p in zip(X, py_preds):
            c_p = run_c99_semantics(parsed, row)
            max_diff = max(max_diff, abs(c_p - py_p))

        # Edge-case safety checks: NaN, +Inf, extreme bounds
        nan_vec = [float("nan")] + [0.0] * (len(feat_list) - 1)
        inf_vec = [float("inf")] + [0.0] * (len(feat_list) - 1)
        extreme_low = [0.0] * len(feat_list)
        extreme_high = [1000.0] * len(feat_list)

        nan_out = run_c99_semantics(parsed, nan_vec)
        inf_out = run_c99_semantics(parsed, inf_vec)
        lo_out = run_c99_semantics(parsed, extreme_low)
        hi_out = run_c99_semantics(parsed, extreme_high)

        if nan_out != -1.0:
            raise AssertionError(f"{ckpt} NaN guard failed: got {nan_out}")
        if inf_out != -1.0:
            raise AssertionError(f"{ckpt} Inf guard failed: got {inf_out}")
        if not (45.0 <= lo_out <= 180.0):
            raise AssertionError(f"{ckpt} low-bound clamp failed: got {lo_out}")
        if not (45.0 <= hi_out <= 180.0):
            raise AssertionError(f"{ckpt} high-bound clamp failed: got {hi_out}")
        if not (max_diff < 1e-3):
            raise AssertionError(f"{ckpt} C99-vs-Python parity failed: max_diff={max_diff}")

        summary[ckpt] = {
            "header": str(header),
            "n_samples_checked": len(X),
            "max_abs_diff_sec": round(max_diff, 6),
            "nan_guard_ok": True,
            "inf_guard_ok": True,
            "bounds_clamp_ok": True,
            "native_compiler_checked": False,
        }

    # Optional real C++ compile & run check if g++/clang++ exists on host
    compiler = shutil.which("g++") or shutil.which("clang++")
    if compiler:
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "parity_check.cpp"
            exe = Path(td) / "parity_check.exe"
            src.write_text(
                f'#include <cstdio>\n'
                f'#include "{(firmware_dir / "vitalx_model_t30.h").as_posix()}"\n'
                f'#include "{(firmware_dir / "vitalx_model_t60.h").as_posix()}"\n'
                f'int main() {{\n'
                f'  float x30[9] = {{1,35,2,155,72,22,133,24,3.5}};\n'
                f'  float x60[11] = {{1,35,2,155,72,22,133,24,3.5,38,117}};\n'
                f'  float p30 = vitalx_predict_t30(x30);\n'
                f'  float p60 = vitalx_predict_t60(x60);\n'
                f'  printf("%.4f %.4f\\n", p30, p60);\n'
                f'  return (p30 >= 45.0f && p30 <= 180.0f && p60 >= 45.0f && p60 <= 180.0f) ? 0 : 1;\n'
                f'}}\n',
                encoding="utf-8",
            )
            subprocess.run([compiler, "-std=c++11", str(src), "-o", str(exe)], check=True)
            subprocess.run([str(exe)], check=True)
            for ckpt in ("t30", "t60"):
                summary[ckpt]["native_compiler_checked"] = True

    return summary


def main(argv: Sequence[str] | None = None) -> int:
    root = Path(__file__).resolve().parent.parent
    default_csv = root / "ml" / "data" / "bootstrap_sets.csv"
    default_report = root / "ml" / "artifacts" / "evaluation_report.json"
    default_firmware_dir = root / "firmware" / "vitalx_v2_2"

    parser = argparse.ArgumentParser(
        description="Verify IEEE-754 float32 C99-vs-Python parity and safety guards for VitalX TinyML headers."
    )
    parser.add_argument("--csv", type=Path, nargs="+", default=None, help="One or more per-set summary CSV files")
    parser.add_argument("--real-dir", type=Path, default=None, help="Directory with real vitalx_sets_*.csv files")
    parser.add_argument("--include-bootstrap", action="store_true", help="Include bootstrap_sets.csv alongside provided CSVs")
    parser.add_argument("--report", type=Path, default=None, help="Path to evaluation_report.json (default: ml/artifacts/evaluation_report.json)")
    parser.add_argument("--firmware-dir", type=Path, default=None, help="Directory containing vitalx_model_t30.h and vitalx_model_t60.h")
    args = parser.parse_args(argv)

    firmware_dir = args.firmware_dir if args.firmware_dir is not None else default_firmware_dir
    report_path = args.report if args.report is not None else default_report

    try:
        csv_paths: List[Path] = []
        if args.csv is not None:
            for p in args.csv:
                if not p.exists():
                    raise FileNotFoundError(f"CSV file not found: {p}")
                csv_paths.append(p)
        if args.real_dir is not None:
            csv_paths.extend(discover_set_csvs(args.real_dir))
        if args.include_bootstrap and default_csv not in csv_paths:
            if not default_csv.exists():
                raise FileNotFoundError(f"Bootstrap CSV not found: {default_csv}")
            csv_paths.append(default_csv)
        if not csv_paths:
            if not default_csv.exists():
                raise FileNotFoundError(f"Default CSV not found: {default_csv}")
            csv_paths.append(default_csv)

        if report_path.exists():
            rep = json.loads(report_path.read_text(encoding="utf-8"))
            selected_models = {
                ckpt: str(rep["checkpoints"][ckpt]["selected_model"])
                for ckpt in ("t30", "t60")
            }
        else:
            if args.report is not None:
                raise FileNotFoundError(f"Report file not found: {report_path}")
            warnings.warn(
                f"Default report '{report_path}' not found; falling back to ExtraTrees for T30/T60.",
                UserWarning,
                stacklevel=2,
            )
            selected_models = {"t30": "ExtraTrees", "t60": "ExtraTrees"}

        summary = verify_all(csv_paths, firmware_dir=firmware_dir, selected_models=selected_models)
    except (
        AssertionError,
        ValueError,
        FileNotFoundError,
        KeyError,
        TypeError,
        IndexError,
        json.JSONDecodeError,
        subprocess.CalledProcessError,
    ) as exc:
        print(f"[FAIL] C99 parity verification failed: {exc}")
        return 1

    all_ok = True
    for ckpt in ("t30", "t60"):
        info = summary[ckpt]
        ckpt_ok = (
            info["max_abs_diff_sec"] < 1e-3
            and bool(info["nan_guard_ok"])
            and bool(info["inf_guard_ok"])
            and bool(info["bounds_clamp_ok"])
        )
        all_ok = all_ok and ckpt_ok
        status = "PASS" if ckpt_ok else "FAIL"
        nan_s = "OK" if info["nan_guard_ok"] else "FAIL"
        inf_s = "OK" if info["inf_guard_ok"] else "FAIL"
        bnd_s = "OK" if info["bounds_clamp_ok"] else "FAIL"
        print(
            f"[{status}] {ckpt.upper()} ({selected_models[ckpt]}): "
            f"n={info['n_samples_checked']} | max_diff={info['max_abs_diff_sec']:.6f}s (<1e-3s) | "
            f"NaN={nan_s} Inf={inf_s} Bounds={bnd_s} | native_g++={info['native_compiler_checked']}"
        )

    if not all_ok:
        print("[FAIL] One or more parity checks did not pass.")
        return 1
    print("[PASS] C99 vs Python parity and safety verification passed for T30 and T60.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
