"""
plugins/calendar_control.py — Google Calendar, by voice.

Reads the next few days, adds an event, and cancels one by name. Uses the SAME
OAuth client secret and token store as plugins/gmail_assistant.py, so if Gmail
is already connected this plugin needs no extra setup: the token is just
re-authorised with the calendar scope added the first time it is used.

SETUP
    1. Google Cloud console → enable the Google Calendar API.
    2. Download the OAuth desktop client JSON to
       config/client_secret.json   (git-ignored, like every credential here).
    3. Say "what's on my calendar tomorrow". The browser opens once; the token
       is cached in config/token_calendar.json.

WHY NOT A MODEL CALL FOR THE DATE
    "tomorrow at 4" is resolved here, in Python, against the machine's own
    clock. Asking a language model what date tomorrow is costs a round trip and
    gets it wrong whenever its idea of today is wrong — which, for a model, is
    most of the time.
"""
from __future__ import annotations

import datetime as _dt
import re
from pathlib import Path

PLUGIN = {
    "name": "calendar_control",
    "description": (
        "Read, add or cancel events in the user's Google Calendar. Use this for "
        "'what's on my calendar', 'am I free on Thursday', 'add a meeting with "
        "Amal tomorrow at 4', 'cancel the dentist appointment'. Do NOT use this "
        "for a one-off alarm or a timer a few minutes out — the 'reminder' tool "
        "handles those locally and needs no internet."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "list | add | cancel",
            },
            "title": {
                "type": "STRING",
                "description": "Event title. Required for add; for cancel, enough of "
                               "the title to identify the event.",
            },
            "when": {
                "type": "STRING",
                "description": "Natural date and time, e.g. 'tomorrow 16:00', "
                               "'Thursday 9am', '2026-11-04 14:30'. For list, the day "
                               "to look at; omit for the next 7 days.",
            },
            "duration_minutes": {
                "type": "INTEGER",
                "description": "Event length in minutes. Default 60.",
            },
        },
        "required": ["action"],
    },
}

PLUGIN_SETTINGS = {
    "namespace": "google",
    "title": "Google account",
    "fields": [
        {"key": "calendar_id", "type": "text", "label": "Calendar ID",
         "default": "primary",
         "placeholder": "primary, or a calendar's address"},
        {"key": "timezone", "type": "text", "label": "Time zone",
         "default": "", "placeholder": "blank = this machine's zone"},
    ],
}

_SCOPES = ["https://www.googleapis.com/auth/calendar"]
_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday",
             "friday", "saturday", "sunday")


def _base_dir() -> Path:
    return Path(__file__).resolve().parent.parent


def _setting(key: str, default):
    try:
        from memory.config_manager import get_plugin_setting
        value = get_plugin_setting("google", key, default)
        return value if value not in ("", None) else default
    except Exception:
        return default


def _service():
    """An authorised Calendar service, or None plus a spoken reason."""
    secret = _base_dir() / "config" / "client_secret.json"
    if not secret.exists():
        return None, ("Sir, the Google client secret is missing. Download the OAuth "
                      "desktop client JSON from the Google Cloud console and save it "
                      "as config/client_secret.json.")
    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build
    except Exception as e:
        return None, (f"Sir, the Google client libraries are not installed ({e}). "
                      f"Install google-api-python-client and google-auth-oauthlib.")

    token_path = _base_dir() / "config" / "token_calendar.json"
    creds = None
    if token_path.exists():
        try:
            creds = Credentials.from_authorized_user_file(str(token_path), _SCOPES)
        except Exception:
            creds = None

    try:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        if not creds or not creds.valid:
            flow = InstalledAppFlow.from_client_secrets_file(str(secret), _SCOPES)
            creds = flow.run_local_server(port=0)
        token_path.write_text(creds.to_json(), encoding="utf-8")
        return build("calendar", "v3", credentials=creds, cache_discovery=False), ""
    except Exception as e:
        return None, f"Sir, I could not authorise the calendar: {e}"


def _tz():
    """The configured zone, else the machine's own."""
    name = _setting("timezone", "")
    if name:
        try:
            from zoneinfo import ZoneInfo
            return ZoneInfo(name)
        except Exception:
            pass
    return _dt.datetime.now().astimezone().tzinfo


def _parse_when(text: str, tz) -> _dt.datetime | None:
    """A date and time out of ordinary speech, resolved against the real clock.

    Handles: an ISO date, 'today', 'tomorrow', a weekday name (the NEXT one),
    'in 2 hours', and a bare time on any of those. Returns None when nothing in
    the text looks like a date or a time at all.
    """
    if not text:
        return None
    s = str(text).strip().lower()
    now = _dt.datetime.now(tz)

    m = re.search(r"in\s+(\d+)\s*(minute|min|hour|hr|day)s?", s)
    if m:
        n = int(m.group(1))
        unit = m.group(2)
        delta = (_dt.timedelta(minutes=n) if unit.startswith(("minute", "min"))
                 else _dt.timedelta(hours=n) if unit.startswith(("hour", "hr"))
                 else _dt.timedelta(days=n))
        return now + delta

    day = None
    m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m:
        day = _dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    elif "tomorrow" in s:
        day = now.date() + _dt.timedelta(days=1)
    elif "today" in s or "tonight" in s:
        day = now.date()
    else:
        for i, name in enumerate(_WEEKDAYS):
            if name in s:
                ahead = (i - now.weekday()) % 7 or 7
                day = now.date() + _dt.timedelta(days=ahead)
                break

    hour, minute = None, 0
    m = re.search(r"(\d{1,2})[:.](\d{2})\s*(am|pm)?", s)
    if m:
        hour, minute = int(m.group(1)), int(m.group(2))
        if m.group(3) == "pm" and hour < 12:
            hour += 12
        if m.group(3) == "am" and hour == 12:
            hour = 0
    else:
        m = re.search(r"\b(\d{1,2})\s*(am|pm)\b", s)
        if m:
            hour = int(m.group(1))
            if m.group(2) == "pm" and hour < 12:
                hour += 12
            if m.group(2) == "am" and hour == 12:
                hour = 0
        elif "noon" in s:
            hour = 12
        elif "midnight" in s:
            hour = 0

    if day is None and hour is None:
        return None
    if day is None:
        day = now.date()
        candidate = _dt.datetime.combine(day, _dt.time(hour, minute), tzinfo=tz)
        # A bare time already past today means the next one, tomorrow.
        if candidate < now:
            candidate += _dt.timedelta(days=1)
        return candidate
    if hour is None:
        hour = 9           # a day with no time means the start of the working day
    return _dt.datetime.combine(day, _dt.time(hour, minute), tzinfo=tz)


def _speak_dt(when: _dt.datetime, tz) -> str:
    now = _dt.datetime.now(tz)
    day = ("today" if when.date() == now.date()
           else "tomorrow" if when.date() == now.date() + _dt.timedelta(days=1)
           else when.strftime("%A %d %B"))
    return f"{day} at {when.strftime('%H:%M')}"


def _list(svc, cal_id: str, when: str, tz) -> str:
    start = _parse_when(when, tz)
    if start is None:
        start = _dt.datetime.now(tz)
        end = start + _dt.timedelta(days=7)
        window = "the next seven days"
    else:
        start = start.replace(hour=0, minute=0, second=0, microsecond=0)
        end = start + _dt.timedelta(days=1)
        window = _speak_dt(start, tz).split(" at ")[0]

    events = svc.events().list(
        calendarId=cal_id, timeMin=start.isoformat(), timeMax=end.isoformat(),
        singleEvents=True, orderBy="startTime", maxResults=20,
    ).execute().get("items", [])

    if not events:
        return f"Sir, nothing is on your calendar for {window}."

    lines = []
    for ev in events[:10]:
        raw = ev["start"].get("dateTime") or ev["start"].get("date")
        title = ev.get("summary") or "untitled"
        try:
            at = _dt.datetime.fromisoformat(raw)
            if at.tzinfo is None:
                lines.append(f"{title}, all day {at.strftime('%A %d %B')}")
            else:
                lines.append(f"{title}, {_speak_dt(at.astimezone(tz), tz)}")
        except Exception:
            lines.append(f"{title}, {raw}")

    head = f"Sir, you have {len(events)} on your calendar for {window}: "
    return head + "; ".join(lines) + "."


def _add(svc, cal_id: str, title: str, when: str, minutes: int, tz) -> str:
    if not title.strip():
        return "Sir, what should I call the event?"
    start = _parse_when(when, tz)
    if start is None:
        return (f"Sir, I could not work out when '{title}' should be. "
                f"Give me a day or a time — 'tomorrow at four', say.")
    end = start + _dt.timedelta(minutes=max(5, minutes))
    body = {
        "summary": title.strip(),
        "start": {"dateTime": start.isoformat()},
        "end": {"dateTime": end.isoformat()},
    }
    svc.events().insert(calendarId=cal_id, body=body).execute()
    return f"Sir, '{title.strip()}' is on your calendar for {_speak_dt(start, tz)}."


def _cancel(svc, cal_id: str, title: str, when: str, tz) -> str:
    if not title.strip():
        return "Sir, which event should I cancel?"
    start = _parse_when(when, tz) or _dt.datetime.now(tz)
    start = start.replace(hour=0, minute=0, second=0, microsecond=0)
    events = svc.events().list(
        calendarId=cal_id, timeMin=start.isoformat(),
        timeMax=(start + _dt.timedelta(days=30)).isoformat(),
        singleEvents=True, orderBy="startTime", maxResults=50,
    ).execute().get("items", [])

    needle = title.strip().lower()
    matches = [e for e in events if needle in (e.get("summary") or "").lower()]
    if not matches:
        return f"Sir, I found nothing called '{title.strip()}' in the next month."
    if len(matches) > 1:
        names = "; ".join(
            f"{e.get('summary')} on {(e['start'].get('dateTime') or e['start'].get('date'))[:16]}"
            for e in matches[:4])
        return (f"Sir, {len(matches)} events match '{title.strip()}' — {names}. "
                f"Tell me which day and I will cancel that one.")

    ev = matches[0]
    svc.events().delete(calendarId=cal_id, eventId=ev["id"]).execute()
    raw = ev["start"].get("dateTime") or ev["start"].get("date")
    return f"Sir, I cancelled '{ev.get('summary')}' on {raw[:16].replace('T', ' at ')}."


def run(parameters: dict, player=None, session_memory=None) -> str:
    action = str(parameters.get("action") or "list").strip().lower()
    title = str(parameters.get("title") or "")
    when = str(parameters.get("when") or "")
    try:
        minutes = int(parameters.get("duration_minutes") or 60)
    except Exception:
        minutes = 60

    def log(text: str) -> None:
        if player:
            try:
                player.write_log(f"JARVIS: {text}")
            except Exception:
                pass

    try:
        svc, why = _service()
        if svc is None:
            log(why)
            return why

        cal_id = _setting("calendar_id", "primary")
        tz = _tz()

        if action == "add":
            result = _add(svc, cal_id, title, when, minutes, tz)
        elif action in ("cancel", "delete", "remove"):
            result = _cancel(svc, cal_id, title, when, tz)
        else:
            result = _list(svc, cal_id, when, tz)

        log(result)
        return result
    except Exception as e:
        return f"Sir, the calendar request failed: {e}"
