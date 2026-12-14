#!/usr/bin/env python3
"""Offline Mesa FOZ system shader-cache packer.

Collects read-only `*.foz` database files from a Mesa disk cache and packs the two files XeMTLDriver actually reads
(`shared.foz` and `shared_idx.foz`) plus their cache objects into one deterministic `.fozpack`.  Verification is strict:
manifest shape, allowed install directory, SHA-256 sizes and archive paths are all checked before a plan is printed.

  python3 subsystems/graphics-metal/foz_bake.py bake --cache DIR --out shared.fozpack
  python3 subsystems/graphics-metal/foz_bake.py verify shared.fozpack
  python3 subsystems/graphics-metal/foz_bake.py plan shared.fozpack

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
import sys
import tarfile
import tempfile

SYSTEM_FOZ_DIR = "/Library/GPUBundles/xemtl/mesa-ro"
SYSTEM_FOZ = SYSTEM_FOZ_DIR + "/shared.foz"
PAYLOAD_NAMES = ("shared.foz", "shared_idx.foz")
PACK_SCHEMA = 1
MANIFEST = "manifest.json"
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")


class FozError(RuntimeError):
    pass


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _safe_rel(rel: str) -> str:
    if not rel or rel.startswith("/") or "\\" in rel:
        raise FozError(f"unsafe archive path: {rel!r}")
    parts = pathlib.PurePosixPath(rel).parts
    if any(p in ("", ".", "..") for p in parts):
        raise FozError(f"unsafe archive path: {rel!r}")
    return rel


def _allowed_system_foz(path: str) -> bool:
    if not isinstance(path, str) or not path.startswith(SYSTEM_FOZ_DIR + "/"):
        return False
    name = pathlib.PurePosixPath(path).name
    return name in PAYLOAD_NAMES and pathlib.PurePosixPath(path).parent.as_posix() == SYSTEM_FOZ_DIR


def collect(cache_dir: pathlib.Path, pattern: str = "*.foz") -> list[dict]:
    cache_dir = cache_dir.resolve()
    if not cache_dir.is_dir():
        raise FozError(f"cache directory not found: {cache_dir}")
    out = []
    for p in sorted(cache_dir.rglob(pattern)):
        if p.is_symlink() or not p.is_file():
            continue
        rel = _safe_rel(p.relative_to(cache_dir).as_posix())
        data = p.read_bytes()
        if not data:
            continue
        out.append({"path": rel, "size": len(data), "sha256": _digest(data), "data": data})
    if not out:
        raise FozError(f"no {pattern} cache objects under {cache_dir}")
    return out


def _payloads(entries: list[dict]) -> list[dict]:
    out = []
    for name in PAYLOAD_NAMES:
        named = [e for e in entries if pathlib.PurePosixPath(e["path"]).name == name]
        if not named:
            continue
        chosen = sorted(named, key=lambda e: (-e["size"], e["path"]))[0]
        out.append({"name": name, "source": chosen["path"], "size": chosen["size"],
                    "sha256": chosen["sha256"], "data": chosen["data"]})
    if not out:
        # No canonical Mesa names: keep the pack useful for a lab by using the largest object as shared.foz.
        chosen = sorted(entries, key=lambda e: (-e["size"], e["path"]))[0]
        out.append({"name": "shared.foz", "source": chosen["path"], "size": chosen["size"],
                    "sha256": chosen["sha256"], "data": chosen["data"]})
    return out


def _tarinfo(name: str, size: int, mode: int) -> tarfile.TarInfo:
    ti = tarfile.TarInfo(name)
    ti.size = size
    ti.mode = mode
    ti.mtime = 0
    ti.uid = ti.gid = 0
    ti.uname = ti.gname = ""
    ti.type = tarfile.REGTYPE
    return ti


def bake(cache_dir: pathlib.Path, out: pathlib.Path, pattern: str = "*.foz") -> dict:
    entries = collect(cache_dir, pattern)
    payloads = _payloads(entries)
    manifest = {
        "schema": PACK_SCHEMA,
        "system_foz": SYSTEM_FOZ,
        "system_foz_dir": SYSTEM_FOZ_DIR,
        "payloads": [{k: p[k] for k in ("name", "source", "size", "sha256")} for p in payloads],
        "entries": [{k: e[k] for k in ("path", "size", "sha256")} for e in entries],
    }
    mbytes = json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8") + b"\n"
    out = out.resolve()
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
    if m.get("schema") != PACK_SCHEMA:
        raise _manifest_error(f"schema must be {PACK_SCHEMA}")
    if not _allowed_system_foz(m.get("system_foz")):
        raise _manifest_error(f"system_foz must be under {SYSTEM_FOZ_DIR}/ and named one of {PAYLOAD_NAMES}")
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
        if not isinstance(source, str) or not source:
            raise _manifest_error(f"payload {name} has no source")
        _safe_rel(source)
        if not isinstance(p.get("size"), int) or p["size"] < 0:
            raise _manifest_error(f"payload {name} has an invalid size")
        if not isinstance(p.get("sha256"), str) or not _SHA_RE.match(p["sha256"]):
            raise _manifest_error(f"payload {name} has an invalid sha256")
    entries = m.get("entries")
    if not isinstance(entries, list):
        raise _manifest_error("entries must be a list")
    for e in entries:
        if not isinstance(e, dict):
            raise _manifest_error("each entry must be an object")
        _safe_rel(e.get("path", ""))
        if not isinstance(e.get("size"), int) or e["size"] < 0:
            raise _manifest_error(f"entry {e.get('path')!r} has an invalid size")
        if not isinstance(e.get("sha256"), str) or not _SHA_RE.match(e["sha256"]):
            raise _manifest_error(f"entry {e.get('path')!r} has an invalid sha256")
    return m


def _read_pack(pack: pathlib.Path) -> tuple[dict, dict[str, bytes]]:
    pack = pack.resolve()
    if not pack.is_file():
        raise FozError(f"pack not found: {pack}")
    files: dict[str, bytes] = {}
    try:
        with tarfile.open(pack, "r:") as tf:
            for ti in tf.getmembers():
                if not ti.isfile():
                    raise FozError(f"pack member is not a regular file: {ti.name}")
                _safe_rel(ti.name)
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
    return manifest, files


def verify(pack: pathlib.Path) -> dict:
    manifest, _ = _read_pack(pack)
    return manifest


def plan(pack: pathlib.Path) -> str:
    manifest = verify(pack)
    qpack = shlex.quote(str(pack.resolve()))
    system_foz = manifest["system_foz"]
    lines = [
        f"pack: {qpack}",
        f"install directory: {SYSTEM_FOZ_DIR}",
        f"shared.foz target: {system_foz}",
        "install (manual, snapshot first):",
        "  tmutil localsnapshot /",
        f"  mkdir -p {shlex.quote(SYSTEM_FOZ_DIR)}",
    ]
    for p in manifest["payloads"]:
        target = SYSTEM_FOZ_DIR + "/" + p["name"]
        lines.append(f"  tar -xOf {qpack} {shlex.quote(p['name'])} | sudo tee {shlex.quote(target)} >/dev/null")
        lines.append(f"  sudo chmod 444 {shlex.quote(target)}")
        lines.append(f"  # {p['name']}: sha256 {p['sha256']} ({p['size']} bytes) from {p['source']}")
    lines.append("rollback: restore the previous read-only FOZ files from the snapshot or remove them")
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("bake")
    b.add_argument("--cache", type=pathlib.Path, required=True)
    b.add_argument("--out", type=pathlib.Path, required=True)
    b.add_argument("--pattern", default="*.foz")
    v = sub.add_parser("verify")
    v.add_argument("pack", type=pathlib.Path)
    p = sub.add_parser("plan")
    p.add_argument("pack", type=pathlib.Path)
    args = ap.parse_args(argv)
    try:
        if args.cmd == "bake":
            manifest = bake(args.cache, args.out, args.pattern)
            print(f"PASS: baked {args.out} ({len(manifest['payloads'])} payload(s), {len(manifest['entries'])} cache object(s))")
            return 0
        if args.cmd == "verify":
            manifest = verify(args.pack)
            print(f"PASS: {args.pack} ({len(manifest['payloads'])} payload(s), {len(manifest['entries'])} cache object(s), sha256 verified)")
            return 0
        print(plan(args.pack))
        return 0
    except FozError as exc:
        print(f"foz_bake: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
