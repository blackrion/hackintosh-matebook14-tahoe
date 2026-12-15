# ForbiddenItlwm 0.7.0-beta.4 Audit & BTLEAdvFixup 0.9.13 on Meteor Lake (`8086:7E40`)

Engineering assessment and staged roadmap for bringing native AirDrop / Continuity to HUAWEI MateBook 14 2024 (`FLMH-XX-PCB`, Meteor Lake CNVi `8086:7E40` MA-B0 + AX201 HR-B0, Bluetooth `8087:0026`).

## 1. Hard Architectural Finding (Verified Against `v0.7.0-beta.4`, commit `d11dfc9`)

Stock `ForbiddenItlwm v0.7.0-beta.4` **cannot** run on `8086:7E40` (`ma-b0`) via a simple device-ID or firmware-name patch:

- `ForbiddenItlwm` is built on OpenBSD / `laobamac` legacy **API 68** non-MLD firmware (`iwlwifi-so-a0-hr-b0-68.ucode`, `iwlwifi-ty-a0-gf-a0-68.ucode`).
- Its `tools/compat/check_compat.sh` explicitly marks `7e40` (`ma`) as `unsupported`.
- Across `itlwm/hal_iwx/ItlIwx.cpp` (**98 call sites**) and `if_iwxreg.h` (**30 definitions**), both normal Wi-Fi and the ~6,000-line AWDL coexistence state machine directly emit legacy non-MLD firmware commands:
  - `IWX_MAC_CONTEXT_CMD` (`0x28`)
  - `IWX_BINDING_CMD`
  - `IWX_ADD_STA` / `IWX_RM_STA`
  - `IWX_TIME_EVENT_CMD`
  - `IWX_PHY_CONTEXT_CMD` (legacy layout)
  - `IWX_SCAN_REQ_UMAC` (legacy layout)
- Meteor Lake CNVi `8086:7E40` has **no API 68 firmware**. Intel only ships **API 83+ MLD** firmware (`iwlwifi-ma-b0-hr-b0-83.ucode`, already verified in our `AirportItlwm-Tahoe.kext`), which removed legacy MAC/Binding/STA commands in favor of the MLD command family:
  - `MAC_CONFIG_CMD` + `LINK_CONFIG_CMD` (replaces `MAC_CONTEXT_CMD` + `BINDING_CMD`)
  - `STA_CONFIG_CMD` / `AUX_STA` (replaces `ADD_STA` / `RM_STA`)
  - `SESSION_PROTECTION_CMD` (replaces `TIME_EVENT_CMD` for slot scheduling)
  - MLD-aware `PHY_CONTEXT_CMD` and UMAC scan/TX queue structures.

## 2. Two-Stage Path Forward

### Stage A — Active `BTLEAdvFixup 0.9.13` Alongside `AirportItlwm-Tahoe.kext` (Verified on Tahoe `25G342`)

- Built from `retropineaple/ForbiddenItlwm` `v0.7.0-beta.4` (`d11dfc95d415`) and verified on USB boot on macOS Tahoe 26.7.3 (`25G342`) with `AirportItlwm-Tahoe.kext` + `BlueToolFixup.kext` (`IntelBTPatcher.kext` disabled as rollback):
  - `BTLEAdvHookRouted=1`, `BTLEAdvVerifyHook=1`, `BTLEAdvVerifyLookupMatch=1`, `BTLEAdvPatchedPages=12`, `BTLEAdvLocalKeys=1`, `BTLEAdvIrkPatches=4`, `BTLEAdvIrkAdds=4`, `BTLEAdvIrkPrivacySent=4`, `BTLEAdvIrkPrivacyStatus=0`, `BTLEAdvSetAddresses=2`, `BTLEAdvEnableAddresses=2`, `BTLEAdvVerifyRescueFailures=0`.
- **AX201 (`8087:0026`) issue #153/#156 fixed in `0.9.13`**: `0.9.13` caps IRK bursts at `<= 3` HCI commands to stay within AX201's EP0 FIFO limit and enables Device Privacy Mode so public-address BLE mice/keyboards reconnect cleanly with `-btleadvirklist`. It also fixes the `bluetoothd` restart after Bluetooth off/on.
- **Active repo invariants (`platform/tools/check_invariants.py`)**: `BTLEAdvFixup.kext` (>= `0.9.13`) must load after `BlueToolFixup.kext`, requires `-btleadv`, and is **strictly mutually exclusive** with `IntelBTPatcher.kext`.
- **macOS OTA update caveat**: Per upstream `BTLEAdvFixup` README, boot once without `-btleadv` (and `-btleadvnodupfilter -btleadvlocalkeys -btleadvirklist`) before applying a macOS incremental update.

### Stage B — Meteor Lake MLD-AWDL Port (Dedicated Kernel Milestone)

Porting `awdl0` AirDrop onto `8086:7E40` requires a dedicated MLD backend for `ForbiddenItlwm` (or porting `ForbiddenItlwm`'s `ItlAWDL` scheduler onto VedCloud's MLD `ItlIwx` base):

1. **Base Wi-Fi MLD parity**: Merge VedCloud MLD API 83 + our 4 verified patches (`tahoe-ax201.patch`, `tahoe-ax201-he-and-cmd-safety.patch`, `tahoe-ax201-quiet-lqm.patch`, `tahoe-ax201-bt-coex.patch`) so normal Wi-Fi + `iwlwifi-ma-b0-hr-b0-83.ucode` boots cleanly with `-itlawdloff`.
2. **MLD Coexistence MAC/Link/STA**: Translate `awdlCoexMacSend`, `awdlCoexBind`, and `awdlCoexStaAdd/Del` from `MAC_CONTEXT`/`BINDING`/`ADD_STA` to secondary MLD `MAC_CONFIG_CMD` + `LINK_CONFIG_CMD` + `STA_CONFIG_CMD`.
3. **MLD Slot Scheduler**: Map `itlawdlsched=1` time-event slots onto `SESSION_PROTECTION_CMD` (already supported on API 83 MLD firmware).
4. **Gate**: Boot and soak on external USB EFI only with `-itllog`, verify `ITLAWDLCoexChannel = 149`, bidirectional AirDrop, and confirm S0ix CNVi D3 (`-s0ixwifipm`) has zero regression.
