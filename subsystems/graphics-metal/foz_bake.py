#!/usr/bin/env python3
"""Offline Mesa FOZ system shader-cache packer.

Collects read-only `*.foz` database files from a Mesa disk cache (for example
`~/Library/Caches/mesa_shader_cache_sf` or the sandboxed per-app caches), packs them into one deterministic
`.fozpack` and verifies the result.  The pack carries a `shared.foz` payload plus every collected object in a
hash-checked manifest; installation is a separate, explicit plan (this tool never writes outside `--out`).

  python3 subsystems/graphics-metal/foz_bake.py bake --cache DIR --out shared.fozpack
  python3 subsystems/graphics-metal/foz_bake.py verify shared.fozpack
  python3 subsystems/graphics-metal/foz_bake.py plan shared.fozpack
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import pathlib
import stat
import sys
import tarfile

SYSTEM_FOZ = "/Library/GPUBundles/xemtl/mesa-ro/shared.foz"
PACK_SCHEMA = 1
MANIFEST = "manifest.json"
PAYLOAD = "shared.foz"


class FozError(RuntimeError):
    pass


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def collect(cache_dir: pathlib.Path, pattern: str = "*.foz") -> list[dict]:
    cache_dir = cache_dir.resolve()
    if not cache_dir.is_dir():
        raise FozError(f"cache directory not found: {cache_dir}")
    out = []
    for p in sorted(cache_dir.rglob(pattern)):
        if p.is_symlink() or not p.is_file():
            continue
        rel = p.relative_to(cache_dir).as_posix()
        if rel.startswith("../"):
            raise FozError(f"cache entry escapes the cache directory: {p}")
        data = p.read_bytes()
        if not data:
            continue
        out.append({"path": rel, "size": len(data), "sha256": _digest(data), "data": data})
    if not out:
        raise FozError(f"no {pattern} cache objects under {cache_dir}")
    return out


def _payload(entries: list[dict]) -> dict:
    named = [e for e in entries if e["path"].endswith("/shared.foz") or e["path"] == "shared.foz"]
    pool = named or entries
    return sorted(pool, key=lambda e: (-e["size"], e["path"]))[0]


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
    payload = _payload(entries)
    manifest = {
        "schema": PACK_SCHEMA,
        "system_foz": SYSTEM_FOZ,
        "payload": {"path": PAYLOAD, "source": payload["path"], "size": payload["size"], "sha256": payload["sha256"]},
        "entries": [{k: e[k] for k in ("path", "size", "sha256")} for e in entries],
    }
    mbytes = json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8") + b"\n"
    out = out.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(out.suffix + ".tmp")
    with tarfile.open(tmp, "w", format=tarfile.USTAR_FORMAT) as tf:
        tf.addfile(_tarinfo(MANIFEST, len(mbytes), 0o444), io.BytesIO(mbytes))
        tf.addfile(_tarinfo(PAYLOAD, len(payload["data"]), 0o444), io.BytesIO(payload["data"]))
        for e in entries:
            name = "cache/" + e["path"]
            tf.addfile(_tarinfo(name, len(e["data"]), 0o444), io.BytesIO(e["data"]))
    os.replace(tmp, out)
    out.chmod(0o444)
    return manifest


def _read_pack(pack: pathlib.Path) -> tuple[dict, bytes, dict[str, bytes]]:
    pack = pack.resolve()
    if not pack.is_file():
        raise FozError(f"pack not found: {pack}")
    files: dict[str, bytes] = {}
    with tarfile.open(pack, "r:") as tf:
        for ti in tf.getmembers():
            if not ti.isfile():
                raise FozError(f"pack member is not a regular file: {ti.name}")
            if ti.name.startswith("/") or ".." in pathlib.PurePosixPath(ti.name).parts:
                raise FozError(f"pack member escapes the archive: {ti.name}")
            fh = tf.extractfile(ti)
            if fh is None:
                raise FozError(f"unreadable pack member: {ti.name}")
            files[ti.name] = fh.read()
    if MANIFEST not in files or PAYLOAD not in files:
        raise FozError(f"pack must contain {MANIFEST} and {PAYLOAD}")
    try:
        manifest = json.loads(files[MANIFEST].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FozError(f"invalid manifest: {exc}") from exc
    payload = files[PAYLOAD]
    want = manifest.get("payload", {})
    if len(payload) != want.get("size") or _digest(payload) != want.get("sha256"):
        raise FozError("shared.foz payload hash/size mismatch")
    for e in manifest.get("entries", []):
        blob = files.get("cache/" + e.get("path", ""))
        if blob is None:
            raise FozError(f"missing cache entry in pack: {e.get('path')}")
        if len(blob) != e.get("size") or _digest(blob) != e.get("sha256"):
            raise FozError(f"cache entry hash/size mismatch: {e.get('path')}")
    return manifest, payload, files


def verify(pack: pathlib.Path) -> dict:
    manifest, _, _ = _read_pack(pack)
    return manifest


def plan(pack: pathlib.Path) -> str:
    manifest = verify(pack)
    return "\n".join([
        f"pack: {pack.resolve()}",
        f"payload: {manifest['payload']['source']} ({manifest['payload']['size']} bytes, sha256 {manifest['payload']['sha256']})",
        f"install target: {manifest.get('system_foz', SYSTEM_FOZ)}",
        "install (manual, snapshot first):",
        "  tmutil localsnapshot /",
        f"  sudo install -m 444 -o root -g wheel <extracted shared.foz> {manifest.get('system_foz', SYSTEM_FOZ)}",
        "rollback: remove the file or restore the previous read-only copy from the snapshot",
    ])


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
            print(f"PASS: baked {args.out} ({manifest['payload']['size']} byte payload, {len(manifest['entries'])} cache object(s))")
            return 0
        if args.cmd == "verify":
            manifest = verify(args.pack)
            print(f"PASS: {args.pack} ({len(manifest['entries'])} cache object(s), sha256 verified)")
            return 0
        print(plan(args.pack))
        return 0
    except FozError as exc:
        print(f"foz_bake: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
