#!/usr/bin/env python3
"""Read-only static preflight integrity checker for experimental EFI and golden backup trees."""
from __future__ import annotations

import argparse
import errno
import hashlib
import os
import pathlib
import plistlib
import re
import stat
import sys
from typing import BinaryIO, Optional, Union

PE_MAGIC = b"MZ"
MAX_BYTES = 16 * 1024 * 1024
DRIVE_RE = re.compile(r"^[A-Za-z]:")
SUM_RE = re.compile(r"^([0-9a-fA-F]{64})[ \t]+(.+)$")
CRITICAL_EFI = (("EFI/BOOT/BOOTx64.efi", "bootx64"), ("EFI/OC/OpenCore.efi", "opencore"))
FORBIDDEN_EXACT = frozenset({"/", "/volumes", "/private", "/private/var", "/var", "/tmp", "/private/tmp"})
FORBIDDEN_PREFIXES = (
    "/system", "/library", "/dev", "/etc", "/private/etc", "/usr", "/bin", "/sbin", "/var/db", "/private/var/db",
    "/var/root", "/private/var/root", "/volumes/oc_esp", "/volumes/efi", "/volumes/macintosh hd",
    "/volumes/preboot", "/volumes/recovery", "/volumes/vm", "/volumes/update",
)
SCOPE_MSG = "static layout + MZ magic coarse check + backup EFI/SHA256SUMS match only; does not replace ocvalidate or real-hardware verification"
LIMITS_MSG = "bootability=not-verified installed_efi_match=not-verified physical_independence=not-verified apfs_snapshot=not-verified deploy_auth=not-granted"


class PreflightError(Exception):
    pass


def _check(cond: bool, code: str) -> None:
    if not cond:
        raise PreflightError(code)


def _within(child: pathlib.Path, parent: pathlib.Path) -> bool:
    if child == parent or parent in child.parents:
        return True
    for cand in (child, *child.parents):
        try:
            if os.path.samefile(cand, parent):
                return True
        except (OSError, ValueError):
            continue
    return False


def _is_forbidden(raw: pathlib.Path, resolved: Optional[pathlib.Path] = None) -> bool:
    for cand in [pathlib.Path(os.path.abspath(str(raw)))] + ([resolved] if resolved else []):
        low = str(cand).lower()
        has_win = any(a.lower() == "efi" and b.lower() == "microsoft" for a, b in zip(cand.parts, cand.parts[1:]))
        if low in FORBIDDEN_EXACT or has_win or any(low == p or low.startswith(p + "/") for p in FORBIDDEN_PREFIXES):
            return True
    return False


def _parse_rel(val: object, unsafe_code: str, *, allow_backslash: bool = False, invalid_code: Optional[str] = None) -> str:
    if not isinstance(val, str) or not val:
        raise PreflightError(invalid_code or unsafe_code)
    bad = any(ord(c) < 0x20 or ord(c) == 0x7F for c in val) or val.startswith(("/", "\\")) or bool(DRIVE_RE.match(val)) or (not allow_backslash and "\\" in val)
    norm = val.replace("\\", "/") if allow_backslash else val
    _check(not bad and not any(s in ("", ".", "..") or DRIVE_RE.match(s) for s in norm.split("/")), unsafe_code)
    return norm


def _lstat_mode(path: pathlib.Path, scope: str, label: str) -> int:
    try:
        return os.lstat(path).st_mode
    except FileNotFoundError as exc:
        raise PreflightError(f"{scope}.missing:{label}") from exc


def _validate_root(raw_arg: Union[os.PathLike, str], scope: str) -> pathlib.Path:
    raw_str = os.fspath(raw_arg) if isinstance(raw_arg, (str, os.PathLike)) else ""
    _check(isinstance(raw_str, str) and bool(raw_str) and not DRIVE_RE.match(raw_str) and not any(ord(c) < 0x20 or ord(c) == 0x7F for c in raw_str), f"{scope}.invalid_root")
    raw = pathlib.Path(raw_str)
    _check(not _is_forbidden(raw), f"{scope}.forbidden_system_path")
    try:
        mode = _lstat_mode(raw, scope, "root")
        _check(not stat.S_ISLNK(mode), f"{scope}.symlink_rejected")
        _check(stat.S_ISDIR(mode), f"{scope}.not_directory")
        resolved = raw.resolve(strict=True)
    except RuntimeError as exc:
        raise PreflightError(f"{scope}.symlink_rejected") from exc
    except ValueError as exc:
        raise PreflightError(f"{scope}.invalid_root") from exc
    except FileNotFoundError as exc:
        raise PreflightError(f"{scope}.missing:root") from exc
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise PreflightError(f"{scope}.symlink_rejected") from exc
        raise
    _check(not _is_forbidden(raw, resolved), f"{scope}.forbidden_system_path")
    return resolved


def _safe_child(root: pathlib.Path, rel: str, scope: str, label: str, *, want_dir: bool = False) -> pathlib.Path:
    cur = root
    try:
        for seg in _parse_rel(rel, f"{scope}.unsafe_path:{label}").split("/"):
            cur = cur / seg
            try:
                _check(not stat.S_ISLNK(os.lstat(cur).st_mode), f"{scope}.symlink_rejected:{label}")
            except FileNotFoundError:
                continue
        if want_dir:
            _check(stat.S_ISDIR(_lstat_mode(cur, scope, label)), f"{scope}.not_dir:{label}")
        resolved = cur.resolve(strict=want_dir)
    except RuntimeError as exc:
        raise PreflightError(f"{scope}.symlink_rejected:{label}") from exc
    except ValueError as exc:
        raise PreflightError(f"{scope}.unsafe_path:{label}") from exc
    except FileNotFoundError as exc:
        raise PreflightError(f"{scope}.missing:{label}") from exc
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise PreflightError(f"{scope}.symlink_rejected:{label}") from exc
        raise
    _check(_within(resolved, root), f"{scope}.unsafe_path:{label}")
    return resolved if want_dir else cur


def _open_regular(path: pathlib.Path, scope: str, label: str) -> BinaryIO:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError as exc:
        raise PreflightError(f"{scope}.missing:{label}") from exc
    except OSError as exc:
        raise PreflightError(f"{scope}.{'symlink_rejected' if exc.errno == errno.ELOOP else 'unreadable'}:{label}") from exc
    try:
        _check(stat.S_ISREG(os.fstat(fd).st_mode), f"{scope}.not_file:{label}")
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def _read_checked(root: pathlib.Path, rel: str, scope: str, label: str, *, limit: Optional[int] = None, non_empty: bool = False, check_pe: bool = False) -> bytes:
    with _open_regular(_safe_child(root, rel, scope, label), scope, label) as fh:
        data = fh.read(limit if limit is not None else MAX_BYTES + 1)
    _check(limit is not None or len(data) <= MAX_BYTES, f"{scope}.unreadable:{label}")
    _check(not non_empty or bool(data), f"{scope}.empty_file:{label}")
    _check(not check_pe or data == PE_MAGIC, f"{scope}.invalid_pe:{label}")
    return data


def _check_efi(root: pathlib.Path, scope: str) -> dict[str, int]:
    for rel, label in CRITICAL_EFI:
        _read_checked(root, rel, scope, label, limit=2, non_empty=True, check_pe=True)
    raw_cfg = _read_checked(root, "EFI/OC/config.plist", scope, "config_plist", non_empty=True)
    try:
        cfg = plistlib.loads(raw_cfg)
    except Exception as exc:
        raise PreflightError(f"{scope}.invalid_plist") from exc
    _check(isinstance(cfg, dict) and bool(cfg), f"{scope}.empty_config")
    nvram, acpi, uefi, kernel = cfg.get("NVRAM"), cfg.get("ACPI"), cfg.get("UEFI"), cfg.get("Kernel")
    _check(isinstance(nvram, dict) and nvram.get("WriteFlash") is False, f"{scope}.writeflash_not_false")
    _check(all(isinstance(s, dict) and isinstance(s.get(k), list)
               for s, k in ((acpi, "Add"), (uefi, "Drivers"), (kernel, "Add"))), f"{scope}.empty_or_invalid_config")
    def rel(val: object, label: str) -> str:
        return _parse_rel(val, f"{scope}.unsafe_path:{label}", allow_backslash=True, invalid_code=f"{scope}.invalid_entry:{label}")
    counts = {"acpi": 0, "drivers": 0, "kexts": 0}
    for key, items, sub, label, is_pe in (("acpi", acpi["Add"], "EFI/OC/ACPI", "acpi", False), ("drivers", uefi["Drivers"], "EFI/OC/Drivers", "driver", True)):
        for item in items:
            _check(isinstance(item, dict) and isinstance(item.get("Enabled"), bool), f"{scope}.invalid_entry:{label}")
            if item["Enabled"]:
                counts[key] += 1
                _read_checked(root, f"{sub}/{rel(item.get('Path'), label)}", scope, label, limit=2 if is_pe else 1, non_empty=True, check_pe=is_pe)
    for item in kernel["Add"]:
        _check(isinstance(item, dict) and isinstance(item.get("Enabled"), bool), f"{scope}.invalid_entry:kext")
        if item["Enabled"]:
            counts["kexts"] += 1
            bdir = _safe_child(root, f"EFI/OC/Kexts/{rel(item.get('BundlePath'), 'kext_bundle')}", scope, "kext_bundle", want_dir=True)
            _read_checked(bdir, rel(item.get("PlistPath"), "kext_plist"), scope, "kext_plist", limit=1, non_empty=True)
            ep = item.get("ExecutablePath")
            _check(isinstance(ep, str), f"{scope}.invalid_entry:kext_executable")
            if ep:
                _read_checked(bdir, rel(ep, "kext_executable"), scope, "kext_executable", limit=1, non_empty=True)
    _check(sum(counts.values()) > 0, f"{scope}.empty_config")
    return counts


def _check_backup(backup: pathlib.Path, target: Optional[pathlib.Path]) -> int:
    _check(target is None or not (_within(backup, target) or _within(target, backup)), "backup.overlaps_target")
    efi_dir = _safe_child(backup, "EFI", "backup", "efi_dir", want_dir=True)
    try:
        lines = _read_checked(backup, "SHA256SUMS", "backup", "sha256sums").decode("utf-8").splitlines()
    except UnicodeDecodeError as exc:
        raise PreflightError("backup.invalid_sha256sums") from exc
    efi_sums: dict[str, str] = {}
    seen_low: set[str] = set()
    for line in (ln for ln in lines if ln.strip()):
        m = SUM_RE.match(line)
        if not m:
            raise PreflightError("backup.malformed_sha256sums")
        rel = _parse_rel(m.group(2), "backup.unsafe_checksum_path")
        segs = rel.split("/")
        _check(not any(a.lower() == "efi" and b.lower() == "microsoft" for a, b in zip(segs, segs[1:])), "backup.windows_efi_present")
        if segs[0] != "EFI":
            _check(segs[0].lower() != "efi", "backup.unsafe_checksum_path")
            continue
        _check(rel.lower() not in seen_low, "backup.duplicate_checksum_entry")
        seen_low.add(rel.lower())
        efi_sums[rel] = m.group(1).lower()
    _check(bool(efi_sums), "backup.empty_efi_checksums")
    for rel, label in (*CRITICAL_EFI, ("EFI/OC/config.plist", "config_plist")):
        _check(rel.lower() in seen_low, f"backup.missing_checksum:{label}")
    def walk_err(_exc: OSError) -> None:
        raise PreflightError("backup.unreadable_dir")
    seen: set[str] = set()
    for dp, dns, fns in os.walk(efi_dir, topdown=True, followlinks=False, onerror=walk_err):
        dp_path = pathlib.Path(dp)
        for name, is_dir in [(d, True) for d in sorted(dns)] + [(f, False) for f in sorted(fns)]:
            _check(not (dp_path == efi_dir and name.lower() == "microsoft"), "backup.windows_efi_present")
            fp = dp_path / name
            mode = _lstat_mode(fp, "backup", "efi_dir" if is_dir else "efi_file")
            _check(not stat.S_ISLNK(mode), "backup.symlink_rejected")
            if not is_dir:
                _check(stat.S_ISREG(mode), "backup.non_regular_file")
                rel = fp.relative_to(backup).as_posix()
                _check(rel in efi_sums, "backup.unlisted_efi_file")
                h = hashlib.sha256()
                with _open_regular(fp, "backup", "sealed_file") as fh:
                    for chunk in iter(lambda: fh.read(1 << 20), b""):
                        h.update(chunk)
                _check(h.hexdigest() == efi_sums[rel], "backup.hash_mismatch")
                seen.add(rel)
    _check(len(seen) == len(efi_sums), "backup.missing_sealed_file")
    _check_efi(backup, "backup")
    return len(efi_sums)


def run_preflight(target: Union[os.PathLike, str], backup: Optional[Union[os.PathLike, str]] = None) -> dict:
    counts = {"acpi": 0, "drivers": 0, "kexts": 0, "backup_efi_files": 0}
    t_root, t_err, b_err = None, None, None
    try:
        t_root = _validate_root(target, "target")
        counts.update(_check_efi(t_root, "target"))
    except (PreflightError, OSError, RuntimeError, ValueError) as exc:
        t_err = str(exc) if isinstance(exc, PreflightError) else "target.unreadable"
    if backup is not None:
        try:
            counts["backup_efi_files"] = _check_backup(_validate_root(backup, "backup"), t_root)
        except (PreflightError, OSError, RuntimeError, ValueError) as exc:
            b_err = str(exc) if isinstance(exc, PreflightError) else "backup.unreadable"
    errors = [e for e in (t_err, b_err) if e is not None]
    return {"ok": not errors, "target_ok": t_err is None,
            "backup_status": "unverified" if backup is None else ("verified" if b_err is None else "fail"),
            "counts": counts, "errors": errors, "scope": SCOPE_MSG, "limits": LIMITS_MSG}


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Read-only static preflight check for experimental EFI trees.")
    ap.add_argument("--target", required=True, help="Staging directory containing EFI/")
    ap.add_argument("--backup", default=None, help="Optional seal-golden.sh backup directory (EFI/ + SHA256SUMS)")
    res = run_preflight(**vars(ap.parse_args(argv)))
    stream, c = (sys.stdout if res["ok"] else sys.stderr), res["counts"]
    print(f"{'PASS' if res['ok'] else 'FAIL'}: preflight static integrity check (target={'ok' if res['target_ok'] else 'fail'}, backup={res['backup_status']})", file=stream)
    if not res["ok"]:
        print(f"reasons: {', '.join(res['errors'])}", file=stream)
    print(f"counts: acpi={c['acpi']} drivers={c['drivers']} kexts={c['kexts']} backup_efi_files={c['backup_efi_files']}\nscope: {res['scope']}\nlimits: {res['limits']}", file=stream)
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
