#!/usr/bin/env python3
"""OC-GOLDEN rescue-slot toolchain: seal, verify, stage and picker policy.

A golden rescue tree is `EFI/OC-GOLDEN/{OpenCore.efi,OC/config.plist,SHA256SUMS}`.  The repo only ships the
template and checksums are generated on the target; the real OpenCore.efi is never committed.  All commands
refuse the repository reference config and the internal OC_ESP, and every mutating command has --dry-run.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import plistlib
import shutil
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
GOLDEN = "EFI/OC-GOLDEN"
REFERENCE_CONFIG = ROOT / "efi" / "reference" / "OC" / "config.plist"
MACHO_MAGICS = (b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xca\xfe\xba\xbe")
UEFI_PE_MAGIC = b"MZ"
FORBIDDEN_TARGETS = ("/Volumes/OC_ESP", "/System", "/Library", "/usr", "/bin", "/sbin", "/etc", str(ROOT))


class GoldenError(RuntimeError):
    pass


def _sha(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _root(target: pathlib.Path) -> pathlib.Path:
    return _guard_target(target) / GOLDEN


def _atomic_write(path: pathlib.Path, data: bytes, mode: int | None = None) -> None:
    fd = tempfile.NamedTemporaryFile(prefix="." + path.name + ".", suffix=".tmp", dir=str(path.parent), delete=False)
    tmp = pathlib.Path(fd.name)
    try:
        with fd:
            fd.write(data)
            fd.flush()
            os.fsync(fd.fileno())
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _guard_target(target: pathlib.Path) -> pathlib.Path:
    t = target.resolve()
    s = str(t)
    for bad in FORBIDDEN_TARGETS:
        if s == bad or (bad != "/" and s.startswith(bad + "/")):
            raise GoldenError(f"refusing protected target path: {s}")
    return t


def seal(target: pathlib.Path, dry: bool = False) -> list[str]:
    root = _root(target)
    if not (root / "OpenCore.efi").is_file() or not (root / "OC" / "config.plist").is_file():
        raise GoldenError(f"{root} is not a golden tree (OpenCore.efi + OC/config.plist required)")
    lines = []
    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.name == "SHA256SUMS" or p.is_symlink():
            continue
        rel = p.relative_to(root).as_posix()
        if rel.startswith(".."):
            raise GoldenError(f"golden file escapes the tree: {rel}")
        lines.append(f"{_sha(p)}  {rel}")
    if dry:
        print(f"DRY-RUN: would seal {root} ({len(lines)} files)")
        for line in lines:
            print("  " + line)
        return lines
    _atomic_write(root / "SHA256SUMS", ("\n".join(lines) + "\n").encode("utf-8"), 0o444)
    return lines


def verify(target: pathlib.Path) -> dict:
    root = _root(target)
    for name in ("OpenCore.efi", "OC/config.plist", "SHA256SUMS"):
        if not (root / name).is_file():
            raise GoldenError(f"golden tree lacks {name}: {root}")
    hdr = (root / "OpenCore.efi").read_bytes()[:4]
    if hdr[:2] != UEFI_PE_MAGIC and hdr not in MACHO_MAGICS:
        raise GoldenError("OpenCore.efi is not a PE32+ UEFI or Mach-O/FAT binary")
    try:
        cfg = plistlib.loads((root / "OC" / "config.plist").read_bytes())
    except (plistlib.InvalidFileException, ValueError) as exc:
        raise GoldenError(f"OC/config.plist is not a valid plist: {exc}") from exc
    if not isinstance(cfg, dict):
        raise GoldenError("OC/config.plist must be a dictionary")
    sums = {}
    for line in (root / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        parts = line.split(None, 1)
        if len(parts) != 2 or len(parts[0]) != 64:
            raise GoldenError(f"malformed SHA256SUMS line: {line!r}")
        rel = parts[1].strip()
        if rel.startswith("/") or ".." in pathlib.PurePosixPath(rel).parts:
            raise GoldenError(f"unsafe path in SHA256SUMS: {rel!r}")
        sums[rel] = parts[0]
    for rel, want in sums.items():
        p = root / rel
        if not p.is_file():
            raise GoldenError(f"sealed file missing: {rel}")
        got = _sha(p)
        if got != want:
            raise GoldenError(f"checksum mismatch: {rel} ({got[:12]} != {want[:12]})")
    extra = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()} - set(sums) - {"SHA256SUMS"}
    if extra:
        raise GoldenError("unsealed file(s) in golden tree: " + ", ".join(sorted(extra)))
    return {"root": str(root), "files": len(sums), "opencore_sha256": _sha(root / "OpenCore.efi"),
            "show_picker": _show_picker(cfg), "timeout": cfg.get("Misc", {}).get("Boot", {}).get("Timeout")}


def _show_picker(cfg: dict) -> bool | None:
    return cfg.get("Misc", {}).get("Boot", {}).get("ShowPicker")


def _golden_source(source: pathlib.Path) -> tuple[pathlib.Path, bool]:
    """Locate a golden tree (`OpenCore.efi` + `OC/config.plist`) or sealed `EFI/OC` tree."""
    src = source.resolve()
    for candidate in (src, src / "OC-GOLDEN", src / "EFI" / "OC-GOLDEN"):
        if (candidate / "OpenCore.efi").is_file() and (candidate / "OC" / "config.plist").is_file():
            return candidate, False
    for candidate in (src, src / "EFI"):
        oc = candidate / "OC"
        if (oc / "OpenCore.efi").is_file() and (oc / "config.plist").is_file():
            return oc, True
    raise GoldenError(f"source has no OpenCore.efi + OC/config.plist: {src}")


def _ignore_golden_backups(_dir: str, names: list[str]) -> set[str]:
    return {n for n in names if n.endswith(".bak") or n.endswith("-backup") or n == "Kexts-backup" or n.startswith("._")}


def stage(source: pathlib.Path, target: pathlib.Path, dry: bool = False) -> pathlib.Path:
    src, is_oc_dir = _golden_source(source)
    dst = _guard_target(target) / GOLDEN
    if dry:
        print(f"DRY-RUN: copy {src} -> {dst}")
        return dst
    if dst.exists():
        shutil.rmtree(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if is_oc_dir:
        (dst / "OC").parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src, dst / "OC", ignore=_ignore_golden_backups, dirs_exist_ok=True)
        shutil.copyfile(src / "OpenCore.efi", dst / "OpenCore.efi")
    else:
        shutil.copytree(src, dst, ignore=_ignore_golden_backups, dirs_exist_ok=True)
    return dst


def picker(config: pathlib.Path, show: bool, timeout: int | None = None, dry: bool = False) -> dict:
    cfg_path = _guard_target(config)
    if cfg_path == REFERENCE_CONFIG.resolve() or ROOT in cfg_path.parents:
        raise GoldenError("refusing to edit the repository reference config; target an external OC config")
    if not cfg_path.is_file():
        raise GoldenError(f"config not found: {cfg_path}")
    cfg = plistlib.loads(cfg_path.read_bytes())
    boot = cfg.setdefault("Misc", {}).setdefault("Boot", {})
    if dry:
        print(f"DRY-RUN: {cfg_path}: ShowPicker={show}" + (f", Timeout={timeout}" if timeout is not None else ""))
        return boot
    boot["ShowPicker"] = bool(show)
    if timeout is not None:
        boot["Timeout"] = int(timeout)
    _atomic_write(cfg_path, plistlib.dumps(cfg))
    return boot


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("verify")
    v.add_argument("--target", type=pathlib.Path, required=True)
    v.add_argument("--json", action="store_true")
    s = sub.add_parser("seal")
    s.add_argument("--target", type=pathlib.Path, required=True)
    s.add_argument("--dry-run", action="store_true")
    st = sub.add_parser("stage")
    st.add_argument("--source", type=pathlib.Path, required=True)
    st.add_argument("--target", type=pathlib.Path, required=True)
    st.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("picker")
    p.add_argument("--config", type=pathlib.Path, required=True)
    p.add_argument("--show-picker", choices=("true", "false"), required=True)
    p.add_argument("--timeout", type=int)
    p.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "verify":
            info = verify(args.target)
            print(json.dumps(info, indent=2, sort_keys=True) if args.json else f"PASS: golden tree verified ({info['files']} files, ShowPicker={info['show_picker']})")
            return 0
        if args.cmd == "seal":
            lines = seal(args.target, dry=args.dry_run)
            print(f"{'DRY-RUN' if args.dry_run else 'PASS'}: {'would seal' if args.dry_run else 'sealed'} {args.target / GOLDEN} ({len(lines)} files)")
            return 0
        if args.cmd == "stage":
            dst = stage(args.source, args.target, dry=args.dry_run)
            print(f"{'DRY-RUN' if args.dry_run else 'PASS'}: staged golden tree -> {dst}")
            return 0
        picker(args.config, args.show_picker == "true", args.timeout, dry=args.dry_run)
        print(f"{'DRY-RUN' if args.dry_run else 'PASS'}: ShowPicker={args.show_picker}")
        return 0
    except GoldenError as exc:
        print(f"oc_golden: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
