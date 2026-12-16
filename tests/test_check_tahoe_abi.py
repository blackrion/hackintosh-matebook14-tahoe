#!/usr/bin/env python3
"""Unit tests for platform/tools/check_tahoe_abi.py (hermetic: no kernel, IORegistry or plugin access)."""
from __future__ import annotations

import json
import pathlib
import tempfile

from _paths import run_cases
import check_tahoe_abi as abi  # noqa: E402

def test_baseline_is_sanitised_names_only() -> None:
    data = json.loads(abi.DEFAULT_BASELINE.read_text(encoding="utf-8"))
    assert data["schema"] == 1
    assert data["os_build"] == "25G342"
    for section in ("kernel_kpi", "iokit_classes", "xemtl_classes"):
        assert data[section], f"{section} must not be empty"
        for name in data[section]:
            assert isinstance(name, str) and name, section
            assert "/" not in name and ":" not in name, f"path-like entry leaked: {name}"
            assert "Serial" not in name and "MLB" not in name and "SystemUUID" not in name
    # every captured XeMTL class keeps its ObjC prefix contract
    assert all(c.startswith("XeMTL") or c.startswith("NVMTL") for c in data["xemtl_classes"])
    assert len(data["kernel_kpi"]) >= 30 and len(data["xemtl_classes"]) >= 60

def test_compare_all_present() -> None:
    baseline = {"kernel_kpi": ["_IOMalloc"], "iokit_classes": ["IOFramebuffer"], "xemtl_classes": ["XeMTLDevice"]}
    r = abi.compare(baseline, {"_IOMalloc"}, {"IOFramebuffer": True}, {"XeMTLDevice"})
    assert r == {"ok": True, "missing": {}, "notes": []}

def test_compare_reports_each_surface() -> None:
    baseline = {"kernel_kpi": ["_IOMalloc", "_Gone"], "iokit_classes": ["IOFramebuffer", "MissingClass"],
                "xemtl_classes": ["XeMTLDevice", "XeMTLGone"]}
    r = abi.compare(baseline, {"_IOMalloc"}, {"IOFramebuffer": True, "MissingClass": False}, {"XeMTLDevice"})
    assert not r["ok"]
    assert r["missing"] == {
        "kernel_kpi": ["_Gone"],
        "iokit_classes": ["MissingClass"],
        "xemtl_classes": ["XeMTLGone"],
    }

def test_compare_missing_sources_are_notes_not_failures() -> None:
    baseline = {"kernel_kpi": ["_IOMalloc"], "iokit_classes": [], "xemtl_classes": ["XeMTLDevice"]}
    r = abi.compare(baseline, None, {}, None)
    assert r["ok"] is True
    assert len(r["notes"]) == 2

def test_render_pass_and_drift() -> None:
    p = pathlib.Path("x.json")
    assert abi.render({"ok": True, "missing": {}, "notes": []}, p).startswith("PASS")
    text = abi.render({"ok": False, "missing": {"kernel_kpi": ["_Gone"]}, "notes": []}, p)
    assert text.startswith("DRIFT") and "_Gone" in text

def test_cli_exit_codes():
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        kernel = ["--source-kc", str(root / "nope.kc")]
        assert abi.main(kernel) == 2
        baseline = root / "b.json"
        plugin = ["--plugin", str(root / "missing-plugin")]
        args = ["--baseline", str(baseline), *kernel, "--allow-missing-kernel"]
        for classes, flags, expected in [
            (False, ["--skip-plugin"], 0),
            (False, plugin, 1),
            (True, [*plugin, "--skip-iokit", "--skip-plugin"], 0),
        ]:
            data = dict(schema=1, os_build="25G342", kernel_kpi=[],
                        iokit_classes=["XeGfxDisplayNub"] if classes else [],
                        xemtl_classes=[] if classes else ["XeMTLDevice"])
            baseline.write_text(json.dumps(data))
            assert abi.main(args + flags) == expected, flags

if __name__ == "__main__":
    run_cases(globals())
