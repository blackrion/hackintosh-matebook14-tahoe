# Graphics patches

[Manifest](../../../platform/manifest.json) lists application order per tree. Regenerate the index with `python3 platform/tools/slice_index.py`.

| Slice | Trees |
|---|---|
| `01-board-identity` | core, plugin |
| `02-cross-process-surfaces` | core |
| `03-boot-display-handoff` | core, drm |
| `04-s0ix-power` | core |
| `05-kms-memory-alloc` | core |
| `06-xemtl-buffer-pool` | plugin |
| `07-xemtl-cache-memory` | plugin |
| `08-xemtl-safety-video-qos` | plugin |
| `09-xemtl-render-correctness` | plugin |
| `10-xemtl-vk-pipeline-cache` | plugin |
| `11-xemtl-static-samplers` | plugin |
| `12-xemtl-submit-tickets` | plugin |
| `13-xemtl-surface-lifetime` | plugin |
| `14-kernel-flip-timeout` | core |
| `15-kernel-rw-fence` | core |
| `16-kernel-rq-stats` | core |
| `17-xemtl-snow-empty-asm` | plugin |
| `18-xemtl-selfsnap-opt` | plugin |
| `19-xemtl-stencil-emu-detect` | plugin |
| `20-xemtl-split-depth-stencil` | plugin |
| `21-xemtl-blit-subresources` | plugin |
| `22-xemtl-fc-coalescing` | plugin |
| `23-xemtl-binary-archive` | plugin |
| `24-xemtl-mixed-hold-release` | plugin |
| `25-kernel-boost-cadence` | core |
| `26-xemtl-vk-conformance` | plugin |
| `27-xemtl-drawable-blit-refl` | plugin |
| `28-kernel-irq-boost-restore` | core |
| `29-xemtl-unbind-lod-resolve` | plugin |
| `30-xemtl-heap-depth-cmdbuf-desc` | plugin |
| `31-xemtl-3d-attachment-view` | plugin |
| `32-kernel-ccs-ggtt-cache` | core |
| `33-xemtl-multiqueue-fence-retire` | plugin |
| `34-xemtl-ahead-fallback-nonblocking` | plugin |
| `35-xemtl-iosurface-intra-encoder-selfsnap` | plugin |
| `36-xemtl-pass-sample-final-layout` | plugin |
| `37-kernel-boot-handoff-seamless` | core |
| `38-xemtl-qos-priority-and-ws-telemetry` | plugin |
| `39-xemtl-attachment-feedback-loop` | plugin |
| `40-xemtl-scheduled-after-submit` | plugin |
| `41-xemtl-protected-ccs-scanout` | plugin |
| `42-kernel-irq-latency` | core |
| `43-kernel-tc2-probe` | core |
| `44-kernel-backlight` | core |
| `45-xemtl-sandbox-and-rg8-srgb` | plugin |
| `46-xemtl-lazy-device-and-reclaim` | plugin |
| `47-iosurface-app-write-sync` | core, plugin |
| `48-xemtl-mps-correctness-and-qos` | plugin |
| `49-kernel-rcu-grace-period` | core |
| `50-xemtl-async-library-and-functions` | plugin |
| `51-xemtl-adaptive-descriptor-batches` | plugin |
| `52-xemtl-compact-first-allocations` | plugin |
| `53-xemtl-partial-clear-and-witness` | plugin |
| `54-kernel-gpu-identity-and-telemetry` | core |
| `55-xemtl-gpu-metadata` | plugin |
| `56-xemtl-fused-translate-reflect` | plugin |

Slice 53 preserves attachment contents for explicit Metal renderTargetWidth/Height clears by using a LOAD render pass and vkCmdClearAttachments over the requested rectangle. Implicit multiple-attachment size differences retain the existing fullclear compatibility path. The completion witness invalidates non-coherent mappings before host reads and rejects a numbered witness unless its fill is recorded in the command buffer that enters the fence submit.

Slice 52 starts an empty compact shared buffer pool with 1 MiB for small
requests. Subsequent blocks retain their original sizes. A short command
buffer starts with 16 address tables, then grows in pages of 256. Reuse
checks each page's capacity at both descriptor fast paths. WindowServer's
default full tier and the idle and memory-pressure triggers are unchanged.
Run `tests/test_resource_contract.py` with the offline pins for page rollover,
recycled pages in reverse order and allocation failure.

Slice 55 aligns `XeMTLDevice` metadata with native macOS conventions while
preserving WindowServer's SkyLight-safe neutral name (`Xe Graphics (XeMTL)`)
and `XEMTL_WS_RAW_NAME` / `XEMTL_RAW_DEVICE_NAME` overrides. Ordinary apps
receive the normalized `Intel Arc Graphics` name so `SPDisplaysReporter`
matches the Metal device and reports `Metal 3`. On Intel UMA,
`recommendedMaxWorkingSetSize` follows `IOAccelerator`'s `VRAM,totalMB`
(falling back to `hw.memsize / 2`), `gpuCoreCount` reads `gpu-core-count`
from IORegistry, `architecture` drops the `nvk_` prefix (`intel_arc_mtl`),
and `currentAllocatedSize` uses atomic 64-bit CAS-saturated accounting.
Build and run `metal_gpu_params` via `tests/test_metal_probe_build.py`.

Slice 54 publishes hardware-derived GPU identity (`model` and SSEU
`gpu-core-count`) on `GFX0` and a versioned, 20 ms-throttled, runtime-PM
wakeref-guarded read-only telemetry KAPI (`XeGfxTelemetryKapi`) only after
stage 5 confirms i915 GT is live (stage 2 never touches LinuxKPI).
`XeGfxAccel` publishes `VRAM,totalMB` (leaving `XeGfxDisplay`'s
`IOFBMemorySize` untouched as the scanout aperture) and subclasses native
`IOAccelStatistics2` (`0x68` ABI verified against Tahoe 25G342 KDK) to
provide IOReport channels `0xfa0` (`Overall GPU Busy`) and `0xfa1`
(`Overall GPU total time`) plus `Device Utilization %`, `Core Clock(MHz)`,
and 64-bit `Alloc/In use system memory`. Live validation on Tahoe 25G342
(2026-12-20) reported `Intel Arc Graphics`, `Total Number of Cores: 7`,
`VRAM (Dynamic, Max): 16384 MB`, `Metal Support: Metal 3`, live utilization
(`21% -> 70%`) and clock (`1800 MHz`) under Metal load, with
`debug.xegfx_irq_max_us = 3 µs`.

Slice 51 starts application descriptor refills at 8 sets and grows to 64
for long command buffers. WindowServer keeps 64 and `XEMTL_DESC_BATCH`
still overrides this choice. Pool sizes and the ceiling stay unchanged.
The companion ANV patch uses the original [Vulkan binding array index](https://docs.vulkan.org/refpages/latest/refpages/source/VkMutableDescriptorTypeCreateInfoEXT.html)
for mutable type lists and allows Darwin to supply zeroed pages on demand
with Mesa's default allocator. Run `metal_native_contract --skip-vision
--descriptor-pressure` with an optional absolute plugin path. The stress
case uses 1,024 distinct output textures and verifies two rounds of GPU
writes after blit readback.

Slice 50 snapshots source, options, names, constants and function descriptors
before returning to the caller of the asynchronous Metal APIs. Compilation
uses the existing bounded pipeline queue. Callbacks run outside its slots so
a callback can request another compile even with `XEMTL_PIPELINE_THREADS=1`.
Build the probe with `python3 -B tests/test_metal_probe_build.py --out DIR`
using a new directory, then run `DIR/metal_async_compile` with the absolute
path to a trusted XeMTLDriver executable inside its bundle. The probe checks
real GPU results, mutation after submission, nested requests and errors.

Slice 49 uses the XeGfx LinuxKPI overlay for FreeBSD's `linux_rcu.c`.
Pinned readers still enter CK epochs. Writers wait for the same grace period
without masking interrupts under the thread lock or emulating CPU migration.
The caller's interrupt state is preserved. No timeout permits early reclamation.
With the offline pins and `XEGFX_SRC` pointing at the build dependencies,
run `python3 -B tests/test_xegfx_rcu.py`. Live validation on Tahoe 25G342
(2026-12-20) reduced `debug.xegfx_irq_max_us` from `9708 µs` under boot load
to `3–8 µs` and passed 1,101 full-core `spindump` stackshots (including 10 s
under 31 concurrent Metal/DRM/RCU churn iterations) plus `fs_usage` with zero
panics; stackshot diagnostic tools are now permitted.

Slice 44 keeps brightness on AppleBacklightDisplay and the existing i915
backlight path. It publishes paired parameters and native property-change
messages and serializes asynchronous updates. For four seconds after a mode
change, repeated writes of the pre-change linear level cannot undo a newer
perceptual target. Matching writes before the adjustment leave the guard
armed. A different linear value ends it immediately. An intentional linear
return to the exact old level can also be rejected during this interval.
Perceptual restores remain available. Run
`python3 -B tests/test_brightness.py` with the offline pins below. The test
cannot verify WindowServer cache updates or physical panel luminance.

Slice 43 is off by default. Only the boot argument `xegfx_ext_tc2=1` enables
a one-shot TC2 diagnostic after successful eDP handoff. Look for `tc2:` in
`debug.xegfx_disp`. It samples HPD, IOM and C20 ownership without acquiring
power or a PHY. Only a live, owned port with idle, powered USBC2 AUX can
issue DPCD and base EDID reads (AUX DATA/CTL and DDC index writes only).
The transfer budget is 25 ms plus 5 ms for STOP. No link training, external
framebuffer or hotplug worker is added. Run `python3 -B tests/test_tc2_probe.py`
with `FLMH_CANARY_PINS` set for the compiled offline tests.

The separate `kms_translator` group applies `translator/01-air-inline-splat.patch`,
`translator/02-air-singleton-sampler.patch` and `translator/03-air-intersect-cull.patch` to metal2vulkan in the plugin checkout. `build-xemtl` needs Cargo,
Rust 1.87+ with the x86_64 Apple Darwin target and the locked wrapper dependencies.
For offline builds, prefetch them and set `CARGO_NET_OFFLINE=true`. Package
`libxemtl_translate.dylib` beside `XeMTLDriver` (identical to the staged
`libnvmtl_translate.dylib`). The loader hashes the loaded library for the shader cache tag.

## Compute ray queries

Slice 26 moves direct acceleration structures into a separate Vulkan push descriptor set.
A primitive query builds a temporary identity instance. An instance query uses the supplied
top-level structure. Translator patch 03 reads the triangle cull mode after AIR's winding
field for both signatures. Rebuild the driver and translator together.

Run `python3 -B tests/test_raytracing.py` offline. Add `--live "$OUT/XeMTLDriver"` to
verify the loaded image and read back primitive IDs, opposite windings, transformed
instances and rebuilds on a GPU. Use a private bundle with its matching runtime.

## Metal comparisons

[Build the probes](../../../tests/test_metal_probe_build.py) into a new directory. CI only compiles them. For a device comparison use a trusted driver with the matching AIR runtime beside it. The blit probe also accepts no argument to test the system device.

```sh
python3 tests/test_metal_probe_build.py --out "$OUT/probes"
"$OUT/probes/metal_split_readback" "$OUT/XeMTLDriver"
"$OUT/probes/metal_blit_readback" "$OUT/XeMTLDriver"
"$OUT/probes/xemtl_fc_compare" "$OUT/XeMTLDriver" "$AIR" "$SPIRV" "$FUNCTION" "$INDEX" "$VALUE"
```

For the offline constant comparison use a fragment AIR fixture with one byte-valued constant and a known-good SPIR-V reference from the same translator revision. Only an empty private cache qualifies as cold. A missing counter (`-1`) gives no evidence of reuse.

## Frame pacing

Use `XEMTL_NO_FEEDBACK_LOOP=1` for a per-process snapshot comparison. Verify pixel readback before timing. A submitted command buffer can be scheduled while GPU work is still pending.

- **Comparison**: Under one display mode without mixing screen capture, run >=3 rounds each of Safari scroll -> open
  Preview PDF -> hide -> unhide -> hide again and QuickTime 1080p60 windowed -> fullscreen -> windowed with shared
  `platform/tools/frame_timeline.py`, `smooth.sh report`, and `perf-kpi.sh --parse-tl`; separate `enqueue`, `pop->mark`,
  `arm->latch`, `latch` interval, signed `turn` (negative = overlap), `>50ms` frames, mark-timeout deltas, and switch-back recovery.
- **Boundary & rollback**: Driver timeline proxies are neither physical-screen nor hardware-decode evidence, and live
  hardware is unverified. Rollback follows [docs/runbooks/recovery.md](../../../docs/runbooks/recovery.md).

## WPS PDF 崩溃记录与 completion witness 降级说明（slice 06）

在旧版 A（对应 `18f2134`）下打开 WPS `12.1.30313` PDF 出现实测崩溃，脱敏后的事件链记录如下。
崩溃前约 10 秒曾出现 GPU fence 已成功但等待 `1000ms` 仍未看到 completion witness，随后当前进程 Vulkan 后端被禁用，之后的 readback/upload 与 command buffer 创建相继失败并返回 `nil`，进程最终沿 `Skia→glDrawRangeElements→gldRenderVertexArray→memmove` 发生近空写退出。
上述先后顺序仅反映时间链条，并不能单独证明具体是哪一个指针出错。

切片 06 的本地保护参考了上游 [issue #322 评论](https://github.com/nullmoth/nvidia-macos-driver/issues/322#issuecomment-6327865969) 与 [commit 815bf028](https://github.com/nullmoth/nvidia-macos-driver/commit/815bf028513864f13f91c259faf71397aff422ef)，并在策略上作了本地收紧。
本地版本在首次丢失 completion witness 时即隔离受影响的缓冲池与对应地址页，这些页要到进程退出时才释放，因此会引入额外内存成本，同时停用该进程后续池复用，可能带来一定性能下降。
禁用池复用后仍会逐笔核验后续提交的 completion witness，若反复丢失可能累计额外内存负担。
该降级路径仅在 fence 已经成功且设备仍健康时触发，遇到真实设备丢失依然直接中止，已被覆盖的序号也不再回池复用。

该改动尚未证明解决 WPS 崩溃，目前仅在本机当前 B 版（macOS `25G342`）上跑通四个无窗口 OpenGL 合成用例，B 版与候选驱动均未完成真实 WPS 验收。
后续真实 WPS 验收只允许使用合成 PDF 样本，只要出现一次异常就应立即停止排查。
候选驱动目前仅保留离线状态，不直接安装到系统，后续若涉及替换与回退一律按 [docs/runbooks/recovery.md](../../../docs/runbooks/recovery.md) 执行。

## Deployment, switches and observation

See [recovery](../../../docs/runbooks/recovery.md) for backup, deployment and rollback.

- **Bootguard**: `/usr/local/xegfx/m4a2-bootguard.sh` (slice 03, `tools/m4a2-bootguard.sh`) logs to
  `/Library/XeGfxTrial/boot-stage.log`. A normal shutdown/restart after WindowServer presented is recorded as
  `shutdown=clean` and does not trip the IntelFB fallback.

## Gates

Slice 42 exposes `sysctl -n debug.xegfx_irq_max_us` (read-only). It reports the
longest completed interval in whole microseconds across marked outer spin/filter
sections and scheduler/log lock attempts, including native lock acquisition.
Each CPU maintains a peak in clock ticks. Only reads aggregate and convert the
values. Reads never reset the peak. This excludes waits with interrupts enabled
and cannot diagnose an interval that never returns. The pinned offline test is
`python3 -B tests/test_xegfx_irq_latency.py`.

For strict offline replay, set `FLMH_CANARY_PINS` to a directory of local Git repositories (symlinks
are fine) named `wtl_nvidia_gfx_core`, `wtl_nvidia_gfx_plugin`, `arrow_whatever`, `drm_kmod` and
`s0ixstandby`. Each must contain its manifest commit. The canary exports clean trees, applies the pinned
ArrowWhatever component chains before the FLMH stack and fails on missing inputs or conflicts.
Run `python3 platform/tools/upstream_canary.py --strict` with those inputs for an offline replay.

Translator Patch 07 performs one sanitized AIR reflection alongside translation, returns the same reflection JSON through backward-compatible fused C ABI entry points, and skips visible-function reference specialization when the specialized AIR has no `.MTL_VISIBLE_FN_REF`. Slice 56 loads those entry points when available, seeds the existing `refl1` memory and atomic disk caches, and falls back to the legacy translator symbols on older dylibs.

Translator Patch 08 reduces the `fixed_frag_lph_cpf` translation hot path. It reuses indexed CFG reachability and all-path state for switch merge inference, avoids redundant token-map key allocation and no-op line scans during TIR substitution, and skips no-op inline renaming scans while preserving the existing output and candidate ordering.


Translator Patch 09 batches single-predecessor phi substitutions and ordinary leaf-inline result substitutions, while reusing parsed AIR items across pointer-select and cursor call-site inlining. It preserves the existing ordering, fallback, and output semantics while removing repeated whole-function scans and reparsing.
