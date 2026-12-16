"""Auto-memory: learn personal facts from what the user says, without being told.

The live model has a save_memory tool, but it often forgets to call it in the
middle of a task. This runs beside it: every few user turns, the words the user
spoke are sent to the FAST text model. It is asked for durable personal facts
only: names of friends and family, their emails and phone numbers, likes,
dislikes, projects, plans. Anything found is written to memory/long_term.json
(git-ignored), the same store save_memory uses.

Runs in a background thread and never blocks the conversation. Failure is silent.
"""
from __future__ import annotations

import json
import re
import threading
import time

_BATCH_TURNS = 4          # look after this many user turns...
_BATCH_SECONDS = 90.0     # ...or this long after the first unseen one
_MIN_CHARS = 25           # skip "ok", "yes", short commands

_CATEGORIES = ("identity", "preferences", "projects", "relationships",
               "contacts", "wishes", "notes")

_PROMPT = """You maintain a personal memory for an assistant. Below is what the
USER said recently (any language, often Malayalam + English mixed).

Extract ONLY durable personal facts about the user or people in their life:
names of friends, family, colleagues; their email addresses or phone numbers;
the user's likes, dislikes, favourite things, hobbies; their projects, goals,
plans, routines. Ignore commands, questions, one-time requests, weather, searches
and anything said about the assistant.

Answer with JSON only: a list of objects
  {{"category": one of {cats}, "key": short_snake_case_english, "value": short English}}
Examples: {{"category":"relationships","key":"friend_rahul","value":"Rahul, college friend"}},
{{"category":"contacts","key":"rahul_email","value":"rahul@example.com"}},
{{"category":"preferences","key":"favorite_food","value":"biryani"}}.
Return [] if there is nothing worth remembering. Never invent facts.

USER SAID:
{text}
"""


class AutoMemory:
    def __init__(self) -> None:
        self._buf: list[str] = []
        self._first = 0.0
        self._lock = threading.Lock()
        self._busy = False

    def feed(self, user_text: str) -> None:
        """Call with each finished user turn (spoken or typed)."""
        t = (user_text or "").strip()
        if len(t) < _MIN_CHARS:
            return
        with self._lock:
            if not self._buf:
                self._first = time.monotonic()
            self._buf.append(t)
            due = (len(self._buf) >= _BATCH_TURNS or
                   time.monotonic() - self._first >= _BATCH_SECONDS)
            if not due or self._busy:
                return
            batch, self._buf = self._buf, []
            self._busy = True
        threading.Thread(target=self._run, args=(batch,), daemon=True).start()

    def _run(self, batch: list[str]) -> None:
        try:
            facts = extract("\n".join(batch))
            if facts:
                save(facts)
        except Exception as e:
            print(f"[AutoMemory] skipped: {e}")
        finally:
            with self._lock:
                self._busy = False


def extract(text: str) -> list[dict]:
    from core import gemini
    resp = gemini.call(_PROMPT.format(cats="|".join(_CATEGORIES), text=text[:6000]),
                       tier=gemini.FAST, timeout_ms=30000)
    raw = getattr(resp, "text", "") if resp is not None else ""
    return parse(raw)


def parse(raw: str) -> list[dict]:
    """The model's answer -> clean fact list. Tolerates ```json fences."""
    m = re.search(r"\[.*\]", raw or "", re.S)
    if not m:
        return []
    try:
        items = json.loads(m.group(0))
    except Exception:
        return []
    out = []
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict):
            continue
        cat = str(it.get("category", "")).strip().lower()
        key = re.sub(r"[^a-z0-9_]+", "_", str(it.get("key", "")).strip().lower()).strip("_")
        val = str(it.get("value", "")).strip()
        if cat not in _CATEGORIES or not key or not val or len(val) > 200:
            continue
        if cat == "identity" and key == "name":
            continue                      # the owner's name is locked
        out.append({"category": cat, "key": key[:60], "value": val})
    return out[:12]


def save(facts: list[dict]) -> None:
    from memory.memory_manager import update_memory
    for f in facts:
        update_memory({f["category"]: {f["key"]: {"value": f["value"]}}})
        print(f"[AutoMemory] 💾 {f['category']}/{f['key']} = {f['value']}")
