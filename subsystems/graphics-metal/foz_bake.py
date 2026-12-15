#!/usr/bin/env python3
"""Offline Mesa FOZ system shader-cache packer.

Repeat --cache for Mesa single-file and multi-file cache roots. Only validated
ANV items for --uuid and --device can enter the deterministic shared pair.
The archive retains anonymous source pairs for independent reconstruction.
A custom --pattern selects FOZ data names only. Use the Vulkan pipelineCacheUUID.

  python3 subsystems/graphics-metal/foz_bake.py bake --uuid UUID --cache DIR --out shared.fozpack
  python3 subsystems/graphics-metal/foz_bake.py verify --uuid UUID shared.fozpack
  python3 subsystems/graphics-metal/foz_bake.py plan --uuid UUID shared.fozpack

This tool never writes outside `--out`; installation is printed as an explicit snapshot-first plan.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import pathlib
import re
import shlex
import stat
import struct
import sys
import tarfile
import tempfile
import zlib

SYSTEM_FOZ_DIR = "/Library/GPUBundles/xemtl/mesa-ro"
SYSTEM_FOZ = SYSTEM_FOZ_DIR + "/shared.foz"
PAYLOAD_NAMES = ("shared.foz", "shared_idx.foz")
# v1 originally packaged opaque files. The W2 preview also used v1, but
# included target identity and paired records. Only that verifiable subset
# is readable, with exactly the same identity, CRC and merge checks as v2.
PACK_SCHEMA = 2
MANIFEST = "manifest.json"
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")


class FozError(RuntimeError):
    pass


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _safe_rel(rel: str) -> str:
    if not isinstance(rel, str) or not rel or rel.startswith("/") or "\\" in rel:
        raise FozError(f"unsafe archive path: {rel!r}")
    parts = pathlib.PurePosixPath(rel).parts
    if any(p in ("", ".", "..") for p in parts):
        raise FozError(f"unsafe archive path: {rel!r}")
    return rel


# Mesa Fossilize v6. The offset addresses the data header *after* the hex key.
MAGIC = b"\x81FOSSILIZEDB\0\0\0\x06"
HEADER = struct.Struct("<IIII")
INDEX = struct.Struct("<40sIIIIQ")
KEY = re.compile(rb"[0-9a-f]{40}")
MAX_SHADER = 64 << 20
MAX_DB = 512 << 20
MAX_MEMBERS = 4096


def _check_limits(size, members=0):
    if size > MAX_DB:
        raise ValueError(f"FOZ data exceeds MAX_DB ({MAX_DB} bytes)")
    if members > MAX_MEMBERS:
        raise ValueError(f"FOZ pack exceeds {MAX_MEMBERS} members")


def _crc(data: bytes) -> int:
    return zlib.crc32(data) ^ 0xffffffff


def _target(uuid: str, device: str) -> bytes:
    if not re.fullmatch("[0-9a-f]{32}", uuid) or not re.fullmatch("anv_[0-9a-f]{4}", device):
        raise FozError("expected a 32-digit lowercase UUID and anv_XXXX device")
    return b"\x01" + uuid.encode() + b"\0" + device.encode() + b"\0\x08"


def _item(blob: bytes, target: bytes) -> None:
    # version, UUID, GPU, pointer size, compiler flags, metadata type, CRC, size
    if not blob.startswith(target):
        raise FozError("ANV UUID/device/header mismatch")
    if len(blob) <= 64:
        raise FozError("truncated ANV item")
    kind, crc, size = struct.unpack_from("<III", blob, 52)
    if kind != 0 or not 0 < size <= MAX_SHADER:
        raise FozError("invalid ANV metadata or size")
    if _crc(blob[64:]) != crc:
        raise FozError("inner CRC mismatch")
    stream = zlib.decompressobj()
    try:
        raw = stream.decompress(blob[64:], size + 1)
    except zlib.error as exc:
        raise FozError("invalid compressed shader") from exc
    if len(raw) != size or not stream.eof or stream.unused_data:
        raise FozError("shader size or stream mismatch")


def parse_pair(data: bytes, index: bytes, target: bytes) -> dict[bytes, bytes]:
    if not data.startswith(MAGIC) or not index.startswith(MAGIC):
        raise FozError("invalid Fossilize header")
    if (len(index) - len(MAGIC)) % INDEX.size:
        raise FozError("truncated index")
    pos = len(MAGIC)
    records = {}
    for key, length, fmt, crc, size, offset in INDEX.iter_unpack(memoryview(index)[pos:]):
        if (length, fmt, crc, size) != (8, 1, 0, 8):
            raise FozError("invalid index header")
        if offset != pos + 40 or offset + HEADER.size > len(data):
            raise FozError("invalid index offset")
        if not KEY.fullmatch(key) or data[pos:offset] != key or key in records:
            raise FozError("invalid, duplicate or mismatched index key")
        length, fmt, crc, size = HEADER.unpack_from(data, offset)
        pos = offset + HEADER.size + length
        if fmt != 1 or length != size or pos > len(data) or not length:
            raise FozError("invalid data header or size")
        blob = data[offset + HEADER.size:pos]
        if _crc(blob) != crc:
            raise FozError("FOZ CRC mismatch")
        _item(blob, target)
        records[key] = blob
    if pos != len(data):
        raise FozError("unindexed data")
    return records


def encode_pair(records: dict[bytes, bytes]) -> tuple[bytes, bytes]:
    data, index = bytearray(MAGIC), bytearray(MAGIC)
    prefixes = set()
    for key, blob in sorted(records.items()):
        # Mesa's FOZ table can address just one entry per 64-bit prefix.
        if key[:16] in prefixes:
            raise FozError("colliding FOZ lookup keys")
        prefixes.add(key[:16])
        data.extend(key)
        index.extend(INDEX.pack(key, 8, 1, 0, 8, len(data)))
        data.extend(HEADER.pack(len(blob), 1, _crc(blob), len(blob)))
        data.extend(blob)
    return bytes(data), bytes(index)


def _read(directory: int, name: str, *, used=0, target=None, offset=0) -> bytes:
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise FozError("not a regular cache file")
        if used + st.st_size > MAX_DB:
            # Skip foreign caches without allocating the oversized body.
            if target is not None and os.pread(fd, len(target), offset) != target:
                return b""
            _check_limits(used + st.st_size)
        with os.fdopen(fd, "rb", closefd=False) as f:
            data = f.read(st.st_size)
        if len(data) != st.st_size or os.fstat(fd).st_mtime_ns != st.st_mtime_ns:
            raise FozError("cache changed during read")
        return data
    finally:
        os.close(fd)


def collect(roots, pattern: str, target: bytes):
    """Yield only whole, validated pairs. Multi-file Mesa keys use the first 20 bytes in FOZ."""
    if isinstance(roots, pathlib.Path):
        roots = [roots]
    size = 0
    for root in sorted(set(roots)):
        loose = {}
        if root.is_symlink() or not root.is_dir():
            raise FozError(f"invalid cache root: {root}")
        for folder, dirs, names, fd in os.fwalk(root, follow_symlinks=False,
                                                onerror=lambda e: print(e, file=sys.stderr)):
            dirs.sort()
            path = pathlib.Path(folder)
            files = set(names)
            for name in sorted(names):
                try:
                    if name.endswith(".foz") and not name.endswith("_idx.foz") and (path / name).match(pattern):
                        idx = name[:-4] + "_idx.foz"
                        if idx not in files:
                            raise FozError("missing same-directory index")
                        first = len(MAGIC) + 40 + HEADER.size
                        data = _read(fd, name, used=size, target=target, offset=first)
                        if not data or (len(data) >= first + len(target) and not data.startswith(target, first)):
                            continue  # foreign database, never transplant its UUID
                        index = _read(fd, idx, used=size + len(data))
                        records = parse_pair(data, index, target)
                        if records:
                            size += len(data) + len(index)
                            yield path / name, records
                    elif (pattern == "*.foz" and path.parent.name == "mesa_shader_cache"
                          and re.fullmatch("[0-9a-f]{2}", path.name)
                          and re.fullmatch("[0-9a-f]{62}", name)):
                        key = (path.name + name)[:40].encode()
                        group = loose.get(path.parent, {})
                        previous = group.get(key)
                        used = size if group else size + 2 * len(MAGIC)
                        if previous is None:
                            used += len(key) + HEADER.size + INDEX.size
                        else:
                            used -= len(previous)
                        blob = _read(fd, name, used=used, target=target)
                        if blob.startswith(target):
                            _item(blob, target)
                            if previous is None or blob < previous:
                                _check_limits(used + len(blob))
                                loose.setdefault(path.parent, group)[key] = blob
                                size = used + len(blob)
                except (OSError, FozError) as exc:
                    print(f"skipping {path / name}: {exc}", file=sys.stderr)
        for source, group in loose.items():
            yield source / "multi-file", group


def _merge(groups):
    records = {}
    flags = set()
    size = 2 * len(MAGIC)
    for group in groups:
        for key, blob in group.items():
            flags.add(blob[44:52])
            # Equal keys can have byte-different serializations. Break ties
            # independently of directory order and keep a complete original item.
            previous = records.get(key)
            if previous is not None:
                if previous <= blob:
                    continue
                size -= len(previous)
            else:
                size += len(key) + HEADER.size + INDEX.size
            size += len(blob)
            _check_limits(size)
            records[key] = blob
    if len(flags) > 1:
        raise FozError("mixed ANV compiler flags")
    if not records:
        raise FozError("no matching valid cache records")
    return records


def _tarinfo(name: str, size: int, mode: int) -> tarfile.TarInfo:
    ti = tarfile.TarInfo(name)
    ti.size = size
    ti.mode = mode
    ti.mtime = 0
    ti.uid = ti.gid = 0
    ti.uname = ti.gname = ""
    ti.type = tarfile.REGTYPE
    return ti


def bake(cache_dir, out: pathlib.Path, pattern: str = "*.foz", *,
         uuid: str, device: str = "anv_7d55") -> dict:
    target = _target(uuid, device)
    sources = {}
    for source, group in collect(cache_dir, pattern, target):
        _check_limits(0, 3 + 2 * (len(sources) + 1))
        sources[source] = group
    records = _merge(sources.values())
    payloads, entries = [], []
    for name, data in zip(PAYLOAD_NAMES, encode_pair(records)):
        payloads.append({"name": name, "source": "merged/" + name, "size": len(data),
                         "sha256": _digest(data), "data": data})
    # Stable anonymous paths keep local container names out of the archive.
    for i, group in enumerate(sorted(encode_pair(g) for g in sources.values())):
        for name, data in zip(PAYLOAD_NAMES, group):
            entries.append({"path": f"{i:04d}/{name}", "size": len(data),
                            "sha256": _digest(data), "data": data})
    manifest = {
        "uuid": uuid, "device": device, "keys": len(records),
        "schema": PACK_SCHEMA,
        "system_foz": SYSTEM_FOZ,
        "system_foz_dir": SYSTEM_FOZ_DIR,
        "payloads": [{k: p[k] for k in ("name", "source", "size", "sha256")} for p in payloads],
        "entries": [{k: e[k] for k in ("path", "size", "sha256")} for e in entries],
    }
    mbytes = json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8") + b"\n"
    _check_limits(len(mbytes) + sum(p["size"] for p in payloads + entries),
                  1 + len(payloads) + len(entries))
    if out.is_symlink() or out.suffix != ".fozpack":
        raise FozError("unsafe output path")
    out = out.absolute()
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=out.name + ".", suffix=".tmp", dir=str(out.parent))
    tmp = pathlib.Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            with tarfile.open(fileobj=fh, mode="w", format=tarfile.USTAR_FORMAT) as tf:
                tf.addfile(_tarinfo(MANIFEST, len(mbytes), 0o444), io.BytesIO(mbytes))
                for p in payloads:
                    tf.addfile(_tarinfo(p["name"], len(p["data"]), 0o444), io.BytesIO(p["data"]))
                for e in entries:
                    name = "cache/" + e["path"]
                    tf.addfile(_tarinfo(name, len(e["data"]), 0o444), io.BytesIO(e["data"]))
            os.fchmod(fh.fileno(), 0o444)   # read-only before the atomic replace
        verify(tmp, uuid=uuid, device=device)
        os.replace(tmp, out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return manifest


def _manifest_error(msg: str) -> FozError:
    return FozError(f"invalid manifest: {msg}")


def _validate_manifest(m: object) -> dict:
    if not isinstance(m, dict):
        raise _manifest_error("top level must be an object")
    schema = m.get("schema")
    if type(schema) is not int or schema not in (1, PACK_SCHEMA):
        raise _manifest_error(f"unsupported schema {schema!r}")
    if not {"uuid", "device", "keys"} <= m.keys():
        raise _manifest_error("missing ANV identity or key count, rebake legacy pack with --uuid")
    if m.get("system_foz") != SYSTEM_FOZ:
        raise _manifest_error(f"system_foz must be {SYSTEM_FOZ}")
    if m.get("system_foz_dir") != SYSTEM_FOZ_DIR:
        raise _manifest_error(f"system_foz_dir must be {SYSTEM_FOZ_DIR}")
    payloads = m.get("payloads")
    if not isinstance(payloads, list) or not payloads:
        raise _manifest_error("payloads must be a non-empty list")
    seen = set()
    for p in payloads:
        if not isinstance(p, dict):
            raise _manifest_error("each payload must be an object")
        name, source = p.get("name"), p.get("source")
        if name not in PAYLOAD_NAMES:
            raise _manifest_error(f"payload name {name!r} is not one of {PAYLOAD_NAMES}")
        if name in seen:
            raise _manifest_error(f"duplicate payload {name}")
        seen.add(name)
        if source != "merged/" + name:
            raise _manifest_error(f"payload {name} has an invalid source")
        if type(p.get("size")) is not int or p["size"] <= 0:
            raise _manifest_error(f"payload {name} has an invalid size")
        if not isinstance(p.get("sha256"), str) or not _SHA_RE.match(p["sha256"]):
            raise _manifest_error(f"payload {name} has an invalid sha256")
    if seen != set(PAYLOAD_NAMES):
        raise _manifest_error("both payloads required")
    entries = m.get("entries")
    if not isinstance(entries, list) or not entries or len(entries) % 2:
        raise _manifest_error("entries must be a list")
    for i, e in enumerate(entries):
        if not isinstance(e, dict):
            raise _manifest_error("each entry must be an object")
        if e.get("path") != f"{i//2:04d}/{PAYLOAD_NAMES[i%2]}":
            raise _manifest_error("invalid cache pair path")
        if type(e.get("size")) is not int or e["size"] <= 0:
            raise _manifest_error(f"entry {e.get('path')!r} has an invalid size")
        if not isinstance(e.get("sha256"), str) or not _SHA_RE.match(e["sha256"]):
            raise _manifest_error(f"entry {e.get('path')!r} has an invalid sha256")
    return m


def _read_pack(pack: pathlib.Path) -> tuple[dict, dict[str, bytes]]:
    pack = pack.resolve()
    if not pack.is_file():
        raise FozError(f"pack not found: {pack}")
    files: dict[str, bytes] = {}
    size = 0
    try:
        with tarfile.open(pack, "r:") as tf:
            for ti in tf:
                if not ti.isfile():
                    raise FozError(f"pack member is not a regular file: {ti.name}")
                _safe_rel(ti.name)
                if ti.name in files or not 0 < ti.size <= MAX_DB or ti.issparse():
                    raise FozError("duplicate or invalid archive member")
                size += ti.size
                _check_limits(size, len(files) + 1)
                fh = tf.extractfile(ti)
                if fh is None:
                    raise FozError(f"unreadable pack member: {ti.name}")
                files[ti.name] = fh.read()
    except (tarfile.TarError, OSError) as exc:
        raise FozError(f"cannot read pack: {exc}") from exc
    if MANIFEST not in files:
        raise FozError(f"pack has no {MANIFEST}")
    try:
        raw = json.loads(files[MANIFEST].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _manifest_error(str(exc)) from exc
    manifest = _validate_manifest(raw)
    for p in manifest["payloads"]:
        blob = files.get(p["name"])
        if blob is None:
            raise FozError(f"missing payload in pack: {p['name']}")
        if len(blob) != p["size"] or _digest(blob) != p["sha256"]:
            raise FozError(f"payload hash/size mismatch: {p['name']}")
    for e in manifest["entries"]:
        blob = files.get("cache/" + e["path"])
        if blob is None:
            raise FozError(f"missing cache entry in pack: {e['path']}")
        if len(blob) != e["size"] or _digest(blob) != e["sha256"]:
            raise FozError(f"cache entry hash/size mismatch: {e['path']}")
    if len(files) != 3 + len(manifest["entries"]):
        raise FozError("unexpected archive members")
    return manifest, files


def verify(pack: pathlib.Path, *, uuid: str, device: str = "anv_7d55") -> dict:
    target = _target(uuid, device)
    manifest, files = _read_pack(pack)
    if manifest.get("uuid") != uuid or manifest.get("device") != device:
        raise FozError("manifest UUID/device mismatch")
    data, index = (files[n] for n in PAYLOAD_NAMES)
    records = parse_pair(data, index, target)
    if not records or type(manifest.get("keys")) is not int or manifest["keys"] != len(records):
        raise FozError("invalid key count")
    entries = manifest["entries"]
    groups = (parse_pair(files["cache/" + a["path"]], files["cache/" + b["path"]], target)
              for a, b in zip(entries[::2], entries[1::2]))
    if encode_pair(_merge(groups)) != (data, index):
        raise FozError("merged pair does not match cache sources")
    return manifest


def plan(pack: pathlib.Path, *, uuid: str, device: str = "anv_7d55") -> str:
    """Print only. Stage both files before replacing the existing directory."""
    manifest = verify(pack, uuid=uuid, device=device)
    qpack = shlex.quote(str(pack.resolve()))
    lines = [
        "#!/bin/bash",
        "set -euo pipefail",
        f"# {SYSTEM_FOZ} and shared_idx.foz for {device} / {uuid}",
        f"dest={shlex.quote(SYSTEM_FOZ_DIR)}",
        '[[ -d "$dest" && ! -L "$dest" ]]',
        '[[ "$(ls -A "$dest")" == "$(printf "%s\\n" shared.foz shared_idx.foz)" ]]',
        'before=$(tmutil listlocalsnapshots /)',
        'tmutil localsnapshot /',
        'after=$(tmutil listlocalsnapshots /)',
        r"""comm -13 <(echo "$before" | sort) <(echo "$after" | sort) | grep -E '^com\.apple\.TimeMachine\.[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9]{6}\.local$'""",
        'next=$(sudo -n mktemp -d "$dest.next.XXXXXXXX")',
        'sudo -n chmod 755 "$next"',
    ]
    for p in manifest["payloads"]:
        name = p["name"]
        lines.extend([
            f'  tar -xOf {qpack} {name} | sudo -n tee "$next/{name}" >/dev/null',
            f'  sudo -n chmod 444 "$next/{name}"',
            f'  echo "{p["sha256"]}  $next/{name}" | shasum -a 256 -c -',
        ])
    # macOS RENAME_SWAP keeps the old directory available for rollback.
    lines.extend([
        'echo "Rollback directory after swap: $next"',
        """sudo -n /usr/bin/python3 -I -S -B -c '
import ctypes, os, sys
swap = ctypes.CDLL(None, use_errno=True).renamex_np
if swap(os.fsencode(sys.argv[1]), os.fsencode(sys.argv[2]), 2):
    raise OSError(ctypes.get_errno(), "directory swap failed")
' "$dest" "$next" """.rstrip(),
    ])
    for p in manifest["payloads"]:
        lines.append(f'echo "{p["sha256"]}  $dest/{p["name"]}" | shasum -a 256 -c -')
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("bake")
    b.add_argument("--cache", action="append", type=pathlib.Path, required=True)
    b.add_argument("--out", type=pathlib.Path, required=True)
    b.add_argument("--pattern", default="*.foz")
    v = sub.add_parser("verify")
    v.add_argument("pack", type=pathlib.Path)
    p = sub.add_parser("plan")
    p.add_argument("pack", type=pathlib.Path)
    for parser in (b, v, p):
        parser.add_argument("--uuid", required=True, help="ANV pipelineCacheUUID in lowercase hex")
        parser.add_argument("--device", default="anv_7d55")
    args = ap.parse_args(argv)
    target = dict(uuid=args.uuid, device=args.device)
    try:
        if args.cmd == "bake":
            manifest = bake(args.cache, args.out, args.pattern, **target)
            print(f"PASS: baked {args.out} ({len(manifest['payloads'])} payload(s), {len(manifest['entries'])} cache object(s))")
            return 0
        if args.cmd == "verify":
            manifest = verify(args.pack, **target)
            print(f"PASS: {args.pack} ({len(manifest['payloads'])} payload(s), {len(manifest['entries'])} cache object(s), sha256 verified, {manifest['keys']} keys, CRC/UUID/index verified)")
            return 0
        print(plan(args.pack, **target))
        return 0
    except (FozError, OSError, ValueError) as exc:
        print(f"foz_bake: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
