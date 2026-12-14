# White-Mac LTS Architecture (`FLMH-XX-PCB` / macOS Tahoe `26.7.3`)

This document defines the target **White-Mac LTS** engineering architecture for the Huawei MateBook 14 2024 (`FLMH-XX-PCB`, Core Ultra 5 125H / Arc Xe-LPG `8086:7D55` / `EDO142` `2880×1920@120Hz` OLED `300×200 mm` `3:2` / `Intel AX201 CNVi 8086:7E40 MA-B0 API83` + BT `8087:0026`) Hackintosh stack.

## 1. Architectural Principles

- **Upstream-first Thin-Hook**: Keep upstream drivers (`XeGfx`, `XeMTLDriver`, `Mesa ANV`, `libdrm`, `AirportItlwm`, `S0ixStandby`, `IntelHybridCores`) clean. Isolate board-specific `FLMH-XX-PCB` code into dedicated `flmh_board_*` translation units and orthogonal per-topic patch slices.
- **Zero-Glue Cohesive Subsystems**: No ad-hoc `/tmp` or `.xemtl-*` polling sentinels and no boot-time `LaunchDaemon`s patching sysctl/kernel defaults. Cross-layer state travels through `IORegistry` and `IOKitPersonalities`.
- **Single-Variable External Validation**: Bootloader, ACPI, APIC, and kernel-PM experiments are verified one variable at a time on external USB media before promoting to internal `OC_ESP`. Keep `xcode-select` at `/Library/Developer/CommandLineTools` so `/usr/bin/python3` boot scripts avoid Xcode's 40–55 s first-launch stall.
- **Dual-Layer Non-USB Rollback**:
  1. APFS `tmutil localsnapshot` taken before `/Library` or `AuxKC` mutations (alongside `subsystems/graphics-metal/xemtl-swap.sh` backup/NMTrust sync and disk-disabled `AMFIPass.kext` / `VoodooHDA_BL.kext` fallbacks).
  2. Dedicated `EFI/OC-GOLDEN/OpenCore.efi` rescue target inside `OC_ESP` (accessible via `Option` picker key once `ShowPicker=False` is enabled).

## 2. Active System Stack

```
+------------------------------------------------------------------------+
| L4  Userland Graphics & Compositor                                     |
|     XeMTLDriver.bundle + Mesa ANV (RO FOZ shared.foz) + VideoToolbox   |
|     Baseline: 4-stream HW decode, HEVC HW encode, Tile4/CCS, SSOT JSON |
+------------------------------------------------------------------------+
| L3  Kernel Graphics & Display (XeGfx 0.0.44 4-kext suite)              |
|     XeGfx.kext + XeGfxDisplay.kext + XeGfxAccel.kext + XeGfxAGDC       |
|     GOP 2880x1920 fastset -> 3072x2048 3:2 HiDPI atomic plane handoff  |
+------------------------------------------------------------------------+
| L2  Platform Power, Audio, Input & Connectivity                        |
|     FLMHHybridPM + IntelHybridCores 0.5.0 (4P+8E 16T, LP-E 64/66 off)  |
|     SimpleHDA 1.0.3 (ALC256 layout-id=95), INTC1083 GPIO 0x0049 TP     |
|     S0ixStandby (~1.25s wake), Intel AX201 CNVi (8086:7E40 MA-B0 API83)|
+------------------------------------------------------------------------+
| L1  Firmware, ACPI & Bootloader                                        |
|     OpenCore (UIScale=02, WriteFlash=False) + DSDT/SSDT + x2APIC BSP32 |
|     /System 100% SSV sealed + NMTrust · Windows 11 EFI (disk0s1) +     |
|     OC-GOLDEN Rescue + m4a2-bootguard 90s watch & NVRAM re-arm         |
+------------------------------------------------------------------------+
```

Bootguard NVRAM reset cheat sheet (only after ruling out a real KMS crash; manual reboot by owner):

```sh
sudo nvram xegfx-disp-phase=%02%00%00%00 xegfx-disp-trial=%01%00%00%00 xegfx-disp-starts=%00%00%00%00 xegfx-disp-fail=%00%00%00%00
```

## 3. Repository and verification

- [Manifest](manifest.json) pins upstream revisions, patch ordering and OpenCore entries. The [graphics slice guide](../subsystems/display-kms/patches/README.md) explains how shared patches reach each tree.
- [Boot slots](../efi/README.md) describe daily and USB configurations. The [S0ix notes](../subsystems/power-s0ix/patch/README.md) distinguish the reference settings from low-power experiments. The [CPU 0 investigation](reports/2026-12-10-cpu0-rendezvous-panics.md) remains open.
- [Workspace commands](../workspace/README.md) cover local tests and CI. Run `./flmh check` from the repository for static and ABI checks. Confirm boot, wake and frame timing separately on the target machine.
- [KMS migration archive](reports/2026-12-08-kms-staging/README.md) records the original compatibility work. [Phases 1–4](https://github.com/blackrion/hackintosh-matebook14-tahoe/blob/60fa06a07109629f1453e710d6fae0ac12fa5a1e/platform/architecture.md#4-four-phase-refactoring-roadmap) remain in Git history.
