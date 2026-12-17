# Agent Operational Charter — Huawei MateBook 14 2024 (`FLMH-XX-PCB` / Tahoe `26.7.3` `25G342`)

## 0. Supreme Technical Principle

**我们应该坚持的是苹果原生系统的接口、语义、行为和体验，而不是坚持某个社区组件的实现。**

## 1. Non-Negotiable Red Lines

1. **Windows 11 EFI Untouchable**: NEVER wipe, format, overwrite, or modify `disk0s1` / `EFI/Microsoft`.
2. **Never Auto-Reboot**: NEVER run `reboot`, `shutdown -r`, or unattended resets. Finish staging and leave reboots to the owner.
3. **SSV Sealed & Zero Runtime NVRAM**: Keep `/System` 100% SSV sealed, OpenCore `WriteFlash=False`, and emit zero runtime NVRAM writes.
4. **Public Repo Zero-Privacy Leak**: Keep `efi/reference/OC/config.plist` SMBIOS fields zeroed; never commit home paths, MACs, tokens, or keys (USB staging inherits host SMBIOS locally only).
5. **CPU 0 NMI & S0ix Guards**: Ban `spindump`, `stackshot`, `fs_usage` and all stackshot triggers until CPU 0 NMI is fixed; keep `IntelSpeedShiftEPP.kext` disabled; keep daily `pmset sleep 0 disablesleep 1` until long S0ix sleep is verified (#27).

## 2. Authority & Risk-Tiered Deployment

- Explicit owner instructions override defaults; examples, roadmaps, and green CI grant no write permission on their own.
- **Requires explicit owner approval**: destructive deletion outside git, NVRAM/`pmset` changes, and internal `OC_ESP` writes.
- **Autonomous once the owner asks to fix/deploy**:
  - **Code & PRs**: topic branch → PR → auto-squash once GitHub Actions is green (fix and re-run if red).
  - **Tier 2 local deploy** (graphics & userland stack under `/Library` or `/usr/local/xegfx`, touching NO `OC_ESP`): automatically run and verify `tmutil localsnapshot` → back up → stage/install + single `nmtrust-sync.sh` AuxKC rebuild → verify read-only → print rollback → stop for manual reboot.
- **Deployment Risk Tiers** (procedures & rollback in [docs/runbooks/recovery.md](docs/runbooks/recovery.md)):
  - **Tier 1 (High Risk — `OC_ESP`, OpenCore `config.plist`, ACPI, core boot kexts like `XeGfx.kext`)**: USB-first + independent EFI backup + APFS snapshot + isolated reboot (never mixed with userland).
  - **Tier 2 (Medium/Low Risk — graphics & userland stack: `XeGfxAccel.kext`, `XeMTLDriver`, `Mesa`, `libdrm`, NO `OC_ESP`)**: May deploy together in **one reboot** once offline build & tests are green and an APFS snapshot is verified. Use single-layer staging when doing strict A/B benchmarks.

## 3. Universal Engineering Rules

- Before editing, check the working tree, upstream pins and applied patches. Preserve unrelated changes. Select tools by symptom using [engineering.md](docs/engineering.md) and rerun the original failing case after the fix.
- Follow [quality.md](docs/quality.md) when comparing with a native Mac. Report what was built, what actually ran and which comparisons remain unverified. Keep personal hooks, skills, paths and raw diagnostics out of public changes.

- Never push directly to `main`; keep PRs small (1–3 fixes); edit real checked-out source and regenerate `.patch` via `git diff`; no fake standalone mock tests or brittle `.patch` regexes.
- Zero-glue: no new `/tmp`/`.xemtl-*` polling sentinels or boot sysctl `LaunchDaemon`s; keep board constants in `flmh_board_*` / `IOKitPersonalities`; isolate upstream patches as thin hooks.
- Keep system `xcode-select` at `/Library/Developer/CommandLineTools` (pass per-command `DEVELOPER_DIR` for full Xcode).
- Run `python3 platform/tools/check_invariants.py repo .` (or `./flmh check`) before PR; separate offline results from live hardware verification.

## 4. Read On Demand

| Need | Reference |
| --- | --- |
| Hardware baseline, stack boundaries, board quirks | [platform/architecture.md](platform/architecture.md), [platform/manifest.json](platform/manifest.json) |
| PR workflow, zero-glue/thin-hook patch rules, test gates | [docs/engineering.md](docs/engineering.md) |
| Tiered deploy, APFS snapshot, `NMTrust`, `OC-GOLDEN`, `bootguard` recovery | [docs/runbooks/recovery.md](docs/runbooks/recovery.md) |
| Verification maturity & known failures | [docs/quality.md](docs/quality.md) |
| Graphics patch slice order & runtime switches | [subsystems/display-kms/patches/README.md](subsystems/display-kms/patches/README.md) |
