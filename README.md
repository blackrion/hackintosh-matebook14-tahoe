# hackintosh-matebook14-tahoe

HUAWEI MateBook 14 2024 (`FLMH-XX-PCB`, Core Ultra 5 125H / Arc Xe-LPG `8086:7D55` / 2880x1920 OLED / AX201 `8086:7E40`) — macOS 26.7.3 Tahoe + Windows 11 single-disk dual-boot.

**Read first: [AGENTS.md](./AGENTS.md)** — real-Mac parity goal, upstream-first policy, hardware boundaries, operational red lines, and repository layout. Current stability is treated as a rollback baseline rather than the final optimum: any verified stack or subsystem switch that moves closer to native Mac experience is welcome, gated by single-variable testing and one-command rollback. Measured KPI baselines live in `git log` and `~/Library/Logs/flmh-kpi/` on-device.

> **Note for cloners**: `efi_reference/OC/config.plist` ships with zeroed SMBIOS serials (`MLB`, `SystemSerialNumber`, `SystemUUID`, `ROM`). Generate your own with [GenSMBIOS](https://github.com/corpnewt/GenSMBIOS) (`MacBookPro16,1`) before first boot, or iServices will not work.

## Quick Commands (macOS)

```bash
bash macos/macos-dev.sh status                       # live GPU / Wi-Fi / kext health
sudo bash macos/macos-dev.sh verify-esp              # mandatory pre-reboot OC_ESP gate
sudo bash /Volumes/OC_ESP/TahoeXeGfx/rollback-auxkc.sh  # one-command AuxKC rollback
python3 macos/check_invariants.py repo .             # offline invariant gate (runs in CI)
```

## Layout

- `efi_reference/` — golden OpenCore baseline: `config.plist` (`-xedisp=1`, `SimpleHDA 1.0.3` ALC256 `layout-id=95`, KMS `XeGfx 0.0.44` ESP-only with multipage shmem + `vm_lowmem` shrinker + `xg_vm_prefault_kernel`) + 10 ACPI tables (kexts are NOT stored here; all are reproducible via CI/local build).
- `docs/kms/` — reproducible FLMH-XX-PCB Meteor Lake (`8086:7D55` + `EDO142` OLED) i915 KMS adaptation patches and canonical base-SHA / apply-order manifest ([docs/kms/README.md](./docs/kms/README.md)); `xemac-0044-mtype1.patch` is reference-only (already integrated into `xemtl-mem-and-cpu-opt.patch`). Also includes runtime config/verification artifacts (`nvrm610.conf`, `DisplayProductID-142.plist`, `com.flmh.disablesleep.plist`, `metal_0033_test.m`).
- `ci_wifi_repo/` — local/CI build recipes for active shared components (`libdrm`, `Mesa ANV`, `VideoToolbox`, `VoodooI2C`, `AirportItlwm-Tahoe`) and pre-KMS Track-1 builders (`XeGfx 0.0.48`, `XeGfxAccel`, `XeGfxIntelFB`) from pinned upstream sources.
- `macos/` — on-device scripts: `macos-dev.sh` (entry point), `check_invariants.py`, `rollback-auxkc.sh`, `setup-all.sh`, `perf-kpi.sh`, plus modules under `macos/modules/` (`metal-renderfix`, `touchpad`, `power`).
- `acpi/` — OEM ACPI dumps (`out/dump/`) and custom Darwin-only SSDT / DSDT patch sources (`custom/`).

All enforceable invariants live in `macos/check_invariants.py` and `.github/workflows/lint-and-test.yml`; the same checks run offline and in CI.

## Known Boundaries

- **Standby / S0ix Sleep & Display Resume**: **Unsupported** — deep CPU idle (PC6) is independent of wake/scanout restoration; keep `pmset sleep 0 disablesleep 1` until upstream `XeGfx` supports display resume.
- **VideoToolbox Hardware Decode**: Verified on pre-KMS Track-1; on active i915 KMS, `VTDecoderXPCService`/`VTEncoderXPCService` remain denied in `nvmtl-allow.txt`/`xemtl-allow.txt` pending KMS Media GT1 + `xemtl` VideoToolbox deployment.
