"""Let root-level unittest discovery resolve the same helpers as standalone suites."""
from pathlib import Path
import sys

_here = str(Path(__file__).resolve().parent)
if _here not in sys.path:
    sys.path.insert(0, _here)
