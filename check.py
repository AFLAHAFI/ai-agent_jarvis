#!/usr/bin/env python
"""
check.py — the gate. Run it before you commit.

    python check.py

Three stages, each one cheap:

  1. Every file parses.                      (tests/test_smoke.py)
  2. The audit bugs have not come back.      (tests/test_audit_regressions.py)
  2b. The screen operator still refuses what it should. (tests/test_screen_operator.py)
  3. ruff finds no undefined name or redefinition.   (ruff.toml)
  4. ruff's unused-import report, advisory only.     (never fails the check)

Nothing here needs a GUI, a microphone, an API key, a network connection or
Windows, which is the whole point: a check you can only run by launching the
assistant and talking to it is a check that does not get run.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def run(label: str, argv: list[str], blocking: bool = True) -> bool:
    print(f"\n── {label} " + "─" * max(0, 72 - len(label)))
    try:
        ok = subprocess.run(argv, cwd=ROOT).returncode == 0
    except FileNotFoundError:
        print(f"   skipped — {argv[0]} is not installed")
        return True
    if not ok and not blocking:
        print("   (advisory — this does not fail the check)")
        return True
    return ok


def main() -> int:
    py = sys.executable
    results = [
        ("smoke", run("smoke tests", [py, "tests/test_smoke.py"])),
        ("regressions", run("audit regression tests", [py, "tests/test_audit_regressions.py"])),
        ("operator", run("screen operator tests", [py, "tests/test_screen_operator.py"])),
        ("wiring", run("HUD wiring tests", [py, "tests/test_ui_wiring.py"])),
        ("instance", run("single instance tests", [py, "tests/test_single_instance.py"])),
        ("camera", run("room camera tests", [py, "tests/test_room_camera.py"])),
        ("mission", run("mission runner tests", [py, "tests/test_mission.py"])),
        ("ruff", run("ruff — undefined names and redefinitions",
                     [py, "-m", "ruff", "check", "."])),
        # Advisory: shown, never fatal. See the note in ruff.toml.
        ("tidy", run("ruff — unused imports and locals (advisory)",
                     [py, "-m", "ruff", "check", ".",
                      "--select", "F401,F841", "--output-format", "concise"],
                     blocking=False)),
    ]
    failed = [name for name, ok in results if not ok]
    print()
    if failed:
        print(f"FAILED: {', '.join(failed)}")
        return 1
    print("everything passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
