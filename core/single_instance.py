"""
core/single_instance.py — one JARVIS, however many times it is launched.

THE BUG THIS EXISTS FOR

    Turn the laptop on and two JARVIS windows appear. Two HUDs, two
    microphones open on the same device, two wake-word detectors, two
    dashboards fighting over port 8001, and every spoken word answered twice.

    Nothing in the app ever checked whether it was already running. Auto-start
    registers HKCU\\...\\Run; a shortcut in the Startup folder, a second
    auto-start entry left behind by an older install, run.bat double-clicked
    while one is already up, or Windows restoring the previous session's apps
    each add one more copy, and all of them start cleanly.

HOW IT IS SOLVED

    The first instance binds a TCP socket on 127.0.0.1 and holds it for the
    life of the process. A later launch cannot bind that port, which is how it
    learns another copy is alive — then it sends one line through that same
    socket asking the running copy to come to the front, and exits.

    A loopback socket rather than a lock file, because a lock file left behind
    by a crash or a hard power-off looks exactly like a running instance, and
    the user is then locked out of their own assistant until they find and
    delete it. A socket cannot outlive the process that holds it: the operating
    system closes it, crash or not.

    The port is paired with a shared secret in the handshake, so if something
    unrelated happens to be on that port, this refuses it and starts anyway
    rather than silently never launching.
"""
from __future__ import annotations

import socket
import threading
from typing import Callable, Optional

# An uncommon, fixed, registered-range port. Fixed because both sides have to
# agree without a file to read, and a file is the thing being avoided.
PORT = 47361
HOST = "127.0.0.1"

# Proof that whatever answers is really JARVIS, and not some other program that
# happened to take the port.
_HELLO = b"JARVIS-MARK-LVI-INSTANCE\n"
_SHOW = b"SHOW\n"
_ACK = b"OK\n"

_server: Optional[socket.socket] = None
_thread: Optional[threading.Thread] = None
_stop = threading.Event()


def _serve(on_activate: Optional[Callable[[], None]]) -> None:
    """Answer later launches: prove who we are, then raise the window."""
    assert _server is not None
    while not _stop.is_set():
        try:
            conn, _addr = _server.accept()
        except socket.timeout:
            # The listening socket carries a timeout so this loop can notice
            # _stop. Closing a socket that another thread is blocked inside
            # accept() does NOT reliably wake that thread on Linux, and the
            # listener then kept answering after release() — which made a
            # restart look like "already running" to the next launch.
            continue
        except OSError:
            return                       # the socket was closed: we are shutting down
        try:
            conn.settimeout(2.0)
            conn.sendall(_HELLO)
            data = conn.recv(64)
            if data.strip() == _SHOW.strip():
                conn.sendall(_ACK)
                if on_activate is not None:
                    try:
                        on_activate()
                    except Exception as e:
                        print(f"[SingleInstance] could not raise the window: {e}")
        except Exception:
            pass
        finally:
            try:
                conn.close()
            except Exception:
                pass


def claim(on_activate: Optional[Callable[[], None]] = None) -> bool:
    """Try to become THE instance.

    True  — this process owns it; carry on starting up.
    False — another JARVIS is already running. It has been asked to come to the
            front, and this process should exit without building a window.

    `on_activate` is called on a worker thread whenever a later launch asks for
    the window, so it must be thread-safe. JarvisUI.bring_to_front() is: it
    only emits a Qt signal.
    """
    global _server, _thread

    if _server is not None:
        return True                      # already claimed in this process

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        # NO SO_REUSEADDR here, deliberately. Reuse is what would let a second
        # instance bind the same port on some platforms, which is the exact
        # thing this must prevent.
        sock.bind((HOST, PORT))
        sock.listen(4)
        sock.settimeout(1.0)
    except OSError:
        sock.close()
        if _nudge_running_instance():
            return False
        # Something else holds the port and it is not JARVIS. Starting is
        # better than refusing to start: the user asked for their assistant,
        # and the worst case is the old behaviour.
        print(f"[SingleInstance] port {PORT} is taken by something that is not "
              f"JARVIS — starting anyway, without the duplicate guard.")
        return True

    _server = sock
    _stop.clear()
    _thread = threading.Thread(target=_serve, args=(on_activate,),
                               name="jarvis-single-instance", daemon=True)
    _thread.start()
    return True


def _nudge_running_instance() -> bool:
    """Ask the running copy to show itself. True when one really answered."""
    try:
        with socket.create_connection((HOST, PORT), timeout=2.0) as conn:
            conn.settimeout(2.0)
            if conn.recv(64).strip() != _HELLO.strip():
                return False             # not JARVIS on that port
            conn.sendall(_SHOW)
            conn.recv(16)
            print("[SingleInstance] JARVIS is already running — "
                  "brought the existing window to the front.")
            return True
    except Exception:
        return False


def release() -> None:
    """Give up the claim. Called on shutdown; the OS does this anyway if the
    process dies, which is the point of using a socket.

    It waits for the listener to actually stop. Returning while that thread is
    still inside accept() would leave the port answering, and the next launch
    would be told a JARVIS is running that has already gone.
    """
    global _server, _thread
    _stop.set()
    thread, _thread = _thread, None
    if thread is not None and thread.is_alive():
        thread.join(timeout=2.5)
    if _server is not None:
        try:
            _server.close()
        except Exception:
            pass
        _server = None
