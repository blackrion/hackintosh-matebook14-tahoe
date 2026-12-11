# Meteor Lake `8086:7D55` + Huawei OLED `EDO142` (`0x340`) Compatibility Audit

Target hardware: **HUAWEI MateBook 14 2024 (`FLMH-XX-PCB`)**, Core Ultra 5 125H, **Intel Meteor Lake Xe-LPG `8086:7D55` rev `0x08`** (`subsys 19E5:3E71`, Display Engine **ver 14.0 / XeLPD+**), **2880×1920@120Hz OLED (`EDO142` / `DP401-SV3`)**, macOS 26.7.3 (`25G342`).
Target stack: **`ArrowWhatever`** (`555fbb2f`, patches `0001..0037` on `WTLNvidiaGfx` `5a19a73f` / `497d521e`) + **`Fromnowon`** (`4da046f`, `patches/graphics/0001..0037`).

---

## 1. Verified Hardware & Live System Ground Truth

All items below were verified read-only from live `ioreg`, `sysctl`, `system_profiler`, `efi/reference/OC/config.plist`, `subsystems/acpi/sources/SSDT-PNLF.dsl`, and `subsystems/wireless/ci_wifi_repo/`.

| Dimension | Verified Ground Truth |
| :--- | :--- |
| **PCI GPU** | `GFX0@2`, `vendor-id=0x8086`, `device-id=0x7D55`, `revision-id=0x08`, `subsystem=19E5:3E71`, BAR0 16 MiB (`0x4018000000`), BAR2 256 MiB (`0x4000000000`), stolen boot FB `0x70800000` (22,118,400 B = `2880*1920*4`). |
| **Display Engine** | Meteor Lake Display **14.0 (XeLPD+)** — same display IP generation as Arrow Lake-H/HX (`7D51`/`7D67`): `max_cdclk = 652.8 MHz`, `max_dotclk = 1305.6 MHz` (2 px/clk), DMC DC5 debug counter `DG1_DMC_DEBUG_DC5_COUNT (0x134154)`. |
| **Panel Identity** | `EDO142` (`Mfg=EDO 0x148F`, `Prod=0x0142`, text `DP401-SV3`), physical size `300×200 mm` (3:2), digital 10 bpc DP (`0xb5`), VRR range `48–120 Hz`, `H = 246 kHz`, `max_pclk = 1000 MHz`. |
| **Live EDID (256 B)** | **Block 0 (EDID 1.4, 128 B):** **Zero standard DTDs** (Desc 0 is empty tag `0x11`; Desc 1..3 are Range/Name/String). **Block 1 (DisplayID 2.0 tag `0x70`, 128 B):** Type VII DTD (`0x22`) = **`2880×1920 @ 120.00 Hz`**, **`pclk = 798,720 kHz` (`798.720 MHz`)**, `H: 2880+156/32/370 (-) htot=3250`, `V: 1920+24/6/128 (-) vtot=2048`. **No CTA-861 (`0x02`) extension block and no CTA-861 HDR Static Metadata block.** |
| **Backlight HW** | Non-PWM OLED driven via **Intel proprietary eDP HDR DPCD AUX `0x340`** (verified in current `XeGfxIntelFB 0.10.9-flmh` / `zdienos` `"aux backlight: Intel nits interface"`, bound via `SSDT-PNLF.dsl` `\_SB.PNLF` `_HID=APP0002`). |
| **Current Stack** | OC Kexts: `XeGfx.kext` (`drm-kmod c16de0f9fa84` + Media GT1 + real `clflush+mfence` in `xg_vm_x_flush` + GT1 ADS/CTB flush + bounded contiguous shmem), `UEFIGraphicsFB.kext`. AuxKC (`/Library/Extensions`): `XeGfxAccel.kext`, `XeGfxAGDC.kext`, `XeGfxIntelFB.kext`. Live `debug.xegfx_env`: `compat.linuxkpi.i915_disable_display=1 compat.linuxkpi.i915_enable_guc=3 xegfx.media_gt=1`. |
| **Unknowns (K1/K2a)** | Exact eDP link rate/lanes (HBR3×4 uncompressed vs HBR2×4+DSC), DPCD `0x060` (DSC caps), DPCD `0x070` (PSR1/PSR2 caps), VBT `BDB_LFP_BACKLIGHT` `entry->type` / `method->type` — none are exposed while `i915_disable_display=1`; all will be dumped read-only by `debug.xegfx_disp` on first **K1 (`xegfx-disp-kms=1`)** boot. |

---

## 2. PCI ID & Platform Gate Audit (`7D67`/`7D51` vs `7D55`)

### Verified Hardcoded `7D67` Blockers (MUST PATCH)

| Priority | Component & Exact Location | Verified Code Defect | Required Fix for `7D55` |
| :--- | :--- | :--- | :--- |
| **P0** | `kexts/XeGfxDisplay/Info.plist:79` (`ArrowWhatever 0015`) | `XeGfxFBClaim` has `<key>IOPCIMatch</key><string>0x7d678086</string>`. On `7D55`, `XeGfxFBClaim` never binds, so `IONDRVFramebuffer`/`XeGfxIntelFB` collides with `XeGfxIntelKMSFramebuffer`. | Change to `0x7d558086 0x7d678086` (or add `0x7d518086`). |
| **P0** | `plugin/nvmtl_vk.c:821` (`ArrowWhatever 0005:10515`) | `if (pp.vendorID != 0x8086 \|\| pp.deviceID != 0x7d67) { ... return -1; }`. **Hard-fails `XeMTLDriver` initialization on `7D55`.** | Accept `0x7d55` (recommended: check `pp.vendorID != 0x8086` or explicit MTL/ARL allowlist `{0x7d55, 0x7d45, 0x7d51, 0x7d67, 0x7dd5}`). |
| **P0** | `kexts/XeGfxIntelFB/Info.plist:17` (`nvgfx-core-5a19a73`) | `<key>IOPCIMatch</key><string>0x7d678086</string>`. Needed if building `XeGfxIntelFB` from `5a19a73` as the L0 fallback. | Change to `0x7d558086 0x7d678086` (or keep existing `XeGfxIntelFB 0.10.9-flmh` as fallback). |
| **P1** | `tools/install-m3d.py` & `tools/m3db-preflight.sh` (`ArrowWhatever 0016:2041, 2652`) | Hardcode `IOPCIMatch='0x7d678086'` and `ioreg ... '"device-id" = <677d0000>'`. Blocks bring-up scripts on `7D55` (`<557d0000>`). | Update to accept `0x7d558086` / `<557d0000>` (or bypass `install-m3d.py` for our custom `TAHOE_OC` workflow). |

### Verified Platform-Clean Components (NO `7D67`-only gate)

- **`XeGfx` core** (`gpu/xegfx/kext/Info.plist`, `xg_kext.cpp:712`): matches generic Intel VGA `xg_find_pci(0x8086, 0x03, 0x00)`.
- **`XeGfxAccel`** (`kexts/NVRM/accel/xe/Info.plist`): matches `IOPCIPrimaryMatch = 0x00008086&0x0000ffff` + `IOPCIClassMatch = 0x03000000&0xff000000` + `nmxgpu-claimed = true`.
- **`XeGfxAGDC`** (`kexts/NVRMAGDC/xe/Info.plist`, `nvrm-agdc.cpp`): the two `0x7d67` checks introduced in `0004` are **both deleted by `0013-agdc-m3d-in-kernel-arm.patch`**. (See §4 for the separate `2560×1600` `NVRMTiming` gap.)
- **`Fromnowon 0018/0019` (Dynamic PSR1 & DC5 `0x134154`)**: gated on `DISPLAY_VER(&i915->display) >= 14` (`0018:58`). Meteor Lake `7D55` is Display 14.0 (`XeLPD+`), so `DG1_DMC_DEBUG_DC5_COUNT (0x134154)` and `DG1_DMC_DEBUG3` are valid on MTL. Opt-in via `xegfx.dyn_psr=1` (default OFF). **Note:** Keep `xegfx.dyn_psr=0` during K1–K2 bring-up; OLED PSR1 support and flicker/exit latency on `EDO142` must be tested in isolation after K2 is stable.
- **`Fromnowon 0030` (Media GT1)**: embeds `mtl_huc_gsc.bin` + `mtl_gsc_1.bin` and gates GT1 on `xegfx-media-gt` NVRAM / `xegfx.media_gt=1`. **CRITICAL MTL DELTA:** In `nvgfx-core-5a19a73/gpu/xegfx/shim/src/xnu/xg_vm.cpp:325`, `xg_vm_x_flush()` still calls `IOFlushProcessorCache()`, which is a **no-op on x86_64 XNU** (verified in our `build_xegfx_xenext_flmh.py:1497-1575`). On MTL `7D55` GT1, failing to flush WB cache lines caused `UKernel=0x74` GuC failure and CTB `-60 ETIMEDOUT`. **Must carry forward our proven MTL GT1 patches**:
  1. Real `mfence; clflush; mfence` loop in `xg_vm_x_flush()` (`xg_vm.cpp`),
  2. `drm_clflush_virt_range` on `GT_MEDIA` ADS (`intel_guc_ads.c`),
  3. `GT_MEDIA` CTB explicit clflush (`intel_guc_ct.c`),
  4. `GT_MEDIA` init failure isolation (`i915_gem.c`),
  5. Bounded contiguous shmem prealloc (`Fromnowon 0028` + `0035` or our `build_xegfx_xenext_flmh.py` prealloc).

---

## 3. OLED DPCD AUX `0x340` Backlight Audit

### Verified Code Path in `ArrowWhatever` + `Fromnowon`

1. **`XeGfxDisplay` (`0025` + `Fromnowon 0002` + `0034`)**:
   - `XeGfxFramebuffer::publishBacklight()` (`XeGfxDisplay.cpp:3037`) calls KAPI `reserved[4]` (`xg_kms_backlight(ctx, -1, &level)`).
   - If core returns `XEGFX_OK`, it attaches `XeGfxBacklightHandler` named `"backlight"` directly under `XeGfxIntelKMSFramebuffer`, and `getAppleSense()` (`:3079`) returns `displayType = 20 (kGenericLCD)` so `AppleBacklightDisplay` binds.
   - `Fromnowon 0002` persists user brightness across reboots in NVRAM `xegfx-b1-user-pct`; `Fromnowon 0034` implements 1:1 `brightness-probe` / `linear-brightness-probe` sync so macOS `CoreDisplay::GetUserBrightness` does not error `0xe00002c7` and snap the slider to 100%.
   - *Adaptation note*: `Fromnowon 0002` references `fBlanked` / `setSleepBlank()` which do **not** exist in `ArrowWhatever 0025` (part of Fromnowon's unpublished S0ix base; see §5). Trivial to strip/default `fBlanked = false` until S0ix PM is added.
2. **`XeGfx` core (`gpu/xkpi/src/i915/xg_display_hook.c:1811`)**:
   - `xg_kms_backlight()` checks `panel->backlight.present` and calls **`intel_backlight_set_acpi(conn->base.state, set_percent, 100)`**.
   - Verified in `gpu/xkpi/exclude.txt` and via `nm`/`strings` on compiled `drm-kmod c16de0f9fa84`: **`intel_dp_aux_backlight.c` IS compiled in**, including `_intel_dp_aux_hdr_{setup,get,set,enable,disable}_backlight` (the Intel DPCD `0x340` nits driver!) and `_sysctl___compat_linuxkpi_i915_enable_dpcd_backlight`.

### P0 Gap: Will NOT Work Out-of-the-Box Without `enable_dpcd_backlight=3`

- **Verified code fact**: Compiled `drm-kmod` `intel_dp_aux_backlight.c` contains the exact upstream Linux check:
  > `Panel is missing HDR static metadata. Possible support for Intel HDR backlight interface is not used. If your backlight controls don't work try booting with i915.enable_dpcd_backlight=3`
- **Verified hardware fact**: Live `EDO142` EDID (256 B) has **no CTA-861 HDR Static Metadata block** (only DisplayID 2.0), AND `exclude.txt` excludes `drm_panel_backlight_quirks.c` (GPL-2.0).
- **Result**: With default `enable_dpcd_backlight=-1`, i915 will **refuse** Intel HDR DPCD `0x340`, fall back to VESA `0x720` (fails on Intel-HDR-only OLEDs) or non-existent PWM, leaving brightness dead or `panel->backlight.present == false`.
- **Required P0 Patch**: Wire `compat.linuxkpi.i915_enable_dpcd_backlight=3` (`INTEL_DP_AUX_BACKLIGHT_FORCE_INTEL`) into `xg_env` in `gpu/xegfx/shim/src/xnu/xg_kext.cpp` (recommended: configurable via boot-arg `xegfx.dpcd_backlight=<n>`, defaulting to `3` on FLMH or passed via `boot-args`).

### Runtime Hypotheses to Verify on First K1/K2 Boot

1. **VBT `parse_lfp_backlight()` gate** (`intel_bios.c:1037`): `panel->vbt.backlight.present = (entry->type == BDB_BACKLIGHT_TYPE_PWM)`. Most Intel OEM VBTs still set `entry->type = 2 (PWM)` and `method->type = 2 (VESA_EDP_AUX)` for OLED panels; however if Huawei's VBT sets `entry->type = 0`, `intel_bios.c` will return early with `vbt.backlight.present = false`, causing `intel_backlight_setup()` to skip backlight init entirely. Check `debug.xegfx_disp` at K1 (`kms: B1 backlight present ...`); if `present 0`, add a 1-line override in `intel_bios.c` when `enable_dpcd_backlight == 3`.
2. **Nits `min..max` range without CTA-861 metadata**: Confirm `kms: B1 backlight present 1 enabled 1 level X (min Y max Z)` reports a valid `max > min` (upstream i915 falls back to SDR nits / `512` when CTA-861 `max_cll` is absent).
3. **`SSDT-PNLF.dsl` coexistence**: `Fromnowon` keeps a declarative `SSDT-PNLF.dsl` enabled alongside `XeGfxDisplay` B1 without issue, because `XeGfxBacklightHandler` attaches directly under `XeGfxIntelKMSFramebuffer`. Verify in `ioreg` at K2 that `AppleBacklightDisplay` binds to `XeGfxBacklightHandler` (and `AppleIntelPanelA` on `PNLF` remains inert).

---

## 4. Mode, DisplayID 2.0 EDID, DSC & Joiner Audit (`2880×1920@120Hz`)

### Verified Timing & Joiner Math

- **Native fixed mode** (from live DisplayID 2.0 Type VII DTD): `2880×1920 @ 120.00 Hz`, **`pclk = 798.720 MHz`** (`htot=3250, vtot=2048`).
- **Single-pipe vs Joiner** (`xg_kms_needs_joiner()` in `xg_display_hook.c:1509-1520`, MTL Display 14 `max_cdclk = 652.8 MHz`, `max_dotclk = 1305.6 MHz`):
  - `2880×1920` native (`1440×960` 2× HiDPI): `798.72 / 2 = 399.36 MHz <= 652.8 MHz` -> **Single pipe A (NO joiner)**.
  - `3360×2240` (`1680×1120` HiDPI): `1087.15 / 2 = 543.57 MHz <= 652.8 MHz` -> **Single pipe A**.
  - `3600×2400` (`1800×1200` HiDPI): `1248.00 / 2 = 624.00 MHz <= 652.8 MHz` -> **Single pipe A**.
  - `3840×2560` (`1920×1280` HiDPI): `1419.95 / 2 = 709.97 MHz > 652.8 MHz` -> requires joiner **AND** exceeds `XG_KMS_PLANE_MAX_H = 2400` (see P2 below).
- **Uncompressed eDP bandwidth** @ 8 bpc (24 bpp): `798.72 MHz × 24 = 19.17 Gbps`. Fits **HBR3×4 uncompressed** (`25.92 Gbps`), exceeds HBR2×4 (`17.28 Gbps`, which would require DSC). Confirmed at K1/K2a via `kms: diag common_rates / max_rate / dsc sink`.
- **DisplayID 2.0 EDID handling**: Verified clean! `XG_DISPLAY_MAX_EDID = 512` (`xg_display_hook.h:36`), `drm_edid` + `displayid_iter_*` are compiled into `XeGfx`, `XeGfxDisplay::getDDCBlock()` serves 1-based multi-block EDID (`0021`), and `loadNubEdid()` falls back cleanly from empty Desc 0 (`wmm=0, hmm=0`) to EDID bytes 21–22 (`300×200 mm`).

### Verified Mode/Resolution Gaps in `ArrowWhatever`

| Priority | File & Line | Verified Defect | Required Fix |
| :--- | :--- | :--- | :--- |
| **P0** | `gpu/xkpi/src/i915/xg_display_hook.c:2596-2599` | **Hardcoded `2560×1600` K2 placeholder FB** (`cmd.width = 2560; cmd.height = 1600; cmd.pitches[0] = 2560 * 4;`). On first K2 boot of our `2880×1920` panel, i915 programs `PLANE_STRIDE = 10240` (`2560×4`) instead of `11520` (`2880×4`) and enables the scaler; `XeGfxAccel` refuses zero-copy flips whose pitch ≠ `PLANE_STRIDE` (`nvrm-accel.cpp:1766`). | Size `cmd.width`/`cmd.height`/`pitches[0]` from `intel_panel_preferred_fixed_mode(edp)` (or active CRTC readout `hdisplay`/`vdisplay`), falling back to `2560×1600` only if NULL. |
| **P1** | `gpu/xkpi/src/i915/xg_display_hook.c:1786` | Exact `cs->hw.adjusted_mode.crtc_clock == m->clock` check fails on 120 Hz modes when DP M/N or PLL rounding shifts `crtc_clock` by a few kHz. | Apply **`Fromnowon 0001-120hz-clock.patch`** (`clk_diff <= 1000` kHz + `gXgKmsLastCommitRet == 0`). |
| **P1** | `kexts/NVRMAGDC/nvrm-agdc.cpp:158-162` & `XeGfxDisplay.cpp` | `XeGfxDisplay` never publishes `"NVRMTiming"`, so `XeGfxAGDC` (`nvdaK5Answer`) always falls back to hardcoded Legion `2560×1600@165Hz` timing! | Publish `"NVRMTiming"` (13-word NVK5 OSData) from `XeGfxDisplay` (and/or fall back to `measured-panel-timing` on `XeGfxDisplayNub`). |
| **P1** | `gpu/xkpi/src/i915/xg_display_hook.c:1783, 2691` | Passes `force_dsc = (hz > 60)` unconditionally in K3 `setMode` and K4 boot commit. On a `120 Hz` panel without DSC sink support, verify at K2a (`kms: check 2880x1920@120/8bpc+dsc`) whether `force_dsc_en = true` fails or falls back cleanly. | Gate `force_dsc` on `(hz > 60 && drm_dp_sink_supports_dsc(edp->dp.dsc_dpcd))` (or disable `force_dsc` if uncompressed 8 bpc succeeds on HBR3×4). |
| **P2** | `xg_display_hook.c:238-239`, `xegfx_kms_kapi.h:465-466`, `nvrm-accel.cpp:1772,1777` | Plane/flip height cap `2400` allows `1440×960` (`2880×1920`), `1680×1120` (`3360×2240`), `1800×1200` (`3600×2400`) HiDPI, but rejects `1920×1280` (`3840×2560`). | Optional: bump `PLANE_MAX_H` to `2560` and `NV_XE_FLIP_MAX_PAGES` to `10624` if `1920×1280` HiDPI is wanted. |
| **P2** | `kexts/XeGfxDisplay/src/XeGfxDisplay.cpp:819-820` | `buildMeasuredModeTable()` hardcodes `340×220 mm` before `loadNubEdid()` updates `fConn.panelWidthMm/HeightMm` to `300×200 mm`. | Cosmetic: update `fMeasuredModes[i].info.imageWidth/Height` after `loadNubEdid()`. |

---

## 5. S0ix Sleep/Wake Path & `.Display_boot` Blocker Audit

### Verified Result 1: `.Display_boot` Sleep Preventer IS Eliminated by `XeGfxDisplay`

- **Verified code fact**: On `XeGfxIntelFB 0.10.9`, `XeGfxIntelFramebuffer` subclasses `IONDRVFramebuffer` and attaches directly to `GFX0@2` as `.Display_boot`.
- When `XeGfxDisplay` takes over (once `XeGfxFBClaim` `IOPCIMatch` includes `0x7d558086`):
  1. `XeGfxFBClaim` (`IOProbeScore = 20100` > `XeGfxIntelFB` `20001` & `IONDRVFramebuffer` `20000`) holds `IOMatchCategory = IOFramebuffer` on `GFX0@2`, preventing `.Display_boot` from ever instantiating.
  2. `XeGfxIntelKMSFramebuffer` subclasses `IOFramebuffer` directly (NOT `IONDRVFramebuffer`), attaches to `XeGfxDisplayNub`, and implements `setPowerState()` returning `kIOReturnSuccess` (`XeGfxDisplay.cpp:2827`).

### Verified Result 2 (MAJOR GAP): S0ix GPU Suspend/Resume Base Is NOT in Either Public Repo

- **Verified code fact**: Searching the entire `ArrowWhatever` (`0001..0037`), `WTLNvidiaGfx` (`5a19a73`, `origin/xe`, `origin/xe-2.6.2`), and `Fromnowon` git trees confirms:
  - `ArrowWhatever` contains **no** `xg_i915_pm.c`, **no** `gSleepGateLock`/`gSleepGateClosed` in `xg_kext.cpp`, and **no** `setSleepBlank()` in `XeGfxDisplay.cpp`.
  - `Fromnowon/patches/graphics/0002`, `0005`, `0008`, `0009`, `0018` are **incremental diffs against an unpublished S0ix PM base** (`shim/src/i915/xg_i915_pm.c` calling i915 `pm->prepare/suspend/resume/complete`, `gSleepGateClosed` ioctl/sysctl gating in `xg_kext.cpp`, and `setSleepBlank()` in `XeGfxDisplay.cpp`).
  - `Fromnowon 0007` (`NVDisplayMachine::display_mode_will_change` duplicate WillSleep guard) applies to `nvrm-accel.cpp` directly, **but** uses raw Tahoe `25A354` struct offsets (`+0x108/+0x10c/+0x128` on `IOAccelLegacyDisplayMachine`, `+0xc78` on `IOGraphicsAccelerator2`) that must be verified against `25G342` (`@abi-auditor`).
- **Actionable impact**:
  - **Phase 3 (KMS bring-up)**: Keep `pmset sleep 0 disablesleep 1` (do **not** enable S0ix sleep yet). `XeGfxDisplay` delivers full i915 KMS, native 120 Hz, scaled HiDPI, C1 HW cursor, hardware gamma/CTM, DPCD `0x340` backlight, and removes `.Display_boot`.
  - **Phase 4 (S0ix sleep/wake)**: Implement/port the missing `xg_i915_pm.c` + `gSleepGateClosed` + `setSleepBlank()` base (wiring `XeGfxResident::setPowerState()` -> i915 `pci_driver.driver.pm->{prepare,suspend,resume,complete}`) alongside `S0ixStandby.kext` + `SSDT-DEEPIDLE`, then layer `Fromnowon 0005/0007/0008/0009`.

---

## 6. Actionable Patch Checklist (Ordered by Gate)

### Required Before Phase 3 K1 -> K2a -> K2 Test Boot (P0)

1. **`kexts/XeGfxDisplay/Info.plist`**: Add `0x7d558086` to `XeGfxFBClaim` `IOPCIMatch`.
2. **`plugin/nvmtl_vk.c:821`**: Replace `pp.deviceID != 0x7d67` gate with `0x7d55`-compatible Intel check.
3. **`gpu/xkpi/src/i915/xg_display_hook.c:2596-2599`**: Replace hardcoded `2560×1600` K2 placeholder FB with `preferred_fixed_mode` (`2880×1920`, pitch `2880*4`).
4. **`gpu/xegfx/shim/src/xnu/xg_kext.cpp`**: Inject `compat.linuxkpi.i915_enable_dpcd_backlight=3` into `xg_env` (configurable via boot-arg `xegfx.dpcd_backlight=3`) so `EDO142` OLED DPCD `0x340` backlight attaches despite missing CTA-861 HDR static metadata.
5. **`kexts/XeGfxIntelFB/Info.plist`** (if rebuilding fallback): Add `0x7d558086` to `IOPCIMatch`.

### Strongly Recommended for Phase 3 Parity (P1)

6. **`Fromnowon 0001-120hz-clock.patch`** (`xg_display_hook.c:1786`): `1000 kHz` pixel-clock tolerance on `set_mode`.
7. **`XeGfxDisplay.cpp` + `nvrm-agdc.cpp`**: Publish `"NVRMTiming"` (13-word NVK5 timing) from `XeGfxDisplay` so `XeGfxAGDC` stops falling back to `2560×1600@165Hz`.
8. **`xg_display_hook.c:1783, 2691`**: Guard `force_dsc` with `drm_dp_sink_supports_dsc(edp->dp.dsc_dpcd)` (verify actual DSC/link-rate output in K1/K2a `debug.xegfx_disp` first).
9. **`Fromnowon 0002` (adapted without `fBlanked`) + `0034`**: Persistent NVRAM backlight (`xegfx-b1-user-pct`) + `brightness-probe` / `linear-brightness-probe` CoreDisplay slider sync.
10. **Carry forward FLMH MTL Media GT1 coherence fixes** (when enabling GT1 / `Fromnowon 0030`): real `x86_64` `clflush+mfence` in `xg_vm_x_flush()`, `GT_MEDIA` ADS & CTB clflush, GT1 init isolation, and bounded contiguous shmem (`0028`+`0035`).
11. **`tools/install-m3d.py` & `m3db-preflight.sh`** (if used): Accept `0x7d558086` / `<557d0000>`.

### Optional / Deferred (P2 & Phase 4)

12. **(P2)** Bump `XG_KMS_PLANE_MAX_H` / `XEGFX_KMS_PLANE_MAX_H` (`2400 -> 2560`) and `NV_XE_FLIP_MAX_PAGES` (`10240 -> 10624`) to unlock `1920×1280` 3:2 HiDPI.
13. **(P2)** Sync `fMeasuredModes[i].info.imageWidth/Height` from `fConn.panelWidthMm/HeightMm` (`300×200 mm`) after `loadNubEdid()`.
14. **(Phase 4 — S0ix)** Build/port missing `xg_i915_pm.c` + `gSleepGateClosed` + `setSleepBlank()` base before applying `Fromnowon 0005/0007/0008/0009` and enabling `xegfx.dyn_psr=1` (`0018/0019`, verify OLED PSR1 separately).
