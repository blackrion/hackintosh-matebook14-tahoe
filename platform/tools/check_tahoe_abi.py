#!/usr/bin/env python3
"""check_tahoe_abi: offline ABI/symbol baseline check for the macOS Tahoe graphics stack.

The machine's kernel KPI exports, IOKit class names and the XeMTL plugin's Objective-C classes are
the three surfaces a Tahoe point update can silently move (a renamed KPI shows up as an unresolved
symbol only at link time; a renamed/removed IOKit class makes a kext fail to match; a dropped ObjC
class breaks the Metal plugin without a build error).  This tool compares the live system against a
checked-in, sanitised baseline of *names only* (no paths, serials, UUIDs or host identifiers).

  python3 platform/tools/check_tahoe_abi.py                       # compare the live machine with the baseline
  python3 platform/tools/check_tahoe_abi.py --json                # machine-readable result
  python3 platform/tools/check_tahoe_abi.py --capture             # print a fresh baseline (review before committing)
  python3 platform/tools/check_tahoe_abi.py --baseline PATH       # use another baseline file
  python3 platform/tools/check_tahoe_abi.py --source-kc PATH      # override the kernel collection path
  python3 platform/tools/check_tahoe_abi.py --plugin PATH         # override the XeMTLDriver binary path

Exit codes: 0 = baseline satisfied, 1 = drift found, 2 = the environment cannot be inspected.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import subprocess
import sys

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
DEFAULT_BASELINE = REPO_ROOT / "platform" / "abi" / "tahoe-25G342.json"
DEFAULT_KC = pathlib.Path("/System/Library/KernelCollections/BootKernelExtensions.kc")
DEFAULT_PLUGIN = pathlib.Path("/Library/GPUBundles/XeMTLDriver.bundle/Contents/MacOS/XeMTLDriver")

# Kernel KPI symbols the XeGfx core / XeMTL plugin link against.  Keeping a curated list (not the
# whole 250k-symbol kernel) keeps the baseline small, reviewable and free of anything personal.
KERNEL_KPI = [
    "_IOMalloc", "_IOMallocZero", "_IOFree", "_IOMallocContiguous", "_IOFreeContiguous",
    "_IOLockAlloc", "_IOLockFree", "_IOLockLock", "_IOLockUnlock", "_IOLockWakeup",
    "_IOSleep", "_IOLog", "_OSKextRequestResource", "_OSKextCancelRequest",
    "_current_thread", "_thread_block", "_nanouptime", "_nanotime", "_microtime",
    "_mach_absolute_time", "_absolutetime_to_nanoseconds", "_clock_interval_to_deadline",
    "_copyin", "_copyout", "_copystr", "_panic",
    "_memcpy", "_memset", "_memmove", "_strlen", "_strlcpy", "_strlcat", "_strcmp", "_strncmp",
]

# IOKit services the boot chain matches by class name.  XeGfxAGDC.kext publishes XeGfxAGDCLoader.
IOKIT_CLASSES = [
    "XeGfxDisplayNub", "XeGfxIntelKMSFramebuffer", "XeGfxFBClaim", "XeGfxAGDCLoader", "NMXAccel",
    "AppleBacklightDisplay", "IOFramebuffer", "IOAccelerator", "IODisplayWrangler", "IOPCIDevice",
]


def _run(cmd: list[str]) -> str:
    p = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if p.returncode != 0:
        raise RuntimeError(f"{cmd[0]} failed (rc={p.returncode}): {p.stderr.strip()[:300]}")
    return p.stdout


def kernel_symbols(kc_path: pathlib.Path) -> set[str] | None:
    """Exported kernel symbols from a BootKernelExtensions.kc; None if the file is absent."""
    if not kc_path.is_file():
        return None
    out = set()
    for line in _run(["nm", "-arch", "x86_64", str(kc_path)]).splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[-2] in "TSDBR":
            out.add(parts[-1])
        elif len(parts) >= 2 and parts[0] in "TSDBR":
            out.add(parts[-1])
    return out


def iokit_class_present(name: str) -> bool:
    return bool(_run(["ioreg", "-r", "-c", name, "-d0"]).strip())


def xemtl_classes(plugin_path: pathlib.Path) -> set[str] | None:
    if not plugin_path.is_file():
        return None
    names = set()
    for line in _run(["nm", "-arch", "x86_64", "-j", str(plugin_path)]).splitlines():
        line = line.strip()
        if line.startswith("_OBJC_CLASS_$_XeMTL"):
            names.add(line[len("_OBJC_CLASS_$_"):])
    return names


def compare(baseline: dict, kernel: set[str] | None, classes: dict[str, bool], plugin: set[str] | None) -> dict:
    """Pure comparison used by the CLI and the unit tests.  Missing sections are reported, not fatal."""
    result: dict = {"ok": True, "missing": {}, "notes": []}
    want_kernel = baseline.get("kernel_kpi", [])
    if kernel is None:
        result["notes"].append("kernel collection not readable; kernel KPI not checked")
    else:
        miss = [s for s in want_kernel if s not in kernel]
        if miss:
            result["missing"]["kernel_kpi"] = miss
            result["ok"] = False

    want_classes = baseline.get("iokit_classes", [])
    miss_c = [c for c in want_classes if not classes.get(c, False)]
    if miss_c:
        result["missing"]["iokit_classes"] = miss_c
        result["ok"] = False

    want_plugin = baseline.get("xemtl_classes", [])
    if plugin is None:
        result["notes"].append("XeMTLDriver not installed; plugin classes not checked")
    else:
        miss_p = [c for c in want_plugin if c not in plugin]
        if miss_p:
            result["missing"]["xemtl_classes"] = miss_p
            result["ok"] = False
    return result


def capture(kc_path: pathlib.Path, plugin_path: pathlib.Path) -> dict:
    kernel = kernel_symbols(kc_path)
    if kernel is None:
        raise RuntimeError(f"kernel collection not found: {kc_path}")
    plugin = xemtl_classes(plugin_path)
    os_build = _run(["sw_vers", "-buildVersion"]).strip()
    return {
        "schema": 1,
        "os_build": os_build,
        "note": "names only; no paths, serials, UUIDs or host identifiers",
        "kernel_kpi": [s for s in KERNEL_KPI if s in kernel],
        "iokit_classes": list(IOKIT_CLASSES),
        "xemtl_classes": sorted(plugin) if plugin else [],
    }


def render(result: dict, baseline_path: pathlib.Path) -> str:
    if result["ok"]:
        return f"PASS: Tahoe ABI baseline satisfied ({baseline_path.name})"
    lines = [f"DRIFT: Tahoe ABI baseline not satisfied ({baseline_path.name})"]
    for section, missing in result["missing"].items():
        lines.append(f"  {section}: missing {len(missing)}")
        for name in missing:
            lines.append(f"    - {name}")
    for note in result.get("notes", []):
        lines.append(f"  note: {note}")
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--capture", action="store_true", help="print a fresh baseline and exit")
    ap.add_argument("--baseline", type=pathlib.Path, default=DEFAULT_BASELINE)
    ap.add_argument("--source-kc", type=pathlib.Path, default=DEFAULT_KC)
    ap.add_argument("--plugin", type=pathlib.Path, default=DEFAULT_PLUGIN)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--skip-iokit", action="store_true",
                    help="skip live IOKit class checks (CI runners never load the XeGfx stack)")
    ap.add_argument("--skip-plugin", action="store_true",
                    help="explicitly skip the XeMTL plugin check (a missing plugin is otherwise a failure)")
    ap.add_argument("--allow-missing-kernel", action="store_true",
                    help="treat an unreadable kernel collection as a note instead of an inspection failure")
    args = ap.parse_args(argv)

    try:
        if args.capture:
            print(json.dumps(capture(args.source_kc, args.plugin), indent=2, sort_keys=True))
            return 0
        baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
        kernel = kernel_symbols(args.source_kc)
        if kernel is None and not args.allow_missing_kernel:
            raise RuntimeError(f"kernel collection not found: {args.source_kc} (use --allow-missing-kernel)")
        if args.skip_iokit:
            classes = {name: True for name in baseline.get("iokit_classes", [])}
        else:
            classes = {name: iokit_class_present(name) for name in baseline.get("iokit_classes", [])}
        plugin = xemtl_classes(args.plugin)
    except (RuntimeError, OSError, json.JSONDecodeError) as e:
        print(f"check_tahoe_abi: {e}", file=sys.stderr)
        return 2

    result = compare(baseline, kernel, classes, plugin)
    if args.skip_iokit:
        result["notes"].append("live IOKit class check skipped explicitly (--skip-iokit)")
    if plugin is None:
        if args.skip_plugin:
            result["notes"].append("XeMTLDriver check skipped explicitly (--skip-plugin)")
        else:
            result["missing"]["xemtl_driver"] = [str(args.plugin)]
            result["ok"] = False
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print(render(result, args.baseline))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
