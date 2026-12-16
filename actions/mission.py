"""
actions/mission.py — one long spoken instruction, carried out end to end.

    "Open my Chrome, open my email, open that site in it, click this, look at
     that, then do this and that."

screen_operator can run ONE task by looking at the screen. A sentence like the
one above is six or seven tasks, in a fixed order, in two different programs,
and it is not a screen problem at all: most of it happens inside a browser,
where there is a document to query and nothing needs to be recognised from
pixels.

WHAT THIS ADDS

    The request is decomposed ONCE into an ordered list of steps, and each step
    is handed to the executor that can do it properly:

      browser  actions/browser_control.py — Playwright on the user's OWN Chrome
               profile, so their sign-ins are there. Clicks by role, label,
               placeholder or text. NO screenshot, NO model call, about 100 ms.

      app      actions/open_app.py — launch a program by name.

      screen   actions/screen_operator.py — the vision loop, for the parts that
               genuinely need eyes: a desktop app with no accessible controls,
               a canvas, a game.

    The browser path is the important one. Clicking "Compose" in Gmail by
    reading the DOM is exact and instant; finding it by taking a screenshot and
    asking a model where it is costs three model calls and can land on the
    wrong button. Pixels are the fallback, not the method.

VERIFY, THEN CONTINUE

    Every executor already answers with an outcome line — done, unverified or
    failed. A failed step stops the run and says WHICH step failed and what the
    executor said, rather than carrying on into a screen that is no longer the
    one the plan was made for. One retry first, because a slow page is the
    commonest failure and it usually succeeds the second time.

MACROS

    A run that worked can be saved by name and replayed later with NO planning
    call at all: the steps are already known. "Do my morning routine" then costs
    nothing and starts immediately.

STOPPING

    stop() works from any thread, takes effect before the next step, and also
    stops a screen_operator loop that is running inside the current step.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Optional

from core import gemini, outcome

_MAX_STEPS = 20
_PLAN_TIMEOUT_MS = 30_000
_RETRY_PAUSE_S = 1.2

_stop = threading.Event()
_running = threading.Event()


def stop() -> str:
    """Halt the run before its next step, and stop the screen loop inside it."""
    _stop.set()
    try:
        from actions import screen_operator
        screen_operator.stop()
    except Exception:
        pass
    return "Stopping the mission."


def is_running() -> bool:
    return _running.is_set()


# ── where macros live ────────────────────────────────────────────────────────
def _macro_file() -> Path:
    return Path(__file__).resolve().parent.parent / "memory" / "macros.json"


def _load_macros() -> dict:
    path = _macro_file()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_macro(name: str, request: str, steps: list) -> None:
    path = _macro_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    macros = _load_macros()
    macros[name.strip().lower()] = {
        "name": name.strip(),
        "request": request,
        "steps": steps,
        "saved": time.strftime("%Y-%m-%d %H:%M"),
    }
    path.write_text(json.dumps(macros, indent=2, ensure_ascii=False), encoding="utf-8")


# ── turning a sentence into steps ────────────────────────────────────────────
_PLAN_PROMPT = """Break this instruction into an ordered list of steps a computer
assistant can carry out. One action per step.

THE INSTRUCTION
{request}

Each step picks ONE executor:

"browser" — anything in a web browser. The browser opens on the user's own
            profile, so they are already signed in to their sites.
    args: {{"action": "go_to",      "url": "https://mail.google.com"}}
          {{"action": "search",     "query": "..."}}
          {{"action": "smart_click","description": "the Compose button"}}
          {{"action": "smart_type", "description": "the search box", "text": "..."}}
          {{"action": "get_text"}}                      reads the page back
          {{"action": "scroll",     "direction": "down", "amount": 4}}
          {{"action": "press",      "key": "enter"}}

"app"     — launch a program that is NOT a browser.
    args: {{"app_name": "Notepad"}}

"screen"  — only when it cannot be done in the browser or by launching a
            program: a desktop app's own window, a canvas, a game. This one is
            slow, so do not use it for anything a browser step can do.
    args: {{"task": "in WhatsApp, open the chat with Amal"}}

Reply with strictly valid JSON and nothing else:

{{"steps": [
  {{"kind": "browser", "why": "open the mail", "args": {{"action": "go_to", "url": "https://mail.google.com"}}}},
  {{"kind": "browser", "why": "open that message", "args": {{"action": "smart_click", "description": "the message from Amal"}}}}
]}}

RULES
- Opening a web page is ONE browser step with a url. Never launch the browser
  with an "app" step first: that starts a second copy on a different profile
  with none of the sign-ins.
- Describe a click target the way it reads on the page: "the blue Send button",
  not "the button".
- At most {limit} steps. If the instruction needs more, do the first {limit}
  and stop.
- If a step needs something the instruction never said — which account, which
  file, which person — do not guess. Return {{"steps": [], "ask": "<the one
  question to ask>"}}.
"""


def _plan(request: str) -> tuple[list, str]:
    """(steps, question). A question means the request is missing something."""
    try:
        reply = gemini.text(
            _PLAN_PROMPT.format(request=request, limit=_MAX_STEPS),
            tier=gemini.SMART, timeout_ms=_PLAN_TIMEOUT_MS,
        )
    except Exception as e:
        return [], f"(the planner did not answer: {e})"

    text = (reply or "").strip()
    if not text:
        return [], "(the planner returned nothing)"
    try:
        clean = text.replace("```json", "").replace("```", "").strip()
        data = json.loads(clean[clean.find("{"): clean.rfind("}") + 1])
    except Exception:
        return [], f"(the plan did not parse: {text[:140]})"

    ask = str(data.get("ask") or "").strip()
    steps = data.get("steps")
    if not isinstance(steps, list):
        steps = []
    clean_steps = []
    for step in steps[:_MAX_STEPS]:
        if not isinstance(step, dict):
            continue
        kind = str(step.get("kind") or "").strip().lower()
        args = step.get("args")
        if kind in ("browser", "app", "screen") and isinstance(args, dict):
            clean_steps.append({"kind": kind,
                                "why": str(step.get("why") or "").strip(),
                                "args": args})
    return clean_steps, ("" if clean_steps else ask)


# ── carrying one step out ────────────────────────────────────────────────────
def _describe(step: dict) -> str:
    why = step.get("why") or ""
    if why:
        return why
    args = step.get("args") or {}
    kind = step.get("kind")
    if kind == "browser":
        return f"{args.get('action', 'browser')} {args.get('url') or args.get('description') or args.get('query') or ''}".strip()
    if kind == "app":
        return f"open {args.get('app_name', '')}".strip()
    return str(args.get("task") or "screen step")


def _execute(step: dict, player) -> str:
    kind = step.get("kind")
    args = dict(step.get("args") or {})

    if kind == "browser":
        from actions.browser_control import browser_control
        return browser_control(args, player=player)

    if kind == "app":
        from actions.open_app import open_app
        return open_app(args, player=player)

    if kind == "screen":
        from actions import screen_operator
        task = str(args.get("task") or "").strip()
        if not task:
            return outcome.failed("mission", "a screen step arrived with no task")
        # The screen loop is bounded on its own; a mission step that needs more
        # than eight actions is a step that was planned too coarsely.
        return screen_operator.screen_operator(
            {"task": task, "max_steps": int(args.get("max_steps") or 8)},
            player=player)

    return outcome.failed("mission", f"unknown step kind {kind!r}")


def _report(player, line: str) -> None:
    print(f"[Mission] {line}")
    if player is not None:
        try:
            player.write_log(f"JARVIS: {line}")
        except Exception:
            pass


def _strip(player, method: str, *args) -> None:
    """Drive the HUD's task strip when the UI has one."""
    if player is None:
        return
    try:
        call = getattr(player, method, None)
        if callable(call):
            call(*args)
    except Exception:
        pass


def _run_steps(request: str, steps: list, player, macro: str) -> str:
    total = len(steps)
    _strip(player, "screen_task_begin", request[:90], total)
    done: list[str] = []

    for index, step in enumerate(steps, start=1):
        if _stop.is_set():
            return outcome.unverified(
                "mission", "you stopped it",
                request=request, finished=f"{index - 1} of {total}",
                did="; ".join(done[-3:]) or "nothing")

        label = _describe(step)
        _report(player, f"step {index} of {total}: {label}")
        _strip(player, "screen_task_step", index, label)

        result = _execute(step, player)

        # A slow page is the commonest failure and usually works the second
        # time. Anything still failing after one retry stops the run: carrying
        # on would act on a screen the rest of the plan was not made for.
        if outcome.is_problem(result) and not _stop.is_set():
            time.sleep(_RETRY_PAUSE_S)
            _report(player, f"step {index} did not take — trying once more")
            result = _execute(step, player)

        if outcome.is_problem(result):
            summary = outcome.failed(
                "mission", f"step {index} of {total} failed ({label})",
                request=request, executor=step.get("kind"),
                said=outcome.unwrap(result)[:160],
                finished=f"{index - 1} of {total}")
            _report(player, summary)
            _strip(player, "screen_task_finish", summary[:140])
            return summary

        done.append(f"{index}: {label}")

    if macro:
        try:
            _save_macro(macro, request, steps)
            _report(player, f"saved as the macro '{macro}'")
        except Exception as e:
            _report(player, f"could not save the macro: {e}")

    summary = outcome.done("mission", request=request, steps=total,
                           did="; ".join(done[-4:]))
    _strip(player, "screen_task_finish", summary[:140])
    return summary


def mission(parameters: dict, player=None, session_memory=None) -> str:
    if bool(parameters.get("cancel")):
        if not _running.is_set():
            return "Sir, no mission is running."
        stop()
        return "Sir, stopping the mission."

    if _running.is_set():
        return ("Sir, a mission is already running. Say stop, then give me the "
                "new one.")

    play = str(parameters.get("play") or "").strip()
    request = str(parameters.get("request") or "").strip()
    macro = str(parameters.get("save_as") or "").strip()
    dry_run = bool(parameters.get("dry_run"))

    # ── replaying a saved macro: no planning call at all ────────────────────
    if play:
        macros = _load_macros()
        saved = macros.get(play.lower())
        if saved is None:
            known = ", ".join(m["name"] for m in macros.values()) or "none saved yet"
            return f"Sir, I have no macro called '{play}'. I know: {known}."
        steps = saved.get("steps") or []
        if not steps:
            return f"Sir, the macro '{play}' has no steps in it."
        _stop.clear()
        _running.set()
        try:
            _report(player, f"replaying '{saved['name']}' — {len(steps)} steps, no planning needed")
            return _run_steps(saved.get("request") or saved["name"], steps, player, "")
        finally:
            _running.clear()
            _stop.clear()

    if not request:
        return "Sir, what would you like me to do?"

    steps, ask = _plan(request)
    if not steps:
        return (f"Sir, {ask}" if ask else
                outcome.failed("mission", "I could not turn that into steps",
                               request=request))

    if dry_run:
        listing = "\n".join(f"  {i}. [{s['kind']}] {_describe(s)}"
                            for i, s in enumerate(steps, start=1))
        return (f"Sir, here is the plan for '{request}':\n{listing}\n"
                f"Say go and I will run it.")

    _stop.clear()
    _running.set()
    try:
        return _run_steps(request, steps, player, macro)
    except Exception as e:
        return outcome.failed("mission", f"it crashed: {e}", request=request)
    finally:
        _running.clear()
        _stop.clear()


# ── Tool declaration (auto-discovered by core/action_loader.py) ─────────────
TOOL = {
    "name": "mission",
    "description": (
        "THE tool for an instruction with SEVERAL things in it, in order, "
        "especially when a browser is involved: 'open Chrome, open my email, "
        "open that site, click the link and tell me what it says', 'go to "
        "YouTube, search for X, play the first result', 'open the invoice in "
        "Drive, download it, then message Amal about it'. Give it the WHOLE "
        "sentence, exactly as the user said it — it breaks the sentence into "
        "steps itself and runs them in order, checking each one before the "
        "next. Use 'browser_control' for ONE browser action, 'open_app' to "
        "only launch a program, and 'screen_operator' for a single task that "
        "has to be done by looking at the screen. To STOP a run, call this "
        "with cancel=true. To replay something saved earlier, pass its name as "
        "'play'."
    ),
    "brief": "Runs a multi-step instruction end to end: browser, apps and screen, in order.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "request": {
                "type": "STRING",
                "description": "The user's whole instruction, in their own words, with "
                               "every step they mentioned.",
            },
            "dry_run": {
                "type": "BOOLEAN",
                "description": "Set true to show the planned steps and NOT act. Use when "
                               "the user asks what it would do, or to confirm first.",
            },
            "save_as": {
                "type": "STRING",
                "description": "A short name to save this run under once it succeeds, so "
                               "it can be replayed later. Only when the user asks to "
                               "remember it.",
            },
            "play": {
                "type": "STRING",
                "description": "The name of a saved run to replay instead of planning a "
                               "new one.",
            },
            "cancel": {
                "type": "BOOLEAN",
                "description": "Set true, with no request, to STOP the mission that is "
                               "running now.",
            },
        },
        "required": [],
    },
    "behavior": "NON_BLOCKING",
    "scheduling": "WHEN_IDLE",
    "tier": "core",
    "handler": mission,
}
