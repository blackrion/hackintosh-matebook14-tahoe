#!/usr/bin/env python3
"""Unit tests for platform/tools/preflight.py (positive, negative, path, privacy, read-only)."""
from __future__ import annotations

import contextlib
import hashlib
import io
import os
import pathlib
import plistlib
import subprocess
import sys
import tempfile
from typing import Callable, Optional

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import _paths  # noqa: F401,E402
import preflight  # noqa: E402

PE_BOOT = b"MZ\x90\x00fake-bootx64"
PE_OC = b"MZ\x90\x00fake-opencore"
PE_DRV = b"MZ\x90\x00fake-driver"


def _sha256(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write(path: pathlib.Path, data: bytes) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _make_config(write_flash: bool = False) -> dict:
    return {
        "ACPI": {"Add": [
            {"Enabled": True, "Path": "DSDT-TEST.aml"},
            {"Enabled": False, "Path": "Disabled-Missing.aml"},
        ]},
        "UEFI": {"Drivers": [
            {"Enabled": True, "Path": "OpenRuntime.efi"},
            {"Enabled": False, "Path": "Disabled-Missing.efi"},
        ]},
        "Kernel": {"Add": [
            {"Enabled": True, "BundlePath": "Lilu.kext", "PlistPath": "Contents/Info.plist", "ExecutablePath": "Contents/MacOS/Lilu"},
            {"Enabled": True, "BundlePath": "Codeless.kext", "PlistPath": "Contents/Info.plist", "ExecutablePath": ""},
            {"Enabled": True, "BundlePath": "Parent.kext/Contents/PlugIns/Child.kext", "PlistPath": "Contents/Info.plist", "ExecutablePath": "Contents/MacOS/Child"},
            {"Enabled": False, "BundlePath": "DisabledRollback.kext", "PlistPath": "Contents/Info.plist", "ExecutablePath": "Contents/MacOS/DisabledRollback"},
        ]},
        "NVRAM": {
            "WriteFlash": write_flash,
            "Add": {"7C436110-AB2A-4BBB-A880-FE41995C9F82": {"boot-args": "canary_bootarg=CANARY_BOOTARG_332211"}},
        },
        "PlatformInfo": {"Generic": {
            "SystemSerialNumber": "CANARY_SERIAL_445566",
            "MLB": "CANARY_MLB_778899",
            "SystemUUID": "11111111-2222-3333-4444-555555555555",
            "ROM": b"\x12\x34\x56\x78\x9a\xbc",
        }},
    }


def _make_efi(root: pathlib.Path, cfg: Optional[dict] = None) -> pathlib.Path:
    files = {
        "EFI/BOOT/BOOTx64.efi": PE_BOOT,
        "EFI/OC/OpenCore.efi": PE_OC,
        "EFI/OC/ACPI/DSDT-TEST.aml": b"DSDT\x24\x00\x00\x00",
        "EFI/OC/Drivers/OpenRuntime.efi": PE_DRV,
        "EFI/OC/Kexts/Lilu.kext/Contents/Info.plist": plistlib.dumps({"CFBundleIdentifier": "test.lilu"}),
        "EFI/OC/Kexts/Lilu.kext/Contents/MacOS/Lilu": b"bin-lilu",
        "EFI/OC/Kexts/Codeless.kext/Contents/Info.plist": plistlib.dumps({"CFBundleIdentifier": "test.codeless"}),
        "EFI/OC/Kexts/Parent.kext/Contents/PlugIns/Child.kext/Contents/Info.plist": plistlib.dumps({"CFBundleIdentifier": "test.child"}),
        "EFI/OC/Kexts/Parent.kext/Contents/PlugIns/Child.kext/Contents/MacOS/Child": b"bin-child",
        "EFI/OC/config.plist": plistlib.dumps(_make_config() if cfg is None else cfg),
    }
    for rel, data in files.items():
        _write(root / rel, data)
    return root


def _seal_backup(root: pathlib.Path, extra_lines: Optional[list[str]] = None) -> pathlib.Path:
    rows = [f"{_sha256(p)}  {p.relative_to(root).as_posix()}" for p in sorted((root / "EFI").rglob("*")) if p.is_file() and not p.is_symlink()]
    if extra_lines:
        rows.extend(extra_lines)
    _write(root / "SHA256SUMS", ("\n".join(rows) + "\n").encode("utf-8"))
    return root


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = preflight.main(argv)
    return rc, out.getvalue(), err.getvalue()


def _chmod_tree(root: pathlib.Path, dir_mode: int, file_mode: int) -> None:
    restoring = bool(dir_mode & 0o200)
    if restoring:
        os.chmod(root, dir_mode)
    for dp, dns, fns in os.walk(root, topdown=restoring, followlinks=False):
        dp_path = pathlib.Path(dp)
        items = ([(dp_path / d, dir_mode) for d in dns] if restoring else []) + [(dp_path / f, file_mode) for f in fns]
        if not restoring:
            items += [(dp_path / d, dir_mode) for d in dns]
        for p, mode in items:
            if not p.is_symlink():
                os.chmod(p, mode)
    if not restoring:
        os.chmod(root, dir_mode)


def _snapshot(root: pathlib.Path) -> list[tuple[str, int, str]]:
    return [(p.relative_to(root).as_posix(), p.stat().st_size, _sha256(p)) for p in sorted(root.rglob("*")) if p.is_file() and not p.is_symlink()]


def test_positive_and_cli_smoke() -> None:
    with tempfile.TemporaryDirectory(prefix="preflight-pos-") as td:
        base = pathlib.Path(td)
        target = _make_efi(base / "exp-target")
        rc, out, err = _run_cli(["--target", str(target)])
        assert rc == 0 and err == "", (rc, out, err)
        for token in ("PASS:", "target=ok", "backup=unverified", "acpi=1 drivers=1 kexts=3",
                      "ocvalidate", "real-hardware", "bootability=not-verified", "apfs_snapshot=not-verified", "deploy_auth=not-granted"):
            assert token in out, (token, out)

        backup = _make_efi(base / "golden-backup")
        other_dir = backup / "GPUBundles"
        _write(other_dir / "XeMTLDriver", b"untouched")
        _seal_backup(backup, [f"{'a' * 64}  GPUBundles/XeMTLDriver", f"{'b' * 64}  AuxKC-Kexts/NotPresent.kext/Info.plist"])
        os.chmod(other_dir, 0o000)
        try:
            rc, out, err = _run_cli(["--target", str(target), "--backup", str(backup)])
            assert rc == 0 and err == "" and "PASS:" in out and "backup=verified" in out, (rc, out, err)
            proc = subprocess.run([sys.executable, str(REPO / "platform/tools/preflight.py"), "--target", str(target), "--backup", str(backup)],
                                  cwd=REPO, capture_output=True, text=True)
            assert proc.returncode == 0 and "backup=verified" in proc.stdout, (proc.returncode, proc.stdout, proc.stderr)
        finally:
            os.chmod(other_dir, 0o700)


def test_target_validation() -> None:
    with tempfile.TemporaryDirectory(prefix="preflight-neg-") as td:
        base = pathlib.Path(td)
        file_cases: tuple[tuple[str, str, Optional[bytes], str], ...] = (
            ("miss-boot", "EFI/BOOT/BOOTx64.efi", None, "target.missing:bootx64"),
            ("miss-oc", "EFI/OC/OpenCore.efi", None, "target.missing:opencore"),
            ("empty-boot", "EFI/BOOT/BOOTx64.efi", b"", "target.empty_file:bootx64"),
            ("empty-oc", "EFI/OC/OpenCore.efi", b"", "target.empty_file:opencore"),
            ("empty-plist", "EFI/OC/config.plist", b"", "target.empty_file:config_plist"),
            ("empty-acpi", "EFI/OC/ACPI/DSDT-TEST.aml", b"", "target.empty_file:acpi"),
            ("empty-drv", "EFI/OC/Drivers/OpenRuntime.efi", b"", "target.empty_file:driver"),
            ("empty-kplist", "EFI/OC/Kexts/Codeless.kext/Contents/Info.plist", b"", "target.empty_file:kext_plist"),
            ("empty-kexe", "EFI/OC/Kexts/Lilu.kext/Contents/MacOS/Lilu", b"", "target.empty_file:kext_executable"),
            ("bad-pe-boot", "EFI/BOOT/BOOTx64.efi", b"\x7fELFnot-pe", "target.invalid_pe:bootx64"),
            ("bad-pe-oc", "EFI/OC/OpenCore.efi", b"\x7fELFnot-pe", "target.invalid_pe:opencore"),
            ("bad-pe-drv", "EFI/OC/Drivers/OpenRuntime.efi", b"\x7fELFnot-pe", "target.invalid_pe:driver"),
            ("bad-plist", "EFI/OC/config.plist", b"<plist><dict><key>CANARY_BROKEN_XML_123", "target.invalid_plist"),
            ("miss-acpi", "EFI/OC/ACPI/DSDT-TEST.aml", None, "target.missing:acpi"),
            ("miss-drv", "EFI/OC/Drivers/OpenRuntime.efi", None, "target.missing:driver"),
            ("miss-kplist", "EFI/OC/Kexts/Codeless.kext/Contents/Info.plist", None, "target.missing:kext_plist"),
            ("miss-kexe", "EFI/OC/Kexts/Lilu.kext/Contents/MacOS/Lilu", None, "target.missing:kext_executable"),
        )
        for name, rel, payload, expect in file_cases:
            t = _make_efi(base / name)
            (t / rel).unlink() if payload is None else (t / rel).write_bytes(payload)
            res = preflight.run_preflight(t)
            assert not res["ok"] and res["errors"] == [expect], (name, res["errors"])

        def _mut_cfg(fn: Callable[[dict], None]) -> dict:
            c = _make_config()
            fn(c)
            return c

        cfg_cases = (
            ("empty-dict", {}, "target.empty_config"),
            ("empty-oc", {"ACPI": {"Add": []}, "UEFI": {"Drivers": []}, "Kernel": {"Add": []}, "NVRAM": {"WriteFlash": False}}, "target.empty_config"),
            ("wf-true", _make_config(write_flash=True), "target.writeflash_not_false"),
            ("miss-bundle", _mut_cfg(lambda c: c["Kernel"]["Add"].append({"Enabled": True, "BundlePath": "CanarySecretKext.kext", "PlistPath": "Contents/Info.plist", "ExecutablePath": ""})), "target.missing:kext_bundle"),
            ("bool-acpi", _mut_cfg(lambda c: c["ACPI"]["Add"][0].__setitem__("Enabled", 1)), "target.invalid_entry:acpi"),
            ("bool-drv", _mut_cfg(lambda c: c["UEFI"]["Drivers"][0].__setitem__("Enabled", "true")), "target.invalid_entry:driver"),
            ("bool-kext", _mut_cfg(lambda c: c["Kernel"]["Add"][0].__setitem__("Enabled", 1)), "target.invalid_entry:kext"),
            ("nonstr-exe", _mut_cfg(lambda c: c["Kernel"]["Add"][0].__setitem__("ExecutablePath", 42)), "target.invalid_entry:kext_executable"),
        )
        for name, cfg, expect in cfg_cases:
            res = preflight.run_preflight(_make_efi(base / name, cfg=cfg))
            assert not res["ok"] and res["errors"] == [expect], (name, res["errors"])


def test_backup_integrity() -> None:
    with tempfile.TemporaryDirectory(prefix="preflight-bak-") as td:
        base = pathlib.Path(td)
        target = _make_efi(base / "target")

        overlap = _seal_backup(_make_efi(base / "overlap"))
        nested = _seal_backup(_make_efi(overlap / "nested"))
        outer = _seal_backup(_make_efi(base / "outer"))
        inner = _make_efi(outer / "inner")
        for t_dir, b_dir in ((overlap, overlap), (overlap, nested), (inner, outer)):
            assert preflight.run_preflight(t_dir, b_dir)["errors"] == ["backup.overlaps_target"]

        def _make_bak(name: str, fn: Callable[[pathlib.Path], None]) -> pathlib.Path:
            d = _make_efi(base / name)
            fn(d)
            return d

        bak_cases: tuple[tuple[str, Callable[[pathlib.Path], None], str], ...] = (
            ("nosum", lambda _d: None, "backup.missing:sha256sums"),
            ("badsum", lambda d: _write(d / "SHA256SUMS", b"not-a-valid-sha256-line\n"), "backup.malformed_sha256sums"),
            ("hash", lambda d: (_seal_backup(d), (d / "EFI/OC/ACPI/DSDT-TEST.aml").write_bytes(b"TAMPERED")), "backup.hash_mismatch"),
            ("extra", lambda d: (_seal_backup(d), _write(d / "EFI/OC/canary_secret_unlisted.dat", b"stray")), "backup.unlisted_efi_file"),
            ("miss-sealed", lambda d: (_seal_backup(d), (d / "EFI/OC/ACPI/DSDT-TEST.aml").unlink()), "backup.missing_sealed_file"),
            ("miss-crit", lambda d: ((d / "EFI/BOOT/BOOTx64.efi").unlink(), _seal_backup(d)), "backup.missing_checksum:bootx64"),
            ("reseal-miss-en", lambda d: ((d / "EFI/OC/ACPI/DSDT-TEST.aml").unlink(), _seal_backup(d)), "backup.missing:acpi"),
            ("esc-rel", lambda d: _seal_backup(d, [f"{'c' * 64}  ../outside.txt"]), "backup.unsafe_checksum_path"),
            ("esc-abs", lambda d: _seal_backup(d, [f"{'d' * 64}  /etc/hosts"]), "backup.unsafe_checksum_path"),
        )
        for name, fn, expect in bak_cases:
            res = preflight.run_preflight(target, _make_bak(name, fn))
            assert not res["ok"] and res["errors"] == [expect], (name, res["errors"])

        bak_win = _seal_backup(_make_efi(base / "bak-win"))
        ms_dir = bak_win / "EFI/Microsoft"
        _write(ms_dir / "Boot/bootmgfw.efi", PE_BOOT)
        os.chmod(ms_dir, 0o000)
        try:
            res = preflight.run_preflight(target, bak_win)
            assert not res["ok"] and res["errors"] == ["backup.windows_efi_present"], res["errors"]
        finally:
            os.chmod(ms_dir, 0o700)


def test_paths_symlinks_and_windows_isolation() -> None:
    with tempfile.TemporaryDirectory(prefix="preflight-path-") as td:
        base = pathlib.Path(td)
        for bad in ("/", "/Volumes", "/Volumes/OC_ESP", "/Volumes/EFI", "/System", "/Library", "/etc"):
            res = preflight.run_preflight(bad)
            assert not res["ok"] and res["errors"] == ["target.forbidden_system_path"], (bad, res["errors"])

        real_t, real_b = _make_efi(base / "real-t"), _seal_backup(_make_efi(base / "real-b"))
        (base / "sym-t").symlink_to(real_t)
        (base / "sym-b").symlink_to(real_b)
        assert preflight.run_preflight(base / "sym-t")["errors"] == ["target.symlink_rejected"]
        assert preflight.run_preflight(real_t, base / "sym-b")["errors"] == ["backup.symlink_rejected"]

        t_sym = _make_efi(base / "t-sym")
        (t_sym / "EFI/OC/OpenCore.efi").unlink()
        (t_sym / "EFI/OC/OpenCore.efi").symlink_to(real_t / "EFI/OC/OpenCore.efi")
        assert preflight.run_preflight(t_sym)["errors"] == ["target.symlink_rejected:opencore"]

        b_sym = _make_efi(base / "b-sym")
        (b_sym / "EFI/OC/link.aml").symlink_to(real_t / "EFI/OC/ACPI/DSDT-TEST.aml")
        _seal_backup(b_sym)
        assert preflight.run_preflight(real_t, b_sym)["errors"] == ["backup.symlink_rejected"]

        for label, mut, expect in (
            ("esc-acpi", lambda c: c["ACPI"]["Add"].append({"Enabled": True, "Path": "../OpenCore.efi"}), "target.unsafe_path:acpi"),
            ("esc-drv", lambda c: c["UEFI"]["Drivers"].append({"Enabled": True, "Path": "/etc/hosts"}), "target.unsafe_path:driver"),
            ("esc-kext", lambda c: c["Kernel"]["Add"].append({"Enabled": True, "BundlePath": "../ACPI", "PlistPath": "Contents/Info.plist", "ExecutablePath": ""}), "target.unsafe_path:kext_bundle"),
            ("esc-plist", lambda c: c["Kernel"]["Add"][0].__setitem__("PlistPath", "../../OpenCore.efi"), "target.unsafe_path:kext_plist"),
            ("esc-exe", lambda c: c["Kernel"]["Add"][0].__setitem__("ExecutablePath", "/bin/sh"), "target.unsafe_path:kext_executable"),
        ):
            cfg = _make_config()
            mut(cfg)
            res = preflight.run_preflight(_make_efi(base / label, cfg=cfg))
            assert not res["ok"] and res["errors"] == [expect], (label, res["errors"])

        t_ms = _make_efi(base / "t-ms")
        ms_dir = t_ms / "EFI/Microsoft"
        _write(ms_dir / "Boot/bootmgfw.efi", PE_BOOT)
        os.chmod(ms_dir, 0o000)
        try:
            assert preflight.run_preflight(t_ms)["ok"]
            assert preflight.run_preflight(ms_dir)["errors"] == ["target.forbidden_system_path"]
        finally:
            os.chmod(ms_dir, 0o700)


def test_privacy_and_readonly() -> None:
    with tempfile.TemporaryDirectory(prefix="CANARY_DIR_918273-") as td:
        base = pathlib.Path(td)
        target = _make_efi(base / "CANARY_TARGET_DIR")
        backup = _seal_backup(_make_efi(base / "CANARY_BACKUP_DIR"))
        snap_t, snap_b = _snapshot(target), _snapshot(backup)
        _chmod_tree(target, 0o555, 0o444)
        _chmod_tree(backup, 0o555, 0o444)
        try:
            rc, out, err = _run_cli(["--target", str(target), "--backup", str(backup)])
            assert rc == 0 and err == "" and _snapshot(target) == snap_t and _snapshot(backup) == snap_b
        finally:
            _chmod_tree(target, 0o700, 0o600)
            _chmod_tree(backup, 0o700, 0o600)

        canaries = (
            "CANARY_DIR_918273", "CANARY_TARGET_DIR", "CANARY_BACKUP_DIR",
            "CANARY_SERIAL_445566", "CANARY_MLB_778899", "11111111-2222-3333-4444-555555555555",
            "CANARY_BOOTARG_332211", "CanarySecretKext", "CANARY_BROKEN_XML_123",
            "canary_secret_unlisted", "Traceback", "Exception", "Errno", str(base),
        )
        for c in canaries:
            assert c not in out and c not in err, f"Leaked {c!r} in PASS output"

        bad_t = _make_efi(base / "CANARY_TARGET_DIR_FAIL")
        (bad_t / "EFI/OC/config.plist").write_bytes(b"<plist><key>CANARY_BROKEN_XML_123")
        _write(backup / "EFI/OC/canary_secret_unlisted.dat", b"stray")
        cfg_k = _make_config()
        cfg_k["Kernel"]["Add"].append({"Enabled": True, "BundlePath": "CanarySecretKext.kext", "PlistPath": "Contents/Info.plist", "ExecutablePath": ""})
        bad_k = _make_efi(base / "CANARY_TARGET_KEXT", cfg=cfg_k)
        for argv in (["--target", str(bad_t), "--backup", str(backup)], ["--target", str(bad_k)]):
            rc, out, err = _run_cli(argv)
            assert rc == 1 and out == "", (argv, rc, out, err)
            for c in canaries:
                assert c not in out and c not in err, f"Leaked {c!r} in FAIL output"


def main() -> int:
    for fn in (test_positive_and_cli_smoke, test_target_validation, test_backup_integrity,
               test_paths_symlinks_and_windows_isolation, test_privacy_and_readonly):
        fn()
    print("PASS: preflight static integrity, path safety, privacy redaction, and read-only checks")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
