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
