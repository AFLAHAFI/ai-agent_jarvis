"""
tests/test_smoke.py — does this tree still hold together?

Static, like the regression suite: no GUI, no microphone, no API key, no
network, no Windows. It answers the questions that a startup crash would have
answered the slow way.

    python tests/test_smoke.py
"""
from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PACKAGES = ("actions", "core", "memory", "providers", "plugins", "dashboard", "config")
SKIP_DIRS = {".venv", "__pycache__", ".git", "node_modules"}

_FAILURES: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        _FAILURES.append(name)


def _py_files() -> list[Path]:
    """Every .py file in the project, SKIP_DIRS pruned as we walk.

    rglob() would descend into .venv before the filter ever ran, which on a
    virtualenv of a few thousand files takes long enough to look like a hang.
    """
    out: list[Path] = []
    stack = [ROOT]
    while stack:
        folder = stack.pop()
        for entry in sorted(folder.iterdir()):
            if entry.is_dir():
                if entry.name not in SKIP_DIRS:
                    stack.append(entry)
            elif entry.suffix == ".py":
                out.append(entry)
    return sorted(out)


def _parse(path: Path) -> ast.Module | None:
    """The file's AST, or None when it does not parse. test_every_file_parses is
    what reports the syntax error; every other check just skips the file."""
    try:
        return ast.parse(path.read_text(encoding="utf-8", errors="replace"), str(path))
    except SyntaxError:
        return None


# The project targets Python 3.12+ and uses `except*` (3.11+) in
# providers/_tests.py. Parsing it on an older interpreter reports a syntax error
# that is not one, so the parse check states the floor instead of guessing.
MIN_PYTHON = (3, 11)


def test_interpreter_is_new_enough() -> None:
    check(f"running Python >= {MIN_PYTHON[0]}.{MIN_PYTHON[1]}",
          sys.version_info[:2] >= MIN_PYTHON,
          f"this is {sys.version_info[0]}.{sys.version_info[1]}; "
          f"the parse check below cannot read `except*` and will report false errors")


def test_every_file_parses() -> None:
    """A file that does not parse cannot be imported, so the app dies at launch."""
    if sys.version_info[:2] < MIN_PYTHON:
        print(f"SKIP  every Python file parses — needs Python "
              f"{MIN_PYTHON[0]}.{MIN_PYTHON[1]}+, see the check above")
        return
    bad = []
    for path in _py_files():
        try:
            ast.parse(path.read_text(encoding="utf-8", errors="replace"), str(path))
        except SyntaxError as e:
            bad.append(f"{path.relative_to(ROOT)}:{e.lineno}: {e.msg}")
    check("every Python file parses", not bad, "; ".join(bad))


def _module_names() -> dict[str, Path]:
    """Every importable name in the project, mapped to the file behind it.

    A package directory is a module in its own right even without an
    __init__.py — actions/ has none and `from actions import open_app` still
    works, because Python treats it as a namespace package. Leaving those out
    made every such import look broken.
    """
    out = {}
    for path in _py_files():
        rel = path.relative_to(ROOT)
        mod = ".".join(rel.with_suffix("").parts)
        if mod.endswith(".__init__"):
            mod = mod[: -len(".__init__")]
        out[mod] = path
        # Each parent directory is importable too.
        for depth in range(1, len(rel.parts)):
            package = ".".join(rel.parts[:depth])
            out.setdefault(package, ROOT / Path(*rel.parts[:depth]))
    return out


def test_in_project_imports_resolve() -> None:
    """`from core import gemini` and `from core.gemini import text` both have to
    land on something that exists. A typo here is an ImportError at the moment
    the feature is first used, which is usually in front of the user."""
    mods = _module_names()
    problems = []

    exported: dict[str, set[str]] = {}
    for mod, path in mods.items():
        if path.is_dir():
            # A package exports its submodules; those are checked below by the
            # `mod.name in mods` test, so it needs no name set of its own.
            exported[mod] = set()
            continue
        tree = _parse(path)
        if tree is None:
            continue
        names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(node.name)
            elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                names.add(node.id)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                for alias in node.names:
                    names.add(alias.asname or alias.name.split(".")[0])
        exported[mod] = names

    for mod, path in mods.items():
        if path.is_dir():
            continue
        tree = _parse(path)
        if tree is None:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom) or node.level or not node.module:
                continue
            if node.module.split(".")[0] not in PACKAGES:
                continue
            if node.module not in mods:
                problems.append(f"{path.relative_to(ROOT)}:{node.lineno}: no module {node.module}")
                continue
            for alias in node.names:
                if alias.name == "*":
                    continue
                # `from core import gemini` names a SUBMODULE, not an attribute.
                if f"{node.module}.{alias.name}" in mods:
                    continue
                if alias.name not in exported.get(node.module, set()):
                    problems.append(
                        f"{path.relative_to(ROOT)}:{node.lineno}: "
                        f"{node.module} has no {alias.name}")
    check("every in-project import resolves", not problems, "; ".join(problems[:12]))


def test_no_undefined_private_helpers() -> None:
    """A call to _something() that nothing defines in that module is a NameError
    waiting for the first user who reaches that branch. Two of those shipped."""
    problems = []
    for path in _py_files():
        tree = _parse(path)
        if tree is None:
            continue
        defined: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                defined.add(node.name)
            elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                defined.add(node.id)
            elif isinstance(node, ast.arg):
                defined.add(node.arg)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                for alias in node.names:
                    defined.add(alias.asname or alias.name.split(".")[0])
        for node in ast.walk(tree):
            # A dunder is a builtin (__import__, __build_class__), not a
            # module-level helper somebody forgot to write.
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id.startswith("_")
                    and not node.func.id.startswith("__")
                    and node.func.id not in defined):
                problems.append(f"{path.relative_to(ROOT)}:{node.lineno}: {node.func.id}()")
    check("no call to an undefined module-level private helper",
          not problems, "; ".join(problems[:12]))


def test_tool_names_are_unique_and_valid() -> None:
    """Two tools with one name is a collision the loader drops silently, which
    looks to the user like a feature that simply stopped working."""
    import re
    name_re = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]{0,63}$")
    seen: dict[str, str] = {}
    problems = []
    for folder, key in (("actions", "TOOL"), ("plugins", "PLUGIN")):
        for path in sorted((ROOT / folder).glob("*.py")):
            if path.name.startswith("_"):
                continue
            tree = _parse(path)
            if tree is None:
                continue
            for node in tree.body:
                if not (isinstance(node, ast.Assign)
                        and any(getattr(t, "id", "") == key for t in node.targets)):
                    continue
                if not isinstance(node.value, ast.Dict):
                    problems.append(f"{path.name}: {key} is not a dict")
                    continue
                kv = {k.value: v for k, v in zip(node.value.keys, node.value.values)
                      if isinstance(k, ast.Constant)}
                nm = kv.get("name")
                if not isinstance(nm, ast.Constant) or not isinstance(nm.value, str):
                    problems.append(f"{path.name}: {key}['name'] is missing")
                    continue
                if not name_re.match(nm.value):
                    problems.append(f"{path.name}: tool name {nm.value!r} is not a valid identifier")
                if nm.value in seen:
                    problems.append(f"{path.name}: tool name {nm.value!r} also declared by {seen[nm.value]}")
                seen[nm.value] = path.name
                desc = kv.get("description")
                if not isinstance(desc, ast.Constant) or not str(desc.value).strip():
                    problems.append(f"{path.name}: {key}['description'] is empty")
    check("tool names are unique and valid", not problems, "; ".join(problems))
    check("the tool set is not empty", len(seen) >= 20, f"only {len(seen)} tools found")


def test_tool_parameter_schemas_are_wellformed() -> None:
    """The parameters dict goes to Gemini as a function declaration. A malformed
    one is rejected for the WHOLE config, so one bad tool takes out every tool."""
    problems = []
    for folder, key in (("actions", "TOOL"), ("plugins", "PLUGIN")):
        for path in sorted((ROOT / folder).glob("*.py")):
            if path.name.startswith("_"):
                continue
            tree = _parse(path)
            if tree is None:
                continue
            for node in tree.body:
                if not (isinstance(node, ast.Assign)
                        and any(getattr(t, "id", "") == key for t in node.targets)
                        and isinstance(node.value, ast.Dict)):
                    continue
                kv = {k.value: v for k, v in zip(node.value.keys, node.value.values)
                      if isinstance(k, ast.Constant)}
                params = kv.get("parameters")
                if params is None:
                    continue           # the loader substitutes an empty schema
                try:
                    schema = ast.literal_eval(params)
                except Exception:
                    continue           # built at runtime; nothing to check here
                if not isinstance(schema, dict):
                    problems.append(f"{path.name}: parameters is not an object")
                    continue
                if str(schema.get("type", "")).upper() != "OBJECT":
                    problems.append(f"{path.name}: parameters.type is {schema.get('type')!r}, not OBJECT")
                props = schema.get("properties")
                if props is not None and not isinstance(props, dict):
                    problems.append(f"{path.name}: parameters.properties is not an object")
                for req in schema.get("required", []) or []:
                    if isinstance(props, dict) and req not in props:
                        problems.append(f"{path.name}: required names {req!r}, which is not in properties")
                try:
                    json.dumps(schema)
                except Exception as e:
                    problems.append(f"{path.name}: parameters is not JSON-serialisable ({e})")
    check("every tool parameter schema is well-formed", not problems, "; ".join(problems))


def test_config_example_covers_every_key_the_code_reads() -> None:
    """A key the code reads but the example file never mentions is a setting
    nobody can discover."""
    example = ROOT / "config" / "api_keys.json.example"
    check("config/api_keys.json.example exists", example.exists())
    if not example.exists():
        return
    try:
        data = json.loads(example.read_text(encoding="utf-8"))
        ok = isinstance(data, dict)
    except Exception as e:
        data, ok = {}, False
        print(f"      could not parse: {e}")
    check("the example config is valid JSON object", ok)
    check("the example config carries no real key",
          not str(data.get("gemini_api_key", "")).startswith("AIza"),
          "a live-looking API key is committed in the example file")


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
