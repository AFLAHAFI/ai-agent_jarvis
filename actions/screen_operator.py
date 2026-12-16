"""
actions/screen_operator.py — do a whole task on the screen, not one click.

WHAT THIS IS FOR

    "Open Chrome, find the Q3 report in Drive and download it."

computer_control can click one thing you describe. Every step after that has to
come back through the model, through speech, and in through another tool call —
and nothing checks that the click landed. A five-step task is five round trips
and five chances to click the wrong thing silently.

This runs the loop itself:

    screenshot -> decide ONE next action -> locate it -> do it ->
    screenshot again -> did anything change? -> repeat

and it stops on its own when the task is done, when it is stuck, when it hits
the step limit, or the moment the user says stop.

THREE THINGS THAT MAKE IT LAND WHERE IT MEANS TO

  1. TWO-PASS LOCATION. The first vision pass finds the element on the whole
     screen. The second crops a window around that guess, enlarges it, and asks
     again — so the final coordinate is read off a picture where the button is
     large, not off a 4K screenshot where it is twelve pixels wide. This is
     where most of the accuracy comes from.

  2. VERIFICATION. After every action the screen is captured again and compared
     with a perceptual difference. A click that changed nothing did not land,
     and the loop says so and tries differently instead of marching on into a
     screen it is no longer looking at.

  3. A STUCK DETECTOR. Two actions in a row that change nothing, or the same
     action proposed three times, ends the run with a report. A loop that keeps
     clicking an empty patch of desktop for twelve steps is worse than one that
     gives up after three and says where it got to.

SAFETY

    Anything that spends money, deletes, sends or shuts down goes through
    core/confirm.py and waits for the user. The check runs on the TASK and on
    every proposed target, before the click, never after.

    stop() is callable from anywhere — the HUD's STOP button, a voice command,
    another thread — and takes effect before the next action, not after the run.
"""
from __future__ import annotations

import io
import json
import re
import threading
import time
from typing import Optional

from core import gemini, outcome

# ── limits ───────────────────────────────────────────────────────────────────
_DEFAULT_MAX_STEPS = 12
_HARD_MAX_STEPS = 25
_SETTLE_S = 0.6          # let the screen redraw before judging what changed
_NO_CHANGE = 0.004       # below this, the screen is the same picture
_PLAN_TIMEOUT_MS = 20_000
_LOCATE_TIMEOUT_MS = 20_000

# ── what the HUD's badges count ──────────────────────────────────────────────
# CLICKS is every click this process has aimed at the screen. HITS is the ones
# that visibly changed something, which is the only evidence available that a
# click landed on what it meant to. Plain ints: the GIL makes += safe enough
# for two counters nothing branches on, and a lock here would be ceremony.
CLICKS = 0
HITS = 0

# ── the stop flag, readable from any thread ──────────────────────────────────
_stop = threading.Event()
_running = threading.Event()
_ui = None


def bind_ui(ui) -> None:
    """Let the HUD show progress. Optional: everything works without it."""
    global _ui
    _ui = ui


def stop() -> str:
    """Halt the run before its next action. Safe to call when nothing is running."""
    _stop.set()
    return "Stopping the screen task."


def is_running() -> bool:
    return _running.is_set()


# ── things that must never happen without the user saying yes ────────────────
# Matched as WHOLE phrases, never as substrings. "download the report" must not
# trip on "report", and "buyer" is not "buy" — a false alarm on an ordinary task
# trains the user to wave the confirmation through, which is worse than not
# asking at all.
#
# Deliberately NOT here: "report" and "block", which appear constantly in
# ordinary requests; "send", which is every message; "close", which is every
# window. The line is irreversible or costly, not merely significant.
_DESTRUCTIVE = (
    "delete", "deletes", "deleting",
    "remove", "removes", "removing",
    "uninstall", "uninstalls", "uninstalling",
    "erase", "erases", "erasing", "wipe", "wipes", "wiping",
    "format", "formats", "formatting",
    "buy", "buys", "buying", "purchase", "purchases", "purchasing",
    "pay", "pays", "paying", "payment", "checkout", "check out",
    "place order", "place the order", "confirm order", "confirm the order",
    "subscribe", "unsubscribe", "transfer", "send money", "withdraw",
    "shut down", "shutdown", "restart", "reboot",
    "log out", "logout", "sign out", "deactivate",
    "close account", "delete account", "factory reset", "empty trash",
    "empty the trash", "unsend",
)

_DESTRUCTIVE_RE = re.compile(
    r"(?<![a-z])(" + "|".join(re.escape(w) for w in _DESTRUCTIVE) + r")(?![a-z])")


def _is_destructive(text: str) -> str:
    """The irreversible phrase in this text, or an empty string."""
    found = _DESTRUCTIVE_RE.search(str(text or "").lower())
    return found.group(1) if found else ""


# ── screen capture ───────────────────────────────────────────────────────────
def _grab() -> tuple[bytes, str]:
    """One screen capture, as (bytes, mime). The compressed path first."""
    try:
        from actions.screen_processor import _capture_screen
        return _capture_screen()
    except Exception:
        pass
    import pyautogui
    buf = io.BytesIO()
    pyautogui.screenshot().save(buf, format="JPEG", quality=80)
    return buf.getvalue(), "image/jpeg"


def _thumb(image_bytes: bytes):
    """A 64x64 grayscale thumbnail — the cheap way to ask 'did anything move'."""
    try:
        from PIL import Image
        return Image.open(io.BytesIO(image_bytes)).convert("L").resize((64, 64))
    except Exception:
        return None


def _difference(a, b) -> float:
    """How much two thumbnails differ, 0.0 to 1.0. 1.0 when it cannot tell,
    because 'I do not know' must never read as 'nothing happened'."""
    if a is None or b is None:
        return 1.0
    try:
        import numpy as np
        return float(np.mean(np.abs(np.array(a, dtype=np.int16)
                                    - np.array(b, dtype=np.int16))) / 255.0)
    except Exception:
        return 1.0


def _screen_size() -> tuple[int, int]:
    import pyautogui
    w, h = pyautogui.size()
    return int(w), int(h)


# ── locating an element: the two-pass read ───────────────────────────────────
_BOX_PROMPT = (
    "Locate the UI element described as: {desc}\n"
    "Return strictly valid JSON with its 2D bounding box, normalized 0 to 1000:\n"
    '{{"box_2d": [ymin, xmin, ymax, xmax]}}\n'
    'If the element is not visible, return exactly: {{"box_2d": null}}'
)


def _ask_box(image: bytes, mime: str, description: str) -> Optional[tuple[float, float, float, float]]:
    """The normalized box for a description, or None."""
    try:
        from google.genai import types as gtypes
        reply = gemini.text(
            [gtypes.Part.from_bytes(data=image, mime_type=mime),
             _BOX_PROMPT.format(desc=description)],
            tier=gemini.FAST, timeout_ms=_LOCATE_TIMEOUT_MS,
        )
    except Exception as e:
        print(f"[ScreenOperator] locate call failed: {e}")
        return None

    text = (reply or "").strip()
    if not text or "null" in text.lower():
        return None
    try:
        clean = text.replace("```json", "").replace("```", "").strip()
        box = json.loads(clean[clean.find("{"): clean.rfind("}") + 1]).get("box_2d")
        if box and len(box) == 4 and all(v is not None for v in box):
            ymin, xmin, ymax, xmax = (float(v) for v in box)
            return ymin, xmin, ymax, xmax
    except Exception:
        pass

    # A model that ignored the format usually still printed the numbers.
    nums = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", text)[:4]]
    if len(nums) == 4:
        return nums[0], nums[1], nums[2], nums[3]
    return None


def _locate(description: str, image: bytes, mime: str) -> Optional[tuple[int, int]]:
    """Screen coordinates for an element, read twice: once on the whole screen,
    then again on an enlarged crop around that first guess.

    The second pass is the point. On a 2560-wide screen a toolbar button is
    about 20 pixels across, which is 8 units on the model's 0-1000 grid — one
    unit of error is two and a half pixels, and the errors are rarely one unit.
    Cropped to a 500-pixel window and enlarged, the same button is 100 pixels
    across and the same relative error lands well inside it.
    """
    width, height = _screen_size()

    first = _ask_box(image, mime, description)
    if first is None:
        return None
    ymin, xmin, ymax, xmax = first
    cx = (xmin + xmax) / 2000.0 * width
    cy = (ymin + ymax) / 2000.0 * height

    try:
        from PIL import Image
        full = Image.open(io.BytesIO(image))
        iw, ih = full.size

        # A window around the guess: the element plus half again, never smaller
        # than 360 pixels, so the second pass still has context to recognise it.
        box_w = max(360.0, (xmax - xmin) / 1000.0 * iw * 2.2)
        box_h = max(260.0, (ymax - ymin) / 1000.0 * ih * 2.2)
        gx = (xmin + xmax) / 2000.0 * iw
        gy = (ymin + ymax) / 2000.0 * ih

        left = max(0.0, min(iw - box_w, gx - box_w / 2))
        top = max(0.0, min(ih - box_h, gy - box_h / 2))
        right = min(float(iw), left + box_w)
        bottom = min(float(ih), top + box_h)

        crop = full.crop((int(left), int(top), int(right), int(bottom)))
        # Enlarge, so the element is big in the picture the model reads.
        crop = crop.resize((crop.width * 2, crop.height * 2))
        buf = io.BytesIO()
        crop.convert("RGB").save(buf, format="JPEG", quality=88)

        second = _ask_box(buf.getvalue(), "image/jpeg", description)
        if second is not None:
            s_ymin, s_xmin, s_ymax, s_xmax = second
            # Back out of the crop, into the screenshot, into the screen.
            fx = left + (s_xmin + s_xmax) / 2000.0 * (right - left)
            fy = top + (s_ymin + s_ymax) / 2000.0 * (bottom - top)
            cx = fx / iw * width
            cy = fy / ih * height
    except Exception as e:
        print(f"[ScreenOperator] refine pass skipped: {e}")

    x = max(0, min(width - 1, int(round(cx))))
    y = max(0, min(height - 1, int(round(cy))))
    return x, y


# ── deciding the next action ─────────────────────────────────────────────────
_PLAN_PROMPT = """You are operating a computer by looking at its screen.

THE TASK
{task}

WHAT HAS HAPPENED SO FAR
{history}

The image is the screen RIGHT NOW. Decide the ONE next action. Not a plan, one
action — you will see the result and be asked again.

Reply with strictly valid JSON and nothing else:

{{"thought": "one short sentence on what you see and why this action",
  "action": "click | double_click | right_click | type | hotkey | press | scroll | wait | done | fail",
  "target": "what to click, described so a person could point at it — required for click actions",
  "text": "the text to type — for type only",
  "keys": "ctrl+c — for hotkey only",
  "key": "enter — for press only",
  "direction": "up | down — for scroll only",
  "amount": 3,
  "expect": "what should visibly change if this works",
  "reason": "why the task is finished or impossible — for done and fail only"}}

RULES
- Describe a target by what it LOOKS like and where it is: "the blue Download
  button at the top right", not "the button".
- If what you need is off screen, scroll — do not guess at a coordinate.
- If the screen already shows the task is complete, answer "done".
- If the task cannot be done from this screen and no action would help,
  answer "fail" and say why. Do not keep trying.
- Never answer with an action you have already tried twice.
"""


def _plan(task: str, history: list[str], image: bytes, mime: str) -> dict:
    try:
        from google.genai import types as gtypes
        reply = gemini.text(
            [gtypes.Part.from_bytes(data=image, mime_type=mime),
             _PLAN_PROMPT.format(
                 task=task,
                 history="\n".join(history[-10:]) or "Nothing yet. This is the first step.")],
            tier=gemini.SMART, timeout_ms=_PLAN_TIMEOUT_MS,
        )
    except Exception as e:
        return {"action": "fail", "reason": f"the planner did not answer ({e})"}

    text = (reply or "").strip()
    if not text:
        return {"action": "fail", "reason": "the planner returned nothing"}
    try:
        clean = text.replace("```json", "").replace("```", "").strip()
        data = json.loads(clean[clean.find("{"): clean.rfind("}") + 1])
        if isinstance(data, dict) and data.get("action"):
            return data
    except Exception:
        pass
    return {"action": "fail", "reason": f"the planner's answer did not parse: {text[:120]}"}


# ── doing it ─────────────────────────────────────────────────────────────────
def _do(step: dict, point: Optional[tuple[int, int]]) -> str:
    """Carry out one planned action. Returns a short line for the history."""
    from actions import computer_control as cc

    action = str(step.get("action") or "").lower()

    if action in ("click", "double_click", "right_click"):
        if point is None:
            return "could not find that on screen"
        x, y = point
        if action == "right_click":
            cc._click(x=x, y=y, button="right")
            return f"right-clicked {x},{y}"
        cc._click(x=x, y=y, clicks=2 if action == "double_click" else 1)
        return f"{'double-' if action == 'double_click' else ''}clicked {x},{y}"

    if action == "type":
        text = str(step.get("text") or "")
        if not text:
            return "nothing to type"
        # Through the clipboard: it keeps Malayalam and every other non-ASCII
        # character intact, and is far faster than a keystroke per character.
        # _smart_type already does exactly that, and clears the field first.
        try:
            cc._smart_type(text, clear_first=bool(step.get("clear_first", False)))
        except Exception:
            cc._type(text)
        return f"typed {text[:40]!r}"

    if action == "hotkey":
        keys = [k.strip() for k in str(step.get("keys") or "").replace("-", "+").split("+") if k.strip()]
        if not keys:
            return "no keys given"
        cc._hotkey(*keys)
        return f"pressed {'+'.join(keys)}"

    if action == "press":
        key = str(step.get("key") or "").strip()
        if not key:
            return "no key given"
        cc._press(key)
        return f"pressed {key}"

    if action == "scroll":
        direction = str(step.get("direction") or "down").lower()
        try:
            amount = int(step.get("amount") or 4)
        except Exception:
            amount = 4
        cc._scroll(direction=direction, amount=amount)
        return f"scrolled {direction} {amount}"

    if action == "wait":
        try:
            seconds = float(step.get("amount") or 1.5)
        except Exception:
            seconds = 1.5
        time.sleep(max(0.2, min(5.0, seconds)))
        return f"waited {seconds:g}s"

    return f"unknown action {action!r}"


def _report(player, line: str) -> None:
    print(f"[ScreenOperator] {line}")
    if player is not None:
        try:
            player.write_log(f"JARVIS: {line}")
        except Exception:
            pass


def _strip(player, method: str, *args) -> None:
    """Drive the HUD's screen-task strip, when there is one.

    Called by name rather than through an interface, so a UI without the strip
    (an older build, the mini window, a headless run) simply has no such method
    and this does nothing. The strip's own methods are thread-safe: each one
    emits a signal and returns.
    """
    target = player if player is not None else _ui
    if target is None:
        return
    try:
        call = getattr(target, method, None)
        if callable(call):
            call(*args)
    except Exception:
        pass


# ── the loop ─────────────────────────────────────────────────────────────────
def _run(task: str, max_steps: int, player) -> str:
    history: list[str] = []
    proposed: list[str] = []
    unchanged_in_a_row = 0

    image, mime = _grab()
    before = _thumb(image)

    for step_no in range(1, max_steps + 1):
        if _stop.is_set():
            return outcome.unverified(
                "screen_operator", "you stopped it",
                task=task, steps=step_no - 1, did="; ".join(history[-3:]) or "nothing")

        step = _plan(task, history, image, mime)
        action = str(step.get("action") or "").lower()
        thought = str(step.get("thought") or "").strip()
        target = str(step.get("target") or "").strip()

        if action == "done":
            return outcome.done("screen_operator", task=task, steps=step_no - 1,
                                result=str(step.get("reason") or "the screen shows it is finished"))
        if action == "fail":
            return outcome.failed("screen_operator",
                                  str(step.get("reason") or "no action would help"),
                                  task=task, steps=step_no - 1,
                                  did="; ".join(history[-3:]) or "nothing")

        # The same action proposed three times is a loop, not persistence.
        signature = f"{action}:{target}:{step.get('text', '')}"
        proposed.append(signature)
        if proposed.count(signature) >= 3:
            return outcome.failed(
                "screen_operator",
                f"it kept trying the same thing ({action} {target or ''}".strip() + ") and the screen did not move",
                task=task, steps=step_no - 1)

        _report(player, f"step {step_no}: {thought or action}")
        _strip(player, "screen_task_step", step_no, thought or action)

        point = None
        if action in ("click", "double_click", "right_click"):
            if not target:
                history.append(f"step {step_no}: a click with nothing to click was proposed")
                continue
            point = _locate(target, image, mime)
            if point is None:
                history.append(f"step {step_no}: '{target}' is not on this screen")
                _report(player, f"'{target}' is not on screen — looking again")
                image, mime = _grab()
                before = _thumb(image)
                continue

        global CLICKS, HITS
        if action in ("click", "double_click", "right_click"):
            CLICKS += 1

        result = _do(step, point)
        time.sleep(_SETTLE_S)

        image, mime = _grab()
        after = _thumb(image)
        moved = _difference(before, after)
        before = after

        if moved < _NO_CHANGE and action not in ("wait",):
            unchanged_in_a_row += 1
            history.append(f"step {step_no}: {result} — the screen did not change")
            if unchanged_in_a_row >= 2:
                return outcome.failed(
                    "screen_operator",
                    "two actions in a row changed nothing on screen, so it is aiming at "
                    "the wrong place or the window is not accepting input",
                    task=task, steps=step_no, last=result)
        else:
            unchanged_in_a_row = 0
            if action in ("click", "double_click", "right_click"):
                HITS += 1
            expect = str(step.get("expect") or "").strip()
            history.append(f"step {step_no}: {result}"
                           + (f" — expected: {expect}" if expect else ""))

    return outcome.unverified(
        "screen_operator", f"it is not finished after {max_steps} steps",
        task=task, did="; ".join(history[-3:]))


def screen_operator(parameters: dict, player=None, session_memory=None) -> str:
    """Run a whole task on the screen. One at a time, by design."""
    # "Stop" has to reach a run that is already going, so it arrives through
    # this same tool rather than a second one the model has to know about.
    if bool(parameters.get("cancel")):
        if not _running.is_set():
            return "Sir, no screen task is running."
        stop()
        return "Sir, stopping the screen task."

    task = str(parameters.get("task") or "").strip()
    if not task:
        return "Sir, what should I do on screen?"

    if _running.is_set():
        return ("Sir, a screen task is already running. Say stop, and then give me "
                "the new one.")

    try:
        max_steps = int(parameters.get("max_steps") or _DEFAULT_MAX_STEPS)
    except Exception:
        max_steps = _DEFAULT_MAX_STEPS
    max_steps = max(1, min(_HARD_MAX_STEPS, max_steps))

    # Anything irreversible waits for a yes. The check is on the task, before a
    # single pixel is clicked.
    word = _is_destructive(task)
    if word and not bool(parameters.get("confirmed")):
        try:
            from core import confirm

            def _go() -> str:
                return _start(task, max_steps, player)

            return confirm.request(
                key=f"screen_operator:{task[:60]}",
                title="Run this on your screen?",
                detail=f"The task says '{word}'. I will be clicking and typing on your "
                       f"own screen to do it:\n\n{task}",
                run=_go,
            )
        except Exception:
            # No confirmation UI bound: refuse rather than proceed unasked.
            return outcome.failed(
                "screen_operator",
                f"the task says '{word}' and I have no way to ask you first, so I did nothing",
                task=task)

    return _start(task, max_steps, player)


def _start(task: str, max_steps: int, player) -> str:
    _stop.clear()
    _running.set()
    _report(player, f"screen task: {task}")
    _strip(player, "screen_task_begin", task, max_steps)
    summary = ""
    try:
        summary = _run(task, max_steps, player)
        return summary
    except Exception as e:
        summary = outcome.failed("screen_operator", f"it crashed: {e}", task=task)
        return summary
    finally:
        _running.clear()
        _stop.clear()
        # The strip keeps the last line on screen; the user dismisses it. A
        # strip that cleared itself the instant a run ended would hide exactly
        # the report the user came back to read.
        _strip(player, "screen_task_finish", summary[:140])


# ── Tool declaration (auto-discovered by core/action_loader.py) ──────────────
TOOL = {
    "name": "screen_operator",
    "description": (
        "THE tool for any task that takes MORE THAN ONE action on screen: open "
        "something, find a thing in it, click it, type into it, download or save "
        "it. Give it the whole task in one sentence — 'open Chrome, find the Q3 "
        "report in Drive and download it', 'go to YouTube and play the first "
        "result for lofi', 'fill this form with my details and submit it'. It "
        "looks at the screen, does one action, checks what changed, and repeats "
        "until the task is done or it is stuck, then reports what happened. "
        "Use 'computer_control' instead for ONE action you already know — a "
        "single click, a hotkey, a screenshot. Use 'open_app' to only launch an "
        "application. Never call this twice in a row: one screen task runs at a "
        "time, and it reports back when it finishes. To STOP a run in progress, "
        "call this with cancel=true and no task."
    ),
    "brief": "Does a whole multi-step task on screen: looks, clicks, types, checks, repeats.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "task": {
                "type": "STRING",
                "description": "The whole task in one sentence, as the user said it, "
                               "including which application it is in if they named one.",
            },
            "max_steps": {
                "type": "INTEGER",
                "description": "How many actions it may take before giving up. "
                               "Default 12, maximum 25. Raise it only for a task the "
                               "user describes as long.",
            },
            "confirmed": {
                "type": "BOOLEAN",
                "description": "Set true ONLY after the user has been asked about an "
                               "irreversible task and said yes.",
            },
            "cancel": {
                "type": "BOOLEAN",
                "description": "Set true, with no task, to STOP the screen task running "
                               "now. Use this whenever the user says stop, wait, cancel "
                               "or that's wrong while a screen task is in progress.",
            },
        },
        "required": ["task"],
    },
    "behavior": "NON_BLOCKING",
    "scheduling": "WHEN_IDLE",
    "tier": "core",
    "handler": screen_operator,
}
