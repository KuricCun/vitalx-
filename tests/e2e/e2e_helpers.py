"""
Shared opaque-box test utilities for VitalX v2.2 E2E Tiers 1-4.
All ML pipeline runs execute in isolated TemporaryDirectory workspaces so
repo `ml/data/`, `ml/artifacts/`, and `firmware/` are never mutated.
"""

from __future__ import annotations

import contextlib
import importlib
import math
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Dict, Iterator, List, Sequence, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
FW_DIR = REPO_ROOT / "firmware" / "vitalx_v2_2"
ML_DIR = REPO_ROOT / "ml"
WEBAPP_DIR = REPO_ROOT / "webapp"
E2E_DIR = Path(__file__).resolve().parent


def strip_c_comments_and_strings(code: str) -> str:
    pattern = re.compile(
        r'//.*?$|/\*.*?\*/|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'',
        re.S | re.M,
    )
    return pattern.sub("", code)


def check_balanced_delimiters(path: Path) -> None:
    cleaned = strip_c_comments_and_strings(path.read_text(encoding="utf-8"))
    stack: List[str] = []
    pairs = {")": "(", "}": "{", "]": "["}
    for ch in cleaned:
        if ch in "({[":
            stack.append(ch)
        elif ch in ")}]":
            if not stack or stack[-1] != pairs[ch]:
                raise AssertionError(f"Unbalanced delimiter '{ch}' in {path.name}")
            stack.pop()
    if stack:
        raise AssertionError(f"Unclosed delimiters {stack} in {path.name}")


@contextlib.contextmanager
def isolated_ml_workspace() -> Iterator[Tuple[Path, Path, Path, Path]]:
    """
    Create an isolated copy of `ml/*.py` inside a temp root directory with
    temp `ml/data/real/`, `ml/artifacts/`, and `firmware/vitalx_v2_2/`.
    """
    with tempfile.TemporaryDirectory(prefix="vitalx_e2e_ml_") as td:
        tmp_root = Path(td)
        tmp_ml = tmp_root / "ml"
        tmp_fw = tmp_root / "firmware" / "vitalx_v2_2"
        tmp_art = tmp_ml / "artifacts"
        tmp_real = tmp_ml / "data" / "real"

        tmp_ml.mkdir(parents=True, exist_ok=True)
        tmp_fw.mkdir(parents=True, exist_ok=True)
        tmp_art.mkdir(parents=True, exist_ok=True)
        tmp_real.mkdir(parents=True, exist_ok=True)

        for py_file in ML_DIR.glob("*.py"):
            shutil.copy2(py_file, tmp_ml / py_file.name)

        yield tmp_root, tmp_ml, tmp_fw, tmp_art


def import_ml_module(module_name: str, ml_dir: Path = ML_DIR):
    """Import an ML module cleanly from `ml_dir` without cross-contamination."""
    ml_str = str(ml_dir)
    if ml_str in sys.path:
        sys.path.remove(ml_str)
    sys.path.insert(0, ml_str)
    if module_name in sys.modules:
        mod_file = getattr(sys.modules[module_name], "__file__", "") or ""
        if str(ml_dir) not in str(Path(mod_file).resolve()):
            del sys.modules[module_name]
    return importlib.import_module(module_name)


def synth_ppg_sample(
    t_sec: float,
    bpm: float,
    ir_dc: float = 85000.0,
    red_dc: float = 78000.0,
    pi_pct: float = 1.4,
    ratio_r: float = 0.52,
) -> Tuple[float, float]:
    """Synthesize arterial PPG sample (fundamental + dicrotic notch, inverted absorption)."""
    f = bpm / 60.0
    pulse = math.sin(2.0 * math.pi * f * t_sec) + 0.30 * math.sin(4.0 * math.pi * f * t_sec - 0.8)
    ir_ac_amp = (pi_pct / 100.0) * ir_dc * 0.5
    red_ac_amp = ir_ac_amp * (red_dc / ir_dc) * ratio_r
    ir = ir_dc - ir_ac_amp * pulse
    red = red_dc - red_ac_amp * pulse
    return ir, red


def build_realistic_set_csv_rows(
    session_day: str,
    n_sets: int = 6,
    data_origin: str = "real_user_session",
    hr_rest_base: float = 66.0,
) -> List[Dict[str, object]]:
    """Build realistic 24-column WebApp-format `vitalx_sets_*.csv` rows."""
    rows: List[Dict[str, object]] = []
    for idx in range(1, n_sets + 1):
        ex_name = "PULLUP" if idx % 2 == 1 else "PUSHUP"
        ex_type = 1.0 if ex_name == "PULLUP" else 0.0
        tut = 34.0 + idx * 1.5 if ex_name == "PULLUP" else 40.0 + idx * 1.5
        peak = (152.0 if ex_name == "PULLUP" else 140.0) + idx * 1.5
        hrr30 = 20.0 if ex_name == "PULLUP" else 26.0
        hrr60 = 36.0 if ex_name == "PULLUP" else 46.0
        hr30 = peak - hrr30
        hr60 = peak - hrr60
        cv_drift = round((idx - 1) * 1.2, 2)
        rmssd30 = 21.0 if ex_name == "PULLUP" else 28.0
        t_phys = 104.0 if ex_name == "PULLUP" else 80.0
        rest_given = 95.0 if idx % 3 != 0 else 72.0
        retention = 96.0 if rest_given >= t_phys - 10 else 82.0
        rpe = 7 if retention >= 92 else 9
        ready = 1 if retention >= 88 and rpe <= 8 else 0
        hr_res = round((peak - hr_rest_base) / max(10.0, 195.0 - hr_rest_base) * 100.0, 2)
        rows.append(
            {
                "session_day": session_day,
                "data_origin": data_origin,
                "ex_type_str": ex_name,
                "ex_type": ex_type,
                "set_idx": idx,
                "tut_sec": tut,
                "hr_rest": hr_rest_base,
                "clean_peak_hr": peak,
                "hr_reserve_pct": hr_res,
                "hr_at_30s": hr30,
                "hrr30": hrr30,
                "rmssd_at_30s": rmssd30,
                "hr_at_60s": hr60,
                "hrr60": hrr60,
                "cv_drift": cv_drift,
                "t_phys_sec": t_phys,
                "rest_given_sec": rest_given,
                "reps_set1": 10 if ex_name == "PULLUP" else 22,
                "reps_next_set": 10 if retention >= 92 else 8,
                "rep_retention_pct": retention,
                "rpe_1_10": rpe,
                "next_set_ready": ready,
                "sqi_mean": 88.5,
                "ml_rest_pred": 96 if ex_name == "PULLUP" else 78,
            }
        )
    return rows


def find_cpp_compiler() -> str | None:
    return shutil.which("g++") or shutil.which("clang++")


def compile_and_run_cpp_harness() -> Tuple[bool, str]:
    """
    Compile and run `cpp_e2e_harness.cpp` against real firmware headers + Arduino stubs
    if a C++ compiler is available on PATH. Returns (ran, message).
    """
    compiler = find_cpp_compiler()
    if not compiler:
        return False, "SKIPPED (no C++ compiler on PATH)"

    with tempfile.TemporaryDirectory(prefix="vitalx_cpp_e2e_") as td:
        exe = Path(td) / "cpp_e2e_harness.exe"
        cmd = [
            compiler,
            "-std=c++11",
            "-Wall",
            "-Wextra",
            "-I",
            str(E2E_DIR / "arduino_stubs"),
            "-I",
            str(FW_DIR),
            str(E2E_DIR / "cpp_e2e_harness.cpp"),
            "-o",
            str(exe),
        ]
        comp = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if comp.returncode != 0:
            raise AssertionError(f"C++11 harness compile failed:\n{comp.stderr}\n{comp.stdout}")
        run = subprocess.run([str(exe)], capture_output=True, text=True, check=False)
        if run.returncode != 0:
            raise AssertionError(f"C++11 harness execution failed:\n{run.stderr}\n{run.stdout}")
        return True, run.stdout.strip()


def format_14_field_telemetry(
    bpm: int,
    hrv: float,
    spo2: float,
    pi: float,
    state: str,
    rest_sec: int,
    ex_type: str,
    tut: int,
    clean_peak: int,
    hrr30: int,
    hrr60: int,
    cv_drift: float,
    sqi: int,
    ml_rest: int,
) -> str:
    return (
        f"{bpm},{hrv:.1f},{spo2:.1f},{pi:.2f},{state},{rest_sec},"
        f"{ex_type},{tut},{clean_peak},{hrr30},{hrr60},{cv_drift:.1f},{sqi},{ml_rest}"
    )
