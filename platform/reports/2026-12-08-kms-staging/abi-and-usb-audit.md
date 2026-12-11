# macOS 26.7.3 (`25G342`) Kernel ABI, Build-Toolchain & `TAHOE_OC` Testbed Audit

**Target Host**: HUAWEI MateBook 14 2024 (`FLMH-XX-PCB`, Core Ultra 5 125H / Meteor Lake `8086:7D55`)  
**Audited OS / Kernel**: `macOS 26.7.3 (25G342)` · `Darwin 25.6.0` (`xnu-12377.161.15.701.48~2/RELEASE_X86_64`)  
**Scope**: Read-only audit of existing `25G342` build/ABI pipeline, ArrowWhatever (`555fbb2f`) + Fromnowon (`4da046f`) ABI assumptions against live `25G342` kernel collections, AuxKC/rollback safety, and `/Volumes/TAHOE_OC` USB testbed readiness.

---

## 1. Executive Verdict

- **Kernel ABI (`26.7.1`/`25G241`/`25A354` -> `26.7.3 25G342`): GREEN (100% verified against live `BootKC`/`SysKC`)**.
  - `xnu-allow.txt`: **72/72** symbols exported in `25G342` `BootKernelExtensions.kc` (0 missing).
  - `IOFramebuffer` (`XeGfxDisplay`): `IOFramebuffer.h` is **byte-identical** between `MacOSX15.4.sdk` and `MacOSX26.5.sdk`; `XeGfxDisplay.cpp` passes `-fsyntax-only` cleanly on both SDKs; all overridden methods exist in `25G342` `IOGraphicsFamily`.
  - `IOAcceleratorFamily2` (`487.4.4`, `XeGfxAccel`): **68/68** hardcoded vtable byte offsets in `tahoe_fwd.h` (`-DNM_TAHOE`) match live `25G342` `SystemKernelExtensions.kc` to the exact byte (0 mismatches); all 7 Tahoe retyped enum signatures match; **all 11 hardcoded `25G241` private struct offsets** (`IOGraphicsAccelerator2+0x178`, `IOSurface+0x40/+0x50/+0x228/+0x22c`, `IOSurfaceDeviceCache+0x10/+0x18/+0x20/+0x30/+0x48/+0x54`) are disassembly-verified exact matches in live `25G342`.
  - `AppleGraphicsDeviceControl` (`XeGfxAGDC`): `sizeof == 0x110` disassembly-verified (`mov $0x110, %ecx` in `MetaClass::MetaClass`), all vtable slots (`vendor_doDeviceAttribute` x2 + `_RESERVED0..7`) match `AppleGraphicsDeviceControl_re.h`; `nvrm-agdc.cpp` passes `-fsyntax-only` on both SDKs.
- **Build Split (Local vs GitHub Actions)**:
  - **All 5 kexts + `XeMTLDriver.bundle` can be built locally on this Mac** once external source deps are fetched (local CLT has `Apple clang 21.0.0`, BOTH `MacOSX15.4.sdk` and `MacOSX26.5.sdk`, `python3 3.13.18`, `kmutil`, `kcditto`, `Vulkan-Headers`, and live `BootKC`/`SysKC`).
  - **`libdrm` and `Mesa ANV` should be built on GitHub Actions (`macos-15`)** (or after `brew install`), because this Mac lacks `meson`, `ninja`, `cmake`, `llvm@20`, `spirv-tools`, `glslang`, `mako`/`pyyaml`/`packaging`, and `rustc`/`cargo` (reuse existing `/Library/GPUBundles/nvmtl/libnvmtl_translate.dylib`). `tools/anv/minininja.py` only performs incremental rebuilds of an *already* Meson-configured `build.ninja` tree.
- **3 Mandatory Safety Fixes Before Phase 3 Install**:
  1. **Keep `XeGfx.kext` ESP-ONLY (never pass `--core` to `install-m3d.py`)**: putting `XeGfx.kext` into `/Library/Extensions` + AuxKC collides with internal `OC_ESP/EFI/OC/Kexts/XeGfx.kext` (`0.0.48`) and breaks `rollback-auxkc.sh`.
  2. **Fix `install-m3d.py` / `m3d-install.sh` bugs + add `kcditto`**: `install-m3d.py` never calls `kcditto`; `m3d-install.sh` hardcodes `IOPCIMatch='0x7d678086'` and stale `IOClass='XeGfxFramebuffer'` (broken after `0018`); `XeGfxDisplay/Info.plist` `XeGfxFBClaim` only matches `0x7d678086` (must add `0x7d558086`).
  3. **Extend rollback beyond `rollback-auxkc.sh`**: existing `rollback-auxkc.sh` does not restore `XeGfxAGDC.kext`, does not remove `XeGfxDisplay.kext`, and does not clear `xegfx-disp-*` NVRAM gates.

---

## 2. Existing `25G342` Build & ABI Pipeline vs Local Toolchain

### 2.1 Live Machine & Toolchain Ground Truth

| Item | Observed Value |
| --- | --- |
| OS / Kernel | `macOS 26.7.3 (25G342)` · `Darwin 25.6.0` (`xnu-12377.161.15.701.48~2/RELEASE_X86_64`) |
| Kernel Collections | `/System/Library/KernelCollections/BootKernelExtensions.kc` (67.6 MB, 204 entries) & `SystemKernelExtensions.kc` (369.2 MB, 172 entries) — readable |
| SIP (`csr-active-config`) | `0x00000a43` (`430a0000`): Kext Signing, FS Protections, NVRAM Protections disabled |
| Xcode CLT & Compiler | `/Library/Developer/CommandLineTools` · `Apple clang 21.0.0 (clang-2100.1.1.101)` (`x86_64-apple-darwin25.6.0`) |
| Installed SDKs | **`MacOSX15.4.sdk`** (`MacOSX15.sdk`) AND **`MacOSX26.5.sdk`** (`MacOSX.sdk`, `MacOSX26.sdk`) — both have `Kernel.framework/Headers` |
| Local Tools Present | `python3` (3.13.18), `git`, `gh`, `kmutil`, `kextutil`, `kcditto`, `iasl`, `ocvalidate` (`tools/bin/ocvalidate`) |
| Local Tools Missing | `meson`, `ninja`, `cmake`, `llvm@20`, `spirv-tools`, `glslang`, `bison`/`flex`, `rustc`/`cargo`, Python `mako`/`pyyaml`/`packaging` |
| Local Pre-existing Deps | `upstream/deps/Vulkan-Headers` (for `XeMTLDriver`/`NVMTLDriver`), `subsystems/wireless/ci_wifi_repo/upstream/MacKernelSDK` (`62de794b8a`, only needed by Wi-Fi/I2C, NOT XeGfx stack), `/Library/GPUBundles/nvmtl/libnvmtl_translate.dylib` (14.9 MB) |
| Live Loaded Graphics Stack | ESP: `XeGfx 0.0.48`, `UEFIGraphicsFB 1.0.0`; AuxKC: `XeGfxAccel 0.9.7`, `XeGfxIntelFB 0.10.9`, `XeGfxAGDC 0.1.1`; LaunchDaemon: `org.flmh.xegfx-desktop.plist` (`activate-gpu-desktop.sh --autostart`) |

### 2.2 Existing `hackintosh-matebook14-tahoe` CI Pipeline (`subsystems/wireless/ci_wifi_repo/` & `.github/workflows/`)

| Component | Current Builder / Workflow | Pinned Upstream Sources | ABI Gate / Notes |
| --- | --- | --- | --- |
| `XeGfx.kext` | `subsystems/wireless/ci_wifi_repo/build_xegfx_xenext_flmh.py` (`build.yml`, `macos-15`) | `WTLIntelGfx 38004307`, `drm-kmod c16de0f9`, `freebsd-src 6c2e1cd3`, `linux-firmware f2a23165093f` (GuC+HuC+GSC) | Uses synthetic `XEGFX_KPI_CACHE` from `xnu-allow.txt` + `NO_LINKCHECK=1` (no `kcabi` on runner); checks `baseline_xegfx_symbols.json` + shadow check |
| `XeGfxAccel.kext` | `subsystems/wireless/ci_wifi_repo/build_xegfxaccel_flmh.py` (`build.yml`, `macos-15`) | `WTLIntelGfx 972d75a3`, `samwu07 d7e7ec7d`, `open-gpu-kernel-modules 615.78.08` + Fromnowon 0013 + AW 0036/0029 | Strips `-DNM_TAHOE` (901 undef syms vs `baseline_xegfxaccel_symbols.json`); works because `25G342` `kmutil` still resolves non-external `n_type=0x0e` symbols in `IOAcceleratorFamily2 487.4.4` |
| `XeGfxIntelFB.kext` | `subsystems/wireless/ci_wifi_repo/build_xegfxintelfb_flmh.py` (`build.yml`, `macos-15`) | `WTLIntelGfx 137618a5`, `zdienos 22635373` | Adds `0x7d558086 0x7d678086` + `APP0002` `XeGfxBacklight` (DPCD `0x340`) |
| `XeGfxAGDC.kext` | Prebuilt `0.1.1` from `vendor/releases/xegfx-drivers-20261123-0001.zip` | No `ci_wifi_repo` builder yet | ArrowWhatever builds from `nvgfx-core-5a19a73/build/nvgfx/build_xegfxagdc.sh` (pure CLT `clang++`, zero external deps) |
| `libdrm.2.dylib` | `subsystems/wireless/ci_wifi_repo/build_libdrm_flmh.py` (`build.yml`, `macos-15`) | `libdrm b97cbde1` + WTL patches + Fromnowon 0014 + AW 0032 | Requires `meson` + `ninja`; already matches ArrowWhatever's `b97cbde1` base! |
| `Mesa ANV` | `subsystems/wireless/ci_wifi_repo/build_mesa_anv_flmh.py` (`build-mesa-anv.yml`, `macos-15`) | `Mesa bffd9194` + `SPIRV-LLVM-Translator v20.1.19` + `llvm@20` + WTL + FLMH patches | Requires `meson`/`ninja`/`cmake`/`llvm@20`/`spirv-tools`/`glslang`; matches ArrowWhatever's `bffd9194` base! Note: performs 2-pass zero-weak-import relink |
| `NVMTLDriver.bundle` | Local `macos/modules/metal-renderfix/build_nvmtl_bundle.sh` | `WTLIntelGfx 137618a` + `samwu07` + `0002..0020` | Pure local `xcrun clang -bundle` + `Vulkan-Headers` (same for `XeMTLDriver.bundle`) |

### 2.3 Local vs CI Recommendation for KMS Migration

- **Build locally on this Mac**: `XeGfx.kext`, `XeGfxDisplay.kext`, `XeGfxAccel.kext`, `XeGfxAGDC.kext`, `XeGfxIntelFB.kext` (or keep existing `0.10.9`), and `XeMTLDriver.bundle`.
  - Local Mac advantage: direct `kmutil libraries -p <kext> --undef-symbols` and real `BootKernelExtensions.kc` / `SystemKernelExtensions.kc` verification against live `25G342` before installing!
  - Local deps still needed (matches `@tree-builder` inventory): `drm-kmod c16de0f9`, `freebsd-src 6c2e1cd3` (sparse `sys/`), `linux-firmware` (`mtl_guc_70.bin`, `LICENSE.i915`, + DMC/HuC/GSC if enabled), `open-gpu-kernel-modules 610.57.04` (or `615.78.08` — verify header compat), and `kcabi` (or use `NO_LINKCHECK=1` + local `kpi_check.py` / `shadow_check.py` against live `BootKC`).
- **Build on GitHub Actions (`macos-15`)**: `libdrm.2.dylib` and `libvulkan_intel.dylib` (reusing existing `build-mesa-anv.yml` / `build.yml` workflows with `ArrowWhatever 0032/0033` + Fromnowon `0014/0025/0027/0031`). For `libnvmtl_translate.dylib`, reuse the existing `/Library/GPUBundles/nvmtl/libnvmtl_translate.dylib` (no Rust toolchain needed).

---

## 3. `26.7.3 (25G342)` Kernel ABI Audit of ArrowWhatever (`0015/0018/0021/0025` & Core/Accel/AGDC/Tools)

### 3.1 Verified Live `25G342` Kernel Collection Symbol & Layout Checks

| Subsystem | Checked Artifact / Assumptions | Live `25G342` Result | Status |
| --- | --- | --- | --- |
| **XNU BootKC** (`XeGfx`) | `gpu/xegfx/tools/xnu-allow.txt` (72 KPI symbols) | **72/72** exported in `25G342` `BootKernelExtensions.kc` (0 missing) | **PASS** |
| **`IOFramebuffer`** (`XeGfxDisplay` `0015/0018/0021/0025`) | `IOFramebuffer.h` (`MacOSX15.4.sdk` vs `MacOSX26.5.sdk`), 98 `IOFramebuffer` vtable slots, `setGammaTable` (4- & 5-arg), `getVBLTime`, `validateDetailedTiming`, `setDetailedTimings`, `setCursorImage/State`, `getDDCBlock`, `deliverFramebufferNotification`, `open`/`close` | `IOFramebuffer.h` **0-line diff** between 15.4 & 26.5 SDKs; all overridden symbols exported in `25G342` `IOGraphicsFamily` (1207 exports); `XeGfxDisplay.cpp` passes `-fsyntax-only` (`exit=0`) on both SDKs | **PASS** |
| **`IOAcceleratorFamily2 487.4.4`** (`XeGfxAccel` `-DNM_TAHOE`) | `kexts/NVRM/accel/tahoe_fwd.h` (68 naked tail-jump slots with hardcoded byte offsets `8*(2+idx)` into 13 base vtables, generated against `26.7.1` KDK) | **68/68 exact vtable slot matches (0 mismatches)** decoded from live `25G342` `SystemKernelExtensions.kc` chained fixups! | **PASS** |
| **`IOAcceleratorFamily2 487.4.4`** (7 retyped methods) | `IOAccelLegacySurface::{set_shape, set_shape_backing_length_ext, surface_lock_options, surface_unlock_options}`, `IOAccelLegacyDisplayPipe::setStereo`, `IOAccelLegacyDisplayMachine::setStereo`, `IOAccelGLContext2::processSwap` | All 7 enum-typed signatures in `nvgfx-core-5a19a73/kexts/NVRM/accel/iofam/` match `25G342` `IOAcceleratorFamily2` exports (`eIOAccelSurfaceShapeBits`, `eLockType`, `IOAccelStereoMode`, `eDoSwap`) | **PASS** |
| **`IOSurface 393.5.11` & `IOGraphicsAccelerator2` private offsets** (`nvrm-accel.cpp`) | Hardcoded `macOS 25G241` offsets in `nvXeDcAccelId`, `nvXePoCurrent`, `nvAccelSurfDirty`: `IOGraphicsAccelerator2+0x178`; `IOSurface+0x40` (cache list), `+0x50` (`IOLock*`), `+0x228` (`roLocks`), `+0x22c` (`rwLocks`); `IOSurfaceDeviceCache+0x10` (`surf`), `+0x18` (`key`), `+0x20` (`ctx`), `+0x30` (`next`), `+0x48` (`accelId`), `+0x54` (`plane`) | **11/11 offsets disassembly-verified exact matches** in live `25G342` `BootKC` (`IOSurface`) & `SysKC` (`IOAcceleratorFamily2::deviceCacheForIOSurface`) | **PASS** |
| **`AppleGraphicsDeviceControl`** (`XeGfxAGDC`) | `AppleGraphicsDeviceControl_re.h`: `sizeof == 0x110` (`15.7.9` assertion), vtable slots `vendor_doDeviceAttribute` (2 overloads) + `_RESERVED0..7` | Disassembly of `MetaClass::MetaClass` proves `mov $0x110, %ecx` (**`0x110` exact**); vtable slots `266..275` match 100%; `nvrm-agdc.cpp` passes `-fsyntax-only` (`exit=0`) on both SDKs | **PASS** |
| **`tools/apple-kc/kcx.py`** | Mach-O fileset extraction from x86_64 KernelCollections | Verified compatible with `25G342` `BootKC` & `SysKC` (`LC_FILESET_ENTRY 0x80000035`) | **PASS** |

> **Recommendation on `-DNM_TAHOE` for `XeGfxAccel`**: Build ArrowWhatever's `XeGfxAccel` **WITH `-DNM_TAHOE`** (`build/nvgfx/build_nvaccel.sh xegfxaccel`). All 68 vtable offsets are verified exact on `25G342`, and `-DNM_TAHOE` avoids relying on `kmutil` tolerating non-external (`n_type=0x0e`) `IOAcceleratorFamily2` symbols. Always run `kmutil libraries -p <kext> --undef-symbols` on the built kexts before touching AuxKC.

### 3.2 Script & Packaging Traps Found in ArrowWhatever `tools/` (Must Fix Before Build/Install)

1. **`tools/build-xegfxdisplay.sh` (line 18)**: Defaults `KEXTROOT` to `$HERE/nvrmfb-adapter/kexts/XeGfxDisplay`, whereas the patched `nvgfx-core-5a19a73` tree has `kexts/XeGfxDisplay`. Must invoke with:
   `KEXTROOT=<workspace>/kms-staging/nvgfx-core-5a19a73/kexts/XeGfxDisplay SDKROOT=/Library/Developer/CommandLineTools/SDKs/MacOSX15.4.sdk bash tools/build-xegfxdisplay.sh`
2. **`kexts/XeGfxDisplay/Info.plist` (line 79)**: `XeGfxFBClaim` has `<key>IOPCIMatch</key><string>0x7d678086</string>` (Arrow Lake only). **Must change to `0x7d558086 0x7d678086`** (or `0x7d558086`) so `XeGfxFBClaim` claims MateBook 14's Meteor Lake GPU and retires `XeGfxIntelFB`.
3. **`tools/m3d-install.sh` (lines 193, 198)**: Hardcodes two broken assertions:
   - `IOPCIMatch='0x7d678086'` (fails once `7D55` is added);
   - `fb.get('IOClass') != 'XeGfxFramebuffer'` (already broken after ArrowWhatever `0018` renamed `IOClass` to `XeGfxIntelKMSFramebuffer`!).
4. **`tools/preflight-m3d.sh` (lines 39-46)**: Expects `$ND/nvrmfb-adapter/...`, marker `"0.5-s3"`, and `XeGfxIntelFB` version `"0.5"` (our baseline is `0.10.9`).
5. **Metal plugin contract (`tools/xegfx_metal_contract.py` & `kexts/NVRM/accel/xe/Info.plist`)**: Requires `MetalPluginName = ../../../Library/GPUBundles/XeMTLDriver` and `MetalPluginClassName = XeMTLDevice` (uses `/Library/GPUBundles/xemtl/` and `/Library/GPUBundles/xemtl-allow.txt`). **Benefit**: installs cleanly *alongside* our golden `NVMTLDriver.bundle` + `/Library/GPUBundles/nvmtl/` without overwriting it!

---

## 4. AuxKC / `install-m3d.py` vs `rollback-auxkc.sh` — Exact Safety & Rollback Architecture

### 4.1 Critical Shared-Volume & Duplicate-Bundle-ID Hazard

- **Fact**: OpenCore on `/Volumes/TAHOE_OC` isolates **injected kexts (`XeGfx.kext`, `UEFIGraphicsFB.kext`), ACPI, and `boot-args`**, keeping internal `OC_ESP` (`/dev/disk0s4`) 100% untouched.
- **HOWEVER**, `/Library/Extensions/`, `/Library/KernelCollections/AuxiliaryKernelExtensions.kc`, `/Library/GPUBundles/`, `/Library/LaunchDaemons/`, and NVRAM live on the **shared internal macOS volume / NVRAM** — both `TAHOE_OC` and internal `OC_ESP` read them!
- **Hazard #1 (Duplicate `org.watchthelight.XeGfx`)**: ArrowWhatever's `install-m3d.py --core ...` copies `XeGfx.kext` into `/Library/Extensions/XeGfx.kext` and compiles it into `AuxiliaryKernelExtensions.kc`. Our internal `OC_ESP` injects `XeGfx.kext 0.0.48` via OpenCore `Kernel.Add`. Having `org.watchthelight.XeGfx` in **both** AuxKC and `OC_ESP` causes a duplicate bundle ID collision on any `OC_ESP` boot and violates our repo invariant (`check_invariants.py:480` + `rollback-auxkc.sh:11`).
  - **Safe Design**: **Keep `XeGfx.kext` ESP-ONLY!** Both ArrowWhatever's `XeGfx.kext` (`0.0.44`+patches) and our current `XeGfx.kext` (`0.0.48`) have the exact same `Info.plist` personality (`IOResources` / `IOResourceMatch = XeGfxArm`) and `OSBundleLibraries` (`AppleACPIPlatform`, `IOPCIFamily`, `kpi.*` — zero `SysKC` deps). Put the new KMS `XeGfx.kext` ONLY in `/Volumes/TAHOE_OC/EFI/OC/Kexts/XeGfx.kext` and **NEVER pass `--core` to `install-m3d.py`** (and never place `XeGfx.kext` in `/Library/Extensions`).
  - Meanwhile, `XeGfxDisplay.kext`, `XeGfxAccel.kext`, and `XeGfxAGDC.kext` depend on `SysKC` (`IOGraphicsFamily`, `IOAcceleratorFamily2`, `AppleGraphicsDeviceControl`), so they MUST be installed into `/Library/Extensions` + AuxKC.
- **Hazard #2 (Missing `kcditto`)**: `install-m3d.py` (lines 243-246) replaces `/Library/KernelCollections/AuxiliaryKernelExtensions.kc` and `fsync`s it, **without running `kcditto`**. On Tahoe `26.7.3`, always run `sudo kcditto && sync` after updating AuxKC so Preboot receives the updated collection.
- **Hazard #3 (`-xedisp=1` Boot-Arg Isolation Shield)**: `XeGfxDisplay::probe()` declines completely unless `-xedisp=1` is present in `boot-args`. Because `-xedisp=1` will ONLY be added to `TAHOE_OC/EFI/OC/config.plist` (NEVER to `OC_ESP`), booting internal `OC_ESP` automatically bypasses `XeGfxDisplay` and falls back to `XeGfxIntelFB 0.10.9`!
- **Hazard #4 (LaunchDaemon Race)**: Live `/Library/LaunchDaemons/org.flmh.xegfx-desktop.plist` runs `activate-gpu-desktop.sh --autostart` at boot. Disable it (`sudo bash /Library/XeGfx/desktop/activate-gpu-desktop.sh --daemon off`) before Phase 3 KMS trials so it cannot race with `m4a2-bootguard` or arm the legacy stack.

### 4.2 Gaps in Existing `rollback-auxkc.sh` & Verified Golden Backups

Verified golden AuxKC backups already exist on disk:
- `/Library/XeGfx/backup-native-hidpi-20261206-pre-23477de/` — contains verified `AuxiliaryKernelExtensions.kc` (`XeGfxAccel 0.9.7` + `XeGfxIntelFB 0.10.9` + `XeGfxAGDC 0.1.1`) plus all 3 `.kext` bundles.
- `/Library/XeGfx/backup-native-hidpi-20261206-pre-b993004/` — second verified golden backup.

**Gaps in current `macos/rollback-auxkc.sh`** when rolling back from a KMS trial:
1. Only restores `XeGfxAccel.kext` and `XeGfxIntelFB.kext` in `/Library/Extensions` — **misses `XeGfxAGDC.kext`** (line 55).
2. Does **not remove `/Library/Extensions/XeGfxDisplay.kext`**.
3. Does **not clear `xegfx-disp-*` NVRAM keys** (`xegfx-disp-kms`, `xegfx-disp-phase`, `xegfx-disp-trial`, `xegfx-disp-expose`, `xegfx-disp-starts`, `xegfx-disp-fail`, `xegfx-disp-bootmode`, `xegfx-disp-bootarm`).
4. Without `--keep-bootarg`, it mounts `OC_ESP` (`disk0s4`) to clean `-xeintelfbnohidpi`. To keep internal `OC_ESP` strictly untouched during Phase 3, always pass `--keep-bootarg`!

### 4.3 Exact Phase 3 Safety & Rollback Protocol (Internal `OC_ESP` Untouched)

1. **Before any Phase 3 install**:
   - Seal a fresh golden snapshot (`make seal-golden` or copy live `/Library/Extensions/{XeGfxAccel,XeGfxAGDC,XeGfxIntelFB}.kext` + `/Library/KernelCollections/AuxiliaryKernelExtensions.kc` to `/Library/XeGfx/backup-pre-kms-20261208/` AND onto `/Volumes/TAHOE_OC/kms-rollback/`).
   - Disable legacy autostart daemon: `sudo bash /Library/XeGfx/desktop/activate-gpu-desktop.sh --daemon off`.
   - Back up `/Volumes/TAHOE_OC/EFI` -> `/Volumes/TAHOE_OC/EFI-backup-pre-kms-20261208`.
2. **During Phase 3 install**:
   - Put KMS `XeGfx.kext` ONLY in `/Volumes/TAHOE_OC/EFI/OC/Kexts/XeGfx.kext` (never `/Library/Extensions`).
   - Install ONLY `XeGfxDisplay.kext`, `XeGfxAccel.kext`, `XeGfxAGDC.kext` into `/Library/Extensions` (leaving `XeGfxIntelFB.kext 0.10.9` untouched as fallback!), rebuild AuxKC via `kmutil create -n aux ...`, verify via `kmutil inspect -a x86_64 -A`, then run `sudo kcditto && sync`.
   - Install `XeMTLDriver.bundle` + `/Library/GPUBundles/xemtl/` alongside (not replacing) `NVMTLDriver.bundle` + `/Library/GPUBundles/nvmtl/`.
3. **One-command full rollback to golden baseline (zero `OC_ESP` writes)**:
   - Boot internal `OC_ESP` (or boot `TAHOE_OC` with `-xeintelfbnohidpi` / Reset NVRAM if black screen).
   - Run:
     1. `sudo rm -rf /Library/Extensions/XeGfxDisplay.kext /Library/Extensions/XeGfx.kext`
     2. Restore `XeGfxAGDC.kext` (`0.1.1`) from `/Library/XeGfx/backup-native-hidpi-20261206-pre-23477de/XeGfxAGDC.kext` (`ditto --norsrc --noextattr`, `chown -R root:wheel`, `chmod -R 755`, `codesign --verify --strict`).
     3. Delete all KMS NVRAM keys: `for k in xegfx-disp-kms xegfx-disp-phase xegfx-disp-trial xegfx-disp-expose xegfx-disp-starts xegfx-disp-fail xegfx-disp-bootmode xegfx-disp-bootarm; do sudo nvram -d "$k" 2>/dev/null || true; done`
     4. Run `sudo bash <repo>/macos/rollback-auxkc.sh --keep-bootarg` (restores `XeGfxAccel 0.9.7` + `XeGfxIntelFB 0.10.9` + golden `AuxiliaryKernelExtensions.kc` + `kcditto && sync`).
     5. Re-enable `activate-gpu-desktop.sh --daemon on` if desired, and reboot to `OC_ESP`.

---

## 5. `/Volumes/TAHOE_OC` USB Testbed Audit (Read-Only, SMBIOS Redacted)

### 5.1 Current Layout & Health

- **Partition**: `/dev/disk2s1` (GPT, Microsoft Basic Data / FAT32, `29 GiB` total, `1.1 GiB` used, **`28 GiB` free** — ample space for EFI backups, rollback snapshots, and logs).
- **Bootloaders / Drivers / Tools**: `EFI/BOOT/BOOTx64.efi`, `EFI/OC/OpenCore.efi` (626 KB, Dec 7), `OpenRuntime.efi`, `ResetNvramEntry.efi`, `ToggleSipEntry.efi`, `OpenShell.efi` — all present and enabled.
- **ACPI (`EFI/OC/ACPI/`)**: All 10 enabled AMLs match `efi_reference` 1:1 (`DSDT-FLMH-SCOPE`, `APIC-FLMH-BSP0`, `SSDT-PLUG-ALT`, `SSDT-EC-USBX`, `SSDT-RTCAWAC`, `SSDT-PS2VIS`, `SSDT-PNLF`, `SSDT-BAT0`, `SSDT-FTSC-OFF`, `SSDT-TPDX`).
- **PlatformInfo**: `MacBookPro16,1` (`SpoofVendor=True`, private SMBIOS fields present and redacted).
- **Security & Debug (already test-friendly!)**:
  - `csr-active-config = 430a0000`, `SecureBootModel = Disabled`, `ScanPolicy = 17760515`.
  - `HideAuxiliary = False`, `ShowPicker = True`, `AppleDebug = True`, `ApplePanic = True`, `DisableWatchDog = True` (all ideal for Phase 3 testing!).
- **Minor drift vs `efi/reference/OC/config.plist`** (non-blocking for display test):
  - Uses `VoodooHDA_BL.kext` (enabled) instead of `SimpleHDA.kext` + `DeviceProperties` (`Pci(0x1F,0x3)`).
  - Still includes `-vi2c-force-polling` in `boot-args`.
  - `Misc.Boot.Timeout = 1` (recommend bumping to `5` on `TAHOE_OC` so selecting `Reset NVRAM` / `OpenShell` / macOS is easy).

### 5.2 Exact `TAHOE_OC` Changes Required for Staged `K1 -> K2a -> K2` Testing

| Stage | `TAHOE_OC/EFI/OC/Kexts/` | `TAHOE_OC` `boot-args` Delta | NVRAM Gates (4-byte LE via `nvram`) | Active Display Owner & Goal |
| --- | --- | --- | --- | --- |
| **Prep** | Backup `TAHOE_OC/EFI` -> `EFI-backup-pre-kms-YYYYMMDD`; set `Timeout=5` | Keep current baseline | Backup `/Library/Extensions` + AuxKC; disable `org.flmh.xegfx-desktop` | Confirm `TAHOE_OC` boots cleanly to baseline before KMS swap |
| **K1** (Read-only eDP readout, inert FB) | Replace **only** `TAHOE_OC/EFI/OC/Kexts/XeGfx.kext` with KMS-built `XeGfx.kext`; keep `UEFIGraphicsFB.kext` **Enabled** | Add `-xedisp=1` (keep `keepsyms=1`, `xegfx.nvram_trace=0`, `xegfx.irqoff_check=0`; drop `xegfxaccel_gpufb=1` once KMS accel is installed) | `xegfx-disp-kms=%01%00%00%00`, `xegfx-disp-phase=%01%00%00%00`, `xegfx-disp-trial=%00%00%00%00`, `xegfx-disp-expose=%01%00%00%00`, `xegfx-disp-fail=%00%00%00%00`, `xegfx-disp-starts=%00%00%00%00` | **`XeGfxIntelFB 0.10.9`** still drives screen; verify `XeGfx` stages 1–7, `XeGfxDisplayNub`, AUX EDID/DPCD, K1 eDP readout (`2880x1920@120Hz`) |
| **K2a** (`drm_atomic_check_only`, zero HW register writes) | Same as K1 | Same as K1 (`-xedisp=1`) | Set `xegfx-disp-kms=%02%00%00%00` (keep `phase=1, trial=0`) | **`XeGfxIntelFB 0.10.9`** still drives screen; verify i915 atomic check accepts MateBook 14 `2880x1920@120Hz` + scanout geometry with zero modeset errors |
| **K2** (Live i915 modeset + `XeGfxDisplay` takeover) | Same as K1; test with `UEFIGraphicsFB.kext` **Disabled** (matches Fromnowon production config — verify `XeGfxFBClaim` retires `XeGfxIntelFB` cleanly) | Same as K1 (`-xedisp=1`) | Arm `m4a2-bootguard` LaunchDaemon; set `xegfx-disp-kms=%03%00%00%00`, `xegfx-disp-phase=%02%00%00%00`, `xegfx-disp-trial=%01%00%00%00`, `xegfx-disp-expose=%01%00%00%00`, `xegfx-disp-starts=%00%00%00%00`, `xegfx-disp-fail=%00%00%00%00` | **`XeGfxIntelKMSFramebuffer`** owns panel; 3-strike watchdog (`xegfx-disp-starts < 3`) + `m4a2-bootguard` auto-disarms to `XeGfxIntelFB` on failure; booting internal `OC_ESP` (no `-xedisp=1`) remains instant fallback |

> **Open Note for Phase 2/3 (`UEFIGraphicsFB.kext` at K2)**: On `TAHOE_OC`, keeping `UEFIGraphicsFB.kext` Enabled during K1/K2a preserves the existing boot console, while Fromnowon disables `UEFIGraphicsFB.kext` once `XeGfxDisplay` claims the panel at K2. Verify during K1 whether `UEFIGraphicsFB.kext` interferes with `XeGfxFBClaim` before disabling it for K2.
