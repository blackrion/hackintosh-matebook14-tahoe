# FLMH-XX-PCB Active i915 KMS Patch Manifest

Single source of truth for the upstream base SHAs and patch application order for the active i915 KMS graphics stack on HUAWEI MateBook 14 2024 (`8086:7D55` Meteor Lake Xe-LPG + `EDO142` 2880x1920@120Hz OLED, macOS 26 Tahoe).

## 1. Kernel / Display / Accel (`XeGfx 0.0.44` + `XeGfxDisplay 0.5` + `XeGfxAGDC 0.1` + `XeGfxAccel 0.1`)

1. **Base tree**: `watchthelight-labs/WTLNvidiaGfx` @ `5a19a73f36249efb99c44c3f9cb34603ef0c0eb8` (`XeGfx 0.0.44`)
2. **Upstream overlay**: `Mountainatic/ArrowWhatever` @ `555fbb2f3c29a1a1b2c5a298ee2107222d28baf4` — 29 core/display/tools patches in numeric order:
   `0001..0004`, `0008..0012`, `0013` (`-E`), `0014..0025`, `0027..0030`, `0034..0036`
3. **FLMH patches (apply in order at tree root with `patch -p1`)**:
   1. `docs/kms/flmh-mtl-core.patch` — Meteor Lake `8086:7D55` / `EDO142` OLED / GGTT framebuffer relocation (`xg_fbreloc.h`)
   2. `docs/kms/fromnowon-core-flmh.patch` — FLMH-adapted Fromnowon core/display/accel patches
4. **Bootguard overlay** (applied to `m4a2-bootguard.sh`):
   - `docs/kms/m4a2-bootguard-fast.patch`

## 2. Userspace Metal Plugin (`XeMTLDriver.bundle`)

1. **Base tree**: `watchthelight-labs/WTLNvidiaGfx` @ `497d521e925bd760c8cde5bbc17d9bf96d2ee2b4`
2. **Upstream overlay**: `Mountainatic/ArrowWhatever` @ `555fbb2f3c29a1a1b2c5a298ee2107222d28baf4` — 6 plugin patches in numeric order:
   `0005` (`-E`), `0006`, `0007`, `0026`, `0031`, `0037`
3. **FLMH patches (apply in order at tree root with `patch -p1`)**:
   1. `docs/kms/flmh-mtl-plugin.patch` — accept Meteor Lake `8086:7D55` / `8086:7D51` PCI IDs
   2. `docs/kms/fromnowon-14-flmh.patch` — FLMH-adapted Fromnowon XeMTL patches (incl. async cache I/O and bounded foreground-priority `.fcwarm.v1`)
   3. `docs/kms/xemtl-mem-and-cpu-opt.patch` — suballocator chunking, fence pool & bounded deferred retirement (#19), 2Q IOSurface host cache + parked image reuse (#17), shared RO metallib & Mesa FOZ caches, and integrated buffer `mtype1` tracking

> **Reference-only (do NOT apply as a separate step)**: `docs/kms/xemac-0044-mtype1.patch` is kept for provenance only; its 7 added `mtype1` lines are already integrated in `docs/kms/xemtl-mem-and-cpu-opt.patch`.

## 3. Userspace Vulkan / DRM (`libdrm` + `Mesa ANV`)

Built via standalone component CI workflows (`.github/workflows/build-libdrm.yml`, `.github/workflows/build-mesa-anv.yml`):
- `libdrm` (`2.4.134` @ `b97cbde15c5c3abfe44d78e8f57139e50f612fec`) — `ci_wifi_repo/build_libdrm_flmh.py`
- `Mesa ANV` (`26.3.0-devel` @ `bffd91947efc1932da99aca69fc540d6d4201b0c`) — `ci_wifi_repo/build_mesa_anv_flmh.py`

## 4. Runtime Configuration & Regression Tests

- Runtime assets: `nvrm610.conf`, `DisplayProductID-142.plist`, `com.flmh.disablesleep.plist`, `metal_0033_test.m`
- Active KMS regression tests run in CI (`lint-and-test.yml`) and locally via:
  ```bash
  python3 macos/modules/metal-renderfix/test_nvmtl.py --ci
  ```
