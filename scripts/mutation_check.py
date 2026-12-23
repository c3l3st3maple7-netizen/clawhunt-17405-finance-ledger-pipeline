#!/usr/bin/env python3
"""Mutation testing: apply semantic mutants to the reference module and require every one to be killed.

Writes docs/mutation_report.json with per-mutant label, description, status and the failing tests.
"""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

TASK_ROOT = Path(__file__).resolve().parents[1]
MODULE = "app/ledger.py"
MUTANTS = [
    {
        "label": "duplicate_check_disabled",
        "description": "_exists_external always returns False so replays are booked twice",
        "old": "    return row is not None",
        "new": "    return False",
    },
    {
        "label": "unbalanced_accepted",
        "description": "entries where only one side is zero/mismatched are accepted as balanced",
        "old": '    if debit == 0 or credit == 0 or debit != credit:\n        return "UNBALANCED", f"debit={debit} credit={credit}"',
        "new": '    if debit == 0 and credit == 0:\n        return "UNBALANCED", f"debit={debit} credit={credit}"',
    },
    {
        "label": "late_not_flagged",
        "description": "records below the checkpoint watermark are never counted as late",
        "old": "        if event_time < checkpoints[source]:\n            report.late += 1",
        "new": "        if event_time < -1e18:\n            report.late += 1",
    },
    {
        "label": "checkpoint_overwrite",
        "description": "checkpoint is overwritten with event_time and can move backwards",
        "old": "            new_high = max(checkpoints[source], event_time)",
        "new": "            new_high = event_time",
    },
    {
        "label": "currency_check_disabled",
        "description": "unknown currencies are no longer rejected",
        "old": '    if rec["currency"] not in ALLOWED_CURRENCIES:\n        return "UNKNOWN_CURRENCY", str(rec["currency"])',
        "new": '    if False:\n        return "UNKNOWN_CURRENCY", str(rec["currency"])',
    },
    {
        "label": "reconcile_always_balanced",
        "description": "reconcile reports balanced=True even when debit != credit",
        "old": '        "balanced": all(v == 0 for v in diff.values()),',
        "new": '        "balanced": True,',
    },
]

_FAILED = re.compile(r"FAILED (tests/[^\s:]+::[^\s]+)")


def main() -> int:
    workdir = Path(sys.argv[1]).resolve()
    source = (workdir / MODULE).read_text(encoding="utf-8")
    results: list[dict[str, object]] = []
    for mutant in MUTANTS:
        label = str(mutant["label"])
        old = str(mutant["old"])
        new = str(mutant["new"])
        if old not in source:
            results.append({"label": label, "description": mutant["description"],
                            "status": "invalid", "reason": "pattern not found"})
            continue
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "work"
            shutil.copytree(workdir, copy)
            (copy / MODULE).write_text(source.replace(old, new, 1), encoding="utf-8")
            env = dict(os.environ)
            env["HARBOR_WORKDIR"] = str(copy)
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            proc = subprocess.run(
                [sys.executable, "-m", "pytest", "tests/test_outputs.py", "-q", "-p", "no:cacheprovider"],
                cwd=TASK_ROOT, env=env, capture_output=True, text=True,
            )
            killed = proc.returncode != 0
            failed = sorted(set(_FAILED.findall(proc.stdout + proc.stderr)))[:6]
            results.append({
                "label": label,
                "description": mutant["description"],
                "status": "killed" if killed else "survived",
                "returncode": proc.returncode,
                "failed_tests": failed,
            })
    total = len(MUTANTS)
    killed_count = sum(1 for r in results if r["status"] == "killed")
    report = {
        "task_id": "17405",
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "python": platform.python_version(),
        "mutants": total,
        "killed": killed_count,
        "kill_rate": round(killed_count / total, 3),
        "results": results,
    }
    out = TASK_ROOT / "docs" / "mutation_report.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))
    return 0 if killed_count == total else 1


if __name__ == "__main__":
    sys.exit(main())
