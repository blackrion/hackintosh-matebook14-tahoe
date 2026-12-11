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
|     FLMHHybridPM + IntelHybridCores 0.4.2 (4P+8E 16T, LP-E 64/66 off)  |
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

## 3. Target Repository Layout (LTS Roadmap)

During Phase 1 -> Phase 3, the repository converges from `subsystems/display-kms/patches/` + `macos/` + `subsystems/wireless/ci_wifi_repo/` into cohesive BSP domains:

- `platform/`: Hardware profile (`FLMH-XX-PCB`), ACPI tables/patches, board capability contracts.
- `subsystems/`: Domain-isolated drivers, Thin-Hook patches, and unit tests:
  - `acpi/`, `cpu-pm/`, `display-kms/`, `graphics-metal/`, `media/`, `audio/`, `wireless/`, `input/`, `power-s0ix/`, `security/`.
- `efi/`: OpenCore reference config (`efi/reference/`), `OC-GOLDEN` rescue template, dual-boot layout.
- `tests/` & `platform/tools/check_invariants.py`: Security red-line enforcement, patch integrity (`@@` hunk verification), offline unit/ABI checks.
- `./flmh` CLI (Phase 3): Unified entrypoint for `daily-lts` and `lab-*` external USB workflows (inheriting host SMBIOS locally without leaking to Git).

## 4. Four-Phase Refactoring Roadmap

1. **Phase 1 — Charter & Seamless Boot/Desktop Baseline**:
   - Rewrite `AGENTS.md` / `platform/architecture.md`; establish `White-Mac LTS` Milestone & Phase Epics.
   - Eliminate boot black-screen window and Apple progress bar jumps (`xg_display_kms_check` 2880x1920 GOP fastset preserve + `NVXE_PRESENT_PRESERVE_BOOT` handoff guard + NVRAM `UIScale=02`).
   - Fix 10 s post-login CCS pause (`512 B` stride gate + static `-2`/`-13` exclusion), enable RO Mesa FOZ for all non-sandboxed/sandboxed processes, add Gamma 2.2 backlight mapping + `usable-linear-brightness`, trim watchdog polling overhead, and harden `#38` `_snap` retention / barrier state.
2. **Phase 2 — Legacy Purge, Full-Stack Build Closure & Upstream Canary CI**:
   - Delete ~13.5k lines of obsolete pre-KMS Track-1 artifacts (`metal-renderfix` legacy patches, `clamshell-sleepd`, superseded workflows).
   - Bring active `XeGfx 0.0.44` + `XeMTLDriver` build pipelines into repo & GitHub Actions CI.
   - Upgrade `upstream-watch.yml` with weekly `git apply --check` canary rehearsals and Tahoe minor-update offline ABI checks.
3. **Phase 3 — BSP Domain Cohesion, Orthogonal Slices & QoS** (3A merged; 3B in review):
   - Reorganize files into `platform/`, `subsystems/*`, `efi/`, `./flmh`, `tests/` with byte/tree-equivalence verification against Phase 1.
   - Extract `flmh_board_*` into `platform/board/flmh_board_mtl.json` and re-slice the 19 graphics patches into 9 orthogonal topic slices; remove the deprecated `/tmp` selfsnap sentinel and `com.flmh.gpu-boost.plist`.
   - Resolve `#38` self-sampling snapshot cost with lazy, scissor-local copies; implement 3-tier GPU priority isolation (`WindowServer` > foreground > background analysis); ship the offline Mesa FOZ bake/verify tool. Physical p50 `<= 5 ms` acceptance stays on the USB lab boot.
4. **Phase 4 — Hardware Longevity, CPU 0 NMI Root Fix, Ecosystem & Rescue** (4A merged; 4B in review):
   - Hardware longevity: independent `displaysleep` -> `0%` DPCD OLED blanking under `disablesleep=1`, SDR burn-in brightness cap, fixed `hibernatemode 0`, calibrated `EDO142` ICC (`edo142_icc.py`), battery charge threshold + SMC telemetry (`subsystems/platform-ec/`), UTC clock & BT key sync (read-only plan).
   - S0ixStandby `0.9.1` (`e11ddbfb52`) with `-s0ixlpssd3` / `-s0ixecfilter` in the `lab-s0ix` USB slot; the internal OC_ESP remains untouched.
   - OC-GOLDEN rescue toolchain (`./flmh golden seal|verify|stage|picker`), reference config and `daily-lts` picker state unchanged.
   - CPU 0/1 NMI: `subsystems/acpi/x2apic_madt.py` preserves native Type 9 records, drops only LP-E APIC 64/66 and re-checksums (`lab-x2apic-nmi`); `irq_spin_audit.py` reports IRQ-off long-wait hotspots with `--strict` CI gating.
   - Boot-security single-variable slot `lab-security-tighten` overrides only the staged plist (`csr-active-config=43020000`, `ForceExitBootServices=False`, `AdviseFeatures=True`); `daily-lts` and `efi/reference` stay safe.
   - Ecosystem/media isolation: `lab-media-vt` (#29 + GT_MEDIA/XeDecVT/XeEncVT), `lab-audio-sof` (#30), `lab-awdl` (#28) and `lab-ridgekey`; all single-layer USB only.
