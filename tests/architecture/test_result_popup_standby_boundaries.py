import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2] / "ClipAI"


def imported_modules(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            yield node.module
            yield from (f"{node.module}.{alias.name}" for alias in node.names)


def test_standby_cannot_construct_hosts_or_emit_workflow_commands():
    source = (ROOT / "ui/result_view_standby.py").read_text(encoding="utf-8")
    forbidden = ("ClipAI.core.commands", "ClipAI.ui.result_dialog", "ClipAI.ui.popup_control", "ClipAI.app")
    assert not tuple(module for module in imported_modules(ast.parse(source)) if module.startswith(forbidden))
    assert not any(name in source for name in ("PopupControl", "_command_sink", "PrimarySurfaceHost("))


def test_only_entry_panel_and_result_factory_can_construct_primary_hosts():
    locations = []
    for path in (ROOT / "ui").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", None)
            if name == "PrimarySurfaceHost":
                parent = parents[node]
                while not isinstance(parent, ast.FunctionDef):
                    parent = parents[parent]
                locations.append((path.name, parent.name))
    assert sorted(locations) == [
        ("result_dialog.py", "_start_unbound_view"), ("result_dialog.py", "present_entry_panel"),
    ]


def test_workflow_projection_is_toolkit_free():
    tree = ast.parse((ROOT / "core/workflow_view_projection.py").read_text(encoding="utf-8"))
    forbidden = ("tkinter", "customtkinter", "ClipAI.ui", "ClipAI.app")
    assert not tuple(module for module in imported_modules(tree) if module.startswith(forbidden))
