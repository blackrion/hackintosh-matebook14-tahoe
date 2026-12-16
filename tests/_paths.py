"""Shared import paths for the unified test suite (Phase 3A layout)."""
from __future__ import annotations

import pathlib
import sys

REPO = pathlib.Path(__file__).resolve().parents[1]

MODULE_DIRS = [
    "platform/tools",
    "subsystems/display-kms/builders",
    "subsystems/graphics-metal",
    "subsystems/media",
    "subsystems/wireless",
    "subsystems/power-s0ix",
    "subsystems/security",
    "subsystems/cpu-pm",
    "subsystems/acpi/sources",
    "subsystems/input/touchpad",
    "subsystems/input/touchpad/voodoogpio-mtl",
]

for _rel in MODULE_DIRS:
    _p = str(REPO / _rel)
    if _p not in sys.path:
        sys.path.insert(0, _p)

def postimage(patch, path, markers="+ "):
    """Read context and additions from one file's unified diff hunks."""
    body = patch.split(f"+++ b/{path}\n", 1)[1].split("diff --git ", 1)[0]
    lines = body.splitlines(True)
    start = next(i for i, line in enumerate(lines) if line.startswith("@@ "))
    return "".join(line[1:] for line in lines[start:] if line[0] in markers)

def ordered(code, *tokens):
    pos = 0
    for token in tokens:
        pos = code.index(token, pos) + len(token)

def run_cases(namespace):
    for name, fn in sorted(namespace.items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"PASS: {name}")
