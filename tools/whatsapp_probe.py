"""
tools/whatsapp_probe.py — what does WhatsApp Desktop actually expose?

WHY THIS EXISTS

    plugins/_whatsapp_core.py reads the chat header out of the Windows UI
    Automation tree to prove the right conversation is open before it types.
    That code has never run against a real WhatsApp window, and the control
    names it looks for are an educated guess. Guessing again is not a fix.

    Run this with WhatsApp open and it writes down everything the tree really
    contains. Send the file back and the driver gets fixed against facts.

PRIVACY — READ THIS

    The tree contains the text of messages on screen. This script REDACTS them
    by default: any text longer than 40 characters is replaced by its length
    and a short fingerprint, so the structure survives and the words do not.
    Contact names and button labels are kept, because the driver has to match
    on those.

    Open the file and read it before you send it to anyone. It is yours.

    Pass --full to keep every string, if you ever need that. Do not send a
    --full dump to anyone you would not show your chat list to.

USAGE

    1. Open WhatsApp Desktop. Open any conversation.
    2. python tools/whatsapp_probe.py
    3. It prints where it saved the file.
"""
from __future__ import annotations

import hashlib
import sys
from datetime import datetime
from pathlib import Path

REDACT_OVER = 40
MAX_DEPTH = 14
MAX_NODES = 4000


def _fingerprint(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()[:6]


def _clean(text: str, full: bool) -> str:
    text = (text or "").replace("\r", " ").replace("\n", " ").strip()
    if full or len(text) <= REDACT_OVER:
        return text
    return f"<redacted {len(text)} chars {_fingerprint(text)}>"


def main() -> int:
    full = "--full" in sys.argv

    if sys.platform != "win32":
        print("This probe reads the Windows UI Automation tree. It only runs on Windows.")
        return 1

    try:
        from pywinauto import Desktop
    except Exception as e:
        print(f"pywinauto is not installed ({e}).")
        print("Run:  .venv\\Scripts\\python.exe -m pip install pywinauto")
        return 1

    out = Path(__file__).resolve().parent / f"whatsapp_probe_{datetime.now():%Y%m%d_%H%M%S}.txt"
    lines: list[str] = []

    def say(text: str = "") -> None:
        lines.append(text)

    say("JARVIS — WhatsApp UI Automation probe")
    say(f"taken {datetime.now():%Y-%m-%d %H:%M:%S}")
    say(f"redaction: {'OFF (--full)' if full else f'ON, strings over {REDACT_OVER} chars'}")
    say("=" * 72)
    say()

    try:
        windows = Desktop(backend="uia").windows()
    except Exception as e:
        print(f"Could not read the desktop tree: {e}")
        return 1

    say("TOP-LEVEL WINDOWS")
    targets = []
    for win in windows:
        try:
            title = win.window_text() or ""
            klass = win.class_name() or ""
        except Exception:
            continue
        say(f"  title={title!r}  class={klass!r}")
        if "whatsapp" in title.lower() or "whatsapp" in klass.lower():
            targets.append(win)
    say()

    if not targets:
        say("NO WHATSAPP WINDOW FOUND.")
        say("Open WhatsApp Desktop, leave a conversation open, and run this again.")
        out.write_text("\n".join(lines), encoding="utf-8")
        print(f"No WhatsApp window found. Notes written to:\n  {out}")
        return 1

    for win in targets:
        say("=" * 72)
        try:
            say(f"WINDOW {win.window_text()!r}")
            rect = win.rectangle()
            say(f"  rect: left={rect.left} top={rect.top} right={rect.right} bottom={rect.bottom}")
        except Exception as e:
            say(f"  (could not read the window: {e})")
            continue
        say()
        say("TREE  — depth | control type | name | automation id | rect")
        say("-" * 72)

        count = 0

        def walk(element, depth: int) -> None:
            nonlocal count
            if depth > MAX_DEPTH or count >= MAX_NODES:
                return
            try:
                children = element.children()
            except Exception:
                return
            for child in children:
                if count >= MAX_NODES:
                    say("  ... stopped at the node limit")
                    return
                count += 1
                try:
                    ctype = child.element_info.control_type or "?"
                except Exception:
                    ctype = "?"
                try:
                    name = _clean(child.window_text(), full)
                except Exception:
                    name = "?"
                try:
                    auto_id = child.element_info.automation_id or ""
                except Exception:
                    auto_id = ""
                try:
                    r = child.rectangle()
                    where = f"{r.left},{r.top},{r.right},{r.bottom}"
                except Exception:
                    where = "?"
                say(f"  {depth:>2} | {ctype:<16} | {name:<46} | {auto_id:<22} | {where}")
                walk(child, depth + 1)

        walk(win, 1)
        say()
        say(f"  {count} elements walked (limit {MAX_NODES}, depth limit {MAX_DEPTH})")

        # The three things the driver needs, called out on their own so the
        # answer is not buried in four thousand lines.
        say()
        say("WHAT THE DRIVER NEEDS TO FIND")
        say("-" * 72)
        for label, kinds in (("Edit controls (the message box is one)", ("Edit",)),
                             ("List controls (the chat list and the messages)", ("List", "ListItem")),
                             ("Buttons", ("Button",)),
                             ("First 25 Text controls (the header is among these)", ("Text",))):
            say(f"{label}:")
            shown = 0
            try:
                for element in win.descendants():
                    if shown >= 25:
                        break
                    try:
                        if (element.element_info.control_type or "") not in kinds:
                            continue
                        name = _clean(element.window_text(), full)
                        auto_id = element.element_info.automation_id or ""
                        r = element.rectangle()
                        say(f"    name={name!r} id={auto_id!r} at {r.left},{r.top}")
                        shown += 1
                    except Exception:
                        continue
            except Exception as e:
                say(f"    (could not enumerate: {e})")
            if shown == 0:
                say("    none found")
            say()

    out.write_text("\n".join(lines), encoding="utf-8")
    print()
    print("Probe written to:")
    print(f"  {out}")
    print()
    print("Open it and read it before sending it anywhere.")
    if not full:
        print(f"Message text longer than {REDACT_OVER} characters was replaced with its")
        print("length and a fingerprint. Contact names and button labels were kept,")
        print("because the driver has to match on those.")
    else:
        print("WARNING: --full was used, so nothing was redacted. This file contains")
        print("the text of every message that was on screen.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
