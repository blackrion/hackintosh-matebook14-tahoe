# Phase 3 Stage K1 Independent Pre-Reboot Preflight Report

**Overall Verdict: PASS — SAFE TO REBOOT FROM EXTERNAL USB (`TAHOE_OC`) FOR STAGE K1 (`xegfx-disp-kms=1`)**

Independent strictly read-only verification completed on 2026-12-08 after `@tree-builder [usb-ready]` (#15) and `@abi-auditor [sys-ready]` (#16). No live system files, ESPs, or NVRAM were modified; no reboot was performed.

---

## 1. Internal `OC_ESP` (`disk0s4`) & `disk0s1` Safety — **PASS**

- `mount` confirms neither `disk0s1` (Windows ESP) nor `disk0s4` (`OC_ESP`) is mounted; both were left 100% untouched throughout Phase 1–3 staging.
- Note: Because `/Library/Extensions` now carries the KMS AuxKC set (`XeGfxAccel 0.1` + `XeGfxAGDC 0.1` + `XeGfxDisplay 0.5` + `XeGfxIntelFB 0.10.9`), returning permanently to the internal `OC_ESP` daily baseline should be preceded by `sudo bash /Library/XeGfx/rollback-kms.sh`. (If accidentally booted from `OC_ESP`, `XeGfxDisplay 0.5` declines cleanly without `-xedisp=1` / `XeGfxDisplayNub` and `XeGfxIntelFB 0.10.9` still renders a console/desktop so rollback remains reachable.)

## 2. External USB `/Volumes/TAHOE_OC` (`disk2s1`) — **PASS**

| Check | Verified Result |
| :--- | :--- |
| **Target Disk** | `/dev/disk2s1`, Volume `TAHOE_OC`, MS-DOS FAT32, USB External, 30.2 GB free. |
| **Backup** | `/Volumes/TAHOE_OC/EFI.pre-kms-bak/` exists (created 2026-12-08 09:22). |
| **`ocvalidate`** | `Completed validating /Volumes/TAHOE_OC/EFI/OC/config.plist in 1 ms. No issues found.` |
| **KMS `XeGfx.kext`** | SHA-256 `43e9e78d2345cb693215177ba00b0150a311ed6d469ecfa040925fdad7f9c28e` matches `<workspace>/kms-staging/out/XeGfx.kext` byte-for-byte; `codesign --verify --strict` PASS (`valid on disk`). |
| **`boot-args`** | Contains `-xedisp=1`, `xegfx.nvram_trace=0`, `xegfx_gt_min=1200`, `xegfx.irqoff_check=0`, `xegfxagdc_fbcapex=1`, `xegfxaccel_gpufb=1`; `NVRAM/Delete` includes `boot-args`. |
| **Safety Flags** | `NVRAM/WriteFlash = False`, `Misc/Boot/ShowPicker = True`, `Timeout = 5`. |
| **S0ix Isolation** | Enabled S0ix kexts: `[]`; Enabled `SSDT-DEEPIDLE` ACPI: `[]`; no `-s0ix*` boot-args. |

*(Non-blocking note: `TAHOE_OC` preserves pre-existing `-vi2c-force-polling` in `boot-args`, harmless for K1 graphics bring-up.)*

## 3. AuxKC, `/Library/Extensions` & LaunchDaemons — **PASS**

- `/Library/LaunchDaemons/`: `org.flmh.xegfx-desktop.plist` is absent/booted out (backed up in `/Library/XeGfx/backup-pre-kms-20261208/`).
- `/Library/Extensions/`: contains `XeGfxDisplay.kext`, `XeGfxAccel.kext`, `XeGfxAGDC.kext`, `XeGfxIntelFB.kext` (all 4 pass `codesign --verify --strict`); **`XeGfx.kext` is ABSENT** (ESP-only, zero duplicate-bundle risk).
- `kmutil inspect --show-kext-uuids` on `/Library/KernelCollections/AuxiliaryKernelExtensions.kc` (`C890BAA6-ED7C-E7F7-C1F3-43D9E86E506A`, 2,048,000 B):
  - `org.watchthelight.XeGfxDisplay 0.5` (`77818ABC-4F09-3741-9B4D-55DD557390C0`, sha256 `07a7a788...`)
  - `org.watchthelight.XeGfxAccel 0.1` (`674A792A-AFBA-39A6-973C-181D1678BE6B`, sha256 `4ec0bc23...`)
  - `org.watchthelight.XeGfxAGDC 0.1` (`A4FD5402-FC5A-3B94-A63C-BAAD10EEB1EC`, sha256 `dda3c30e...`)
  - `org.watchthelight.XeGfxIntelFB 0.10.9` (`8C66B117-08D6-3D6E-8EC5-319AC9E45476`, sha256 `ab00826a...`)
  - `org.watchthelight.XeGfx`: **NOT PRESENT** in AuxKC.

## 4. Userland `XeMTLDriver.bundle` & `/Library/GPUBundles/xemtl/` — **PASS**

- **Code signing**: `XeMTLDriver.bundle` (`--deep`), `NVMTLDriver.bundle` (`--deep`), `libdrm.2.dylib`, `libvulkan_intel.dylib`, and `libxemtl_translate.dylib` all pass `codesign --verify --strict`.
- **Dynamic linkage (`otool -L`)**: Zero missing or `/Library/GPUBundles/nvmtl/*` cross-references; `libvulkan_intel.dylib` links cleanly to `/Library/GPUBundles/xemtl/libdrm.2.dylib`, and `XeMTLDriver.bundle/Contents/MacOS/air-runtime/libLLVM.dylib` is present (`146 MB`, in-process AIR path; `air-opt` is not required).
- **ICD & Config**: `/Library/GPUBundles/xemtl/intel_icd.json` points to `/Library/GPUBundles/xemtl/libvulkan_intel.dylib`; `/Library/GPUBundles/xemtl/nvrm610.conf` sets `INTEL_DEBUG=nofc`, `NVMTL_FBFETCH_WS=1`, `NVMTL_XE_UNIFIED=1`.
- **Allowlist**: Verified binary reads `/Library/GPUBundles/xemtl-allow.txt` and checks `debug.xegfxaccelfb=1` for `!`-prefixed entries (`!WindowServer`, `!loginwindow`, `!Terminal`, `!WallpaperAgent`, etc.) plus `*` catch-all.
- **Coexistence**: `/Library/GPUBundles/NVMTLDriver.bundle`, `/Library/GPUBundles/nvmtl/`, and `/Library/GPUBundles/nvmtl-allow.txt` are intact and untouched.

## 5. Rollback Script, Backup, NVRAM Encoding & `pmset` — **PASS**

- **Rollback & Backup**:
  - `/Library/XeGfx/rollback-kms.sh` and `<workspace>/kms-staging/rollback-kms.sh` are byte-identical (`4,132 B`, `755`), pass `bash -n`, and cleanly remove `XeGfxDisplay.kext`, restore `XeGfxAccel 0.9.7` / `XeGfxAGDC 0.1.1` / `XeGfxIntelFB 0.10.9` from `/Library/XeGfx/backup-pre-kms-20261208/`, validate & install rebuilt AuxKC + `kcditto && sync`, restore `org.flmh.xegfx-desktop.plist`, and clear all 9 `xegfx-disp-*` / `xegfx-b1-user-pct` NVRAM keys.
  - `/Library/XeGfx/backup-pre-kms-20261208/` verified complete (`XeGfxAccel.kext`, `XeGfxAGDC.kext`, `XeGfxIntelFB.kext`, `AuxiliaryKernelExtensions.kc`, `org.flmh.xegfx-desktop.plist`, `auxkc-inspect.txt`).
- **NVRAM raw 4-byte little-endian verification (`nvram -x -p`)**:
  - `xegfx-disp-kms`: `01000000` (`u32_le = 1` -> **Stage K1 read-only adoption**)
  - `xegfx-disp-phase`: `01000000` (`u32_le = 1` -> inert S2)
  - `xegfx-disp-trial`: `00000000` (`u32_le = 0` -> `XeGfxFBClaim` declines; `XeGfxIntelFB 0.10.9` retains `.Display_boot`)
  - `xegfx-disp-expose`: `01000000` (`u32_le = 1`)
  - `xegfx-disp-fail`: `00000000` (`u32_le = 0`)
  - `xegfx-disp-starts`: `00000000` (`u32_le = 0`)
  - `xegfx-disp-bootarm`: `01000000` (`u32_le = 1` -> auto-runs Stage 1–4 K1 readout on boot)
  - *(Note: `xegfx-media-gt = 03000000` remains from baseline and is safely ignored by `XeGfx 0.0.44`.)*
- **`pmset -g`**: `SleepDisabled 1`, `sleep 0`, `standby 0`, `hibernatemode 0`.

---

## Expected Stage K1 Boot & Post-Boot Checks (User Action Only)

1. Manually reboot and select **`TAHOE_OC`** (USB) in BIOS/OpenCore picker (do NOT boot internal `OC_ESP`).
2. Desktop should come up safely via `XeGfxIntelFB 0.10.9` (`.Display_boot`), while `XeGfx 0.0.44` performs read-only i915 K1 eDP readout without touching display registers.
3. After login, capture read-only K1 evidence:
   ```sh
   sysctl debug.xegfx_env debug.xegfx_disp debug.xegfx_stage debug.xegfxaccelfb
   ioreg -r -c XeGfxDisplayNub -l | head -n 60
   ```
   Key fields to verify in `debug.xegfx_disp` before advancing to K2a/K2:
   - `kms: dp rev ... max_rate ... lanes ... dsc ...` (confirms HBR3×4 uncompressed vs HBR2+DSC on `EDO142`)
   - `kms: fixed[0] 2880x1920 clock 798720 kHz ...` (confirms DisplayID 2.0 mode parsing)
   - `kms: crtc pipe A active 1 ...` and `i915_enable_dpcd_backlight=3` backlight readout (confirms VBT + Intel HDR DPCD `0x340` probe).
4. Emergency rollback (if needed): boot with `-xeintelfbnohidpi` or single-user/OC_ESP and run `sudo bash /Library/XeGfx/rollback-kms.sh`.
