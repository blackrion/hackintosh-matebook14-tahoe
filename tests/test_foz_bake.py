#!/usr/bin/env python3
"""Offline Mesa FOZ pack: deterministic bake, hash verification, tamper rejection and install plan."""
from __future__ import annotations

import hashlib
import pathlib
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(REPO / "subsystems" / "graphics-metal"))

import foz_bake  # noqa: E402


def _cache(root: pathlib.Path) -> None:
    (root / "app-a").mkdir(parents=True)
    (root / "app-b").mkdir(parents=True)
    (root / "app-a" / "shared.foz").write_bytes(b"FOZ-A" * 1000)
    (root / "app-b" / "other.foz").write_bytes(b"FOZ-B" * 10)
    (root / "app-b" / "empty.foz").write_bytes(b"")
    (root / "app-b" / "ignored.bin").write_bytes(b"not a foz")


def test_bake_verify_and_determinism() -> str:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        cache = root / "cache"
        _cache(cache)
        p1, p2 = root / "one.fozpack", root / "two.fozpack"
        m1 = foz_bake.bake(cache, p1)
        m2 = foz_bake.bake(cache, p2)
        assert p1.read_bytes() == p2.read_bytes(), "bake must be deterministic"
        assert hashlib.sha256((p1).read_bytes()).hexdigest() == hashlib.sha256(p2.read_bytes()).hexdigest()
        assert p1.stat().st_mode & 0o777 == 0o444, "the pack must be read-only"
        assert m1["payload"]["path"] == "shared.foz"
        assert m1["payload"]["source"] == "app-a/shared.foz", "a named shared.foz must win over a larger file"
        assert len(m1["entries"]) == 2, "empty and non-foz files are ignored"
        back = foz_bake.verify(p1)
        assert back["payload"]["sha256"] == m1["payload"]["sha256"]
        plan = foz_bake.plan(p1)
        assert foz_bake.SYSTEM_FOZ in plan and "tmutil localsnapshot" in plan and "install -m 444" in plan
    return "PASS: FOZ bake is deterministic, read-only, hash-verified and plans a snapshot-first install"


def test_tamper_is_rejected() -> str:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        cache = root / "cache"
        _cache(cache)
        pack = root / "shared.fozpack"
        foz_bake.bake(cache, pack)
        pack.chmod(0o644)
        raw = bytearray(pack.read_bytes())
        # Flip one payload byte inside the tar (the payload follows the manifest member).
        idx = raw.find(b"FOZ-A") + 1
        assert idx > 0
        raw[idx] ^= 0xFF
        pack.write_bytes(raw)
        try:
            foz_bake.verify(pack)
        except foz_bake.FozError as exc:
            assert "hash/size mismatch" in str(exc)
        else:
            raise AssertionError("a tampered payload must not verify")
    return "PASS: FOZ verify rejects a tampered payload"


def main() -> int:
    print(test_bake_verify_and_determinism())
    print(test_tamper_is_rejected())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
