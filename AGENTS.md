# Agent Operational Charter — Huawei MateBook 14 2024 (`FLMH-XX-PCB` / White-Mac LTS)

Use [platform/architecture.md](platform/architecture.md) for subsystem boundaries, boot, deployment or recovery, [docs/quality.md](docs/quality.md) for verification status, and [docs/runbooks/recovery.md](docs/runbooks/recovery.md) for pre-write and recovery steps.

## 0. Supreme Technical Principle

**我们应该坚持的是苹果原生系统的接口、语义、行为和体验，而不是坚持某个社区组件的实现。**

Explicit user instructions override skill guidance. Examples, roadmaps and green checks grant no permission.
Require explicit owner approval for destructive file deletion outside git, NVRAM or `pmset` changes, and internal `OC_ESP` writes. For topic-branch PRs, squash/merge automatically once GitHub Actions is green; if CI fails, fix and re-run until green. For explicitly authorized local single-layer staging, follow §3 directly. Examples include external USB test EFI staging and userland `XeMTLDriver` replacement via `xemtl-swap.sh` (which syncs only the codeless `NMTrustList.kext` CDHash allowlist after APFS snapshot verification, §5). Absolute physical safety bans still apply without exception.

## 1. Physical Safety Red Lines (Non-Negotiable)

1. **Windows 11 EFI & Dual-Boot Untouchable**: NEVER wipe, reformat, overwrite, or modify the factory Windows 11 EFI (`disk0s1` / `EFI/Microsoft`). Keep the minimal Windows 11 firmware-maintenance partition intact.
2. Never run `reboot`, `shutdown -r` or unattended resets. Leave reboots to the owner. Finish independent work.
3. **SSV Sealed & Runtime Zero-NVRAM**: Keep macOS `/System` 100% SSV sealed (never recommend or require disabling SSV). Keep `WriteFlash=False` in OpenCore and emit zero runtime NVRAM writes from userland/kernel code.
4. **Public Repo Zero-Privacy Leak**: Keep template `efi/reference/OC/config.plist` SMBIOS identifiers (`SystemSerialNumber`, `MLB`, `SystemUUID`, `ROM`) zeroed. Never commit personal home paths, MAC addresses, tokens, or keys. When generating an external USB test drive, inherit real SMBIOS identifiers locally from the host `OC_ESP` only on local staging media (to protect Apple ID / iMessage trust).
5. Until the CPU 0 NMI failure is root-caused and fixed, ban `spindump`, `stackshot`, `fs_usage` and all stackshot triggers (including sampling daemons) from manual runs, scripts and automation. Keep `IntelSpeedShiftEPP.kext` disabled.

## 2. Target Hardware Baseline (`FLMH-XX-PCB` / macOS Tahoe `26.7.3` `25G342`)

For pins and patch order use [platform/manifest.json](platform/manifest.json), for board data [platform/board/](platform/board/) and for stack details [README.md](README.md). Flag conflicts with source. Distinguish documented targets from live evidence.

- `APIC-FLMH-BSP0.aml` masks LP-E 64/66, BSP=32. FLMHHybridPM `flmhpmepp=48 flmhpmcst=1`, IntelHybridCores `hcpower=4,4 hcboost=8 -hctput`. See [CPU PM](subsystems/cpu-pm/hybridpm/README.md).
- `EDO142` OLED, 2880×1920@120Hz, 300×200 mm, DPCD `0x340`, 3:2 HiDPI `DisplayProductID-142`. Require logical `W % 32 == 0` for 256B Tile4 pitch.
- AX201 MA-B0 API83, `itlwm_he=1`, 160 MHz. BTLEAdvFixup flags `-btleadv -btleadvnodupfilter -btleadvlocalkeys -btleadvirklist`. Keep `IntelBTPatcher` disabled for rollback.
- ALC256 via SimpleHDA 1.0.3 `layout-id=95`. INTC1083 GPIO `0x0049`, VoodooI2C 2.9.2 + VoodooI2CHID. UVC `0x3277:0x00A0`, SIL6250 unsupported, no SD reader.
- S0ix only. Keep daily `pmset sleep 0 disablesleep 1` until long sleep is stable and `PC10 / SLP_S0 > 0%` (#27).
- XeGfx 0.0.44 + XeMTLDriver + Mesa ANV 0033 + libdrm 0032. Preserve 4-stream HW decode (`xegfx-media-gt=3`) and HEVC HW encode.

## 3. Collaboration & Release Workflow

- Never push directly to `main`. Use a phase/topic branch → PR → GitHub Actions: squash/merge automatically once CI is green; if CI fails, fix and re-run. Keep hardware verification as a separate gate before live internal deployment (§5).
- **Upstream-first** as a means (replaceable when native behavior requires it). Keep upstream trees clean. Apply the single-variable USB rule in §5.
- Build in staging. When the owner asks to apply/deploy a verified single-layer build, automatically run and verify `tmutil localsnapshot` (confirming the new snapshot entry in `tmutil listlocalsnapshots /`), back up, install or stage, verify read-only, print rollback commands, and leave the manual reboot to the owner.

## 4. Zero-Glue Engineering Rules & Host Recovery

1. **No New Polling Sentinels or Glue Daemons**: Do NOT introduce new `/tmp` or `.xemtl-*` polling sentinel files, and do NOT add new boot-time `LaunchDaemon`s just to override sysctl/kernel defaults.
2. **Co-located Platform Constants**: Platform tunables and board quirks belong inside their owning subsystem source/config (`flmh_board_*` / `IOKitPersonalities`), not scattered across shell wrappers.
3. **Clean Cross-Layer State**: Communicate state across driver/compositor boundaries via `IORegistry` properties or `IOKitPersonalities`, never via ad-hoc filesystem semaphores.
4. **Thin-Hook Upstream Patching**: Isolate FLMH-specific board logic into standalone `flmh_board_*` files and maintain orthogonal feature slices per topic. Never layer patch-on-patch edits across unrelated topics.
5. Keep system `xcode-select` at `/Library/Developer/CommandLineTools` to avoid 40–55 s bootguard delays. Use `DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer` per command for Xcode.
6. `m4a2-bootguard` logs to `/Library/XeGfxTrial/boot-stage.log` and falls back to `XeGfxIntelFB` if WindowServer fails to settle within 90 s. Only the owner may [re-arm KMS](docs/runbooks/recovery.md) after confirming a false trip and ruling out a real crash.

## 5. Dual-Layer Non-USB Rollback Target

- **USB first**. All EFI, ACPI and core `XeGfx.kext` experiments and high-risk kernel or OpenCore quirk changes require single-variable staging and verification on the external USB EFI. Require a clean USB boot before touching internal `OC_ESP`. Removing USB must restore the stable internal boot.
- **Snapshot first**. Approved workflows must automatically run `tmutil localsnapshot` and verify the new APFS snapshot exists before any write to `/Library` (including `/Library/Extensions` and `/Library/GPUBundles`), `/usr/local/xegfx`, `AuxKC` or `OC_ESP`. Otherwise block the write.
- **One layer per reboot**. Never mix kernel changes (`OC_ESP`, `AuxKC`) and userland graphics changes (`XeMTLDriver`, `Mesa`). Require owner reboot and verification between layers.
- Keep `AMFIPass.kext` and `VoodooHDA_BL.kext` disabled on disk for non-USB recovery.
- On live `NMTrust` hosts, `sudo bash subsystems/graphics-metal/xemtl-swap.sh install <bin>` MUST run its codeless `NMTrustList.kext` CDHash sync so the new `XeMTLDriver` loads after reboot (`XEMTL_SWAP_NO_SYNC=1` is for offline tests only). Take and verify `tmutil localsnapshot` first; leave `OC_ESP` and kernel drivers (`XeGfx*.kext`) untouched in the same reboot.
- Preserve `EFI/OC-GOLDEN/OpenCore.efi` in `OC_ESP`. `ShowPicker=False` (hold `Option` for Windows 11 or `OC-GOLDEN`) requires verified daily LTS stability and explicit approval.

## 6. Invariant Gate Calibration

- `python3 platform/tools/check_invariants.py repo .` checks privacy, LF, script bans (`disk0s1`, `spindump`, `stackshot`, `fs_usage`), path escapes, manifest patch/builder existence and plist invariants (`WriteFlash=False`, `UIScale`, SMBIOS).
- In scope, compare repository files offline without asking again. Complete the requested work and authorized checks. Keep PRs small (1–3 focused fixes), edit real checked-out source and regenerate `.patch` via `git diff` instead of hand-editing hunk headers, and cap reviews to real P0/P1 bugs. Never write fake standalone mock C tests disconnected from production code or brittle whitespace/comment regexes on `.patch` files. Fix regressions and rerun affected checks.
- If blocked, try another authorized approach and finish independent work. Ask before changing the outcome. Report blockers and separate offline results from owner verification.
