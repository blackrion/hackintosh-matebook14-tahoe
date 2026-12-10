# Phase 2 Isolated Local Build & `macOS 26.7.3 (25G342)` ABI Verification Report

**Build Host**: `macOS 26.7.3 (25G342)` · `Darwin 25.6.0` · `Apple clang 21.0.0 (clang-2100.1.1.101)` · `SDKROOT=/Library/Developer/CommandLineTools/SDKs/MacOSX15.4.sdk`  
**Source Inputs**:
- Core/Display tree: `<workspace>/kms-staging/nvgfx-core-5a19a73` (ArrowWhatever `555fbb2f` + `flmh-mtl-core.patch`)
- Plugin tree: `<workspace>/kms-staging/nvgfx-plugin-497d521` (ArrowWhatever `555fbb2f` + `flmh-mtl-plugin.patch`)
- Dependencies: `<workspace>/kms-staging/deps/` (`drm-kmod c16de0f9`, `freebsd 6c2e1cd3`, `linux-firmware f2a23165093f`, `kcabi 99808a2d`, `open-gpu-610.57.04`, `Vulkan-Headers v1.4.328`)
**Output Directory**: `<workspace>/kms-staging/out/` (strictly isolated; zero touches to live system, `OC_ESP`, `TAHOE_OC`, or `hackintosh-matebook14-tahoe/`).

---

## 1. Built Artifacts, Hashes & `25G342` Verification Matrix

| Artifact | Path | Binary Size | Mach-O UUID | Binary SHA-256 | Undef Syms (`BootKC+SysKC`) | `kpi_check.py` (live `kmutil`) | `shadow_check.py` | Codesign |
| --- | --- | ---: | --- | --- | --- | --- | --- | --- |
| **`XeGfx.kext`** (`0.0.44`+KMS+MTL) | `<workspace>/kms-staging/out/XeGfx.kext` | `4,501,632 B` | `0583D88B-5463-3B1C-ADCA-3783EF352D07` | `43e9e78d2345cb693215177ba00b0150a311ed6d469ecfa040925fdad7f9c28e` | `452/452` (BootKC only: `444` kernel + `7` IOPCIFamily + `1` AppleACPIPlatform; `0` missing; `0` stubs) | **PASS** (452 syms) | **PASS** (5378 defined) | **PASS** |
| **`XeGfxDisplay.kext`** (`0.5`+MTL+B1) | `<workspace>/kms-staging/out/XeGfxDisplay.kext` | `163,248 B` | `77818ABC-4F09-3741-9B4D-55DD557390C0` | `07a7a78823146430bc36fce4a50be8f95be2eb7d140a0121ab3970277922aadf` | `431/431` (`0` missing) | **PASS** (431 syms) | **PASS** (191 defined) | **PASS** |
| **`XeGfxAccel.kext`** (`0.1`+`-DNM_TAHOE`) | `<workspace>/kms-staging/out/XeGfxAccel.kext` | `397,904 B` | `674A792A-AFBA-39A6-973C-181D1678BE6B` | `4ec0bc233300615aa3e7af918f6f5999999db00d91f9b5464dfb5d3edc867086` | `901/901` (`0` missing) | **PASS** (901 syms) | **PASS** (571 defined) | **PASS** |
| **`XeGfxAGDC.kext`** (`0.1`+K5+colour) | `<workspace>/kms-staging/out/XeGfxAGDC.kext` | `84,880 B` | `A4FD5402-FC5A-3B94-A63C-BAAD10EEB1EC` | `dda3c30e4fabee30f983a4db1e4b0ec7e830e3ebe1accda41148ab251b519ad9` | `340/340` (`0` missing) | **PASS** (340 syms) | **PASS** (62 defined) | **PASS** |
| **`XeGfxIntelFB.kext`** (`0.5` L0-ready, optional) | `<workspace>/kms-staging/out/XeGfxIntelFB.kext` | `68,304 B` | `13C91296-7C89-351E-90B0-1A6B0E295ED2` | `6a9d2787fce2305570f9746e1ae08663956a7a8b70477a1f4a50c67313a42b09` | `427/427` (`0` missing) | **NOTE** (see §2) | **PASS** (21 defined) | **PASS** |
| **`XeMTLDriver.bundle`** (`0.1`+`7D55`) | `<workspace>/kms-staging/out/XeMTLDriver.bundle` | `1,679,712 B` | `E8C2DFF6-C15A-32A6-B833-85AE10C6DDBB` | `f60f79fbbf71e304abc50ca300291c0ed35cf7d9142fa9dbae7e8040c5931a39` | Userspace bundle (`Foundation`, `Metal`, `IOSurface`, `IOKit`, `CoreFoundation`, `libobjc`, `libSystem`) | N/A | N/A | **PASS** (`--deep`) |

---

## 2. Verified Patch Markers & Single Minor Plist Finding

### 2.1 Patched Feature Verification (Confirmed in Compiled Binaries)

- **`XeGfx.kext`**:
  - `0` GPL files compiled (`licence gate: 0 GPL-only files`), `0` panic stubs (`stubs: 0 functions, 0 variables`), `424/424` C sources compiled cleanly once `freebsd/sys/net80211` was added.
  - `compat.linuxkpi.i915_enable_dpcd_backlight=3` string verified present (`1` hit).
  - `xg_vm_x_flush()` disassembly verified emitting real `clflush` instruction (`1` hit).
  - `Contents/Resources/mtl_guc_70.bin` packaged (`320,320 B`).
- **`XeGfxDisplay.kext`**:
  - `IOPCIMatch = 0x7d558086 0x7d678086` verified in `Contents/Info.plist` (`XeGfxFBClaim`).
  - `XeGfxIntelKMSFramebuffer`, `NVRMTiming`, `xegfx-b1-user-pct` verified in binary.
  - **Requested check from #10**: `_gIODisplayBrightnessProbeKey` and `_gIODisplayLinearBrightnessProbeKey` both verified exported and resolved by live `25G342` `kmutil` from `com.apple.iokit.IOGraphicsFamily (600)` in `SystemKernelExtensions.kc`.
- **`XeGfxAccel.kext`**:
  - Built WITH `-DNM_TAHOE`: `__ZTV16IOAccelResource2` verified in `nm -u` (`tahoe_fwd.h` active), passes `xegfx_metal_contract.validate()` (`MetalPluginName = ../../../Library/GPUBundles/XeMTLDriver`, `MetalPluginClassName = XeMTLDevice`), and passes `kpi_check.py` (901/901 symbols) on live `25G342`.
- **`XeMTLDriver.bundle`**:
  - Compiled at `-O2` with `XeMTLDevice.m` + `nvmtl_vk.c` (`0x7d55` / `0x7d51` / `0x7d67` gate in source verified), `XeMTLDevice` class verified, strict `--deep` ad-hoc codesign passed.

### 2.2 Minor Finding on Optional `XeGfxIntelFB.kext` (`0.5`)

- `kpi_check.py` flagged 5 Mach symbols in ArrowWhatever's `XeGfxIntelFB.kext` (`0.5`):
  `_absolutetime_to_nanoseconds`, `_clock_get_uptime`, `_clock_interval_to_deadline`, `_thread_call_allocate`, `_thread_call_enter_delayed`.
- **Root cause**: ArrowWhatever's `kexts/XeGfxIntelFB/Info.plist` declares `com.apple.kpi.iokit` and `com.apple.kpi.libkern`, omitting `<key>com.apple.kpi.mach</key><string>8.0</string>` in `OSBundleLibraries` (all 5 symbols ARE exported in `25G342` `BootKernelExtensions.kc`).
- **Impact**: **Non-blocking for Phase 3**. We **MUST keep our existing verified `/Library/Extensions/XeGfxIntelFB.kext` (`0.10.9`)** untouched during Phase 3 anyway (it provides our proven DPCD `0x340` + 120Hz VBL safe fallback). If we ever deploy ArrowWhatever's `XeGfxIntelFB 0.5` later, adding `com.apple.kpi.mach = 8.0` to its `Info.plist` resolves `kpi_check.py` immediately.

---

## 3. Userland Compatibility (`XeMTLDriver.bundle` vs Live `/Library/GPUBundles/nvmtl/*`)

Can `XeMTLDriver.bundle` run with our existing live `/Library/GPUBundles/nvmtl/` libraries for Phase 3 **K1 -> K2a -> K2** bring-up, without waiting for a fresh Mesa ANV / libdrm CI build? **YES — 100% compatible for bring-up!**

| Userland Library | Path `XeMTLDriver` Loads | Live `/Library/GPUBundles/nvmtl/` Compatibility | Phase 3 Bring-Up Status |
| --- | --- | --- | --- |
| **Shader Translator** (`libxemtl_translate.dylib`) | `/Library/GPUBundles/xemtl/libxemtl_translate.dylib` | **16/16** `nvmtl_translate*` / `nvmtl_link*` / `nvmtl_lower*` / `nvmtl_reflect*` / `nvmtl_visible_refs` symbols **EXACT MATCH** in live `libnvmtl_translate.dylib` (`14.9 MB`). (Missing `nvmtl_nvk_*` are NVIDIA-only NVK paths.) | **DROP-IN READY** (symlink/copy `nvmtl/libnvmtl_translate.dylib` -> `xemtl/libxemtl_translate.dylib`) |
| **LLVM AIR Runtime** (`air-runtime/libLLVM.dylib`) | `XeMTLDriver.bundle/Contents/MacOS/air-runtime/libLLVM.dylib` | Live `/Library/GPUBundles/NVMTLDriver.bundle/Contents/MacOS/air-runtime/` exists (`180 MB`) | **DROP-IN READY** (symlink/copy into `XeMTLDriver.bundle/Contents/MacOS/air-runtime` at Phase 3 install) |
| **`libdrm.2.dylib`** (`ArrowWhatever 0032`) | Linked by `libvulkan_intel.dylib` + `drmIoctl` / `drmPrimeFDToHandle` | Live `/Library/GPUBundles/nvmtl/libdrm.2.dylib` **ALREADY includes ArrowWhatever `0032` + Fromnowon `0014`** (`build_libdrm_flmh.py`); both `drmIoctl` & `drmPrimeFDToHandle` verified exported | **DROP-IN READY** |
| **`libvulkan_intel.dylib`** (`ArrowWhatever 0033`) | `/Library/GPUBundles/xemtl/libvulkan_intel.dylib` (and `intel_icd.json`) | Live `/Library/GPUBundles/nvmtl/libvulkan_intel.dylib` does **NOT** include `ArrowWhatever 0033` (`anv_xemtl_*` explicit residency + SSBO/ptr push). **Verified in `nvmtl_vk.c:7113-7119`**: `XeMTLDriver` probes all 4 `anv_xemtl_*` symbols dynamically via `dlsym` and cleanly falls back (`"xres: explicit residency for surface imports off (ANV without it)"`). Also its `LC_LOAD_DYLIB` already resolves `/Library/GPUBundles/nvmtl/libdrm.2.dylib`. | **BRING-UP READY (NO BLOCKER)** for K1/K2a/K2. Rebuilding `libvulkan_intel.dylib` with `ArrowWhatever 0033` on GitHub Actions (`build-mesa-anv.yml`, same `Mesa bffd9194` base!) is a clean **post-K2 performance upgrade** (adds explicit residency + SSBO/pointer push). |

### What's Needed If Building `0033`-Enabled Mesa ANV via GitHub Actions Later
- Existing `.github/workflows/build-mesa-anv.yml` (`macos-15`) already installs `llvm@20`, `spirv-tools`, `glslang`, `ninja`, `cmake`, `meson`, `mako`, `pyyaml`, `packaging`, and pins the **exact same `Mesa bffd9194` + `libdrm b97cbde1`** commits as ArrowWhatever!
- Adding `ArrowWhatever/patches/0033-mesa-anv-xemtl-residency-pointer-push.patch` (rebased/checked alongside our existing `hostptr-mesa.patch` + `mesa-anv-video-decode.patch`) to a CI workflow branch produces a zero-weak-import `libvulkan_intel.dylib` with `anv_xemtl_*` + SSBO/ptr push + VideoToolbox decode in one ~15-min `macos-15` run.

---

## 4. Phase 3 Readiness Summary

- **Zero build or `25G342` ABI blockers** remain for staged `TAHOE_OC` testing (`K1 -> K2a -> K2`).
- Ready artifacts under `<workspace>/kms-staging/out/`:
  - **ESP-only (`TAHOE_OC/EFI/OC/Kexts/` ONLY — NEVER `/Library/Extensions`)**: `XeGfx.kext`
  - **AuxKC (`/Library/Extensions/` + `kmutil create -n aux` + `kcditto && sync`)**: `XeGfxDisplay.kext`, `XeGfxAccel.kext`, `XeGfxAGDC.kext` (keeping live `XeGfxIntelFB.kext 0.10.9` intact!)
  - **Userspace (`/Library/GPUBundles/`)**: `XeMTLDriver.bundle` (+ `air-runtime` symlink) and `/Library/GPUBundles/xemtl/` (symlinks to live `nvmtl/{libnvmtl_translate,libvulkan_intel,libdrm.2}.dylib` + `intel_icd.json` + `nvrm610.conf`).
