# Agent Operational Charter — Huawei MateBook 14 2024 (`FLMH-XX-PCB` / White-Mac LTS)

Read this file and [platform/architecture.md](platform/architecture.md) before modifying anything in this repository.

## 0. 最高技术原则

**我们应该坚持的是苹果原生系统的接口、语义、行为和体验，而不是坚持某个社区组件的实现。**

做技术取舍时，先看目标原生行为，再定实机验收办法。现有的 kext、补丁和脚本都可以按需替换，Upstream-first 只是工程手段。所有兼容方案都要可验证、可回退，同时严格遵守下文的稳定性、隐私、安全和单变量验证要求。具体评估见 [项目实现审查](platform/reports/2026-12-14-native-macos-review.md)。

## 1. Physical Safety Red Lines (Non-Negotiable)

1. **Windows 11 EFI & Dual-Boot Untouchable**: NEVER wipe, reformat, overwrite, or modify the factory Windows 11 EFI (`disk0s1` / `EFI/Microsoft`). Keep the minimal Windows 11 firmware-maintenance partition intact.
2. **Never Auto-Reboot**: NEVER execute `reboot`, `shutdown -r`, or unattended reset flows. Always stop after staging, building, or documenting install commands and let the owner trigger manual reboots.
3. **SSV Sealed & Runtime Zero-NVRAM**: Keep macOS `/System` 100% SSV sealed (never recommend or require disabling SSV). Keep `WriteFlash=False` in OpenCore and emit zero runtime NVRAM writes from userland/kernel code.
4. **Public Repo Zero-Privacy Leak**: Keep template `efi/reference/OC/config.plist` SMBIOS identifiers (`SystemSerialNumber`, `MLB`, `SystemUUID`, `ROM`) zeroed. Never commit personal home paths, MAC addresses, tokens, or keys. When generating an external USB test drive, inherit real SMBIOS identifiers locally from the host `OC_ESP` only on local staging media (to protect Apple ID / iMessage trust).
5. **No Stackshot Panic Triggers Until CPU 0 NMI Is Fixed**: Until `CPU 0` NMI rendezvous loss is root-caused and resolved, forbid stackshot-triggering tools (`spindump` / `stackshot` / panic-inducing sampling daemons) in repo automation and scripts.

## 2. Target Hardware Baseline (`FLMH-XX-PCB` / macOS Tahoe `26.7.3` `25G342`)

Aligned strictly with [platform/manifest.json](platform/manifest.json):

- **Board & CPU / ACPI**: Huawei MateBook 14 2024 (`FLMH-XX-PCB`), Intel Core Ultra 5 125H (Meteor Lake, `4P+8E` 16T; custom MADT `APIC-FLMH-BSP0.aml` masks cacheless LP-E cores `64, 66`, `BSP=32`). `FLMHHybridPM 0.4.0` (`flmhpmepp=48 flmhpmcst=1`) rescues P-core HWP scaling, live package temp/RAPL `MSR 0x610`, and Huawei `WMI1.WMAA` dual-fan/battery-limit control, while upstream `IntelHybridCores 0.5.0` (`hcpower=4,4 hcboost=8 -hctput`, signature-resolved offsets + `hc_selftest`) handles Apple-like heterogeneous QoS and HT avoidance.
- **Graphics & Panel**: Intel Arc Xe-LPG (`8086:7D55`); `EDO142` `2880×1920@120Hz` OLED (`3:2` aspect, `300×200 mm`, eDP DPCD `0x340` backlight, 3:2 HiDPI via `DisplayProductID-142`, logical widths `W % 32 == 0` for 256B Tile4 pitch).
- **Wireless & Bluetooth**: `Intel AX201 CNVi (8086:7E40 MA-B0 API83 / BT 8087:0026)` via `AirportItlwm-Tahoe.kext` (`itlwm_he=1`, 160 MHz) + `BlueToolFixup` + `BTLEAdvFixup 0.9.13` (`-btleadv -btleadvnodupfilter -btleadvlocalkeys -btleadvirklist`; `IntelBTPatcher` kept disabled for rollback).
- **Audio & Input**: Realtek `ALC256` via `SimpleHDA 1.0.3` (`layout-id=95`, `/System` SSV intact; `VoodooHDA_BL.kext` kept disabled for rollback); `INTC1083` native GPIO touchpad (pin `0x0049`, `VoodooI2C 2.9.2` + `VoodooI2CHID`).
- **Other Peripherals & Sleep**: USB UVC FHD Camera (`0x3277:0x00A0`), SPI Fingerprint (`SIL6250`, no macOS driver), no physical SD card reader. S0ix-only platform (`S0ixStandby` ~1.25 s clamshell wake ready; daily `pmset sleep 0 disablesleep 1` kept until `PC10 / SLP_S0 > 0%`).
- **Active Verified Graphics Stack**: `XeGfx 0.0.44` (KMS + `XeGfxDisplay` + `XeGfxAccel` + `XeGfxAGDC`) + `XeMTLDriver` + `Mesa ANV 0033` + `libdrm 0032`; 4-stream HW video decode (`xegfx-media-gt=3`) and HEVC HW encode are active and verified.

## 3. Collaboration & Release Workflow

- **GitHub Branch & PR Gate**: Direct pushes to `main` are forbidden. Every change follows: **Phase/topic branch -> Pull Request -> GitHub Actions green -> owner physical-machine verification -> squash/merge**.
- **Upstream-first & single-variable verification**: Keep upstream patch trees clean (`Upstream-first`), and test high-risk EFI, ACPI, kernel, or OpenCore quirk changes with **single-variable** isolation on an external USB boot disk before touching the internal `OC_ESP`.
- **No Unconfirmed Live System Writes**: Do not overwrite internal `OC_ESP` or system `/Library` bundles without owner confirmation. Build into staging directories, list `tmutil localsnapshot` + install + rollback commands, and pause for owner verification.

## 4. Zero-Glue Engineering Rules & Host Recovery

1. **No New Polling Sentinels or Glue Daemons**: Do NOT introduce new `/tmp` or `.xemtl-*` polling sentinel files, and do NOT add new boot-time `LaunchDaemon`s just to override sysctl/kernel defaults.
2. **Co-located Platform Constants**: Platform tunables and board quirks belong inside their owning subsystem source/config (`flmh_board_*` / `IOKitPersonalities`), not scattered across shell wrappers.
3. **Clean Cross-Layer State**: Communicate state across driver/compositor boundaries via `IORegistry` properties or `IOKitPersonalities`, never via ad-hoc filesystem semaphores.
4. **Thin-Hook Upstream Patching**: Isolate FLMH-specific board logic into standalone `flmh_board_*` files and maintain orthogonal feature slices per topic. Never layer patch-on-patch edits across unrelated topics.
5. **Host Toolchain Hygiene (`xcode-select` 40–55 s Boot Delay Rule)**: Keep system `xcode-select` pointed at `/Library/Developer/CommandLineTools`. Boot-time guards (`m4a2-bootguard` / `nmtrust-recover`) invoke the `/usr/bin/python3` shim; when `xcode-select` points to full Xcode (`Xcode.app`), every boot triggers `xcodebuild` first-launch checks and stalls boot protection for **40–55 s**. Override `DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer` per-command when Xcode is required.
6. **Bootguard KMS Failure Recovery Cheat Sheet**: `m4a2-bootguard` logs to `/Library/XeGfxTrial/boot-stage.log` and falls back to `XeGfxIntelFB` if WindowServer fails to settle within 90 s. Once a false trip is ruled out, re-arm KMS takeover manually and trigger a manual reboot:
   ```sh
   sudo nvram xegfx-disp-phase=%02%00%00%00 xegfx-disp-trial=%01%00%00%00 xegfx-disp-starts=%00%00%00%00 xegfx-disp-fail=%00%00%00%00
   ```

## 5. Dual-Layer Non-USB Rollback Target

- **USB-First Experiments (Hard Red Line)**: All EFI / ACPI / core `XeGfx.kext` experiments must first be deployed and verified on the external USB boot disk's EFI partition. Never overwrite the internal steady-state `OC_ESP` until the change has booted cleanly from USB; pulling the USB must always return the machine to the internal steady-state boot.
- **Snapshot Before Any Disk Write (Hard Red Line)**: Before modifying anything under `/Library/Extensions`, `/Library/GPUBundles`, `/usr/local/xegfx`, or `OC_ESP`, first run `tmutil localsnapshot` and verify the snapshot exists. A snapshot created after a kext write (as happened 2026-12-10: kexts written 20:05, snapshot only at 20:39) is worthless — never repeat that ordering.
- **Kernel/Userland Reboot Isolation (Hard Red Line)**: Never change kernel-level components (`OC_ESP` / `AuxKC`) and userland graphics components (`XeMTLDriver` / `Mesa`) in the same reboot cycle. Ship one layer, reboot, verify, then ship the other — otherwise a boot failure cannot be attributed to a single variable.
- **Userland & Kernel Extension Rollback**: Automatically create a `tmutil localsnapshot` APFS snapshot prior to `/Library` GPU bundle (`sudo bash subsystems/graphics-metal/xemtl-swap.sh install <bin>`) or `AuxKC` updates so single-user/recovery rollback works without external USB media. Keep `AMFIPass.kext` and `VoodooHDA_BL.kext` disabled on disk as fallback slots.
- **Bootloader Rescue Entry**: Maintain a dedicated `EFI/OC-GOLDEN/OpenCore.efi` rescue entry in `OC_ESP`. Once daily LTS configuration is verified stable, set `ShowPicker=False` (boot straight to Apple logo; hold `Option` to select Windows 11 or `OC-GOLDEN`).

## 6. Invariant Gate Calibration

- `platform/tools/check_invariants.py` enforces physical safety red lines (public zero-privacy, zero `disk0s1`/`spindump`, LF line endings), `platform/manifest.json` patch hygiene (`@@` hunk counts, no path escapes), and plist invariants (`WriteFlash=False`, `UIScale`, SMBIOS redaction).
- As White-Mac LTS migrates directories and builds away from legacy pre-KMS Track-1 artifacts, update `check_invariants.py` and `platform/manifest.json` in lockstep rather than pinning obsolete legacy paths.
