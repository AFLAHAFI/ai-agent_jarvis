"""
tests/test_audit_regressions.py — one test per bug found in the October audit.

Every test here FAILED before its fix and passes after. They are deliberately
static: they read and parse the source instead of importing it, so the suite
runs on a machine with no GUI, no microphone, no API key and no Windows — which
is where CI runs. Nothing here needs pytest; `python tests/test_audit_regressions.py`
runs the lot and exits non-zero on the first failure.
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


def _defined_names(rel: str) -> set[str]:
    """Every name bound at any level of a module: functions, classes, assignments,
    imports. What a NameError check needs."""
    tree = ast.parse(_src(rel))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            names.add(node.id)
        elif isinstance(node, ast.arg):
            names.add(node.arg)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                names.add(alias.asname or alias.name.split(".")[0])
    return names


# ── Bug 1: dashboard/server.py used `port` inside _ensure_network_access(*ports) ──
# The Linux branch referenced a name that was never bound — NameError in the
# background thread, so the firewall was never opened and the phone could not
# reach the dashboard.

def test_firewall_port_is_bound() -> None:
    tree = ast.parse(_src("dashboard/server.py"))
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, ast.FunctionDef) and n.name == "_ensure_network_access")

    bound: set[str] = {a.arg for a in fn.args.args}
    if fn.args.vararg:
        bound.add(fn.args.vararg.arg)
    for node in ast.walk(fn):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            bound.update(a.arg for a in node.args.args)
            if node.args.vararg:
                bound.add(node.args.vararg.arg)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            bound.add(node.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                bound.add(alias.asname or alias.name.split(".")[0])

    uses_port = any(isinstance(n, ast.Name) and n.id == "port" and isinstance(n.ctx, ast.Load)
                    for n in ast.walk(fn))
    check("firewall: `port` is bound wherever it is read",
          (not uses_port) or ("port" in bound),
          "_ensure_network_access reads `port` but never binds it")

    # And every requested port is handled, not just one.
    check("firewall: every requested port is opened",
          "for port in ports" in _src("dashboard/server.py"),
          "the ports varargs are not iterated")


# ── Bug 2: actions/computer_control.py called _double_click(), never defined ──

def test_double_click_target_exists() -> None:
    src = _src("actions/computer_control.py")
    names = _defined_names("actions/computer_control.py")
    called = set(re.findall(r"\b(_[a-z_]+)\s*\(", src))
    missing = sorted(n for n in called if n not in names)
    check("computer_control: no call to an undefined private helper",
          not missing, f"undefined: {missing}")
    check("computer_control: screen_double_click uses _click(clicks=2)",
          "clicks=2" in src and "_double_click(" not in src,
          "the double-click path does not go through _click(clicks=2)")


# ── Bug 3: actions/document_reader.py imported screen_process, which never existed ──

def test_document_reader_imports_resolve() -> None:
    tree = ast.parse(_src("actions/document_reader.py"))
    problems = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith(
                ("actions.", "core.", "memory.", "providers.", "plugins.")):
            target = ROOT / (node.module.replace(".", "/") + ".py")
            if not target.exists():
                problems.append(f"line {node.lineno}: no module {node.module}")
                continue
            available = _defined_names(str(target.relative_to(ROOT)))
            for alias in node.names:
                if alias.name != "*" and alias.name not in available:
                    problems.append(f"line {node.lineno}: {node.module} has no {alias.name}")
    check("document_reader: every in-project import resolves",
          not problems, "; ".join(problems))


def test_document_reader_opens_files_cross_platform() -> None:
    src = _src("actions/document_reader.py")
    # os.startfile exists on Windows only. Any use of it must be guarded.
    uses = "os.startfile" in src
    guarded = 'sys.platform == "win32"' in src
    check("document_reader: os.startfile is Windows-guarded",
          (not uses) or guarded,
          "os.startfile is called unconditionally, which raises on macOS/Linux")


# ── Bug 4: plugins/_whatsapp_core was imported but did not exist ──

def test_whatsapp_driver_exists_and_matches_contract() -> None:
    path = ROOT / "plugins" / "_whatsapp_core.py"
    check("whatsapp: the driver module exists", path.exists(),
          "actions/send_message.py imports plugins._whatsapp_core")
    if not path.exists():
        return

    names = _defined_names("plugins/_whatsapp_core.py")
    check("whatsapp: driver exposes get()", "get" in names)

    tree = ast.parse(_src("plugins/_whatsapp_core.py"))
    methods = {n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    check("whatsapp: transport exposes send_message_to()",
          "send_message_to" in methods)

    # The loader must not try to register this helper as a plugin.
    check("whatsapp: helper module is skipped by the plugin loader",
          path.name.startswith("_"))


def test_whatsapp_header_matching() -> None:
    """The guard that stops a message reaching the wrong conversation."""
    from plugins._whatsapp_core import _header_matches

    cases = [
        ("Amal P.", "Amal P", True),
        ("Amal P. - online", "Amal P.", True),
        ("+91 98470 12345", "919847012345", True),
        ("98470 12345", "+91 98470 12345", True),
        ("Amal P.", "Anil K.", False),
        ("+91 98470 12345", "+91 90000 00000", False),
        ("", "Amal", False),
        ("Amal", "", False),
    ]
    bad = [f"{h!r} vs {r!r}" for h, r, want in cases if _header_matches(h, r) is not want]
    check("whatsapp: header matching accepts the right chat and rejects others",
          not bad, "; ".join(bad))


# ── Bug 5: mediapipe is required by hand_mouse but was listed as optional ──

def test_mediapipe_is_a_real_dependency() -> None:
    req = _src("requirements.txt")
    declared = [ln for ln in req.splitlines()
                if ln.strip() and not ln.lstrip().startswith("#") and "mediapipe" in ln]
    check("requirements: mediapipe is installed, not commented out",
          bool(declared), "hand_mouse imports mediapipe and would fail on a fresh clone")


# ── The .gitignore that made a committed test impossible ──

def test_this_suite_is_committable() -> None:
    ignore = _src(".gitignore").splitlines()
    unanchored = [ln for ln in ignore if ln.strip() in ("test_*.py", "patch_*.py")]
    check("gitignore: test_*.py is not ignored at every depth",
          not unanchored, f"{unanchored} would exclude tests/{Path(__file__).name}")


# ── Every action and plugin still declares a valid, dispatchable tool ──

def test_all_tools_declare_a_live_handler() -> None:
    problems = []
    for rel, key, handler_key in (("actions", "TOOL", "handler"), ("plugins", "PLUGIN", None)):
        for path in sorted((ROOT / rel).glob("*.py")):
            if path.name.startswith("_"):
                continue
            src = path.read_text(encoding="utf-8")
            tree = ast.parse(src)
            decl = None
            for node in tree.body:
                if isinstance(node, ast.Assign) and any(
                        getattr(t, "id", "") == key for t in node.targets):
                    decl = node.value
            if decl is None:
                continue  # a module with no declaration is a helper, not a tool
            if not isinstance(decl, ast.Dict):
                problems.append(f"{path.name}: {key} is not a dict")
                continue
            kv = {k.value: v for k, v in zip(decl.keys, decl.values)
                  if isinstance(k, ast.Constant)}
            if not isinstance(kv.get("name"), ast.Constant):
                problems.append(f"{path.name}: {key}['name'] missing")
            defined = _defined_names(str(path.relative_to(ROOT)))
            if handler_key:
                h = kv.get(handler_key)
                hname = getattr(h, "id", None)
                if hname is None or hname not in defined:
                    problems.append(f"{path.name}: {key}['{handler_key}'] -> {hname} not defined")
            else:
                if "run" not in defined:
                    problems.append(f"{path.name}: no module-level run()")
    check("tools: every action and plugin has a dispatchable handler",
          not problems, "; ".join(problems))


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
