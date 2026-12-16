"""
plugins/printer_control.py — print a file, and read the printer's state.

Two unrelated jobs behind one tool, because from the user's side they are one:

  PRINTING goes through the operating system — the default printer on Windows,
  lp on macOS and Linux. No MQTT, no network, nothing to configure.

  STATUS comes over MQTT, for the printers that publish it: Bambu Lab, Prusa
  Connect's local bridge, OctoPrint with the MQTT plugin, Klipper with
  moonraker-mqtt. That is where paho-mqtt earns its place in requirements.txt.
  Configure the broker in the plugin's settings; without it, printing still
  works and status says so plainly rather than hanging.
"""
from __future__ import annotations

import json
import queue
import subprocess
import sys
import threading
from pathlib import Path

PLUGIN = {
    "name": "printer_control",
    "description": (
        "Print a document or image on the user's printer, list the printers, or "
        "read a 3D printer's live state over MQTT. Use for 'print this', 'print "
        "the report on my desktop', 'what printers do I have', 'how is the print "
        "going', 'how long left on the print'. Do NOT use this to create a "
        "document — 'file_processor' and 'excel_writer' make files; this one "
        "sends an existing file to a printer."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING",
                       "description": "print | printers | status"},
            "file_path": {"type": "STRING",
                          "description": "The file to print. A full path, or just the "
                                         "name if it is on the Desktop, in Documents "
                                         "or in Downloads."},
            "printer": {"type": "STRING",
                        "description": "Printer name. Omit for the default printer."},
            "copies": {"type": "INTEGER", "description": "Number of copies. Default 1."},
        },
        "required": ["action"],
    },
}

PLUGIN_SETTINGS = {
    "namespace": "printer",
    "title": "Printer",
    "fields": [
        {"key": "mqtt_host", "type": "text", "label": "MQTT broker host",
         "default": "", "placeholder": "blank = no 3D printer status"},
        {"key": "mqtt_port", "type": "text", "label": "MQTT port", "default": "1883"},
        {"key": "mqtt_topic", "type": "text", "label": "Status topic",
         "default": "device/+/report"},
        {"key": "mqtt_user", "type": "text", "label": "MQTT username", "default": ""},
        {"key": "mqtt_password", "type": "password", "label": "MQTT password", "default": ""},
        {"key": "mqtt_tls", "type": "toggle", "label": "Use TLS", "default": False},
    ],
}

_SEARCH = ("Desktop", "Documents", "Downloads")


def _setting(key: str, default=""):
    try:
        from memory.config_manager import get_plugin_setting
        value = get_plugin_setting("printer", key, default)
        return value if value not in ("", None) else default
    except Exception:
        return default


def _resolve(raw: str) -> Path | None:
    """The file the user meant. A bare name is looked for in the usual folders."""
    clean = str(raw or "").strip().strip('"').strip("'")
    if not clean:
        return None
    direct = Path(clean).expanduser()
    if direct.is_file():
        return direct
    for folder in _SEARCH:
        candidate = Path.home() / folder / direct.name
        if candidate.is_file():
            return candidate
    # A name without its extension: take the newest match.
    if not direct.suffix:
        hits = []
        for folder in _SEARCH:
            base = Path.home() / folder
            if base.is_dir():
                hits += [p for p in base.glob(f"{direct.name}.*") if p.is_file()]
        if hits:
            return max(hits, key=lambda p: p.stat().st_mtime)
    return None


def _printers() -> tuple[list[str], str]:
    """Every printer the OS knows, and the default one's name."""
    if sys.platform == "win32":
        try:
            import win32print
            default = ""
            try:
                default = win32print.GetDefaultPrinter()
            except Exception:
                pass
            flags = win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
            names = [p[2] for p in win32print.EnumPrinters(flags)]
            return names, default
        except Exception:
            return [], ""
    try:
        out = subprocess.run(["lpstat", "-p", "-d"], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=8).stdout
        names = [line.split()[1] for line in out.splitlines()
                 if line.startswith("printer ") and len(line.split()) > 1]
        default = ""
        for line in out.splitlines():
            if line.startswith("system default destination:"):
                default = line.split(":", 1)[1].strip()
        return names, default
    except Exception:
        return [], ""


def _print(path: Path, printer: str, copies: int) -> str:
    copies = max(1, min(50, copies))

    if sys.platform == "win32":
        try:
            import win32api
            # ShellExecute "print" hands the file to whatever application owns
            # the type, which is the only way a .docx or .xlsx prints correctly;
            # a raw spool of those files prints their XML.
            for _ in range(copies):
                win32api.ShellExecute(0, "print", str(path), None, str(path.parent), 0)
            where = f" on {printer}" if printer else ""
            many = f" {copies} copies of" if copies > 1 else ""
            return f"Sir, I sent{many} '{path.name}' to the printer{where}."
        except Exception as e:
            return f"Sir, printing '{path.name}' failed: {e}"

    argv = ["lp", "-n", str(copies)]
    if printer:
        argv += ["-d", printer]
    argv.append(str(path))
    try:
        r = subprocess.run(argv, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=25)
        if r.returncode != 0:
            return f"Sir, printing failed: {(r.stderr or r.stdout or '').strip()[:160]}"
        return (f"Sir, '{path.name}' is printing"
                + (f" on {printer}" if printer else "")
                + (f", {copies} copies" if copies > 1 else "") + ".")
    except FileNotFoundError:
        return "Sir, there is no printing command on this system (lp is not installed)."
    except Exception as e:
        return f"Sir, printing '{path.name}' failed: {e}"


def _mqtt_status(timeout: float = 8.0) -> str:
    """The first status message the broker sends, read into plain speech."""
    host = _setting("mqtt_host", "")
    if not host:
        return ("Sir, no printer broker is configured, so I cannot read a print's "
                "progress. Set the MQTT host in the plugin's settings.")
    try:
        import paho.mqtt.client as mqtt
    except Exception as e:
        return f"Sir, the MQTT library is not installed ({e}). Install paho-mqtt."

    topic = _setting("mqtt_topic", "device/+/report")
    try:
        port = int(_setting("mqtt_port", "1883"))
    except Exception:
        port = 1883

    inbox: queue.Queue = queue.Queue(maxsize=4)

    def on_connect(client, _ud, _flags, _rc, *_a):
        try:
            client.subscribe(topic)
        except Exception:
            pass

    def on_message(_client, _ud, msg):
        try:
            inbox.put_nowait(msg.payload.decode("utf-8", errors="replace"))
        except Exception:
            pass

    try:
        try:                      # paho 2.x
            client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        except Exception:         # paho 1.x
            client = mqtt.Client()
        user = _setting("mqtt_user", "")
        if user:
            client.username_pw_set(user, _setting("mqtt_password", "") or None)
        if _setting("mqtt_tls", False):
            client.tls_set()
            client.tls_insecure_set(True)   # printer certificates are self-signed
        client.on_connect = on_connect
        client.on_message = on_message
        client.connect(host, port, keepalive=15)
    except Exception as e:
        return f"Sir, I could not reach the printer broker at {host}: {e}"

    stop = threading.Event()

    def pump():
        while not stop.is_set():
            try:
                client.loop(timeout=0.4)
            except Exception:
                return

    thread = threading.Thread(target=pump, daemon=True)
    thread.start()
    try:
        payload = inbox.get(timeout=timeout)
    except queue.Empty:
        payload = None
    finally:
        stop.set()
        try:
            client.disconnect()
        except Exception:
            pass

    if payload is None:
        return (f"Sir, the broker at {host} is reachable but said nothing on "
                f"'{topic}' within {int(timeout)} seconds. The printer may be idle.")

    try:
        data = json.loads(payload)
    except Exception:
        return f"Sir, the printer reports: {str(payload)[:180]}"

    # Bambu nests everything under "print"; most others are flat.
    body = data.get("print") if isinstance(data.get("print"), dict) else data
    parts = []

    stage = body.get("gcode_state") or body.get("state") or body.get("status")
    if stage:
        parts.append(f"state {str(stage).lower()}")
    name = body.get("subtask_name") or body.get("gcode_file") or body.get("file")
    if name:
        parts.append(f"printing {Path(str(name)).name}")
    done = body.get("mc_percent", body.get("progress"))
    if isinstance(done, (int, float)):
        pct = done * 100 if done <= 1 else done
        parts.append(f"{round(pct)} percent done")
    left = body.get("mc_remaining_time", body.get("time_remaining"))
    if isinstance(left, (int, float)) and left > 0:
        minutes = round(left / 60) if left > 600 else round(left)
        parts.append(f"about {minutes} minutes left")
    nozzle = body.get("nozzle_temper", body.get("nozzle_temp"))
    bed = body.get("bed_temper", body.get("bed_temp"))
    if isinstance(nozzle, (int, float)) and isinstance(bed, (int, float)):
        parts.append(f"nozzle {round(nozzle)} degrees, bed {round(bed)}")

    if not parts:
        return f"Sir, the printer answered, but with nothing I recognise: {payload[:160]}"
    return "Sir, the printer reports " + ", ".join(parts) + "."


def run(parameters: dict, player=None, session_memory=None) -> str:
    action = str(parameters.get("action") or "").strip().lower()
    printer = str(parameters.get("printer") or "").strip()
    try:
        copies = int(parameters.get("copies") or 1)
    except Exception:
        copies = 1

    def log(text: str) -> None:
        if player:
            try:
                player.write_log(f"JARVIS: {text}")
            except Exception:
                pass

    try:
        if action in ("printers", "list", "list_printers"):
            names, default = _printers()
            if not names:
                result = "Sir, I can see no printers installed on this machine."
            else:
                marked = ", ".join(f"{n} (default)" if n == default else n for n in names)
                result = f"Sir, {len(names)} printers: {marked}."
            log(result)
            return result

        if action in ("status", "progress", "job"):
            result = _mqtt_status()
            log(result)
            return result

        if action in ("print", "send"):
            path = _resolve(parameters.get("file_path"))
            if path is None:
                result = (f"Sir, I could not find '{parameters.get('file_path') or ''}' "
                          f"on your Desktop, in Documents or in Downloads.")
            else:
                result = _print(path, printer, copies)
            log(result)
            return result

        return (f"Sir, I can print a file, list the printers or read a print's "
                f"progress — '{action or 'nothing'}' is none of those.")
    except Exception as e:
        return f"Sir, the printer request failed: {e}"
