"""
plugins/room_camera.py — the ESP32-CAM in the room, reachable from anywhere.

WHAT IT HAS TO DO

    Ask JARVIS what the room looks like and get an answer, whether the laptop
    is on the same WiFi as the camera or on a phone hotspot in another town.
    Say "save that" and the picture lands in a folder.

TWO TRANSPORTS, TRIED IN THAT ORDER

  1. LAN — plain HTTP to the camera's own web server: GET /capture. About
     200 ms, no cloud, no account. Only works on the same network.

  2. MQTT — the camera holds an OUTBOUND connection to a broker and waits.
     JARVIS publishes "snap" on one topic; the camera answers with the JPEG on
     another. This is what makes the camera reachable from anywhere:
     every connection is outbound, from both sides, so NOTHING is
     port-forwarded and nothing is exposed to the internet. A router that
     blocks everything inbound, a CGNAT connection and a phone hotspot all
     work unchanged.

     The reason this is worth the extra moving part: port-forwarding a camera
     is how rooms end up in public camera indexes. Scanners find an open
     camera port within hours. An outbound MQTT session cannot be scanned,
     because there is nothing listening.

     firmware/jarvis_cam/jarvis_cam.ino is the sketch that does both halves.

SETTINGS
    ⚙ → PLUGINS → room_camera. The LAN address alone is enough on one network;
    fill the broker in as well and it keeps working off it.
"""
from __future__ import annotations

import base64
import queue
import threading
import time
from datetime import datetime
from pathlib import Path

from core import gemini, outcome

PLUGIN = {
    "name": "room_camera",
    "description": (
        "Look through the ESP32 camera in the room and answer questions about "
        "what it sees, or save a picture from it. Use for 'what's happening in "
        "the room', 'check the room camera', 'is anyone there', 'who is at the "
        "door', 'take a picture of the room', 'save that photo'. This is the "
        "camera IN THE ROOM, on its own hardware. Do NOT use this for the "
        "laptop's own webcam or for anything on the laptop screen — "
        "'screen_process' and 'computer_control' handle those."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "look | save | show. 'look' describes what the camera "
                               "sees; 'save' writes the picture to disk; 'show' puts it "
                               "on the HUD. Default look.",
            },
            "question": {
                "type": "STRING",
                "description": "What to answer about the picture, in the user's own "
                               "words. For look. Omit for a general description.",
            },
            "camera": {
                "type": "STRING",
                "description": "Which camera, when more than one is configured. Omit "
                               "for the first.",
            },
        },
        "required": [],
    },
}

PLUGIN_SETTINGS = {
    "namespace": "room_camera",
    "title": "Room camera (ESP32-CAM)",
    "fields": [
        {"key": "name", "type": "text", "label": "Camera name",
         "default": "room", "placeholder": "room, door, workshop"},
        {"key": "lan_url", "type": "text", "label": "LAN address",
         "default": "", "placeholder": "http://192.168.1.50"},
        {"key": "mqtt_host", "type": "text", "label": "MQTT broker host",
         "default": "", "placeholder": "blank = LAN only"},
        {"key": "mqtt_port", "type": "text", "label": "MQTT port", "default": "8883"},
        {"key": "mqtt_user", "type": "text", "label": "MQTT username", "default": ""},
        {"key": "mqtt_password", "type": "password", "label": "MQTT password", "default": ""},
        {"key": "mqtt_tls", "type": "toggle", "label": "Use TLS (port 8883)", "default": True},
        {"key": "topic_prefix", "type": "text", "label": "Topic prefix",
         "default": "jarvis/cam"},
        {"key": "save_folder", "type": "text", "label": "Save pictures to",
         "default": "", "placeholder": "blank = Pictures/JARVIS"},
    ],
}

_HTTP_TIMEOUT = 6.0
_MQTT_TIMEOUT = 20.0        # a sleeping ESP32 needs a moment to wake and shoot

# The last picture taken, so "save that" means the one just described rather
# than a second trip to the camera. A second trip would save a DIFFERENT
# moment from the one the user just heard about.
_last: dict = {"bytes": None, "at": 0.0, "camera": ""}
_lock = threading.Lock()


def _setting(key: str, default=""):
    try:
        from memory.config_manager import get_plugin_setting
        value = get_plugin_setting("room_camera", key, default)
        return value if value not in ("", None) else default
    except Exception:
        return default


def _camera_name() -> str:
    return str(_setting("name", "room")).strip() or "room"


# ── transport 1: the local network ───────────────────────────────────────────
def _grab_lan() -> tuple[bytes | None, str]:
    base = str(_setting("lan_url", "")).strip().rstrip("/")
    if not base:
        return None, "no LAN address is configured"
    if not base.startswith(("http://", "https://")):
        base = "http://" + base
    try:
        import requests
        reply = requests.get(f"{base}/capture", timeout=_HTTP_TIMEOUT)
        if reply.status_code != 200:
            return None, f"the camera answered {reply.status_code}"
        if len(reply.content) < 1024:
            return None, "the camera sent an empty frame"
        return reply.content, ""
    except Exception as e:
        return None, f"the camera is not reachable on the LAN ({type(e).__name__})"


# ── transport 2: the broker, from anywhere ───────────────────────────────────
def _grab_mqtt() -> tuple[bytes | None, str]:
    host = str(_setting("mqtt_host", "")).strip()
    if not host:
        return None, "no broker is configured"
    try:
        import paho.mqtt.client as mqtt
    except Exception as e:
        return None, f"the MQTT library is missing ({e})"

    prefix = str(_setting("topic_prefix", "jarvis/cam")).strip("/")
    name = _camera_name()
    cmd_topic = f"{prefix}/{name}/cmd"
    img_topic = f"{prefix}/{name}/img"
    try:
        port = int(_setting("mqtt_port", "8883"))
    except Exception:
        port = 8883

    inbox: queue.Queue = queue.Queue(maxsize=2)
    chunks: dict[int, bytes] = {}
    expected = {"total": 0}

    def on_connect(client, _u, _f, _rc, *_a):
        try:
            client.subscribe(img_topic, qos=1)
            # Only ask once SUBSCRIBE has been acknowledged. Publishing first
            # races the camera's answer against our own subscription, and the
            # picture arrives before anyone is listening for it.
            client.publish(cmd_topic, b"snap", qos=1)
        except Exception:
            pass

    def on_message(_c, _u, msg):
        payload = msg.payload
        try:
            # A frame larger than the broker's limit arrives in parts, each one
            # prefixed "i/n|". A single-part frame has no prefix at all.
            head, _, body = payload.partition(b"|")
            if b"/" in head and len(head) <= 12 and head.replace(b"/", b"").isdigit():
                index, total = (int(x) for x in head.split(b"/"))
                chunks[index] = body
                expected["total"] = total
                if len(chunks) == total:
                    inbox.put_nowait(b"".join(chunks[i] for i in sorted(chunks)))
                return
            inbox.put_nowait(payload)
        except Exception:
            pass

    try:
        try:
            client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        except Exception:
            client = mqtt.Client()
        user = str(_setting("mqtt_user", "")).strip()
        if user:
            client.username_pw_set(user, str(_setting("mqtt_password", "")) or None)
        if _setting("mqtt_tls", True):
            client.tls_set()
        client.on_connect = on_connect
        client.on_message = on_message
        client.connect(host, port, keepalive=20)
    except Exception as e:
        return None, f"the broker at {host} refused the connection ({type(e).__name__})"

    client.loop_start()
    try:
        data = inbox.get(timeout=_MQTT_TIMEOUT)
    except queue.Empty:
        data = None
    finally:
        try:
            client.loop_stop()
            client.disconnect()
        except Exception:
            pass

    if data is None:
        return None, (f"the broker is reachable but the camera did not answer within "
                      f"{int(_MQTT_TIMEOUT)} seconds — check that it is powered")
    if len(data) < 1024:
        return None, "the camera sent an empty frame"
    return data, ""


def _grab() -> tuple[bytes | None, str]:
    """A picture, by whichever route works. LAN first: it is faster and the
    answer never leaves the house."""
    data, lan_why = _grab_lan()
    if data is not None:
        return data, "the local network"
    data, mqtt_why = _grab_mqtt()
    if data is not None:
        return data, "the broker"
    return None, f"{lan_why}; and {mqtt_why}"


# ── what to do with the picture ──────────────────────────────────────────────
def _remember(data: bytes) -> None:
    with _lock:
        _last["bytes"] = data
        _last["at"] = time.time()
        _last["camera"] = _camera_name()


def _recent() -> bytes | None:
    """The last picture, if it is fresh. Older than two minutes is not 'that
    photo' any more — the room has moved on."""
    with _lock:
        if _last["bytes"] and (time.time() - _last["at"]) < 120:
            return _last["bytes"]
    return None


def _save_folder() -> Path:
    raw = str(_setting("save_folder", "")).strip()
    folder = Path(raw).expanduser() if raw else (Path.home() / "Pictures" / "JARVIS")
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except Exception:
        folder = Path.home()
    return folder


def _save(data: bytes) -> Path:
    folder = _save_folder()
    stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    path = folder / f"{_camera_name()}_{stamp}.jpg"
    path.write_bytes(data)
    return path


def _describe(data: bytes, question: str) -> str:
    try:
        from google.genai import types as gtypes
        prompt = (question.strip() or
                  "Describe what this camera can see. Say who or what is in the "
                  "room, what they appear to be doing, and anything unusual. Two "
                  "or three sentences, for reading aloud.")
        answer = gemini.text(
            [gtypes.Part.from_bytes(data=data, mime_type="image/jpeg"), prompt],
            tier=gemini.FAST, timeout_ms=25_000,
        )
        return (answer or "").strip()
    except Exception as e:
        return f"(the picture arrived, but I could not look at it: {e})"


def run(parameters: dict, player=None, session_memory=None) -> str:
    action = str(parameters.get("action") or "look").strip().lower()
    question = str(parameters.get("question") or "")

    def log(text: str) -> None:
        if player:
            try:
                player.write_log(f"JARVIS: {text}")
            except Exception:
                pass

    def show(data: bytes) -> None:
        """Put it on the HUD, where the webcam preview already goes."""
        if player:
            try:
                player.show_camera_frame(data)
            except Exception:
                pass

    try:
        # "Save that" means the picture just described, not a new one — a
        # second trip to the camera would save a different moment.
        if action in ("save", "store", "keep"):
            data = _recent()
            route = "the one I just took"
            if data is None:
                data, route = _grab()
                if data is None:
                    return outcome.failed("room_camera", route, camera=_camera_name())
                _remember(data)
            path = _save(data)
            show(data)
            result = f"Sir, saved to {path}."
            log(result)
            return result

        data, route = _grab()
        if data is None:
            result = outcome.failed("room_camera", route, camera=_camera_name())
            log(result)
            return result
        _remember(data)
        show(data)

        if action == "show":
            result = f"Sir, that is the {_camera_name()} camera, live, over {route}."
            log(result)
            return result

        said = _describe(data, question)
        result = said or f"Sir, I have the picture from the {_camera_name()} camera."
        log(result)
        return result
    except Exception as e:
        return f"Sir, the room camera failed: {e}"
