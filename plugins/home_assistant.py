"""
plugins/home_assistant.py — Tuya / Smart Life bulbs and sockets, by voice.

Controls devices on the LOCAL network with tinytuya. No cloud round trip once
the device keys are saved, so "lights off" takes about as long as the switch on
the wall.

SETUP, ONCE
    1. Pair every device in the Smart Life or Tuya app as usual.
    2. Get the local keys:  python -m tinytuya wizard
       It writes devices.json next to wherever you ran it. Move that file to
       config/tuya_devices.json  (git-ignored).
    3. Say "turn off the bedroom light".

NAMES
    The name you say is matched against the name in the Tuya app, loosely: "bed
    room", "bedroom" and "Bedroom Lamp" all find "Bedroom Lamp". Say "lights"
    or "everything" to hit every device at once.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

PLUGIN = {
    "name": "home_assistant",
    "description": (
        "Switch Tuya / Smart Life smart bulbs and sockets on or off, dim them, or "
        "change a bulb's colour, over the local network. Use for 'turn off the "
        "bedroom light', 'lights on', 'dim the lamp to 30 percent', 'make the "
        "light red', 'is the fan on'. Do NOT use this for the computer's own "
        "screen brightness or volume — 'computer_settings' does that."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING",
                       "description": "on | off | dim | colour | status"},
            "device": {"type": "STRING",
                       "description": "The device name as it appears in the Tuya app. "
                                      "'all', 'lights' or 'everything' for every device."},
            "level": {"type": "INTEGER",
                      "description": "Brightness percent, 1-100. For dim."},
            "colour": {"type": "STRING",
                       "description": "A colour name: red, green, blue, warm, white, "
                                      "orange, purple, pink, yellow. For colour."},
        },
        "required": ["action"],
    },
}

PLUGIN_SETTINGS = {
    "namespace": "tuya",
    "title": "Smart home (Tuya)",
    "fields": [
        {"key": "protocol", "type": "choice", "label": "Device protocol version",
         "options": ["auto", "3.1", "3.3", "3.4", "3.5"], "default": "auto"},
        {"key": "timeout", "type": "text", "label": "Per-device timeout (seconds)",
         "default": "5"},
    ],
}

# Hue and saturation for the colours people actually ask for. Value is set from
# the device's current brightness so "make it red" does not also make it dim.
_COLOURS = {
    "red": (0, 1000), "orange": (30, 1000), "yellow": (60, 1000),
    "green": (120, 1000), "cyan": (180, 1000), "blue": (240, 1000),
    "purple": (280, 1000), "pink": (320, 700), "magenta": (300, 1000),
}
_WHITES = ("white", "warm", "warm white", "cool", "cool white", "daylight", "normal")


def _base_dir() -> Path:
    return Path(__file__).resolve().parent.parent


def _setting(key: str, default):
    try:
        from memory.config_manager import get_plugin_setting
        value = get_plugin_setting("tuya", key, default)
        return value if value not in ("", None) else default
    except Exception:
        return default


def _load_devices() -> tuple[list[dict], str]:
    """Every paired device from the wizard's file, or an empty list plus why."""
    path = _base_dir() / "config" / "tuya_devices.json"
    if not path.exists():
        return [], ("Sir, no smart devices are set up. Run `python -m tinytuya wizard` "
                    "and save the devices.json it writes as config/tuya_devices.json.")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        return [], f"Sir, config/tuya_devices.json could not be read: {e}"

    rows = data if isinstance(data, list) else data.get("devices", [])
    out = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        dev_id = row.get("id") or row.get("device_id")
        key = row.get("key") or row.get("local_key")
        ip = row.get("ip") or row.get("address")
        if dev_id and key:
            out.append({
                "name": str(row.get("name") or dev_id),
                "id": dev_id,
                "key": key,
                "ip": ip or "Auto",
                "version": row.get("version") or row.get("ver"),
            })
    if not out:
        return [], ("Sir, config/tuya_devices.json has no device with a local key in it. "
                    "Re-run the tinytuya wizard.")
    return out, ""


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


def _pick(devices: list[dict], spoken: str) -> list[dict]:
    """The devices the user means. Everything, for a plural or 'all'."""
    want = _norm(spoken)
    if not want or want in ("all", "everything", "lights", "alllights", "every", "house"):
        return devices

    exact = [d for d in devices if _norm(d["name"]) == want]
    if exact:
        return exact
    # Loose both ways: "bedroom" finds "Bedroom Lamp", "bedroom lamp light" finds
    # "Bedroom Lamp".
    loose = [d for d in devices if want in _norm(d["name"]) or _norm(d["name"]) in want]
    if loose:
        return loose
    # Last try: any word of the request in the name.
    words = [w for w in re.split(r"[^a-z0-9]+", str(spoken).lower()) if len(w) > 2]
    return [d for d in devices if any(w in d["name"].lower() for w in words)]


def _connect(dev: dict):
    import tinytuya
    bulb = tinytuya.BulbDevice(dev["id"], dev["ip"], dev["key"])
    try:
        bulb.set_socketTimeout(float(_setting("timeout", "5")))
    except Exception:
        pass

    version = _setting("protocol", "auto")
    if version == "auto":
        # The wizard records the version per device; trust it, and fall back to
        # 3.3, which is what the great majority of devices speak.
        try:
            bulb.set_version(float(dev.get("version") or 3.3))
        except Exception:
            bulb.set_version(3.3)
    else:
        try:
            bulb.set_version(float(version))
        except Exception:
            bulb.set_version(3.3)
    return bulb


def _is_on(status: dict) -> bool | None:
    dps = (status or {}).get("dps") or {}
    for key in ("1", "20"):          # 1 on older bulbs and sockets, 20 on newer
        if key in dps:
            return bool(dps[key])
    return None


def _apply(dev: dict, action: str, level: int, colour: str) -> str:
    """One device. Returns a short phrase for the spoken summary."""
    try:
        bulb = _connect(dev)
    except Exception as e:
        return f"{dev['name']} unreachable ({e})"

    try:
        if action == "status":
            state = _is_on(bulb.status())
            return (f"{dev['name']} is " +
                    ("on" if state else "off" if state is False else "not answering"))

        if action == "on":
            bulb.turn_on()
            return f"{dev['name']} on"

        if action == "off":
            bulb.turn_off()
            return f"{dev['name']} off"

        if action == "dim":
            pct = max(1, min(100, int(level or 50)))
            bulb.turn_on()
            # Tuya brightness runs 10-1000, not 0-100, and anything under 10 is
            # rejected rather than clamped.
            bulb.set_brightness(max(10, round(pct * 10)))
            return f"{dev['name']} at {pct} percent"

        if action == "colour":
            name = str(colour or "").strip().lower()
            bulb.turn_on()
            if name in _WHITES or not name:
                bulb.set_mode("white")
                return f"{dev['name']} white"
            if name not in _COLOURS:
                return f"{dev['name']} — I do not know the colour '{name}'"
            hue, sat = _COLOURS[name]
            value = 1000
            try:
                dps = (bulb.status() or {}).get("dps") or {}
                for key in ("3", "22"):
                    if key in dps and isinstance(dps[key], int):
                        value = max(100, min(1000, int(dps[key])))
                        break
            except Exception:
                pass
            bulb.set_mode("colour")
            bulb.set_hsv(hue / 360.0, sat / 1000.0, value / 1000.0)
            return f"{dev['name']} {name}"

        return f"{dev['name']} — '{action}' is not something I can do"
    except Exception as e:
        return f"{dev['name']} failed ({e})"


def run(parameters: dict, player=None, session_memory=None) -> str:
    action = str(parameters.get("action") or "").strip().lower()
    spoken = str(parameters.get("device") or "")
    colour = str(parameters.get("colour") or "")
    try:
        level = int(parameters.get("level") or 0)
    except Exception:
        level = 0

    if action in ("toggle", "switch"):
        action = "on"
    if action not in ("on", "off", "dim", "colour", "color", "status"):
        return (f"Sir, I can switch a light on or off, dim it, change its colour or "
                f"read its state — '{action or 'nothing'}' is none of those.")
    if action == "color":
        action = "colour"

    def log(text: str) -> None:
        if player:
            try:
                player.write_log(f"JARVIS: {text}")
            except Exception:
                pass

    try:
        import tinytuya  # noqa: F401
    except Exception as e:
        msg = f"Sir, the smart home library is not installed ({e}). Install tinytuya."
        log(msg)
        return msg

    devices, why = _load_devices()
    if not devices:
        log(why)
        return why

    targets = _pick(devices, spoken)
    if not targets:
        names = ", ".join(d["name"] for d in devices[:6])
        msg = (f"Sir, I have no device called '{spoken}'. "
               f"What I know about: {names}.")
        log(msg)
        return msg

    results = [_apply(dev, action, level, colour) for dev in targets]
    summary = "Sir, " + "; ".join(results) + "."
    log(summary)
    return summary
