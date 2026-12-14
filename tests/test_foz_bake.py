#!/usr/bin/env python3
"""Offline Mesa FOZ pack: two payloads, deterministic bake, strict manifest, tamper and path safety."""
from __future__ import annotations

import io
import json
import pathlib
import subprocess
import sys
import tarfile
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(REPO / "subsystems" / "graphics-metal"))

import foz_bake  # noqa: E402


def _cache(root: pathlib.Path) -> None:
    (root / "app-a").mkdir(parents=True)
    (root / "app-b").mkdir(parents=True)
    (root / "app-a" / "shared.foz").write_bytes(b"FOZ-SHARED" * 1000)
    (root / "app-a" / "shared_idx.foz").write_bytes(b"FOZ-INDEX" * 500)
    (root / "app-b" / "other.foz").write_bytes(b"FOZ-B" * 10)
    (root / "app-b" / "empty.foz").write_bytes(b"")
    (root / "app-b" / "ignored.bin").write_bytes(b"not a foz")


def _rewrite_manifest(pack: pathlib.Path, mutate) -> None:
    with tarfile.open(pack, "r:") as tf:
        files = {ti.name: tf.extractfile(ti).read() for ti in tf.getmembers() if ti.isfile()}
    manifest = json.loads(files["manifest.json"])
    mutate(manifest)
    files["manifest.json"] = (json.dumps(manifest, sort_keys=True) + "\n").encode()
    pack.chmod(0o644)
    with tarfile.open(pack, "w", format=tarfile.USTAR_FORMAT) as tf:
        for name, data in files.items():
            ti = tarfile.TarInfo(name)
            ti.size, ti.mode, ti.mtime, ti.uid, ti.gid = len(data), 0o444, 0, 0, 0
            tf.addfile(ti, io.BytesIO(data))


def test_bake_verify_two_payloads_and_determinism() -> str:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        cache = root / "cache"
        _cache(cache)
        p1, p2 = root / "one.fozpack", root / "two.fozpack"
        m1 = foz_bake.bake(cache, p1)
        m2 = foz_bake.bake(cache, p2)
        assert p1.read_bytes() == p2.read_bytes(), "bake must be deterministic"
        assert p1.stat().st_mode & 0o777 == 0o444, "the pack must be read-only"
        assert [p["name"] for p in m1["payloads"]] == ["shared.foz", "shared_idx.foz"]
        assert m1["system_foz"] == foz_bake.SYSTEM_FOZ
        assert m1["system_foz_dir"] == foz_bake.SYSTEM_FOZ_DIR
        assert m1["payloads"][0]["source"] == "app-a/shared.foz"
        assert m1["payloads"][1]["source"] == "app-a/shared_idx.foz"
        assert len(m1["entries"]) == 3, "empty and non-foz files are ignored"
        selected = root / "selected.fozpack"
        subprocess.run([sys.executable, str(REPO / "flmh"), "foz", "bake", "--cache", str(cache),
                        "--out", str(selected), "--pattern", "shared*.foz"], check=True)
        assert len(foz_bake.verify(selected)["entries"]) == 2
        back = foz_bake.verify(p1)
        assert {p["name"] for p in back["payloads"]} == {"shared.foz", "shared_idx.foz"}
        assert not list(root.glob("one.fozpack.*.tmp")), "no temporary file may survive a successful bake"
        plan = foz_bake.plan(p1)
        assert foz_bake.SYSTEM_FOZ in plan and "tmutil localsnapshot" in plan
        assert "shared_idx.foz" in plan and "chmod 444" in plan
    return "PASS: FOZ bake is deterministic, read-only, carries shared.foz + shared_idx.foz and plans a snapshot-first install"


def test_tamper_is_rejected() -> str:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        cache = root / "cache"
        _cache(cache)
        pack = root / "shared.fozpack"
        foz_bake.bake(cache, pack)
        pack.chmod(0o644)
        raw = bytearray(pack.read_bytes())
        idx = raw.find(b"FOZ-INDEX") + 1
        assert idx > 0
        raw[idx] ^= 0xFF
        pack.write_bytes(raw)
        try:
            foz_bake.verify(pack)
        except foz_bake.FozError as exc:
            assert "hash/size mismatch" in str(exc)
        else:
            raise AssertionError("a tampered payload must not verify")
    return "PASS: FOZ verify rejects a tampered shared_idx.foz payload"


def test_manifest_shape_and_path_are_strict() -> str:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        cache = root / "cache"
        _cache(cache)
        pack = root / "shared.fozpack"
        foz_bake.bake(cache, pack)

        _rewrite_manifest(pack, lambda m: m.update(system_foz="/tmp/evil.foz"))
        try:
            foz_bake.verify(pack)
        except foz_bake.FozError as exc:
            assert "system_foz" in str(exc)
        else:
            raise AssertionError("system_foz outside " + foz_bake.SYSTEM_FOZ_DIR + " must be rejected")

        foz_bake.bake(cache, pack)
        _rewrite_manifest(pack, lambda m: m.update(payloads="not-a-list"))
        try:
            foz_bake.verify(pack)
        except foz_bake.FozError as exc:
            assert "payloads" in str(exc)
        else:
            raise AssertionError("a malformed payloads field must be rejected")

        # Invalid JSON must become FozError, never a traceback.
        foz_bake.bake(cache, pack)
        pack.chmod(0o644)
        with tarfile.open(pack, "w", format=tarfile.USTAR_FORMAT) as tf:
            data = b"{not json"
            ti = tarfile.TarInfo("manifest.json"); ti.size = len(data); ti.mode = 0o444
            tf.addfile(ti, io.BytesIO(data))
        try:
            foz_bake.verify(pack)
        except foz_bake.FozError as exc:
            assert "invalid manifest" in str(exc)
        else:
            raise AssertionError("invalid JSON must raise FozError")
    return "PASS: FOZ verify rejects a wrong install path, malformed fields and invalid JSON as FozError"


def test_plan_quotes_paths() -> str:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td) / "pack with space"
        cache = root / "cache"
        cache.mkdir(parents=True)
        _cache(cache)
        pack = root / "shared with space.fozpack"
        foz_bake.bake(cache, pack)
        plan = foz_bake.plan(pack)
        assert "'%s'" % pack.resolve() in plan, "the pack path must be shlex-quoted in the install plan"
        assert "tar -xOf %s" % ("'%s'" % pack.resolve()) in plan
    return "PASS: FOZ install plan shell-quotes paths with spaces"


def main() -> int:
    print(test_bake_verify_two_payloads_and_determinism())
    print(test_tamper_is_rejected())
    print(test_manifest_shape_and_path_are_strict())
    print(test_plan_quotes_paths())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
