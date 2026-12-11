#!/usr/bin/env python3
"""Unit tests for platform/tools/check_tahoe_abi.py (hermetic: no kernel, IORegistry or plugin access)."""
from __future__ import annotations

import json
import pathlib
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))
import _paths  # noqa: F401,E402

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


def test_cli_unreadable_kernel_is_exit_2() -> None:
    with tempfile.TemporaryDirectory() as td:
        missing = pathlib.Path(td) / "nope.kc"
        rc = abi.main(["--source-kc", str(missing)])
    assert rc == 2


def test_cli_skip_plugin_with_temp_baseline() -> None:
    baseline = {
        "schema": 1,
        "os_build": "25G342",
        "kernel_kpi": [],
        "iokit_classes": [],
        "xemtl_classes": ["XeMTLDevice"],
    }
    with tempfile.TemporaryDirectory() as td:
        b = pathlib.Path(td) / "b.json"
        b.write_text(json.dumps(baseline), encoding="utf-8")
        # an absent kernel collection short-circuits before any system tool is invoked
        rc = abi.main(["--baseline", str(b), "--source-kc", str(pathlib.Path(td) / "nope.kc"),
                       "--skip-plugin", "--allow-missing-kernel"])
    # both inspection failures are explicitly tolerated -> the baseline is trivially satisfied
    assert rc == 0


def test_cli_missing_plugin_is_failure_without_skip() -> None:
    baseline = {"schema": 1, "os_build": "25G342", "kernel_kpi": [], "iokit_classes": [],
                "xemtl_classes": ["XeMTLDevice"]}
    with tempfile.TemporaryDirectory() as td:
        b = pathlib.Path(td) / "b.json"
        b.write_text(json.dumps(baseline), encoding="utf-8")
        rc = abi.main(["--baseline", str(b), "--source-kc", str(pathlib.Path(td) / "nope.kc"),
                       "--plugin", str(pathlib.Path(td) / "missing-plugin"),
                       "--allow-missing-kernel"])
    assert rc == 1


def test_cli_skip_iokit_on_foreign_host() -> None:
    baseline = {"schema": 1, "os_build": "25G342", "kernel_kpi": [], "iokit_classes": ["XeGfxDisplayNub"],
                "xemtl_classes": []}
    with tempfile.TemporaryDirectory() as td:
        b = pathlib.Path(td) / "b.json"
        b.write_text(json.dumps(baseline), encoding="utf-8")
        rc = abi.main(["--baseline", str(b), "--source-kc", str(pathlib.Path(td) / "nope.kc"),
                       "--plugin", str(pathlib.Path(td) / "missing"),
                       "--allow-missing-kernel", "--skip-iokit", "--skip-plugin"])
    assert rc == 0


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        t()
        print(f"PASS: {t.__name__}")
    print(f"PASS: check_tahoe_abi.py ({len(tests)} tests)")
