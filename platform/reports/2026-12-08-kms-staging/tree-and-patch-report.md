# Phase 1 Source Tree Assembly, Patch Replay & Build Dependency Report

**Target**: HUAWEI MateBook 14 2024 (`FLMH-XX-PCB`, Core Ultra 5 125H / Meteor Lake Xe-LPG `8086:7D55`, macOS 26.7.3 `25G342`)  
**Staging root**: `<workspace>/kms-staging/`  
**Generated**: 2026-12-08

---

## 1. Cloned Repositories & Worktrees

| Path | Upstream Repo | Checked-out Commit | Notes |
| --- | --- | --- | --- |
| `<workspace>/kms-staging/ArrowWhatever` | `Mountainatic/ArrowWhatever` | `555fbb2f3c29a1a1b2c5a298ee2107222d28baf4` (`main`) | Matches `Fromnowon/patches/upstream.lock.json` pin verbatim |
| `<workspace>/kms-staging/Fromnowon` | `Fromnowon/ThinkBook-14-G7-IAH-Hackintosh` | `4da046f` (`main`) | Contains `patches/graphics/0001..0037` |
| `<workspace>/kms-staging/WTLNvidiaGfx` | `watchthelight-labs/WTLNvidiaGfx` | `nvgfx-2.6.2` (repo clone backing worktrees) | Full object store incl. `origin/xe` (`bd5daf18`) |
| `<workspace>/kms-staging/nvgfx-core-5a19a73` | Git worktree of `WTLNvidiaGfx` | `5a19a73f36249efb99c44c3f9cb34603ef0c0eb8` (XeGfx 0.0.44) | **29 ArrowWhatever core/display/tools patches applied cleanly (`0 .rej`, `0 .orig`)** |
| `<workspace>/kms-staging/nvgfx-plugin-497d521` | Git worktree of `WTLNvidiaGfx` | `497d521e925bd760c8cde5bbc17d9bf96d2ee2b4` (XeGfx 0.0.35) | **6 ArrowWhatever XeMTL plugin patches applied cleanly (`0 .rej`, `0 .orig`)** |

---

## 2. ArrowWhatever Patch Replay Verification (All 37 Patches)

Replayed strictly per `ArrowWhatever/patches/README.md`:

| Target Tree | Patches Applied | Command Flags | Result |
| --- | --- | --- | --- |
| `nvgfx-core-5a19a73` | **29 patches**: `0001..0004`, `0008..0012`, `0013` (`-E`), `0014..0025`, `0027..0030`, `0034..0036` | `patch -p1 --batch --forward` (`-E` on `0013` to remove deleted timing headers) | **PASS (29/29)** — `0 .rej`, `0 .orig`, 112 modified/new paths |
| `nvgfx-plugin-497d521` | **6 patches**: `0005` (`-E`), `0006`, `0007`, `0026`, `0031`, `0037` | `patch -p1 --batch --forward` (`-E` on `0005` for file replacements) | **PASS (6/6)** — `0 .rej`, `0 .orig`, 19 modified/new paths |
| `libdrm` *(not cloned in Phase 1)* | **1 patch**: `0032-libdrm-stale-export-and-trace.patch` | Base: `https://gitlab.freedesktop.org/mesa/libdrm.git` @ `b97cbde15c5c3abfe44d78e8f57139e50f612fec` (2.4.134) + `nvgfx-core-5a19a73/gpu/userland/patches/libdrm-{macos,xegfx}.patch` | **Deferred** (exact base recorded; matches `subsystems/wireless/ci_wifi_repo/build_libdrm_flmh.py` `DRM_REV`) |
| `Mesa ANV` *(not cloned in Phase 1)* | **1 patch**: `0033-mesa-anv-xemtl-residency-pointer-push.patch` | Base: `https://gitlab.freedesktop.org/mesa/mesa.git` @ `bffd91947efc1932da99aca69fc540d6d4201b0c` (26.3.0-devel) + `nvgfx-core-5a19a73/gpu/userland/patches/mesa-{macos,xegfx}.patch` | **Deferred** (exact base recorded; matches `subsystems/wireless/ci_wifi_repo/build_mesa_anv_flmh.py` `MESA_REV`) |

---

## 3. Fromnowon `patches/graphics/0001..0037` Compatibility Matrix

Each patch was inspected for exact apply `cwd` (note: Fromnowon generated several patches from subdirectories such as `gpu/xegfx/`, `gpu/xkpi/`, `gpu/`, `kexts/XeGfxDisplay/`, `kexts/NVRM/`, `plugin/` rather than repo root) and tested in **two modes** against the ArrowWhatever-patched trees without modifying `nvgfx-core-5a19a73` or `nvgfx-plugin-497d521`:
- **Ind (`--dry-run`)**: `patch -p1 --dry-run` directly on the ArrowWhatever-patched tree.
- **Seq (cumulative)**: sequential apply in `0001..0037` order on throwaway copies of the ArrowWhatever-patched trees.

### Critical Structural Finding: Why 15 Non-External Patches Need Adaptation

Although `Fromnowon/patches/upstream.lock.json` pins `ArrowWhatever` at `555fbb2f` (same as HEAD), Fromnowon's actual working trees contained **3 unpublished intermediate patch layers** absent from public `ArrowWhatever 555fbb2f` (and absent from `WTLNvidiaGfx 5a19a73f` / `497d521e`):

1. **Unpublished XeGfx S0ix PM layer (`gpu/xegfx/shim/src/i915/xg_i915_pm.c`, `xg_sleep_exec_enter` in `xg_fd.cpp`/`xg_kext.cpp`, `fBlanked` in `XeGfxBacklightHandler`)** — causes rejects in `0002` (1/5 hunks, trivial), `0005` (file missing), `0008`, `0009` (`xg_i915_pm.c` missing), `0018` (`xg_i915_pm.c` + `xg_sleep_exec_enter`), and `0034` (cascades from `0002` + `fBlanked`, trivial).
2. **Unpublished `§37.31` / `S37.31 P1` VM pool & shmem batch layer (`xg_vm_pool_max`, `xg_vm_vmap_fast`, `xg_vm_shmem_batch`, `i915_vma.c`/`i915_gem_shmem.c` overlays, `xg_vb_note`)** — causes rejects in `0020` (`xg_vm.c`/`xg_kext.cpp`; `xg_mem.c` is clean), `0021` (1 context line `xg_vb_note` in `xg_i915_map.c` — trivial 1-line fix; `i915_gem_execbuffer.c` is clean), `0028`, `0030` (`linux_page.c` hunk 2 + `exclude.txt` + `link.sh` + external `drm-kmod` diffs), and `0035`.
3. **Unpublished XeMTL standby descriptor pool (`g_desc_spare` / `nvmtl_make_desc_pool`) + vendor-neutral `MESA_SHADER_CACHE_DIR` line in `plugin/nvmtl_vk.c`** — causes only **4 tiny isolated hunks** across all 17 XeMTL patches (`0010`: 1 hunk / 7 lines; `0017`: line 737 `nvmtl_vk_vendor() == 0x10de &&` guard; `0023`: 1/19 hunks cascading from `0010`; `0024`: 1/23 hunks because ArrowWhatever inlines `vkCreateDescriptorPool` instead of calling `nvmtl_make_desc_pool`). All other 10 XeMTL patches apply 100% cleanly in sequence!

### Full 37-Patch Compatibility Table

| # | Patch File | Target Tree & Apply `cwd` (`-p1`) | Ind Dry-Run | Seq Apply | Classification & Exact Notes |
| --- | --- | --- | --- | --- | --- |
| 0001 | `0001-120hz-clock.patch` | `nvgfx-core-5a19a73/` | **CLEAN** | **CLEAN** | Ready as-is (`xg_display_hook.c` 1 kHz clock tolerance) |
| 0002 | `0002-xegfxdisplay-b1-persist.patch` | `nvgfx-core-5a19a73/kexts/XeGfxDisplay/` | FAIL | FAIL | **Trivial adapt**: 4/5 hunks clean; hunk 3 expects `fBlanked` in `XeGfxBacklightHandler::doIntegerSet` |
| 0003 | `0003-xemtl-fast-desc-snapshot.patch` | `nvgfx-plugin-497d521/` | **CLEAN** | **CLEAN** | Ready as-is |
| 0004 | `0004-xegfx-c1-cursor-legacy-fastpath.patch` | `nvgfx-core-5a19a73/` | **CLEAN** | **CLEAN** | Ready as-is (`xg_display_hook.c`) |
| 0005 | `0005-xegfx-pm-cursor-reapply.patch` | `nvgfx-core-5a19a73/gpu/xegfx/` | FAIL | FAIL | **Missing base file**: `shim/src/i915/xg_i915_pm.c` not in ArrowWhatever `555fbb2f` (needs S0ix PM base or hook into new PM path) |
| 0006 | `0006-xemtl-window-anim-pipelining.patch` | `nvgfx-plugin-497d521/` | **CLEAN** | **CLEAN** | Ready as-is |
| 0007 | `0007-xegfxaccel-dm-dup-willsleep-guard.patch` | `nvgfx-core-5a19a73/kexts/NVRM/` | **CLEAN** | **CLEAN** | Ready as-is (`IOAccel*DisplayMachine.h`, `nvrm-accel.cpp`) |
| 0008 | `0008-xegfx-darkwake-d3-ioctl-gate.patch` | `nvgfx-core-5a19a73/gpu/xegfx/` | FAIL | FAIL | **Missing base layer**: expects `xg_sleep_exec_enter` / `gSleepGateLock` in `xg_fd.cpp` (3/5 fail) & `xg_kext.cpp` (3/7 fail) |
| 0009 | `0009-xegfx-irqoff-bootarg-and-pm-diag.patch` | `nvgfx-core-5a19a73/gpu/xegfx/` | FAIL | FAIL | **Partial**: `xg_i915.h` & `xg_kext.cpp` apply cleanly; `shim/src/i915/xg_i915_pm.c` missing |
| 0010 | `0010-xemtl-daily-perf-rootfix.patch` | `nvgfx-plugin-497d521/` | FAIL | FAIL | **Trivial adapt**: 4/5 files clean; only 1 hunk in `nvmtl_vk.c` (expects `g_desc_spare` / `nvmtl_make_desc_pool`) |
| 0011 | `0011-xemtl-stagemgr-lockfree-and-arena.patch` | `nvgfx-plugin-497d521/plugin/` | FAIL (seq dep) | **CLEAN** | Ready in sequence after `0003`+`0006`+`0010` |
| 0012 | `0012-xegfx-sandbox-xgdr-open-close.patch` | `nvgfx-core-5a19a73/gpu/xegfx/` | **CLEAN** | **CLEAN** | Ready as-is |
| 0013 | `0013-xegfxaccel-sandbox-xgdr-open-close.patch` | `nvgfx-core-5a19a73/kexts/NVRM/` | **CLEAN** | **CLEAN** | Ready as-is |
| 0014 | `0014-libdrm-sandbox-xgdr-virtual-fd.patch` | **External: `libdrm`** | N/A | N/A | Targets `xf86drm.c`, `xf86drm_xegfx.{c,h}` (already ported in `subsystems/wireless/ci_wifi_repo/build_libdrm_flmh.py`) |
| 0015 | `0015-xemtl-stagemgr-deadlock-and-cmdbuf-reuse.patch` | `nvgfx-plugin-497d521/plugin/` | FAIL (seq dep) | **CLEAN** | Ready in sequence |
| 0016 | `0016-xemtl-sandbox-xdg-runtime-dir.patch` | `nvgfx-plugin-497d521/plugin/` | **CLEAN** | **CLEAN** | Ready as-is |
| 0017 | `0017-xemtl-sandbox-shader-cache.patch` | `nvgfx-plugin-497d521/plugin/` | FAIL | FAIL | **Trivial adapt**: `NVMTLLibraryLoad.m` clean; `nvmtl_vk.c` line 737 has `nvmtl_vk_vendor() == 0x10de &&` prefix |
| 0018 | `0018-xegfx-dyn-psr1-and-arl-dc5-diag.patch` | `nvgfx-core-5a19a73/gpu/xegfx/` | FAIL | FAIL | **Missing base layer**: `xg_i915_pm.c` missing + `xg_kext.cpp` 1/5 hunk depends on `0008` `xg_sleep_exec_enter` + `xg_i915.h` offset |
| 0019 | `0019-xkpi-dyn-psr1-ondemand-vblank.patch` | `nvgfx-core-5a19a73/gpu/xkpi/` | **CLEAN** | **CLEAN** | Ready as-is (`src/i915/xg_display_hook.c`) |
| 0020 | `0020-xegfx-mem-vmpool-and-surfsync-sysctl.patch` | `nvgfx-core-5a19a73/gpu/xegfx/` | FAIL | FAIL | **Adapt needed**: `xg_mem.c` clean; `xg_vm.c` (2/7) & `xg_kext.cpp` (3/3) expect `§37.31` `xg_vm_pool_max`/`xg_vm_shmem_batch` |
| 0021 | `0021-xkpi-iosurface-implicit-gpu-fence.patch` | `nvgfx-core-5a19a73/gpu/xkpi/` | FAIL | FAIL | **Trivial adapt**: `i915_gem_execbuffer.c` clean, 5/6 hunks of `xg_i915_map.c` clean; 1 context line (`extern void xg_vb_note`) |
| 0022 | `0022-xegfxaccel-client-iosurface-ticket.patch` | `nvgfx-core-5a19a73/kexts/NVRM/` | **CLEAN** | **CLEAN** | Ready as-is |
| 0023 | `0023-xemtl-shared-cache-hc-lru-xgdr-and-async-surf-flush.patch` | `nvgfx-plugin-497d521/plugin/` | FAIL | FAIL | **Trivial adapt**: 4/5 files & 18/19 hunks clean; 1 hunk in `nvmtl_vk.c` cascades from `0010` (`nvmtl_make_desc_pool`) |
| 0024 | `0024-xemtl-resset-hash-dyn-ssbo-and-fast-cache.patch` | `nvgfx-plugin-497d521/` | FAIL | FAIL | **Trivial adapt**: 6/7 files & 22/23 hunks clean; 1 hunk in `nvmtl_vk.c` expects `nvmtl_make_desc_pool()` helper |
| 0025 | `0025-mesa-anv-dyn-ssbo-push-and-bulk-desc-copy.patch` | **External: `Mesa ANV`** | N/A | N/A | Targets `src/intel/vulkan/*` (5 files) |
| 0026 | `0026-xemtl-stagemgr-60fps-ccs-standin-pool-and-zero-arc.patch` | `nvgfx-plugin-497d521/` | FAIL (seq dep) | **CLEAN** | Ready in sequence |
| 0027 | `0027-mesa-anv-offscreen-fast-clear-and-runtime-state-fastpath.patch` | **External: `Mesa ANV`** | N/A | N/A | Targets `src/intel/vulkan/*` + `src/vulkan/runtime/vk_graphics_state.c` (8 files) |
| 0028 | `0028-xegfx-shmem-contiguous-multipage-runs.patch` | `nvgfx-core-5a19a73/gpu/xegfx/` | FAIL | FAIL | **Missing base layer**: builds on `S37.31 P1` `xg_vm_shmem_batch` in `xg_vm.c` & `xg_kext.cpp` |
| 0029 | `0029-xemtl-xres-pool-guard-and-witness-wraparound.patch` | `nvgfx-plugin-497d521/` | FAIL (seq dep) | **CLEAN** | Ready in sequence |
| 0030 | `0030-xegfx-media-gt1-huc-gsc-wc-and-slpc-clflush.patch` | `nvgfx-core-5a19a73/gpu/` + **`drm-kmod`** | FAIL | FAIL | **Mixed/Adapt**: `xg_i915.h` & `xg_kext.cpp` clean; `link.sh` (`mtl_dmc.bin`), `linux_page.c` (`xg_vm_vmap_fast`), `exclude.txt` need adapt; `intel_gt.c` & `intel_guc_slpc.c` diff against `drm-kmod` (note: MTL GT1 fixes also exist in `subsystems/wireless/ci_wifi_repo/build_xegfx_xenext_flmh.py`) |
| 0031 | `0031-mesa-anv-video-decode-auto-enable-and-dpb-sanitize.patch` | **External: `Mesa ANV`** | N/A | N/A | Targets `src/intel/vulkan/{anv_instance,anv_physical_device,genX_cmd_video}.c` (already in `subsystems/wireless/ci_wifi_repo/patches/mesa-anv-video-decode.patch`) |
| 0032 | `0032-videotoolbox-gen12-av1-filmgrain-fallback-and-64-bindings.patch` | **External: `videotoolbox`** | N/A | N/A | Targets `yusufklncc/intel-gpu-macos-driver` `videotoolbox/{vtdirect,intelxeav1}.c` (already in `subsystems/wireless/ci_wifi_repo/build_videotoolbox_flmh.py`) |
| 0033 | `0033-xemtl-intelxe-videotoolbox-registration.patch` | `nvgfx-plugin-497d521/` | **CLEAN** | **CLEAN** | Ready as-is (`plugin/XeMTLDevice.m`) |
| 0034 | `0034-xegfxdisplay-b1-probe-sync.patch` | `nvgfx-core-5a19a73/kexts/XeGfxDisplay/` | FAIL | FAIL | **Trivial adapt**: 2/3 hunks clean; hunk 2 cascades from `0002` + `fBlanked` in `XeGfxBacklightHandler` |
| 0035 | `0035-xegfx-shmem-contig-adaptive-backoff.patch` | `nvgfx-core-5a19a73/gpu/xegfx/` | FAIL | FAIL | **Missing base layer**: builds on `0028` + `S37.31 P1` `xg_vm_shmem_batch` |
| 0036 | `0036-xemtl-tile4-scanout-id-guard-and-retire-order.patch` | `nvgfx-plugin-497d521/` | FAIL (seq dep) | **CLEAN** | Ready in sequence |
| 0037 | `0037-xemtl-tiered-mem-pools-for-clients.patch` | `nvgfx-plugin-497d521/` | FAIL (seq dep) | **CLEAN** | Ready in sequence |

**Totals (37 Fromnowon patches)**:
- **17 apply cleanly in sequence** (10 cleanly standalone + 7 cleanly in sequence on top of earlier Fromnowon patches): `0001, 0003, 0004, 0006, 0007, 0011, 0012, 0013, 0015, 0016, 0019, 0022, 0026, 0029, 0033, 0036, 0037`
- **5 target external repos**: `0014` (`libdrm`), `0025, 0027, 0031` (`Mesa ANV`), `0032` (`videotoolbox`)
- **7 need only trivial 1–10 line adaptation** (missing `fBlanked`, `xg_vb_note`, `g_desc_spare`/`nvmtl_make_desc_pool`, or `0x10de` guard): `0002, 0010, 0017, 0021, 0023, 0024, 0034`
- **8 depend on unpublished S0ix PM (`xg_i915_pm.c`/`xg_sleep_exec_enter`), `S37.31 P1` (`xg_vm_shmem_batch`), or `drm-kmod` overlay**: `0005, 0008, 0009, 0018, 0020, 0028, 0030, 0035`

---

## 4. External Build Dependency Inventory (`ArrowWhatever/docs/building.md`)

Cross-referenced against `nvgfx-core-5a19a73/build/`, `gpu/xegfx/README.md`, `gpu/xegfx/tools/link.sh`, `gpu/xegfx/harness/score.py`, local filesystem, and `<repo>/subsystems/wireless/ci_wifi_repo/`.

| Dependency | Used By | Required Version / Pin | Local Status on This Mac | Referenced in `subsystems/wireless/ci_wifi_repo/`? |
| --- | --- | --- | --- | --- |
| **Xcode CLT & macOS SDK** | All 5 kexts + `XeMTLDriver` | CLT `clang`/`clang++` + SDK with `Kernel.framework/Headers` (`MacOSX15.4.sdk` or `MacOSX26.5.sdk`) | **PRESENT**: `/usr/bin/clang`, `MacOSX15.4.sdk`, `MacOSX26.5.sdk`, `python3`, `git` | Yes (`_ci_lib.py` `find_sdk()`) |
| **`freebsd/drm-kmod`** | `XeGfx.kext` (`$XEGFX_SRC/drm-kmod`) | Commit `c16de0f9fa84f70b9551f69fde837a7f3a73c0e9` (Linux 6.14 level) | **MISSING locally** (`~/src` empty) | **Yes**: `build_xegfx_xenext_flmh.py` (`DRM_KMOD_REV = c16de0f9...`) |
| **`freebsd/freebsd-src`** (sparse `sys/`) | `XeGfx.kext` (`$XEGFX_SRC/freebsd`) | LinuxKPI (`sys/compat/linuxkpi`) + `sys/kern/subr_eventhandler.c` | **MISSING locally** | **Yes**: `build_xegfx_xenext_flmh.py` (`FREEBSD_SRC_REV = 6c2e1cd3...`, sparse `sys`) |
| **`torvalds/linux`** (uapi headers) | `XeGfx.kext` (`$XEGFX_SRC/linux`, e.g., `sync_file.h` if needed by `score.py`) | Sparse uapi headers (note `ci_wifi_repo` builds without full Linux clone via overlay) | **MISSING locally** | Check `score.py` lines 121+ before deciding if needed |
| **`linux-firmware` blobs** | `XeGfx.kext` (`$XEGFX_FW` / `$XEGFX_SRC/linux-firmware`) | `mtl_guc_70.bin`, `LICENSE.i915` (+ `mtl_dmc.bin` for DC5, `mtl_huc_gsc.bin` + `mtl_gsc_1.bin` for Media GT1 `0030`) | **MISSING locally** (only `iwlwifi` in `subsystems/wireless/ci_wifi_repo/firmware/`) | **Yes**: `build_xegfx_xenext_flmh.py` pins `f2a23165093f` raw URLs + SHA256 for GuC/HuC/GSC (`mtl_dmc.bin` URL needs adding if DC5/PSR1 used) |
| **`watchthelight-labs/kcabi`** | `XeGfx.kext` link/ABI check (`$XEGFX_KCABI`, `link.sh`, `kpi_split.py`) | `https://github.com/watchthelight-labs/kcabi` (`linkcheck.py`) | **MISSING locally** | No (`ci_wifi_repo` uses `baseline_xegfx_symbols.json` instead, though `nvgfx-core` `link.sh` calls `$KCABI/linkcheck.py` directly) |
| **`NVIDIA/open-gpu-kernel-modules`** | `XeGfxAccel.kext` (`$OGKM`, `kext_flags.sh` / `build_nvaccel.sh`) | `nvgfx-core-5a19a73` expects tag **`610.57.04`** (`src/nvidia/generated` headers) | **MISSING locally** | **Yes (newer tag)**: `build_xegfxaccel_flmh.py` fetches tag `615.78.08` — verify header compat or fetch `610.57.04` tarball |
| **`acidanthera/MacKernelSDK`** | Optional / VoodooI2C (`Fromnowon` pins `a2ba595`); XeGfx/Display/AGDC/IntelFB/Accel use Apple CLT `Kernel.framework/Headers` | Commit `a2ba595` (if needed) | **PRESENT** at `<repo>/subsystems/wireless/ci_wifi_repo/upstream/MacKernelSDK` | Yes (`build_voodooi2c_flmh.py` pins `a2ba595`) |
| **`KhronosGroup/Vulkan-Headers`** | `XeMTLDriver.bundle` (`$NVGFX_DEPS/Vulkan-Headers`) | `v1.4.328` (`9a0f309`) | **PRESENT** at `<workspace>/upstream/deps/Vulkan-Headers` (`v1.4.328`) | Yes (local `upstream/deps/Vulkan-Headers`) |
| **`libnvmtl_translate.dylib` / Rust toolchain** | `XeMTLDriver.bundle` (`build_xlate.sh` needs `cargo`/`rustc >= 1.87`) | `translator/` is inside `nvgfx-plugin-497d521/translator` | **`cargo`/`rustc` MISSING locally**, **BUT** prebuilt `/Library/GPUBundles/nvmtl/libnvmtl_translate.dylib` (14.9 MB) already exists on disk | Can reuse existing `libnvmtl_translate.dylib` or build in CI |
| **`libdrm` + `Mesa ANV` + `SPIRV-LLVM-Translator` + `meson`/`ninja`** | `/Library/GPUBundles/xemtl/{libdrm.2.dylib,libvulkan_intel.dylib}` | `libdrm b97cbde1`, `Mesa bffd9194`, `SPIRV-LLVM-Translator v20.1.19` | **`meson` & `ninja` MISSING locally** (`tools/anv/minininja.py` only rebuilds existing `build.ninja`) | **Yes**: `build_libdrm_flmh.py` & `build_mesa_anv_flmh.py` (GitHub Actions CI builds both cleanly!) |
| **`yusufklncc/intel-gpu-macos-driver` (`videotoolbox`)** | Optional M1–M3 HW decode (`Fromnowon 0032`) | Sparse `videotoolbox/` | **MISSING locally** (prebuilt `/Library/GPUBundles/nvmtl/libintelxeav1dec.dylib` exists) | **Yes**: `build_videotoolbox_flmh.py` |

### Summary of Missing Local Dependencies for Phase 2 Kext + Plugin Build

To compile all 5 kexts (`XeGfx`, `XeGfxDisplay`, `XeGfxAccel`, `XeGfxAGDC`, `XeGfxIntelFB`) + `XeMTLDriver.bundle` **locally** on this Mac (which already has CLT `clang++`, `MacOSX15.4.sdk`, `MacOSX26.5.sdk`, `python3`, `Vulkan-Headers`, and `libnvmtl_translate.dylib`):
1. Clone `freebsd/drm-kmod` @ `c16de0f9fa84f70b9551f69fde837a7f3a73c0e9`
2. Sparse-clone `freebsd/freebsd-src` (`sys/`) @ `6c2e1cd39ed57f75bcc612515b70907b6f33170d`
3. Download `linux-firmware` blobs: `mtl_guc_70.bin`, `LICENSE.i915` (+ `mtl_dmc.bin`, `mtl_huc_gsc.bin`, `mtl_gsc_1.bin` as needed)
4. Clone `watchthelight-labs/kcabi` (for `link.sh` / `kpi_split.py` / `linkcheck.py`)
5. Download NVIDIA `open-gpu-kernel-modules` tag `610.57.04` tarball (for `XeGfxAccel` `kext_flags.sh`)
6. *(For userland ANV/libdrm)* Either install `meson`+`ninja` locally or build via the existing GitHub Actions workflows in `hackintosh-matebook14-tahoe/.github/workflows/` (adapted with `ArrowWhatever 0032/0033` + `Fromnowon 0014/0025/0027/0031`).
