#!/usr/bin/env python3
"""Unit tests for platform/tools/upstream_canary.py.  One local git clone, no network."""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import tempfile
from unittest import mock
from _paths import run_cases

import upstream_canary as canary  # noqa: E402

def test_load_targets_routes_drm_and_plugin_trees() -> None:
    manifest = {
        "upstreams": {
            "wtl_nvidia_gfx_core": {"url": "https://example/a.git", "rev": "aaa"},
            "wtl_nvidia_gfx_plugin": {"url": "https://example/a.git", "rev": "ppp"},
            "drm_kmod": {"url": "https://example/d.git", "rev": "ddd"},
            "arrow_whatever": {"url": "https://example/b.git", "rev": "bbb"},
            "s0ixstandby": {"url": "https://example/c.git", "rev": "ccc"},
        },
        "patches": {
            "kms_core": ["subsystems/display-kms/patches/1.patch", "subsystems/display-kms/patches/2.patch"],
            "kms_drm": ["subsystems/display-kms/patches/3.patch"],
            "kms_bootguard": ["subsystems/display-kms/patches/4.patch"],
            "kms_plugin": ["subsystems/display-kms/patches/5.patch"],
            "s0ix": ["subsystems/power-s0ix/patch/6.patch"],
        },
    }
    targets = {t["name"]: t for t in canary.load_targets(manifest)}
    assert targets["WTLNvidiaGfx"]["patches"] == ["subsystems/display-kms/patches/1.patch", "subsystems/display-kms/patches/2.patch"]
    assert targets["WTLNvidiaGfx"]["includes"] == ["gpu/**", "kexts/**", "tools/**", "flmh_board_mtl.h"]
    assert targets["drm-kmod"]["patches"] == ["subsystems/display-kms/patches/3.patch"]
    assert targets["drm-kmod"]["rev"] == "ddd"
    assert targets["drm-kmod"]["includes"] == ["drivers/**"]
    assert targets["WTLNvidiaGfx-plugin"]["patches"] == ["subsystems/display-kms/patches/5.patch"]
    assert targets["WTLNvidiaGfx-plugin"]["rev"] == "ppp"
    assert targets["WTLNvidiaGfx-plugin"]["includes"] == ["plugin/**", "translator/**"]
    assert targets["S0ixStandby"]["patches"] == ["subsystems/power-s0ix/patch/6.patch"]
    assert targets["WTLNvidiaGfx"]["rev"] == "aaa"

def test_classify() -> None:
    assert canary.classify("p", 0, "")["status"] == "ok"
    missing = canary.classify("p", 1, "error: subsystems/display-kms/patches/x.patch: No such file or directory")
    assert missing["status"] == "missing"
    conflict = canary.classify("p", 1, "error: patch failed: plugin/NVMTLObjects.m:5751")
    assert conflict["status"] == "conflict"
    assert "5751" in conflict["detail"]

def test_render_marks_conflicts_and_clone_errors() -> None:
    results = [
        {"name": "A", "rev": "aaaa", "head": "1234567890abcdef", "error": None,
         "patches": [{"patch": "x.patch", "status": "ok", "detail": ""},
                     {"patch": "y.patch", "status": "conflict", "detail": "patch failed"}]},
        {"name": "B", "rev": "bbbb", "head": "", "error": "network down", "patches": []},
    ]
    text = canary.render(results)
    assert "⚠️ A" in text and "⚠️ B" not in text
    assert "applied 1/2" in text and "`y.patch`" in text
    assert "clone failed" in text and "network down" in text

def _git(args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)

def init_repo(src, name="file.txt", value="one", message="base"):
    src.mkdir(parents=True)
    _git(["init", "-q"], src)
    (src / name).write_text(value + "\n")
    _git(["add", "-A"], src)
    _git(["-c", "user.email=a@b", "-c", "user.name=t", "commit", "-qm", message], src)

def test_patch_stack_and_local_conflicts():
    for name, second, expected in [
        ("stack", "@@ -1,2 +1,3 @@\n one\n two\n+three\n", ["ok", "ok"]),
        ("local", "@@ -1 +1 @@\n-nope\n+two\n", ["ok", "conflict", "missing"]),
    ]:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            src = root / "src"
            init_repo(src)
            header = "diff --git a/file.txt b/file.txt\n--- a/file.txt\n+++ b/file.txt\n"
            (root / "1.patch").write_text(header + "@@ -1 +1,2 @@\n one\n+two\n")
            (root / "2.patch").write_text(header + second)
            paths = [f"{i+1}.patch" for i in range(len(expected))]
            target = dict(name=name, url=str(src), rev="base", patches=paths)
            result = canary.run_target(target, root / "work", root)
            assert result["error"] is None, result
            assert [(p["patch"], p["status"]) for p in result["patches"]] == list(zip(paths, expected)), result

def test_offline_pins_preserve_existing_workdir() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        src = root / "pins" / "drm_kmod"
        init_repo(src, value="base")
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=src, text=True).strip()
        work = root / "work"
        existing = work / "drm-kmod"
        existing.mkdir(parents=True)
        sentinel = existing / "keep"
        sentinel.write_bytes(b"local changes")
        for rev in ("0" * 40, head):
            target = {"name": existing.name, "upstream": src.name, "rev": rev, "patches": []}
            result = canary.run_target(target, work, root, pins=src.parent)
            assert list(existing.iterdir()) == [sentinel] and sentinel.read_bytes() == b"local changes"
            if rev == head:
                assert result["error"] is None and result["head"] == head, result
            else:
                assert result["error"] and not result["head"], result

def test_missing_arrow_commit_prevents_primary_extraction() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        pins = root / "pins"
        src = pins / "wtl_nvidia_gfx_core"
        arrow = pins / "arrow_whatever"
        src.mkdir(parents=True)
        arrow.mkdir()
        _git(["init", "-q"], src)
        _git(["init", "-q"], arrow)
        _git(["-c", "user.email=a@b", "-c", "user.name=t", "commit", "--allow-empty", "-qm", "base"], src)
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=src, text=True).strip()
        # The commit exists in the primary repo only. Both revisions are well formed.
        target = {"name": "WTLNvidiaGfx", "upstream": src.name, "rev": head,
                  "arrow_rev": head, "patches": []}
        work = root / "work"
        with mock.patch.object(canary, "_extract_pin", wraps=canary._extract_pin) as extract:
            result = canary.run_target(target, work, root, pins=pins)
            extract.assert_not_called()
        assert result["error"] == f"cannot verify local commit {head} for arrow_whatever", result
        assert not result["head"] and not result["patches"]
        assert not work.exists()

def test_main_writes_summary() -> None:
    with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ):
        os.environ.pop("FLMH_CANARY_PINS", None)
        root = pathlib.Path(td)
        src = root / "src"
        init_repo(src, "flmh_board_mtl.h", "x", "b")
        p = root / "p.patch"
        p.write_text("diff --git a/flmh_board_mtl.h b/flmh_board_mtl.h\n--- a/flmh_board_mtl.h\n+++ b/flmh_board_mtl.h\n@@ -1 +1,2 @@\n x\n+y\n", encoding="utf-8")
        (root / "platform").mkdir()
        manifest = root / "platform" / "manifest.json"
        manifest.write_text(json.dumps({
            "upstreams": {"wtl_nvidia_gfx_core": {"url": str(src), "rev": "b"},
                          "arrow_whatever": {"url": str(src), "rev": "b"},
                          "s0ixstandby": {"url": str(src), "rev": "b"}},
            "patches": {"kms_core": ["p.patch"]},
        }), encoding="utf-8")
        summary = root / "summary.md"
        rc = canary.main(["--manifest", str(manifest), "--workdir", str(root / "work"),
                          "--summary", str(summary), "--json"])
        assert rc == 0
        report = summary.read_text(encoding="utf-8")
        assert "Upstream canary" in report and "applied 1/1" in report

if __name__ == "__main__":
    run_cases(globals())
