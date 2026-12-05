"""
Unified Opaque-Box E2E Test Runner for VitalX v2.2 (Tiers 1-4).

Usage:
  python tests/e2e/run_e2e.py
  python tests/e2e/run_e2e.py --tier 1
  python tests/e2e/run_e2e.py --tier all --json report.json
  python tests/e2e/run_e2e.py --skip-browser
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path
from typing import Dict, List, Tuple

E2E_DIR = Path(__file__).resolve().parent
REPO_ROOT = E2E_DIR.parent.parent

TIER_SPECS: Dict[int, dict] = {
    1: {
        "name": "Tier 1 — Isolated Happy-Path (F1-F10)",
        "py_modules": ["test_tier1_features"],
        "mjs_files": ["test_tier1_webapp.mjs"],
    },
    2: {
        "name": "Tier 2 — Boundary, Corner & Invalid-Input (F1-F10)",
        "py_modules": ["test_tier2_boundaries"],
        "mjs_files": ["test_tier2_webapp.mjs"],
    },
    3: {
        "name": "Tier 3 — Cross-Feature Pairwise & Headless CDP Browser",
        "py_modules": ["test_tier3_cross_feature"],
        "mjs_files": ["test_tier3_browser.mjs"],
    },
    4: {
        "name": "Tier 4 — Real-World Application Scenarios (1-6)",
        "py_modules": ["test_tier4_scenarios"],
        "mjs_files": ["test_tier4_e2e_workflows.mjs"],
    },
}


class _StructuredResult(unittest.TestResult):
    def __init__(self) -> None:
        super().__init__()
        self.passed: List[str] = []
        self.failed_items: List[dict] = []
        self.skipped_items: List[dict] = []

    def addSuccess(self, test: unittest.TestCase) -> None:
        super().addSuccess(test)
        self.passed.append(test.id())

    def addFailure(self, test: unittest.TestCase, err) -> None:
        super().addFailure(test, err)
        self.failed_items.append(
            {
                "test": test.id(),
                "kind": "FAIL",
                "message": self._exc_info_to_string(err, test),
            }
        )

    def addError(self, test: unittest.TestCase, err) -> None:
        super().addError(test, err)
        self.failed_items.append(
            {
                "test": test.id(),
                "kind": "ERROR",
                "message": self._exc_info_to_string(err, test),
            }
        )

    def addSkip(self, test: unittest.TestCase, reason: str) -> None:
        super().addSkip(test, reason)
        self.skipped_items.append({"test": test.id(), "reason": reason})


def run_python_modules(modules: List[str]) -> dict:
    if str(E2E_DIR) not in sys.path:
        sys.path.insert(0, str(E2E_DIR))
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    for mod in modules:
        suite.addTests(loader.loadTestsFromName(mod))

    result = _StructuredResult()
    buf = io.StringIO()
    orig_stdout, orig_stderr = sys.stdout, sys.stderr
    try:
        sys.stdout = buf
        sys.stderr = buf
        suite.run(result)
    finally:
        sys.stdout = orig_stdout
        sys.stderr = orig_stderr

    return {
        "total": result.testsRun,
        "passed": len(result.passed),
        "failed": len(result.failed_items),
        "skipped": len(result.skipped_items),
        "failures": result.failed_items,
        "skips": result.skipped_items,
    }


def parse_node_tap(tap_text: str) -> dict:
    total = passed = failed = skipped = 0
    failures: List[dict] = []
    skips: List[dict] = []

    lines = tap_text.splitlines()
    for i, ln in enumerate(lines):
        m_ok = re.match(r"^ok\s+\d+\s+-\s+(.*)$", ln)
        m_fail = re.match(r"^not ok\s+\d+\s+-\s+(.*)$", ln)
        if m_ok:
            title = m_ok.group(1)
            if "# SKIP" in title:
                skips.append({"test": title.split("# SKIP")[0].strip(), "reason": title.split("# SKIP", 1)[1].strip()})
        elif m_fail:
            title = m_fail.group(1)
            diag_lines: List[str] = []
            j = i + 1
            if j < len(lines) and lines[j].strip() == "---":
                j += 1
                while j < len(lines) and lines[j].strip() != "...":
                    diag_lines.append(lines[j])
                    j += 1
            failures.append(
                {
                    "test": title,
                    "kind": "FAIL",
                    "message": "\n".join(diag_lines).strip() or title,
                }
            )

    def _summary_int(key: str) -> int | None:
        m = re.search(rf"^#\s+{key}\s+(\d+)\s*$", tap_text, flags=re.M)
        return int(m.group(1)) if m else None

    s_tests = _summary_int("tests")
    s_pass = _summary_int("pass")
    s_fail = _summary_int("fail")
    s_cancel = _summary_int("cancelled") or 0
    s_skip = _summary_int("skipped")
    if s_tests is not None and s_pass is not None and s_fail is not None and s_skip is not None:
        total = s_tests
        passed = s_pass
        failed = s_fail + s_cancel
        skipped = s_skip
    else:
        passed = sum(1 for ln in lines if re.match(r"^ok\s+\d+", ln) and "# SKIP" not in ln)
        skipped = len(skips)
        failed = len(failures)
        total = passed + failed + skipped

    return {
        "total": total,
        "passed": passed,
        "failed": failed,
        "skipped": skipped,
        "failures": failures,
        "skips": skips,
    }


def run_node_files(mjs_files: List[str], skip_browser: bool) -> dict:
    agg = {"total": 0, "passed": 0, "failed": 0, "skipped": 0, "failures": [], "skips": []}
    env = os.environ.copy()
    if skip_browser:
        env["VITALX_E2E_SKIP_BROWSER"] = "1"
    else:
        env.pop("VITALX_E2E_SKIP_BROWSER", None)

    for rel in mjs_files:
        file_path = E2E_DIR / rel
        proc = subprocess.run(
            ["node", "--test", "--test-reporter=tap", str(file_path)],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        parsed = parse_node_tap(proc.stdout + "\n" + proc.stderr)
        if proc.returncode != 0 and parsed["failed"] == 0:
            parsed["failed"] = 1
            parsed["total"] = max(1, parsed["total"])
            parsed["failures"].append(
                {
                    "test": rel,
                    "kind": "ERROR",
                    "message": (proc.stderr or proc.stdout).strip(),
                }
            )
        for k in ("total", "passed", "failed", "skipped"):
            agg[k] += parsed[k]
        agg["failures"].extend(parsed["failures"])
        agg["skips"].extend(parsed["skips"])
    return agg


def main() -> int:
    parser = argparse.ArgumentParser(description="VitalX v2.2 Unified Opaque-Box E2E Test Runner")
    parser.add_argument("--tier", choices=["1", "2", "3", "4", "all"], default="all", help="Tier to execute")
    parser.add_argument("--json", type=Path, default=None, help="Optional output path for JSON summary")
    parser.add_argument("--skip-browser", action="store_true", help="Skip headless CDP browser tests (diagnostics only)")
    args = parser.parse_args()

    tiers = [1, 2, 3, 4] if args.tier == "all" else [int(args.tier)]
    t_start = time.perf_counter()

    compiler = shutil.which("g++") or shutil.which("clang++")
    cpp_status = f"AVAILABLE ({compiler})" if compiler else "SKIPPED (no C++ compiler on PATH)"

    report: Dict[str, object] = {
        "runner": "VitalX v2.2 Opaque-Box E2E",
        "cpp_compiler": cpp_status,
        "skip_browser": args.skip_browser,
        "tiers": {},
        "totals": {"total": 0, "passed": 0, "failed": 0, "skipped": 0},
    }

    print("=" * 74)
    print("VitalX v2.2 Opaque-Box E2E Suite (Tiers 1-4)")
    print(f"Optional C++11 compiler: {cpp_status}")
    print("=" * 74)

    for tier_id in tiers:
        spec = TIER_SPECS[tier_id]
        py_res = run_python_modules(spec["py_modules"])
        mjs_res = run_node_files(spec["mjs_files"], skip_browser=args.skip_browser)

        tier_summary = {
            "name": spec["name"],
            "total": py_res["total"] + mjs_res["total"],
            "passed": py_res["passed"] + mjs_res["passed"],
            "failed": py_res["failed"] + mjs_res["failed"],
            "skipped": py_res["skipped"] + mjs_res["skipped"],
            "python": py_res,
            "node": mjs_res,
        }
        report["tiers"][f"tier_{tier_id}"] = tier_summary  # type: ignore[index]
        for k in ("total", "passed", "failed", "skipped"):
            report["totals"][k] += tier_summary[k]  # type: ignore[index]

        status_tag = "PASS" if tier_summary["failed"] == 0 else "FAIL"
        print(
            f"[{status_tag}] {spec['name']}: "
            f"{tier_summary['passed']}/{tier_summary['total']} passed, "
            f"{tier_summary['failed']} failed, {tier_summary['skipped']} skipped"
        )
        for item in py_res["failures"] + mjs_res["failures"]:
            first_line = item["message"].strip().splitlines()[-1] if item["message"].strip() else ""
            print(f"    - [{item['kind']}] {item['test']}: {first_line}")
        for sk in py_res["skips"] + mjs_res["skips"]:
            print(f"    - [SKIP] {sk['test']}: {sk['reason']}")

    elapsed = round(time.perf_counter() - t_start, 2)
    report["duration_sec"] = elapsed
    tot = report["totals"]
    print("-" * 74)
    print(
        f"TOTAL ({elapsed:.2f}s): "
        f"{tot['passed']}/{tot['total']} passed, {tot['failed']} failed, {tot['skipped']} skipped"  # type: ignore[index]
    )
    print("=" * 74)

    if args.json is not None:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(report, indent=2), encoding="utf-8")

    return 0 if tot["failed"] == 0 else 1  # type: ignore[index]


if __name__ == "__main__":
    raise SystemExit(main())
