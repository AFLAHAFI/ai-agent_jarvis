"""
tests/test_ui_wiring.py — is the unified HUD actually connected?

ui.py needs PyQt6, a display and an API key to run, so none of it can be
imported here. What CAN be checked is the wiring: that the widgets are mounted,
that the signals exist and are connected, that the screen operator reaches the
strip by a name the UI really defines, and that every mount is guarded.

Those are precisely the mistakes that turn into "the app will not start" on a
machine this session cannot run anything on.

    python tests/test_ui_wiring.py
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_FAILURES: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        _FAILURES.append(name)


def _src(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_ui_stark_parses_and_exports() -> None:
    tree = ast.parse(_src("ui_stark.py"))
    names = {n.name for n in ast.walk(tree)
             if isinstance(n, (ast.ClassDef, ast.FunctionDef))}
    wanted = {"StarkPanel", "GaugeRow", "Heartbeat", "Donut", "Globe",
              "SegMeters", "ScreenTaskStrip", "paint_reactor"}
    missing = sorted(wanted - names)
    check("ui_stark defines every widget the HUD mounts", not missing, f"missing: {missing}")


def test_ui_stark_does_not_import_ui_at_module_level() -> None:
    """ui.py imports ui_stark. If ui_stark imported ui back at module level the
    pair would deadlock on first import. The palette lookup imports ui INSIDE
    the function, which is fine."""
    tree = ast.parse(_src("ui_stark.py"))
    bad = [n.lineno for n in tree.body
           if isinstance(n, (ast.Import, ast.ImportFrom))
           and "ui" in [a.name.split(".")[0] for a in n.names] + [getattr(n, "module", "") or ""]]
    check("ui_stark does not import ui at module level", not bad, f"lines {bad}")


def test_every_mount_is_guarded() -> None:
    """Each ui_stark mount in ui.py sits in a try/except. A widget that fails to
    build must cost its own panel, never the window."""
    tree = ast.parse(_src("ui.py"))
    guarded: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Try):
            for sub in ast.walk(node):
                if isinstance(sub, ast.AST) and hasattr(sub, "lineno"):
                    guarded.add(sub.lineno)

    unguarded = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(a.name == "ui_stark" for a in node.names):
            if node.lineno not in guarded:
                unguarded.append(node.lineno)
    check("every `import ui_stark` in ui.py is inside a try/except",
          not unguarded, f"unguarded at lines {unguarded}")
    check("ui.py mounts the stark widgets at all",
          "ui_stark" in _src("ui.py"))


def test_screen_task_signals_exist_and_are_connected() -> None:
    src = _src("ui.py")
    for sig in ("_screen_begin_sig", "_screen_step_sig", "_screen_finish_sig"):
        # The declarations are column-aligned, so the spacing varies.
        check(f"{sig} is declared",
              bool(re.search(rf"{sig}\s*=\s*pyqtSignal", src)))
        check(f"{sig} is connected to a slot", f"{sig}.connect(" in src)

    # The worker thread must only ever emit.
    for public, private in (("screen_task_begin", "_screen_task_begin"),
                            ("screen_task_step", "_screen_task_step"),
                            ("screen_task_finish", "_screen_task_finish")):
        check(f"MainWindow.{public} exists", f"def {public}(" in src)
        check(f"MainWindow.{private} slot exists", f"def {private}(" in src)


def test_the_strip_methods_the_operator_calls_really_exist() -> None:
    """screen_operator calls these BY NAME through getattr. A rename in ui.py
    would silently do nothing, which is the worst possible failure for a STOP
    button, so the names are pinned here."""
    operator = _src("actions/screen_operator.py")
    ui = _src("ui.py")
    called = set(re.findall(r'_strip\([^,]+,\s*"([a-z_]+)"', operator))
    check("the operator calls at least begin, step and finish",
          {"screen_task_begin", "screen_task_step", "screen_task_finish"} <= called,
          f"found {sorted(called)}")
    missing = [m for m in called if f"def {m}(" not in ui]
    check("every method the operator calls exists in ui.py", not missing, f"missing: {missing}")


def test_the_facade_forwards_them() -> None:
    """The operator is handed JarvisUI, not MainWindow. JarvisUI has to forward."""
    src = _src("ui.py")
    facade = src[src.index("class JarvisUI:"):]
    for name in ("screen_task_begin", "screen_task_step", "screen_task_finish"):
        check(f"JarvisUI forwards {name}", f"def {name}(" in facade)


def test_stop_button_is_wired_to_the_operator() -> None:
    src = _src("ui.py")
    check("the strip's STOP is connected", "stop_clicked.connect(self._stop_screen_task)" in src)
    check("STOP calls into the screen operator",
          "screen_operator.stop()" in src)


def test_stark_is_a_real_hud_style() -> None:
    cfg = _src("memory/config_manager.py")
    check("'stark' is an allowed HUD style", '"stark"' in cfg and "HUD_STYLES" in cfg)
    check("'chathan' is the default", 'get("hud_style", "chathan")' in cfg)
    check("ui.py draws the stark reactor", 'hud_style == "stark"' in _src("ui.py"))


def test_palette_contrast() -> None:
    """Text has to be readable on the ground it is drawn on. The HUD is dark,
    so every text colour is checked against BG at 4.5:1."""
    src = _src("ui.py")
    body = src[src.index("class C:"):src.index("# Keys tied to the accent")]
    palette = dict(re.findall(r'(\w+)\s*=\s*"(#[0-9a-fA-F]{6})"', body))

    def luminance(hexcolour: str) -> float:
        r, g, b = (int(hexcolour[i:i + 2], 16) / 255 for i in (1, 3, 5))
        def channel(c):
            return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
        r, g, b = channel(r), channel(g), channel(b)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    bg = luminance(palette["BG"])
    poor = []
    for name in ("TEXT", "TEXT_MED", "WHITE", "PRI", "GREEN", "ACC", "ACC2", "RED"):
        if name not in palette:
            continue
        fg = luminance(palette[name])
        ratio = (max(fg, bg) + 0.05) / (min(fg, bg) + 0.05)
        if ratio < 4.5:
            poor.append(f"{name} {ratio:.1f}:1")
    check("every text colour clears 4.5:1 against the background",
          not poor, "; ".join(poor))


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
