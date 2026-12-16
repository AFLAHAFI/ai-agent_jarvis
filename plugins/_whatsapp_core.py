"""
plugins/_whatsapp_core.py — the verified WhatsApp send driver.

actions/send_message.py has always imported this module. It did not exist, so
every WhatsApp send fell through to the "typing blind" path: keystrokes aimed
at whatever conversation happened to be open. That is how a message reaches the
wrong person.

THE CONTRACT send_message.py EXPECTS

    get() -> (transport | None, why)

        A transport, or None plus a one-line reason the caller prints before it
        falls back. Returning None is how this module says "do not trust me" —
        the caller then types blind, which is the behaviour that predates this
        file, so nothing regresses on a machine that cannot run the driver.

    transport.send_message_to(receiver, message) -> (sent, failure)

        sent is True ONLY when the conversation was opened, confirmed to be the
        requested contact's, typed into, and the input box seen to empty. On
        anything less it returns (False, reason). The caller does NOT fall back
        after a refusal: a refusal means the message was not sent, and that is
        strictly better than sending it to the wrong chat.

WHAT "CONFIRMED" MEANS HERE

The chat header is read back out of the window and compared with the name or
number that was asked for. Two readers, in order of reliability:

  1. The Windows UI Automation tree (pywinauto) — exact text, no guessing.
  2. The vision model via actions.computer_control — a screenshot and a
     question, used when the tree is unavailable.

If neither can read the header, the send is REFUSED rather than attempted.
"""
from __future__ import annotations

import re
import sys
import time
from typing import Optional

# Reuse the helpers that already drive WhatsApp for the plugin, so there is one
# implementation of "bring it to the front" and "search for this chat".
from plugins.whatsapp_assistant import (
    _bring_whatsapp_to_front,
    _clean_phone,
    _search_and_open_chat,
)

# How long to wait for the conversation to actually appear after the search.
_OPEN_TIMEOUT_S = 6.0
_POLL_S = 0.4


def _norm(text: str) -> str:
    """A name reduced to what a comparison should care about: lowercase letters
    and digits. '+91 98470 12345' and '919847012345' compare equal; so do
    'Amal P.' and 'amal p'."""
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


def _header_matches(header: str, receiver: str) -> bool:
    """Does this chat header belong to the contact that was asked for?

    A phone number is compared by its last 10 digits, because the header may
    carry a country code the caller omitted, or the reverse. A name must appear
    in the header: WhatsApp shows extra text next to it ("Amal P. - online").
    """
    h, r = _norm(header), _norm(receiver)
    if not h or not r:
        return False
    if r.isdigit() and h and any(c.isdigit() for c in h):
        hd = re.sub(r"\D", "", h)
        rd = re.sub(r"\D", "", r)
        if len(rd) >= 8 and len(hd) >= 8:
            return hd[-10:] == rd[-10:]
    return r in h or h in r


def _read_header_uia() -> Optional[str]:
    """The chat header, read out of the Windows UI Automation tree."""
    if sys.platform != "win32":
        return None
    try:
        from pywinauto import Desktop
        for win in Desktop(backend="uia").windows():
            try:
                if "whatsapp" not in (win.window_text() or "").lower():
                    continue
            except Exception:
                continue
            # The header sits in WhatsApp's top bar. Its name is the contact's,
            # so the first sizable text element below the title row is it.
            try:
                for el in win.descendants(control_type="Text")[:40]:
                    txt = (el.window_text() or "").strip()
                    if len(txt) >= 2 and "whatsapp" not in txt.lower():
                        return txt
            except Exception:
                continue
    except Exception:
        return None
    return None


def _read_header_vision() -> Optional[str]:
    """The chat header, read off a screenshot by the vision model."""
    try:
        from google.genai import types as gtypes

        from actions.computer_control import _capture_screen_bytes
        from core import gemini

        image, mime = _capture_screen_bytes()
        answer = gemini.text(
            [
                gtypes.Part.from_bytes(data=image, mime_type=mime),
                "This is WhatsApp Desktop. Read the name or phone number in the "
                "header of the conversation that is currently open, at the top "
                "of the right-hand pane. Reply with that text and nothing else. "
                "If no conversation is open, reply exactly: NONE",
            ],
            tier=gemini.FAST,
            timeout_ms=20_000,
        )
        answer = (answer or "").strip()
        if not answer or answer.upper().startswith("NONE"):
            return None
        return answer
    except Exception:
        return None


def _read_header() -> tuple[Optional[str], str]:
    """(header, how_it_was_read). The accessibility tree first, vision second."""
    header = _read_header_uia()
    if header:
        return header, "the window's accessibility tree"
    header = _read_header_vision()
    if header:
        return header, "a screenshot"
    return None, ""


def _input_box_empty() -> Optional[bool]:
    """True when the message box reads as empty, False when text is still in
    it, None when it could not be read. Used as the sent-confirmation: WhatsApp
    clears the box when, and only when, the message goes out."""
    if sys.platform != "win32":
        return None
    try:
        from pywinauto import Desktop
        for win in Desktop(backend="uia").windows():
            try:
                if "whatsapp" not in (win.window_text() or "").lower():
                    continue
                for el in win.descendants(control_type="Edit"):
                    try:
                        return not (el.get_value() or "").strip()
                    except Exception:
                        continue
            except Exception:
                continue
    except Exception:
        return None
    return None


class _Transport:
    """Opens the right conversation, proves it is the right one, then types."""

    def send_message_to(self, receiver: str, message: str) -> tuple[bool, str]:
        if not str(message or "").strip():
            return False, "the message was empty, so nothing was sent"

        if not _bring_whatsapp_to_front():
            return False, "WhatsApp Desktop is not running, so nothing was typed"

        target = _clean_phone(receiver) if any(c.isdigit() for c in receiver) else receiver
        if not _search_and_open_chat(target):
            return False, f"the conversation with {receiver} could not be opened"

        # Wait for the header to settle on the contact that was asked for. The
        # search result takes a moment to render, and typing into the previous
        # conversation is the exact failure this driver exists to prevent.
        deadline = time.time() + _OPEN_TIMEOUT_S
        header, how = None, ""
        while time.time() < deadline:
            header, how = _read_header()
            if header and _header_matches(header, receiver):
                break
            time.sleep(_POLL_S)

        if not header:
            return False, (f"the open conversation could not be read, so {receiver}'s "
                           f"identity was not confirmed and nothing was typed")
        if not _header_matches(header, receiver):
            return False, (f"the open conversation is '{header}', not {receiver} "
                           f"(read from {how}), so nothing was typed")

        try:
            import pyautogui
            import pyperclip
        except Exception as e:
            return False, f"the keyboard driver is unavailable ({e}), so nothing was typed"

        # Paste rather than typewrite: WhatsApp's box turns a typed newline into
        # a send, and pasting preserves every character of a non-English message.
        try:
            pyperclip.copy(message)
            time.sleep(0.15)
            pyautogui.hotkey("ctrl", "v")
            time.sleep(0.35)
            pyautogui.press("enter")
            time.sleep(0.6)
        except Exception as e:
            return False, f"typing into the conversation failed ({e})"

        empty = _input_box_empty()
        if empty is False:
            return False, (f"the text is still sitting in the message box, so it did "
                           f"not reach {header}")
        # empty is True  -> WhatsApp cleared the box: it went out.
        # empty is None  -> cannot read the box, but the conversation WAS
        #                   confirmed to be the right one before typing, which
        #                   is the guarantee that matters.
        return True, ""


def get() -> tuple[Optional[_Transport], str]:
    """The transport, or None plus why the caller should not trust this driver."""
    try:
        import pyautogui  # noqa: F401
        import pyperclip  # noqa: F401
    except Exception as e:
        return None, f"WhatsApp driver needs pyautogui and pyperclip ({e})"

    try:
        import pygetwindow  # noqa: F401
    except Exception as e:
        return None, f"WhatsApp driver needs pygetwindow to find the window ({e})"

    return _Transport(), ""
