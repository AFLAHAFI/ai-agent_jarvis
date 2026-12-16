"""
tests/test_single_instance.py — one JARVIS, however many times it is launched.

The bug: turn the laptop on, and two JARVIS windows appear. Two HUDs, two
microphones on one device, two wake-word detectors, two dashboards fighting
over port 8001, every word answered twice.

These tests spawn REAL second processes, because the failure was never about
one process's state — it was about two of them, and only a second process can
prove the port is held.

    python tests/test_single_instance.py
"""
from __future__ import annotations

import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import single_instance as si          # noqa: E402

_FAILURES: list[str] = []

_CHILD = (
    "import sys; sys.path.insert(0, %r)\n"
    "from core import single_instance as si\n"
    "print('CLAIM', si.claim(lambda: None))\n"
) % str(ROOT)


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        _FAILURES.append(name)


def _launch() -> str:
    """A second launch, as a real separate process. Returns 'True' or 'False'."""
    out = subprocess.run([sys.executable, "-c", _CHILD], capture_output=True,
                         text=True, timeout=40).stdout
    for line in out.splitlines():
        if line.startswith("CLAIM "):
            return line.split()[1]
    return f"no answer ({out.strip()[:80]})"


def test_a_second_launch_is_refused_and_raises_the_first() -> None:
    raised: list[int] = []
    owned = si.claim(lambda: raised.append(1))
    check("the first launch owns the instance", owned is True)
    try:
        check("a second launch is refused", _launch() == "False")
        time.sleep(0.4)
        check("the running window is asked to come to the front",
              len(raised) == 1, f"raised {len(raised)} times")

        check("a third launch is refused too", _launch() == "False")
        time.sleep(0.4)
        check("and raises the window again, so it is not a one-shot",
              len(raised) == 2, f"raised {len(raised)} times")

        check("claiming twice inside one process stays True and does not hang",
              si.claim(None) is True)
    finally:
        si.release()


def test_release_really_frees_the_port() -> None:
    """release() must wait for the listener to stop. Closing a socket another
    thread is blocked inside accept() does not reliably wake it, and the
    listener then kept answering — so the next launch after a restart was told
    a JARVIS was running that had already gone."""
    si.claim(None)
    si.release()
    time.sleep(0.2)
    check("after release, a fresh launch may claim the instance",
          _launch() == "True")
    time.sleep(0.3)


def test_an_impostor_on_the_port_never_blocks_startup() -> None:
    """If something unrelated holds the port, JARVIS starts anyway. Refusing to
    start would be worse than the bug: the user asked for their assistant, and
    the worst case of starting is the old behaviour.

    Run on a port of its own. The real one carries connections in TIME_WAIT
    from the launches above, and a test that skips itself half the time checks
    nothing.
    """
    original = si.PORT
    si.PORT = original + 7
    impostor = socket.socket()
    impostor.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        impostor.bind((si.HOST, si.PORT))
        impostor.listen(1)
        check("an unrelated service on the port does not stop JARVIS starting",
              si.claim(None) is True)
    except OSError as e:
        check("an unrelated service on the port does not stop JARVIS starting",
              False, f"could not set the test up: {e}")
    finally:
        si.release()
        impostor.close()
        si.PORT = original


def test_main_actually_uses_the_guard() -> None:
    src = (ROOT / "main.py").read_text(encoding="utf-8")
    check("main() claims the instance", "single_instance.claim(" in src)
    check("main() returns without building a window when refused",
          "if not single_instance.claim(" in src)
    check("main() releases the claim on exit", "single_instance.release()" in src)
    before = src.index("single_instance.claim(")
    check("the claim happens BEFORE the window is built",
          before < src.index('JarvisUI("face.png")'),
          "a window built first is a window the user sees twice")


def main() -> int:
    for fn in [v for k, v in sorted(globals().items()) if k.startswith("test_")]:
        fn()
    print()
    if _FAILURES:
        print(f"{len(_FAILURES)} FAILED: {', '.join(_FAILURES)}")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
