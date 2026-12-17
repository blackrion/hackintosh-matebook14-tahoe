"""Generate the compact slice index from the active per-tree application lists."""
from collections import defaultdict
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DIR = Path("subsystems/display-kms/patches/slices")


def render(patches: dict[str, list[str]]) -> str:
    routes = defaultdict(list)
    for key in ("kms_core", "kms_drm", "kms_plugin"):
        for item in patches[key]:
            path = Path(item)
            if path.parent == DIR:
                routes[path.stem].append(key.removeprefix("kms_"))
    lines = ["| Slice | Trees |", "|---|---|"]
    for name, groups in sorted(routes.items()):
        lines.append(f"| `{name}` | {', '.join(groups)} |")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    patches = json.loads((ROOT / "platform/manifest.json").read_text())["patches"]
    print(render(patches), end="")
