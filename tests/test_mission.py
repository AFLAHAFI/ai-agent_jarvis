"""
tests/test_mission.py — the mission runner, without a browser or a screen.

Every executor is replaced with a stub, so what is checked here is the part
that decides things: how a plan is read, which executor a step goes to, what
happens when a step fails, when a run stops, and whether a macro really
replays without planning.

    python tests/test_mission.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from actions import mission as M          # noqa: E402
from core import outcome                  # noqa: E402

_FAILURES: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        _FAILURES.append(name)


class _Spy:
    """Stands in for every executor and records what it was asked to do."""

    def __init__(self, fail_on: int = 0, fail_times: int = 99):
        self.calls: list[tuple[str, dict]] = []
        self.fail_on = fail_on
        self.fail_times = fail_times
        self._failed = 0

    def __call__(self, step, player):
        self.calls.append((step["kind"], dict(step["args"])))
        if self.fail_on and len(self.calls) >= self.fail_on and self._failed < self.fail_times:
            self._failed += 1
            return outcome.failed("stub", "the page did not load")
        return outcome.done("stub")


def _plan_as(steps, ask=""):
    return lambda request: (steps, ask)


_BROWSER = {"kind": "browser", "why": "open the mail",
            "args": {"action": "go_to", "url": "https://mail.google.com"}}
_CLICK = {"kind": "browser", "why": "open that message",
          "args": {"action": "smart_click", "description": "the message from Amal"}}
_APP = {"kind": "app", "why": "open Notepad", "args": {"app_name": "Notepad"}}


def test_steps_reach_the_right_executor() -> None:
    spy = _Spy()
    M._execute, old = spy, M._execute
    M._plan, oldplan = _plan_as([_BROWSER, _APP, _CLICK]), M._plan
    try:
        result = M.mission({"request": "open my email then Notepad then that message"})
        kinds = [kind for kind, _ in spy.calls]
        check("every step ran, in order", kinds == ["browser", "app", "browser"], str(kinds))
        check("the run reports done", not outcome.is_problem(result), result[:90])
        check("the browser step kept its url",
              spy.calls[0][1].get("url") == "https://mail.google.com")
    finally:
        M._execute, M._plan = old, oldplan


def test_a_failed_step_is_retried_once_then_stops_the_run() -> None:
    spy = _Spy(fail_on=2, fail_times=99)       # step 2 always fails
    M._execute, old = spy, M._execute
    M._plan, oldplan = _plan_as([_BROWSER, _APP, _CLICK]), M._plan
    try:
        result = M.mission({"request": "three things"})
        check("the failing step was tried twice, not once", len(spy.calls) == 3, f"{len(spy.calls)} calls")
        check("the third step never ran",
              [k for k, _ in spy.calls] == ["browser", "app", "app"],
              str([k for k, _ in spy.calls]))
        check("the run reports a failure", outcome.is_problem(result), result[:90])
        check("the failure names which step", "step 2 of 3" in result, result[:120])
    finally:
        M._execute, M._plan = old, oldplan


def test_a_slow_step_that_works_on_the_retry_does_not_stop_the_run() -> None:
    spy = _Spy(fail_on=2, fail_times=1)        # fails once, then succeeds
    M._execute, old = spy, M._execute
    M._plan, oldplan = _plan_as([_BROWSER, _APP, _CLICK]), M._plan
    try:
        result = M.mission({"request": "three things"})
        check("the run finished after the retry succeeded",
              not outcome.is_problem(result), result[:90])
        check("all three steps ran, with one retry", len(spy.calls) == 4, f"{len(spy.calls)} calls")
    finally:
        M._execute, M._plan = old, oldplan


def test_stop_takes_effect_before_the_next_step() -> None:
    calls = []

    def stopper(step, player):
        calls.append(step["kind"])
        if len(calls) == 1:
            M.stop()
        return outcome.done("stub")

    M._execute, old = stopper, M._execute
    M._plan, oldplan = _plan_as([_BROWSER, _APP, _CLICK]), M._plan
    try:
        result = M.mission({"request": "three things"})
        check("it stopped after the step that was running", len(calls) == 1, str(calls))
        check("the report says you stopped it", "stopped" in result.lower(), result[:90])
    finally:
        M._execute, M._plan = old, oldplan
        M._stop.clear()


def test_a_missing_detail_is_asked_about_rather_than_guessed() -> None:
    M._plan, oldplan = _plan_as([], "which email account do you mean?"), M._plan
    spy = _Spy()
    M._execute, old = spy, M._execute
    try:
        result = M.mission({"request": "open my email"})
        check("nothing was executed", not spy.calls, str(spy.calls))
        check("the question is passed back", "which email account" in result, result[:90])
    finally:
        M._execute, M._plan = old, oldplan


def test_dry_run_plans_and_does_nothing() -> None:
    spy = _Spy()
    M._execute, old = spy, M._execute
    M._plan, oldplan = _plan_as([_BROWSER, _CLICK]), M._plan
    try:
        result = M.mission({"request": "two things", "dry_run": True})
        check("a dry run touches nothing", not spy.calls, str(spy.calls))
        check("it lists the steps", "1." in result and "2." in result, result[:120])
    finally:
        M._execute, M._plan = old, oldplan


def test_a_macro_saves_and_replays_without_planning() -> None:
    # A temporary store, never the real memory/macros.json: a test must not
    # write into — or delete — the user's own saved macros.
    import tempfile
    tmp = Path(tempfile.mkdtemp()) / "macros.json"
    M._macro_file, old_store = (lambda: tmp), M._macro_file
    spy = _Spy()
    M._execute, old = spy, M._execute
    M._plan, oldplan = _plan_as([_BROWSER, _CLICK]), M._plan
    try:
        M.mission({"request": "open my email and that message", "save_as": "morning"})
        check("the macro was written", "morning" in M._load_macros())

        # Replay must NOT consult the planner at all.
        def forbidden(_request):
            raise AssertionError("the planner was called during a replay")

        M._plan = forbidden
        spy.calls.clear()
        result = M.mission({"play": "morning"})
        check("a replay runs the saved steps", len(spy.calls) == 2, f"{len(spy.calls)} calls")
        check("a replay reports done", not outcome.is_problem(result), result[:90])

        missing = M.mission({"play": "nothing-like-this"})
        check("an unknown macro is reported, not invented",
              "no macro" in missing.lower(), missing[:90])
    finally:
        M._execute, M._plan, M._macro_file = old, oldplan, old_store
        try:
            tmp.unlink(missing_ok=True)
            tmp.parent.rmdir()
        except Exception:
            pass


def test_cancel_and_empty_request() -> None:
    check("cancelling when nothing runs says so",
          "no mission" in M.mission({"cancel": True}).lower())
    check("an empty request is a question, not a run",
          M.mission({"request": "  "}).strip().endswith("?"))


def test_the_declaration() -> None:
    tool = M.TOOL
    check("the handler exists", callable(tool.get("handler")))
    check("it is non-blocking", tool.get("behavior") == "NON_BLOCKING")
    for key in ("request", "dry_run", "save_as", "play", "cancel"):
        check(f"the {key} argument is declared", key in tool["parameters"]["properties"])
    check("the description steers single actions elsewhere",
          "browser_control" in tool["description"] and "screen_operator" in tool["description"])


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
