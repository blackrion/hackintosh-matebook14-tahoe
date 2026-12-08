# AGENTS.md — HUAWEI MateBook 14 2024 (FLMH-XX-PCB) x macOS 26 Tahoe

Single source of truth for agents and maintainers. Hackintosh on Core Ultra 5 125H / Arc Xe-LPG `8086:7D55` / AX201, macOS Tahoe + Windows 11 dual-boot. Primary objective: **real-Mac experience parity** — current stability is a fallback baseline, not the optimal end state; actively switch to better drivers, stacks, or subsystems whenever they meaningfully close the gap to native Mac behavior (sleep/wake, display/HiDPI, Continuity/AirDrop, power/smoothness, native security), protected by upstream alignment and one-command rollback.

**Machine-enforced rules live in `macos/check_invariants.py` and CI** (kext blocklist/budget/order, ACPI checksums + MADT ordering, ASCII comments, banned boot-args, banned scaler/NVMTL patch content, LF endings, hardcoded paths, `WriteFlash=False`, Wi-Fi Gen3 TX ring, `disk0s1`/`spindump` script scan, `nvmtl-allow.txt` policy, AuxKC 4-kext set, this file's integrity). Run `python3 macos/check_invariants.py repo .` before and after any change; `sudo bash macos/macos-dev.sh verify-esp` before rebooting.

## Non-negotiable judgment calls (cannot be machine-checked)

1. **Real-Mac parity over status-quo stability**: do not reject a better stack or subsystem switch merely because the current setup already works stably. Whenever a verified upstream/community path meaningfully narrows the gap to a real Mac (e.g., native S0ix sleep/resume, multi-pipe KMS/HiDPI, native AirDrop/Continuity, lower idle power, restored code-signing), prefer switching to it — gated by single-variable validation, A/B evidence, and instant rollback rather than inertia.
2. **Upstream-first**: never hand-roll kernel/MMIO drivers, framebuffer mode tables, or binary patches. Align with `watchthelight-labs/WTLIntelGfx` (GPU/Metal), `zdienos` (framebuffer), `OpenIntelWireless/itlwm` (Wi-Fi), `samwu07` (MTL peripherals — filtering Sequoia-era breakage), or switch to stronger upstream stacks when hardware support matures. For scaled HiDPI beyond native `1440x960`, use userspace BetterDisplay or adopt upstream `i915 KMS` once ready — hand-rolled kernel scalers remain off-limits.
3. **Single-variable reboot budget**: at most ONE subsystem per reboot; `git commit && git push` before any `OC_ESP` write; never auto-reboot.
4. **Measure-first**: tuning or stack-migration changes need `sudo bash macos/perf-kpi.sh 15 before-X`/`after-X` (or functional parity) A/B evidence, isolated, one at a time.
5. **Recovery**: `disk0s1` (Windows ESP) is untouchable; AuxKC breakage recovery is `sudo bash /Volumes/OC_ESP/TahoeXeGfx/rollback-auxkc.sh` after booting `-xeintelfbnohidpi`.

## Hardware facts that determine the possible

- CPU `4P+8E` 16T; LP-E cores (APIC 64,66) disabled in custom MADT, BSP=32. `CpuTopologyRebuild` hangs on this topology — do not retry it.
- OLED `2880x1920@120Hz` (`EDO142`, DisplayID 2.0, Intel DPCD AUX `0x340` native brightness, no PWM, no DSC, single-pipe A). Graphics stack migrated to upstream **i915 KMS (`ArrowWhatever` + `Fromnowon`)**: `XeGfx 0.0.44` (ESP-only, PR#16 GGTT reloc `0x80000000`, `aux-did2`, embedded `mtl_guc_70.bin` + `mtl_dmc.bin`, `i915_enable_dpcd_backlight=3`) + `XeGfxDisplay 0.5` (AuxKC, `A1` hardware plane scaler + single-rate HiDPI fix + `C1` HW cursor) + `XeGfxAccel 0.1` + `XeGfxAGDC 0.1` + `XeMTLDriver` + **Mesa ANV `0033`** (explicit residency + SSBO/pointer push) + **`libdrm 0032`**, running zero-copy Tile4 + CCS_E/page-off + hardware colour LUT + `DisplayProductID-142` 3:2 HiDPI overrides (`1152x768`..`1728x1152` @ 120Hz; logical width MUST be `W % 32 == 0` so 2x backing pitch is 256B-aligned with macOS IOSurface + i915 Tile4) + `m4a2-bootguard` WindowServer handoff; native `INTC1083` GPIO touchpad IRQ (pin `0x0049`); AX201 Wi-Fi 6 (`802.11ax` 160MHz 2401 Mbps / MCS 11 via `itlwm_he=1`); no DRM/FairPlay ever (no T2). Reproducible FLMH diffs live in `docs/kms/`.
- S0ix sleep only (no S3): keep `pmset sleep 0 disablesleep 1` until Phase 4 S0ix GPU PM (`xg_i915_pm.c` / sleep-blank) is ready.
- Audio: `SimpleHDA 1.0.3` (native AppleHDA + embedded AppleALC + Apple-signed HAL plugin) on `PciRoot(0x0)/Pci(0x1F,0x3)` (`8086:7E28` spoofed to `0x7F50`, ALC256 `layout-id=95` — avoids Pin `0x19` unsolicited storm under `AFGLowPowerState=3` while preserving native speaker/headphone auto-switch and idle power gating); `VoodooHDA_BL.kext` kept disabled on disk as instant rollback. DMIC unsupported.
- No SD card reader exists on this chassis (verified in OEM DSDT). Fingerprint unavailable on macOS.
- USB-C/HDMI external video requires upstream multi-pipe KMS expansion beyond single-panel eDP-1 (do not hand-roll).

## Layout

`efi_reference/` golden config.plist + ACPI (kexts reproducible via CI); `ci_wifi_repo/` kext build recipes; `macos/` on-device scripts (entry: `macos-dev.sh`) + modules; `acpi/` OEM dumps + SSDT sources. Measured KPI baselines live in git history (`git log`) and `~/Library/Logs/flmh-kpi/` on-device, not in this file.
