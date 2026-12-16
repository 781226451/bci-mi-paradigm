"""Guard the package layout and import direction of the refactored framework."""

from __future__ import annotations

import ast
import importlib.util
import tomllib
from pathlib import Path

from bci_mi_paradigm.paradigms import get_paradigm, paradigm_names

PACKAGE_ROOT = Path(__file__).resolve().parents[1] / "src" / "bci_mi_paradigm"
PACKAGE = "bci_mi_paradigm"

# Each subsystem may only import from the packages allowed to be below it.
FORBIDDEN = {
    "core": {"app", "panel", "presentation", "recording", "reward", "velocity_inputs", "video"},
    "presentation": {"app", "panel", "recording", "reward", "velocity_inputs", "video"},
    "velocity_inputs": {"app", "panel", "presentation", "recording", "reward", "video"},
    "recording": {"app", "panel", "presentation", "velocity_inputs", "video"},
    "reward": {"app", "panel", "presentation", "recording", "velocity_inputs", "video"},
    "video": {"app", "panel", "presentation", "reward", "velocity_inputs"},
    "panel": {"app", "presentation", "velocity_inputs"},
    # A paradigm may use the shared layers, but not the panel that runs it
    # (that would be a cycle).  Its console entry point (``cli.py``) is the one
    # adapter allowed to reach the application layer; see the check below.
    "paradigms": {"panel"},
}

# The headless core must stay free of display and hardware libraries.
CORE_FORBIDDEN_EXTERNAL = {"psychopy", "pylsl", "serial", "loguru"}

# Concrete paradigm modules: the shared layers may only see the registry.
CONCRETE_PARADIGMS = tuple(
    f"{PACKAGE}.paradigms.{name}" for name in paradigm_names()
)


def _package_name(path: Path) -> str:
    relative = path.relative_to(PACKAGE_ROOT).with_suffix("")
    return ".".join((PACKAGE, *relative.parts[:-1]))


def _module_name(path: Path) -> str:
    relative = path.relative_to(PACKAGE_ROOT).with_suffix("")
    return ".".join((PACKAGE, *relative.parts))


def _absolute_import(node: ast.AST, package: str) -> str | None:
    if isinstance(node, ast.Import):
        return node.names[0].name
    if not isinstance(node, ast.ImportFrom):
        return None
    if not node.level:
        return node.module or ""
    relative = "." * node.level + (node.module or "")
    try:
        return importlib.util.resolve_name(relative, package)
    except (ImportError, ValueError):
        return None


def _target(module: str) -> str | None:
    if module == PACKAGE:
        return None
    prefix = PACKAGE + "."
    if not module.startswith(prefix):
        return None
    return module[len(prefix) :].split(".", 1)[0]


def _imports() -> list[tuple[Path, str]]:
    found: list[tuple[Path, str]] = []
    for path in sorted(PACKAGE_ROOT.rglob("*.py")):
        package = _package_name(path)
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            module = _absolute_import(node, package)
            if module:
                found.append((path, module))
    return found


def test_root_has_only_package_metadata() -> None:
    root_modules = {path.name for path in PACKAGE_ROOT.glob("*.py")}
    assert root_modules == {"__init__.py", "__main__.py"}


def test_subsystem_imports_follow_the_layering_rules() -> None:
    problems: list[str] = []
    for path, module in _imports():
        relative = path.relative_to(PACKAGE_ROOT)
        top = relative.parts[0] if len(relative.parts) > 1 else None
        if top is None:
            continue
        if top == "core" and module.split(".", 1)[0] in CORE_FORBIDDEN_EXTERNAL:
            problems.append(f"{relative}: core imports {module}")
            continue
        target = _target(module)
        if target and target in FORBIDDEN.get(top, set()):
            problems.append(f"{relative}: {top} imports {target} ({module})")
        if top == "paradigms" and target == "app" and relative.name != "cli.py":
            problems.append(
                f"{relative}: only a paradigm's cli.py may import the app layer"
            )
    assert not problems, "import direction violations:\n" + "\n".join(problems)


def test_shared_layers_only_see_the_paradigm_registry() -> None:
    problems: list[str] = []
    for path, module in _imports():
        relative = path.relative_to(PACKAGE_ROOT)
        if relative.parts[0] == "paradigms":
            continue
        if module in CONCRETE_PARADIGMS or module.startswith(
            tuple(f"{name}." for name in CONCRETE_PARADIGMS)
        ):
            problems.append(f"{relative}: imports concrete paradigm {module}")
    assert not problems, "paradigm coupling violations:\n" + "\n".join(problems)


def test_paradigms_do_not_import_each_other() -> None:
    problems: list[str] = []
    for path, module in _imports():
        relative = path.relative_to(PACKAGE_ROOT)
        if relative.parts[0] != "paradigms" or len(relative.parts) < 3:
            continue
        own = relative.parts[1]  # paradigms/<name>/
        for name in paradigm_names():
            if own != name and module.startswith(f"{PACKAGE}.paradigms.{name}"):
                problems.append(f"{relative}: paradigm imports {module}")
    assert not problems, "paradigms must stay independent:\n" + "\n".join(problems)


def test_core_stays_headless() -> None:
    for path, module in _imports():
        if path.relative_to(PACKAGE_ROOT).parts[0] != "core":
            continue
        imported = module.split(".", 1)[0]
        assert imported not in CORE_FORBIDDEN_EXTERNAL, (
            f"{path.relative_to(PACKAGE_ROOT)} imports {module}"
        )


def test_shared_panel_ships_no_web_ui() -> None:
    """The control panel serves a paradigm's UI; it must not carry one itself."""
    assert not (PACKAGE_ROOT / "panel" / "static").exists()


def test_every_paradigm_ships_its_own_web_ui() -> None:
    for name in paradigm_names():
        webui = PACKAGE_ROOT / "paradigms" / name / "webui"
        assert (webui / "__init__.py").is_file(), name
        assert (webui / "static" / "index.html").is_file(), name


def test_every_paradigm_has_its_own_console_command() -> None:
    """``webgrid`` style commands are declared next to the framework command."""
    project = tomllib.loads(
        (PACKAGE_ROOT.parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    )
    scripts = project["project"]["scripts"]
    assert scripts["bcimi"] == f"{PACKAGE}.app.cli:main"
    for name in paradigm_names():
        paradigm = get_paradigm(name)
        assert scripts[paradigm.command] == f"{PACKAGE}.paradigms.{name}.cli:main"


def test_the_panel_never_logs_while_holding_its_lock() -> None:
    """No ``logger.*`` call inside ``with self._cond:`` in the panel.

    Logging runs every sink in the logging thread (a console write can block,
    e.g. while text is selected in a Windows console), so a log call made
    while holding the Station lock would stall every thread waiting for it.
    """
    offenders = []
    for path in sorted(path for layer in ("app", "panel") for path in (PACKAGE_ROOT / layer).glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.With):
                continue
            if not any(ast.unparse(item.context_expr) == "self._cond" for item in node.items):
                continue
            for inner in ast.walk(node):
                if (
                    isinstance(inner, ast.Call)
                    and isinstance(inner.func, ast.Attribute)
                    and ast.unparse(inner.func.value) == "logger"
                ):
                    offenders.append(f"{path.name}:{inner.lineno} logger.{inner.func.attr}")
    assert offenders == []
