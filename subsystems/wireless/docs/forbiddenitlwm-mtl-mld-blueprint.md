# ForbiddenItlwm 0.7.0-beta.3 + BTLEAdvFixup 0.9.12 on Meteor Lake (`8086:7E40`)

Engineering assessment and staged roadmap for bringing native AirDrop / Continuity to HUAWEI MateBook 14 2024 (`FLMH-XX-PCB`, Meteor Lake CNVi `8086:7E40` MA-B0 + AX201 HR-B0, Bluetooth `8087:0026`).

## 1. Hard Architectural Finding (Verified Against `v0.7.0-beta.3`, commit `5271d05`)

Stock `ForbiddenItlwm v0.7.0-beta.3` **cannot** run on `8086:7E40` (`ma-b0`) via a simple device-ID or firmware-name patch:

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

### Stage A — Offline Staging of `BTLEAdvFixup 0.9.12` (Held Until Stage B)

- `BTLEAdvFixup-0.9.12-Tahoe.zip` (SHA-256 `c7790d2f07b58d8311d254ceb832fa2af435893db3a69a9eacfadef6deeb9f61`) has been downloaded and verified offline under `firmware/staged-kexts/wifi-experimental/` for macOS Tahoe 26.7.3 (`25G342`).
- **Active repo invariant (`platform/tools/check_invariants.py`)**: `BTLEAdvFixup.kext` and `-btleadv` remain explicitly banned alongside `AirportItlwm-Tahoe.kext` (`Tahoe double-hook panic & AirportItlwm conflict`). Do **not** enable `BTLEAdvFixup.kext` on an EFI running `AirportItlwm-Tahoe.kext` or `IntelBTPatcher.kext`; keep it staged offline until Stage B produces an MLD-capable `ForbiddenItlwm.kext`.
- **Known AX201 (`8087:0026`) caveat**: Do **not** enable `-btleadvirklist` on 0.9.12 — upstream issue #156 documented BLE public-address disconnects and EP0 FIFO overflow on AX201 until the burst-cap patch lands. Keep `-btleadv` only when Stage B is tested.
- **Keep isolated from S0ix testing**: Upstream #133/#138 note occasional `bluetoothd` restarts after sleep wakes; test separately from L3 S0ix power measurements.

### Stage B — Meteor Lake MLD-AWDL Port (Dedicated Kernel Milestone)

Porting `awdl0` AirDrop onto `8086:7E40` requires a dedicated MLD backend for `ForbiddenItlwm` (or porting `ForbiddenItlwm`'s `ItlAWDL` scheduler onto VedCloud's MLD `ItlIwx` base):

1. **Base Wi-Fi MLD parity**: Merge VedCloud MLD API 83 + our 3 verified patches (`tahoe-ax201.patch`, `tahoe-ax201-he-and-cmd-safety.patch`, `tahoe-ax201-quiet-lqm.patch`) so normal Wi-Fi + `iwlwifi-ma-b0-hr-b0-83.ucode` boots cleanly with `-itlawdloff`.
2. **MLD Coexistence MAC/Link/STA**: Translate `awdlCoexMacSend`, `awdlCoexBind`, and `awdlCoexStaAdd/Del` from `MAC_CONTEXT`/`BINDING`/`ADD_STA` to secondary MLD `MAC_CONFIG_CMD` + `LINK_CONFIG_CMD` + `STA_CONFIG_CMD`.
3. **MLD Slot Scheduler**: Map `itlawdlsched=1` time-event slots onto `SESSION_PROTECTION_CMD` (already supported on API 83 MLD firmware).
4. **Gate**: Boot and soak on external USB EFI only with `-itllog`, verify `ITLAWDLCoexChannel = 149`, bidirectional AirDrop, and confirm S0ix CNVi D3 (`-s0ixwifipm`) has zero regression.
