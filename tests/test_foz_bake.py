#!/usr/bin/env python3
"""Offline Mesa FOZ pack: two payloads, deterministic bake, strict manifest, tamper and path safety."""
from __future__ import annotations

import hashlib
import io
import json
import pathlib
import struct
import subprocess
import sys
import tarfile
import tempfile
import zlib
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(REPO / "subsystems" / "graphics-metal"))

import foz_bake  # noqa: E402


UUID = "ab" * 16
OTHER = "cd" * 16
A, B, C = (bytes([x]) * 40 for x in b"abc")


def _item(raw: bytes, uuid: str = UUID, device: str = "anv_7d55") -> bytes:
    compressed = zlib.compress(raw)
    return (b"\1" + uuid.encode() + b"\0" + device.encode() + b"\0\x08"
            + struct.pack("<QIII", 123, 0, ~zlib.crc32(compressed) & 0xffffffff, len(raw)) + compressed)


def _pair(root, stem, records):
    root.mkdir(parents=True, exist_ok=True)
    data = bytearray(b"\x81FOSSILIZEDB\0\0\0\6")
    index = data.copy()
    for key, blob in records.items():
        data += key
        index += key + struct.pack("<IIIIQ", 8, 1, 0, 8, len(data))
        data += struct.pack("<IIII", len(blob), 1, ~zlib.crc32(blob) & 0xffffffff, len(blob)) + blob
    (root / (stem + ".foz")).write_bytes(data)
    (root / (stem + "_idx.foz")).write_bytes(index)


def _cache(root: pathlib.Path) -> None:
    _pair(root / "app-a", "shared", {A: _item(b"shader A"), B: _item(b"shader B")})
    _pair(root / "app-b", "foz_cache", {B: _item(b"shader B"), C: _item(b"shader C")})
    _pair(root / "app-b", "old", {A: _item(b"foreign", OTHER)})
    _pair(root / "app-b", "empty", {})
    (root / "app-b" / "ignored.bin").write_bytes(b"not a foz")


def _rewrite_manifest(pack: pathlib.Path, mutate, payload=False) -> None:
    with tarfile.open(pack, "r:") as tf:
        files = {ti.name: tf.extractfile(ti).read() for ti in tf.getmembers() if ti.isfile()}
    manifest = json.loads(files["manifest.json"])
    if payload:
        mutate(manifest, files)
    else:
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
        m1 = foz_bake.bake(cache, p1, uuid=UUID)
        m2 = foz_bake.bake(cache, p2, uuid=UUID)
        assert m1 == m2 and m1["schema"] == 2
        assert p1.read_bytes() == p2.read_bytes(), "bake must be deterministic"
        assert p1.stat().st_mode & 0o777 == 0o444, "the pack must be read-only"
        assert [p["name"] for p in m1["payloads"]] == ["shared.foz", "shared_idx.foz"]
        assert m1["system_foz"] == foz_bake.SYSTEM_FOZ
        assert m1["system_foz_dir"] == foz_bake.SYSTEM_FOZ_DIR
        assert m1["payloads"][0]["source"] == "merged/shared.foz"
        assert m1["payloads"][1]["source"] == "merged/shared_idx.foz"
        assert len(m1["entries"]) == 4 and m1["keys"] == 3, "only complete, current pairs count"
        selected = root / "selected.fozpack"
        subprocess.run([sys.executable, str(REPO / "flmh"), "foz", "bake", "--uuid", UUID, "--cache", str(cache),
                        "--out", str(selected), "--pattern", "shared*.foz"], check=True)
        assert len(foz_bake.verify(selected, uuid=UUID)["entries"]) == 2
        back = foz_bake.verify(p1, uuid=UUID)
        assert {p["name"] for p in back["payloads"]} == {"shared.foz", "shared_idx.foz"}
        assert not list(root.glob("one.fozpack.*.tmp")), "no temporary file may survive a successful bake"
        plan = foz_bake.plan(p1, uuid=UUID)
        assert foz_bake.SYSTEM_FOZ in plan and "tmutil localsnapshot" in plan
        assert "shared_idx.foz" in plan and "chmod 444" in plan
        assert "tmutil listlocalsnapshots" in plan and "renamex_np" in plan
        subprocess.run(["bash", "-n"], input=plan, text=True, check=True)
    return "PASS: FOZ bake is deterministic, read-only, carries shared.foz + shared_idx.foz and plans a snapshot-first install"


def test_tamper_is_rejected() -> str:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        cache = root / "cache"
        _cache(cache)
        pack = root / "shared.fozpack"
        foz_bake.bake(cache, pack, uuid=UUID)
        pack.chmod(0o644)
        with tarfile.open(pack, "r:") as tf:
            idx = tf.getmember("shared_idx.foz").offset_data + 1
        raw = bytearray(pack.read_bytes())
        assert idx > 0
        raw[idx] ^= 0xFF
        pack.write_bytes(raw)
        try:
            foz_bake.verify(pack, uuid=UUID)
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
        foz_bake.bake(cache, pack, uuid=UUID)

        _rewrite_manifest(pack, lambda m: m.update(system_foz="/tmp/evil.foz"))
        try:
            foz_bake.verify(pack, uuid=UUID)
        except foz_bake.FozError as exc:
            assert "system_foz" in str(exc)
        else:
            raise AssertionError("system_foz outside " + foz_bake.SYSTEM_FOZ_DIR + " must be rejected")

        foz_bake.bake(cache, pack, uuid=UUID)
        _rewrite_manifest(pack, lambda m: m.update(payloads="not-a-list"))
        try:
            foz_bake.verify(pack, uuid=UUID)
        except foz_bake.FozError as exc:
            assert "payloads" in str(exc)
        else:
            raise AssertionError("a malformed payloads field must be rejected")

        # Invalid JSON must become FozError, never a traceback.
        foz_bake.bake(cache, pack, uuid=UUID)
        pack.chmod(0o644)
        with tarfile.open(pack, "w", format=tarfile.USTAR_FORMAT) as tf:
            data = b"{not json"
            ti = tarfile.TarInfo("manifest.json"); ti.size = len(data); ti.mode = 0o444
            tf.addfile(ti, io.BytesIO(data))
        try:
            foz_bake.verify(pack, uuid=UUID)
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
        foz_bake.bake(cache, pack, uuid=UUID)
        plan = foz_bake.plan(pack, uuid=UUID)
        assert "'%s'" % pack.resolve() in plan, "the pack path must be shlex-quoted in the install plan"
        assert "tar -xOf %s" % ("'%s'" % pack.resolve()) in plan
    return "PASS: FOZ install plan shell-quotes paths with spaces"


def _reject(call, reason, error=foz_bake.FozError):
    try:
        call()
    except error as exc:
        assert reason in str(exc), exc
    else:
        raise AssertionError(f"expected {reason}")


def test_pack_limits() -> str:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        cache, pack = root / "cache", root / "small.fozpack"
        groups = [{A: _item(b"a")}, {B: _item(b"b")}]
        for i, group in enumerate(groups):
            _pair(cache, str(i), group)
        merged_size = sum(map(len, foz_bake.encode_pair({**groups[0], **groups[1]})))
        with mock.patch.object(foz_bake, "MAX_DB", merged_size - 1):
            _reject(lambda: foz_bake._merge(groups), "MAX_DB", ValueError)

        foz_bake.bake(cache, pack, uuid=UUID)
        with tarfile.open(pack, "r:") as tf:
            sizes = [member.size for member in tf]
        # Each member fits separately. Only the total or member count exceeds the limit.
        out = root / "rejected.fozpack"
        for key, limit, reason in (("MAX_DB", sum(sizes) - 1, "MAX_DB"),
                                   ("MAX_MEMBERS", len(sizes) - 1, "members")):
            with mock.patch.object(foz_bake, key, limit):
                _reject(lambda: foz_bake.bake(cache, out, uuid=UUID), reason, ValueError)
                assert not out.exists()
                _reject(lambda: foz_bake._read_pack(pack), reason, ValueError)
    return "PASS: FOZ merge, bake and read enforce cumulative byte and member limits"


def test_loose_collection_stops_at_limit() -> str:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        loose = root / "mesa_shader_cache" / "ab"
        loose.mkdir(parents=True)
        names = [digit * 62 for digit in "123"]
        blob = _item(b"loose")
        for name in names:
            (loose / name).write_bytes(blob)
        first = {("ab" + names[0][:38]).encode(): blob}
        limit = sum(map(len, foz_bake.encode_pair(first)))
        target = foz_bake._target(UUID, "anv_7d55")
        with mock.patch.object(foz_bake, "MAX_DB", limit), \
                mock.patch.object(foz_bake, "_read", wraps=foz_bake._read) as read, \
                mock.patch.object(foz_bake.os, "fdopen", wraps=foz_bake.os.fdopen) as body:
            _reject(lambda: list(foz_bake.collect(root, "*.foz", target)), "MAX_DB", ValueError)
            assert [call.args[1] for call in read.call_args_list] == names[:2]
            body.assert_called_once()  # Only the first body fits. The second needs a header probe only.
    return "PASS: loose collection rejects the second item before reading its body or visiting the third"


def test_bad_records_with_valid_sha256() -> str:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        _cache(root / "cache")
        pack = root / "shared.fozpack"
        foz_bake.bake(root / "cache", pack, uuid=UUID)
        _reject(lambda: foz_bake.verify(pack, uuid=OTHER), "UUID")
        _reject(lambda: foz_bake.verify(pack, uuid=UUID, device="anv_1234"), "device")
        original = pack.read_bytes()

        def corrupt(name, change, reason):
            pack.chmod(0o644)
            pack.write_bytes(original)

            def edit(m, files):
                data = bytearray(files[name])
                change(data)
                files[name] = bytes(data)
                entry = next(p for p in m["payloads"] if p["name"] == name)
                entry.update(size=len(data), sha256=hashlib.sha256(data).hexdigest())

            _rewrite_manifest(pack, edit, payload=True)
            _reject(lambda: foz_bake.verify(pack, uuid=UUID), reason)

        def flip(pos):
            return lambda b: b.__setitem__(pos, b[pos] ^ 1)

        def replace_first(blob):
            def change(b):
                assert len(blob) == struct.unpack_from("<I", b, 56)[0]
                b[72:72+len(blob)] = blob
                struct.pack_into("<I", b, 64, ~zlib.crc32(blob) & 0xffffffff)
            return change

        data, idx = foz_bake.PAYLOAD_NAMES
        corrupt(data, flip(15), "Fossilize")
        corrupt(idx, flip(0), "Fossilize")
        corrupt(data, flip(60), "data header")
        corrupt(idx, flip(60), "index header")
        corrupt(data, flip(64), "FOZ CRC")
        corrupt(data, replace_first(_item(b"shader A", OTHER)), "UUID")
        corrupt(data, replace_first(_item(b"shader A", device="anv_1234")), "device")
        blob = bytearray(_item(b"shader A"))
        blob[56] ^= 1
        corrupt(data, replace_first(blob), "inner CRC")
        corrupt(idx, flip(16), "index key")
        corrupt(idx, flip(79), "offset")
        corrupt(idx, lambda b: b.__setitem__(slice(136, 144), b[72:80]), "offset")
        corrupt(idx, lambda b: b.pop(), "truncated index")
        corrupt(idx, lambda b: b.__delitem__(slice(-64, None)), "unindexed")
        corrupt(data, lambda b: b.pop(), "data header")
    return "PASS: rehashed corrupt records, UUID/device, both CRCs, headers, keys and offsets rejected"


def test_roots_and_pairing() -> str:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        cache, pack = root / "cache", root / "out.fozpack"
        _cache(cache)
        a, b = cache / "app-a", cache / "app-b"
        m = foz_bake.bake([a, b, a], pack, uuid=UUID)
        assert m["keys"] == 3 and len(m["entries"]) == 4
        before = pack.read_bytes()
        foz_bake.bake([b, a], pack, uuid=UUID)
        assert pack.read_bytes() == before
        (a / "shared_idx.foz").write_bytes((b / "foz_cache_idx.foz").read_bytes())
        _reject(lambda: foz_bake.bake(a, pack, uuid=UUID), "no matching")
        assert pack.read_bytes() == before
        (a / "shared_idx.foz").unlink()
        (b / "shared_idx.foz").write_bytes((b / "foz_cache_idx.foz").read_bytes())
        (a / "shared_idx.foz").symlink_to(b / "shared_idx.foz")
        (a / "linked").symlink_to(b, target_is_directory=True)
        _reject(lambda: foz_bake.bake(a, pack, uuid=UUID), "no matching")
        (a / "shared_idx.foz").unlink()
        assert foz_bake.bake(cache, pack, uuid=UUID)["keys"] == 2
        _pair(a, "local", {A: _item(b"A"), B: _item(b"B", OTHER)})
        _reject(lambda: foz_bake.bake(a, pack, uuid=UUID), "no matching")
        bad_crc = a / "local.foz"
        data = bytearray(bad_crc.read_bytes())
        data[64] ^= 1
        bad_crc.write_bytes(data)
        _reject(lambda: foz_bake.bake(a, pack, uuid=UUID), "no matching")
        loose = root / "mesa_shader_cache" / "ab"
        loose.mkdir(parents=True)
        (loose / ("12" * 31)).write_bytes(_item(b"loose"))
        (loose / ("34" * 31)).write_bytes(_item(b"old", OTHER))
        assert foz_bake.bake([loose.parent, b], pack, uuid=UUID)["keys"] == 3
        assert foz_bake.verify(pack, uuid=UUID)["keys"] == 3
    return "PASS: independent roots, default names, dedup, wrong pairs, symlinks, foreign and loose items"


def test_schema_and_cli() -> str:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        _cache(root / "cache")
        pack = root / "shared.fozpack"
        foz_bake.bake(root / "cache", pack, uuid=UUID)
        _rewrite_manifest(pack, lambda m: m.update(schema=1))
        assert foz_bake.verify(pack, uuid=UUID)["keys"] == 3
        _reject(lambda: foz_bake.verify(pack, uuid=OTHER), "UUID")
        for action in ("verify", "plan"):
            cli = [sys.executable, str(REPO / "flmh"), "foz", action, str(pack)]
            subprocess.run(cli + ["--uuid", UUID], check=True, capture_output=True)
            missing = subprocess.run(cli, capture_output=True, text=True)
            assert missing.returncode == 2 and "--uuid" in missing.stderr
        _rewrite_manifest(pack, lambda m: m.pop("uuid"))
        _reject(lambda: foz_bake.verify(pack, uuid=UUID), "rebake")
        for schema in (True, 2.0, 3):
            _rewrite_manifest(pack, lambda m: m.update(schema=schema, uuid=UUID))
            _reject(lambda: foz_bake.verify(pack, uuid=UUID), "schema")
    return "PASS: schema 2, verified Wave 2 preview packs, legacy rejection and CLI UUID"


def main() -> int:
    print(test_bake_verify_two_payloads_and_determinism())
    print(test_tamper_is_rejected())
    print(test_manifest_shape_and_path_are_strict())
    print(test_plan_quotes_paths())
    print(test_pack_limits())
    print(test_loose_collection_stops_at_limit())
    print(test_bad_records_with_valid_sha256())
    print(test_roots_and_pairing())
    print(test_schema_and_cli())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
