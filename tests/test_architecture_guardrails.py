from __future__ import annotations

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DF_TRACKER_DIR = REPO_ROOT / "df_tracker"


def _collect_imports(py_file: Path) -> set[str]:
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    return imported


def _matches_forbidden(module_name: str, prefixes: tuple[str, ...]) -> bool:
    return any(
        module_name == prefix or module_name.startswith(prefix + ".")
        for prefix in prefixes
    )


def test_core_has_no_qt_or_win32_or_ui_imports() -> None:
    forbidden = (
        "PySide6",
        "ctypes",
        "win32api",
        "win32con",
        "win32gui",
        "win32process",
        "winsound",
        "df_tracker.ui",
        "df_tracker.capture",
    )
    violations: list[str] = []
    for py_file in sorted((DF_TRACKER_DIR / "core").rglob("*.py")):
        for mod in sorted(_collect_imports(py_file)):
            if _matches_forbidden(mod, forbidden):
                violations.append(f"{py_file.relative_to(REPO_ROOT)}: {mod}")
    assert not violations, "\n".join(violations)


def test_data_has_no_qt_or_ui_imports() -> None:
    forbidden = ("PySide6", "df_tracker.ui")
    violations: list[str] = []
    for py_file in sorted((DF_TRACKER_DIR / "data").rglob("*.py")):
        for mod in sorted(_collect_imports(py_file)):
            if _matches_forbidden(mod, forbidden):
                violations.append(f"{py_file.relative_to(REPO_ROOT)}: {mod}")
    assert not violations, "\n".join(violations)


def test_read_only_capture_no_memory_reading_apis() -> None:
    forbidden_tokens = (
        "ReadProcessMemory",
        "WriteProcessMemory",
        "VirtualAllocEx",
        "CreateRemoteThread",
        "pymem",
    )
    violations: list[str] = []
    for py_file in sorted(DF_TRACKER_DIR.rglob("*.py")):
        source = py_file.read_text(encoding="utf-8")
        for token in forbidden_tokens:
            if token in source:
                violations.append(f"{py_file.relative_to(REPO_ROOT)}: {token}")
    assert not violations, "\n".join(violations)
