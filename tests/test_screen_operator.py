"""
tests/test_screen_operator.py — the parts of the screen operator that can be
checked without a screen.

The loop itself needs a display, a mouse and a vision model. Its JUDGEMENT does
not: whether a task is treated as irreversible, whether two screenshots count as
the same picture, and whether a planner reply is read correctly. Those are the
parts that decide whether a click lands on the wrong thing, so those are the
parts that are tested.

    python tests/test_screen_operator.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_FAILURES: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        _FAILURES.append(name)


# The module imports core.gemini, which must not need an API key just to load.
from actions import screen_operator as so          # noqa: E402


def test_destructive_tasks_are_caught() -> None:
    caught = [
        "delete the old invoices from the Downloads folder",
        "buy the first result on Amazon",
        "pay the electricity bill",
        "uninstall Steam",
        "shut down the computer",
        "empty trash",
        "transfer 500 rupees to Amal",
    ]
    missed = [t for t in caught if not so._is_destructive(t)]
    check("every irreversible task is flagged", not missed, f"missed: {missed}")

    ordinary = [
        "open Chrome and search for the weather",
        "find the Q3 report in Drive and download it",
        "play lofi on YouTube",
        "take a screenshot of this page",
        "scroll down and read me the headings",
    ]
    wrong = [t for t in ordinary if so._is_destructive(t)]
    check("an ordinary task is not flagged", not wrong, f"wrongly flagged: {wrong}")


def test_unreadable_screens_never_read_as_unchanged() -> None:
    """_difference returns 1.0 when it cannot compare. If it returned 0.0, a
    failed capture would look exactly like 'the click did nothing' and the loop
    would abort a run that was going fine."""
    check("a missing thumbnail reads as fully changed, not unchanged",
          so._difference(None, None) == 1.0 and so._difference(None, object()) == 1.0)


def test_identical_and_different_screens() -> None:
    try:
        from PIL import Image
    except Exception:
        print("SKIP  thumbnail comparison — Pillow is not installed")
        return
    black = Image.new("L", (64, 64), 0)
    black2 = Image.new("L", (64, 64), 0)
    white = Image.new("L", (64, 64), 255)
    same = so._difference(black, black2)
    different = so._difference(black, white)
    check("two identical screens compare as unchanged", same < so._NO_CHANGE, f"{same}")
    check("two different screens compare as changed", different > 0.9, f"{different}")


def test_step_limits_are_bounded() -> None:
    check("the step limit cannot be raised past the hard cap",
          so._HARD_MAX_STEPS <= 25 and so._DEFAULT_MAX_STEPS <= so._HARD_MAX_STEPS)


def test_stop_is_callable_when_idle() -> None:
    """The HUD's STOP button must not raise when nothing is running."""
    try:
        so.stop()
        so._stop.clear()
        ok = True
    except Exception as e:
        ok = False
        print(f"      {e}")
    check("stop() is safe to call with no run in progress", ok)
    check("is_running() is False at rest", so.is_running() is False)


def test_tool_declaration() -> None:
    tool = so.TOOL
    check("the tool declares a handler that exists",
          callable(tool.get("handler")))
    check("the tool is non-blocking, so speech is not held up",
          tool.get("behavior") == "NON_BLOCKING")
    check("the task argument is required",
          tool["parameters"].get("required") == ["task"])
    check("cancel is declared, so a run can be stopped by voice",
          "cancel" in tool["parameters"]["properties"])


def test_cancel_with_no_run_says_so() -> None:
    reply = so.screen_operator({"cancel": True})
    check("cancelling when nothing runs answers plainly, and does not start anything",
          "no screen task" in reply.lower(), reply)


def test_empty_task_asks_rather_than_acting() -> None:
    reply = so.screen_operator({"task": "   "})
    check("an empty task is a question, not a run", reply.strip().endswith("?"), reply)


def main() -> int:
    for fn in [v for k, v in sorted(globals().items()) if k.startswith("test_")]:
        fn()
    print()
    if _FAILURES:
        print(f"{len(_FAILURES)} FAILED: {', '.join(_FAILURES)}")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
