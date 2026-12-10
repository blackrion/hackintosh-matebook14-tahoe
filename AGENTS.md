# Agent Operational Charter — Huawei MateBook 14 2024 (FLMH-X / White-Mac LTS)

Read this file and [docs/architecture.md](docs/architecture.md) before modifying anything in this repository.

## 1. Physical Safety Red Lines (Non-Negotiable)

1. **Windows 11 EFI & Dual-Boot Untouchable**: NEVER wipe, reformat, overwrite, or modify the factory Windows 11 EFI (`disk0s1` / `EFI/Microsoft`). Keep the minimal Windows 11 firmware-maintenance partition intact.
2. **Never Auto-Reboot**: NEVER execute `reboot`, `shutdown -r`, or unattended reset flows. Always stop after staging, building, or documenting install commands and let the owner trigger manual reboots.
3. **SSV Sealed & Runtime Zero-NVRAM**: Keep macOS `/System` 100% SSV sealed (never recommend or require disabling SSV). Keep `WriteFlash=False` in OpenCore and emit zero runtime NVRAM writes from userland/kernel code.
4. **Public Repo Zero-Privacy Leak**: Keep template `efi_reference/OC/config.plist` SMBIOS identifiers (`SystemSerialNumber`, `MLB`, `SystemUUID`, `ROM`) zeroed. Never commit personal home paths, MAC addresses, tokens, or keys. When generating an external USB test drive, inherit real SMBIOS identifiers locally from the host `OC_ESP` only on local staging media (to protect Apple ID / iMessage trust).
5. **No Stackshot Panic Triggers Until CPU 0 NMI Is Fixed**: Until `CPU 0` NMI rendezvous loss is root-caused and resolved, forbid stackshot-triggering tools (`spindump` / `stackshot` / panic-inducing sampling daemons) in repo automation and scripts.

## 2. Target Hardware Baseline (FLMH-X / macOS Tahoe 26.x)

- **Platform**: Huawei MateBook 14 2024 (`FLMH-X`), Intel Core Ultra 5 125H (Meteor Lake-H, Arc Xe-LPG `0x7D55`), 32 GB LPDDR5x, `EDO142` 2880x1920 120 Hz OLED eDP (`16:10`), Intel AX211 CNVi Wi-Fi/BT, I2C Precision Touchpad, USB UVC FHD Camera (`0x3277:0x00A0`), SPI Fingerprint (`SIL6250`).
- **Active Verified Stack**: `XeGfx 0.0.44` (KMS + `XeGfxDisplay` + `XeGfxAccel` + `XeGfxAGDC`) + `XeMTLDriver` (Mesa ANV Vulkan over Apple Metal); 4-stream hardware video decode, HEVC hardware encode, and ~1.25 s clamshell S0ix wake are ready on the active stack.

## 3. Collaboration & Release Workflow

- **GitHub Branch & PR Gate**: Direct pushes to `main` are forbidden. Every change follows: **Phase/topic branch -> Pull Request -> GitHub Actions green -> owner physical-machine verification -> squash/merge**.
- **Upstream-first & single-variable verification**: Keep upstream patch trees clean (`Upstream-first`), and test high-risk EFI, ACPI, kernel, or OpenCore quirk changes with **single-variable** isolation on an external USB boot disk before touching the internal `OC_ESP`.
- **No Unconfirmed Live System Writes**: Do not overwrite internal `OC_ESP` or system `/Library` bundles without owner confirmation. Build into staging directories, list `tmutil localsnapshot` + install + rollback commands, and pause for owner verification.

## 4. Zero-Glue Engineering Rules

1. **No New Polling Sentinels or Glue Daemons**: Do NOT introduce new `/tmp` or `.xemtl-*` polling sentinel files, and do NOT add new boot-time `LaunchDaemon`s just to override sysctl/kernel defaults.
2. **Co-located Platform Constants**: Platform tunables and board quirks belong inside their owning subsystem source/config (`flmh_board_*` / `IOKitPersonalities`), not scattered across shell wrappers.
3. **Clean Cross-Layer State**: Communicate state across driver/compositor boundaries via `IORegistry` properties or `IOKitPersonalities`, never via ad-hoc filesystem semaphores.
4. **Thin-Hook Upstream Patching**: Isolate FLMH-specific board logic into standalone `flmh_board_*` files and maintain orthogonal feature slices per topic. Never layer patch-on-patch edits across unrelated topics.
5. **Host Toolchain Hygiene**: Keep active `xcode-select` at `/Library/Developer/CommandLineTools` unless explicitly overridden via `DEVELOPER_DIR` for a scoped build.

## 5. Dual-Layer Non-USB Rollback Target

- **Userland & Kernel Extension Rollback**: Automatically create a `tmutil localsnapshot` APFS snapshot prior to `/Library` GPU bundle or `AuxKC` updates so single-user/recovery rollback works without external USB media.
- **Bootloader Rescue Entry**: Maintain a dedicated `EFI/OC-GOLDEN/OpenCore.efi` rescue entry in `OC_ESP`. Once daily LTS configuration is verified stable, set `ShowPicker=False` (boot straight to Apple logo; hold `Option` to select Windows 11 or `OC-GOLDEN`).

## 6. Invariant Gate Calibration

- `macos/check_invariants.py` enforces physical safety red lines (public zero-privacy, zero `disk0s1`/`spindump`, LF line endings), `docs/manifest.json` patch hygiene (`@@` hunk counts, no path escapes), and plist invariants (`WriteFlash=False`, `UIScale`, SMBIOS redaction).
- As White-Mac LTS migrates directories and builds away from legacy pre-KMS Track-1 artifacts, update `check_invariants.py` and `docs/manifest.json` in lockstep rather than pinning obsolete legacy paths.
