"""Enforce the dependency boundary even when running with application fixtures."""

import ast
from graphlib import TopologicalSorter
from pathlib import Path
import subprocess
import sys


SRC = Path(__file__).resolve().parents[2] / "src"


def test_error_modules_are_acyclic_and_depend_only_on_the_standard_library():
    package = SRC / "bci_mi_paradigm" / "errors"
    modules = {path.stem: path for path in package.glob("*.py")}
    graph = TopologicalSorter()
    for module, path in modules.items():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                if node.level:
                    assert node.level == 1 and node.module in modules, path
                    graph.add(module, node.module)
                else:
                    assert node.module.split(".")[0] in sys.stdlib_module_names, path
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] in sys.stdlib_module_names, path
    graph.prepare()  # Raises CycleError on circular imports.


def test_standalone_import_without_site_packages_or_application_modules():
    script = """
import sys
sys.path.insert(0, sys.argv[1])
from bci_mi_paradigm.errors import ErrorEvent, ErrorHandler
handler = ErrorHandler()
assert handler.queue.report(ErrorEvent(source="lsl", code="timeout", message="timeout", time_s=0))
pending, decision = handler.next_pending()
assert decision.stop_session
handler.acknowledge(pending)
handler.seal()
for name in sys.modules:
    if name.startswith("bci_mi_paradigm."):
        assert name.split(".")[1] == "errors", name
"""
    subprocess.run([sys.executable, "-I", "-S", "-c", script, str(SRC)], check=True, timeout=15)
