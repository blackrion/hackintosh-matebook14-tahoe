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

- `efi_reference/` — golden OpenCore baseline: `config.plist` (`-xedisp=1`, `SimpleHDA 1.0.3`, `XeGfx 0.0.44` ESP-only) + 10 ACPI tables (kexts are NOT stored here; all are reproducible via CI/local build).
- `docs/kms/` — reproducible FLMH-XX-PCB Meteor Lake (`8086:7D55` + `EDO142` OLED) adaptation patches on top of `ArrowWhatever` (`flmh-mtl-core.patch`, `flmh-mtl-plugin.patch`).
- `ci_wifi_repo/` — CI recipes (`build.yml`) building `AirportItlwm-Tahoe`, `XeGfx`/`XeGfxAccel`/`XeGfxIntelFB`, `VoodooI2C`, `libdrm` from pinned upstream sources.
- `macos/` — on-device scripts: `macos-dev.sh` (entry point), `check_invariants.py`, `rollback-auxkc.sh`, `setup-all.sh`, `perf-kpi.sh`, plus modules under `macos/modules/` (`metal-renderfix`, `touchpad`, `power`).
- `acpi/` — OEM ACPI dumps (`out/dump/`) and custom Darwin-only SSDT / DSDT patch sources (`custom/`).

All enforceable invariants live in `macos/check_invariants.py` and `.github/workflows/lint-and-test.yml`; the same checks run offline and in CI.

## Known Boundaries

- **Standby / S0ix Sleep & Display Resume**: **Unsupported** — deep CPU idle (PC6) is independent of wake/scanout restoration; keep `pmset sleep 0 disablesleep 1` until upstream `XeGfx` supports display resume.
- **VideoToolbox Hardware Decode**: Active for GUI apps and `VTDecoderXPCService`; pure headless CLI processes that never initialize Metal may fall back to software decode.
