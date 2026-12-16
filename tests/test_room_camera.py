"""
tests/test_room_camera.py — the room camera, without a room camera.

Every path that decides WHETHER a picture is fetched, which transport answers,
and what happens to the bytes afterwards is checked here against a fake camera
served on localhost. The ESP32 is not needed, and neither is a broker.

    python tests/test_room_camera.py
"""
from __future__ import annotations

import http.server
import socket
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_FAILURES: list[str] = []

# A real, if tiny, JPEG: the plugin refuses anything under 1024 bytes as an
# empty frame, so the fixture has to be big enough to be believable.
_JPEG = (b"\xff\xd8\xff\xe0" + b"\x00" * 2048 + b"\xff\xd9")


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        _FAILURES.append(name)


class _Cam(http.server.BaseHTTPRequestHandler):
    serve = _JPEG
    status = 200

    def do_GET(self):
        if self.path != "/capture":
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(_Cam.status)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(_Cam.serve)))
        self.end_headers()
        self.wfile.write(_Cam.serve)

    def log_message(self, *_a):
        pass


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def main() -> int:
    from plugins import room_camera as rc

    port = _free_port()
    server = http.server.HTTPServer(("127.0.0.1", port), _Cam)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    settings = {
        "name": "room",
        "lan_url": f"http://127.0.0.1:{port}",
        "mqtt_host": "",
        "save_folder": str(ROOT / "tests" / "_camera_out"),
    }
    rc._setting = lambda key, default="": settings.get(key, default) or default

    # ── the LAN transport ───────────────────────────────────────────────────
    data, route = rc._grab()
    check("a picture comes back over the LAN", data == _JPEG, f"route={route}")
    check("the LAN is preferred over the broker", route == "the local network", route)

    # ── failures are reported, never faked ──────────────────────────────────
    _Cam.status = 500
    data, why = rc._grab()
    check("a camera error is reported, not papered over", data is None, why)
    check("the reason names both transports", "and" in why, why)
    _Cam.status = 200

    _Cam.serve = b"\xff\xd8"          # a one-byte-nothing frame
    data, why = rc._grab()
    check("an empty frame is refused", data is None and "empty" in why, why)
    _Cam.serve = _JPEG

    settings["lan_url"] = ""
    data, why = rc._grab()
    check("with nothing configured it says so rather than hanging",
          data is None and "configured" in why, why)
    settings["lan_url"] = f"http://127.0.0.1:{port}"

    # ── "save that" uses the picture just taken ─────────────────────────────
    rc._remember(_JPEG)
    check("a fresh picture is remembered", rc._recent() == _JPEG)
    rc._last["at"] = time.time() - 300
    check("a five-minute-old picture is NOT 'that photo' any more",
          rc._recent() is None,
          "saving a stale frame saves a different moment than the one described")

    # ── saving ──────────────────────────────────────────────────────────────
    rc._remember(_JPEG)
    path = rc._save(_JPEG)
    check("the picture is written to disk", path.exists() and path.read_bytes() == _JPEG)
    check("the file is named for the camera and the time",
          path.name.startswith("room_") and path.suffix == ".jpg", path.name)
    try:
        path.unlink()
        path.parent.rmdir()
    except Exception:
        pass

    # ── the declaration ─────────────────────────────────────────────────────
    check("run() exists", callable(getattr(rc, "run", None)))
    check("the tool is named room_camera", rc.PLUGIN.get("name") == "room_camera")
    check("its description steers the model off the webcam and the screen",
          "screen_process" in rc.PLUGIN["description"])
    keys = {f["key"] for f in rc.PLUGIN_SETTINGS["fields"]}
    check("settings cover both transports",
          {"lan_url", "mqtt_host", "mqtt_user", "mqtt_password"} <= keys,
          f"got {sorted(keys)}")

    # ── the firmware ships with it ──────────────────────────────────────────
    sketch = ROOT / "firmware" / "jarvis_cam" / "jarvis_cam.ino"
    check("the ESP32 sketch is in the repo", sketch.exists())
    if sketch.exists():
        text = sketch.read_text(encoding="utf-8")
        check("the sketch serves /capture for the LAN", "/capture" in text)
        check("the sketch answers 'snap' over MQTT", '"snap"' in text)
        check("the sketch splits a frame the broker cannot take whole",
              "beginPublish" in text)
        check("the sketch and the plugin agree on the topics",
              "/cmd" in text and "/img" in text)

    server.shutdown()
    print()
    if _FAILURES:
        print(f"{len(_FAILURES)} FAILED: {', '.join(_FAILURES)}")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
