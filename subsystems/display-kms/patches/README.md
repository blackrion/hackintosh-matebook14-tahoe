# FLMH-XX-PCB graphics patch slices (Phase 3B)

The active i915 KMS + XeMTL graphics stack is applied from **thirty-nine topic slices** under
[`slices/`](slices/). `platform/manifest.json` is the machine-checked source of truth: `patches.kms_core`,
`patches.kms_drm` and `patches.kms_plugin` give the per-tree application order. A shared slice appears once in each affected group.

| Slice | Topic | Trees |
|---|---|---|
| `01-board-identity` | `FLMH-XX-PCB` PCI IDs, board parameter header, plugin identity gate | core + plugin |
| `02-cross-process-surfaces` | `XGDR` virtual renderD and cross-process `IOSurface` GPU fences | core |
| `03-boot-display-handoff` | `#31/#32/#33` boot handoff, EFI framebuffer preserve, K4 atomic first-frame desktop handoff + placeholder/CCS prewarm, display readiness, 120 Hz boost, bootguard | core + drm |
| `04-s0ix-power` | duplicate-`WillSleep` guard, PM suspend/resume, OLED blanking, accel-ready gate, Dynamic PSR1 (`SRDENT`/`LINK_FULL_OFF`) + DMC DC5 (`xegfx.dyn_psr=1`, fastset VRR-off + `intel_crtc_vblank_on`/Pipe DMC) & `debug.xegfx_pm_diag` | core |
| `05-kms-memory-alloc` | critical-section safe kernel allocation (`xg_mem.c`) | core |
| `06-xemtl-buffer-pool` | graded VRAM pool, Tile4 tuple recycling, async cache I/O, video decode | plugin |
| `07-xemtl-cache-memory` | texture suballocator, fence reuse, IOSurface caches, shared RO Mesa FOZ | plugin |
| `08-xemtl-safety-video-qos` | ObjC whitelist safety, HEVC encode registration, three-tier GPU QoS | plugin |
| `09-xemtl-render-correctness` | `#38` scissor-local self-sampling snapshot + `#37` CCS retry | plugin |
| `10-xemtl-vk-pipeline-cache` | WindowServer Vulkan pipeline cache with background saves and crash recovery | plugin |
| `11-xemtl-static-samplers` | Device-local static samplers, AIR reflection and fragment translation errors | plugin |
| `12-xemtl-submit-tickets` | Serial picker, FIFO submission, targeted flush and ordered presentation | plugin |
| `13-xemtl-surface-lifetime` | Recording pins, snapshot ownership, Tile4/CCS transitions, upload and failed-mark handling | plugin |
| `14-kernel-flip-timeout` | Claim the flip before colour/layout changes and keep the last frame on timeout or failure | core |
| `15-kernel-rw-fence` | Cross-process read/write hazards, conservative writes for ASYNC imports, alias merging and failure-safe fence publication | core |
| `16-kernel-rq-stats` | Cumulative request, GuC priority and timing counters | core |
| `17-xemtl-snow-empty-asm` | ANGLE empty assembly markers, fragment errors and descriptor allocation failures | plugin |
| `18-xemtl-selfsnap-opt` | Skip redundant self-sampling copies, track backing images and preserve pass and error state | plugin |
| `19-xemtl-stencil-emu-detect` | Detect stencil export from the SPIR-V push constant layout | plugin |
| `20-xemtl-split-depth-stencil` | Preserve independent depth and stencil attachments for single-sample and 4x MSAA passes | plugin |
| `21-xemtl-blit-subresources` | Preserve blit data, mip levels and array slice boundaries, and report encoding errors | plugin |
| `22-xemtl-fc-coalescing` | Share in-flight function constant translations with bounded waits and per-owner priority donation | plugin |
| `23-xemtl-binary-archive` | Mixed Metal binary archive capture and backend cache reuse for compute, BGRA8 and RGBA8 pipelines with safe fallback | plugin |
| `24-xemtl-mixed-hold-release` | Track deferred unnumbered IOSurface marks so a trailing numbered release clears the legacy kernel bit cleanly | plugin |
| `25-kernel-boost-cadence` | Anchor late-frame boost cadence to mark-wait completion so sustained slow frames do not suppress GPU frequency boost | core |
| `26-xemtl-vk-conformance` | Reset default raster dynamic states after `nvmtlBuildPass:` split gather, enable supported Vulkan 1.0 shader/raster features (`shaderInt16`, etc.), and use `UNDEFINED` initialLayout for DRM-modifier/external buffer images | plugin |
| `27-xemtl-drawable-blit-refl` | Implement native `-[XeMTLTexture isDrawable]`, full multi-slice/multi-mip `copyFromTexture:toTexture:` with cross-type guard and 3D barrier fix, and preserve shader reflection across pixel-coord sampler specialization | plugin |
| `28-kernel-irq-boost-restore` | Eliminate hard-IRQ `IOMallocZero`/`lck_spin_alloc_init` in `xg_irqoff_mark()`, defer race-loser `lck_spin_free`/`IOFree` after unlock, guard `xgGtMin` with `xg_sleep_gate_enter/leave`, and retry failed GPU boost floor restores instead of stranding GT at 2200 MHz | core |
| `29-xemtl-unbind-lod-resolve` | Implement Render & Compute `nil` single/batch resource unbinding (with dynamic SSBO range conformance), per-sampler cached dynamic `lodMinClamp:lodMaxClamp:` across Render/Compute with bounded variant caches, and deferred `MTLStoreActionUnknown` MSAA resolve with command-buffer-owned fallback render pass | plugin |
| `30-xemtl-heap-depth-cmdbuf-desc` | Unify Placement Heap size/align queries and creation for multi-mip, array, cube, and MSAA depth/color textures (with consistent A8 MSAA/storage refusal), and implement `MTLCommandBufferDescriptor` (`retainedReferences`, `errorOptions`, thread-safe `MTLCommandBufferEncoderInfoErrorKey` and `MTLLogContainer`) | plugin |
| `31-xemtl-3d-attachment-view` | Never reuse `VK_IMAGE_VIEW_TYPE_3D` `img->view` as a framebuffer attachment on 3D `depthPlane=0` (`VUID-VkFramebufferCreateInfo-flags-04113`); create a retired 2D slice view and validate per-mip 3D depth bounds safely | plugin |
| `32-kernel-ccs-ggtt-cache` | Cache pinned CCS compressed scanout GGTT slot mappings across frames (eliminating per-frame 5,800+ MMIO PTE writes & TLB invalidation) with fail-closed `xgScanoutPin` refcounting independent of DRM client close, strict `gXeMapLock -> gXeCcsLock` lock hierarchy, and `xgFlipKick` fallback | core |
| `33-xemtl-multiqueue-fence-retire` | Eliminate cross-queue head-of-line blocking in `nvmtl.execution` via non-blocking `vkGetFenceStatus` + `vkWaitForFences(..., VK_FALSE, 4ms)` with per-inflight independent 500 ms watchdog aging and immediate error escalation | plugin |
| `34-xemtl-ahead-fallback-nonblocking` | Split `aheadFallback` (`hasHostCopies`) submission in `nvmtlAdvancePart` into asynchronous `nvmtl_vk_submit_begin` + multi-queue fence retirement, with per-backing host-range overlap serialization (`nvmtl_inflight_host_copies`) held until post-completion `sync_out` and strict `nvmtl_gsub_cap()` enforcement | plugin |
| `35-xemtl-iosurface-intra-encoder-selfsnap` | Enable safe intra-encoder (`refresh == YES`) partial scissor selfsnap refresh and redundant-barrier `allowSkip` for exclusive GPU-private (`_po && !_hostImg`) IOSurface targets (preserving full initial copy and cross-encoder invalidation, gated by `nvmtl_roots_others == 0`, `_writeAliasBound`, and `XEMTL_NO_SURF_SNAP_PARTIAL=1`), plus `w3_diag` counters in `texcensus` | plugin |
| `36-xemtl-pass-sample-final-layout` | Transition eligible single-colour, single-mip, single-layer non-CCS/non-resolve render targets directly to `nvmtl_sample_layout()` (`SHADER_READ_ONLY_OPTIMAL` or `GENERAL` for storage images) via render-pass `finalLayout` and accept matching `NVMTL_RP_KEEP_READ` on LOAD, eliminating mid-pass `nvmtlPrepareSample` render-pass splits | plugin |
| `37-kernel-boot-handoff-seamless` | Add read-only `xegfx_bootmode=WxH@Hz` K4 boot-arg override (preventing stale NVRAM `xegfx-disp-bootmode` second full-screen reconfiguration while keeping zero runtime NVRAM writes), preserve `gXgBootSaved` on native `gop_matches` fastset, and hold the live EFI boot framebuffer across all-black initial linear WindowServer frames (`nvXeBootSurfaceIsAllBlack`) until the first lit frame latches (with Tile4/CCS pass-through, sleep/home cancellation, and hard 3.5s/12s safety caps) | core |
| `38-xemtl-qos-priority-and-ws-telemetry` | Remove interactive `Spotlight` UI from the background QoS throttle list (keeping `corespotlightd`/`spotlightknowledged` throttled), align `XeMTLCommandQueue` foreground/background GPU priority validation with native `IOAcceleratorFamily2` (`fg ∈ {0,1,2,4,5}`, `bg ∈ {2,3}`) and route explicit Low priority to the QoS gate while honoring UserInteractive/UserInitiated threads, plus `surfin_copy`/`host_in`/`snap` counters in `ws late` logs | plugin |
| `39-xemtl-attachment-feedback-loop` | Implement zero-copy, zero-split in-pass self-sampling via `VK_EXT_attachment_feedback_loop_layout` (for both single-mip CCS/pageoff/plain/heap targets and multi-mip pyramid chains under unified `ATTACHMENT_FEEDBACK_LOOP_OPTIMAL_EXT` layout), explicit `(view, kind)` bindless descriptor heap keys, unified full-slot fallback rebinding, narrow `MTLBarrierScopeRenderTargets` / `textureBarrier` local barriers (preserving full external barriers for `MTLBarrierScopeTextures`), `NVMTL_TC_HEAP` sample-ready final layouts, `XEMTL_NO_FEEDBACK_LOOP=1` kill switch, and `w3_diag2` telemetry | plugin |

Slice 17 removes only the empty `tail call void asm sideeffect "", ""()` marker with the observed ANGLE fragment metadata and attributes. Only affected modules get the `-call1` cache suffix. Ordinary tail calls keep their original AIR and cache keys, including WindowServer's `fixed_frag_lph_cph`. Fetch layouts are published together. Heap exhaustion cannot trigger a texture-only fallback, and pipelines requiring an absent sampler binding are rejected.

Slice 19 checks each `PushConstant` variable independently. Its pointer must lead to a `Block` with a
single unsigned 32-bit member at byte offset 160. Both direct decorations and decoration groups
(`OpGroupDecorate`, `OpGroupMemberDecorate`) count. The same offset in Graphite's `StorageBuffer`
no longer triggers stencil emulation during SVG rendering.

Some slices carry hunks for more than one tree (board identity: core + plugin; boot handoff: core + drm +
bootguard). `./flmh build` routes them with `git apply --include`, so one file stays one topic without being
split again. `python3 subsystems/display-kms/builders/stack_build.py check` and
`python3 platform/tools/upstream_canary.py` validate the same routing.

Slice 20 handles separate `Depth32Float` and `Stencil8` attachments using a command-buffer-owned
combined target. Each aspect is loaded and stored only when requested. The single-sample path
uses a GPU buffer. The 4x path uses per-sample draws to preserve coverage and reconstruct each
stencil bit. Four immutable transfer programs can be reused by the same GPU device, keyed
by aspect and direction. Each encoding owns its own views, framebuffer and descriptor pool.
The first build may still compile and concurrent first use can duplicate work. Preserving
multisample stencil costs eight draws per transfer. Desktop performance is unverified.

The supported scope is standalone 2D textures with identical full extents, one mip and one layer,
standard sample positions and a matching pipeline. Unsupported split combinations such as depth
or stencil resolve, aliased texture views and custom sample positions report an encoding error.
Color resolve remains available. The original packed depth/stencil and stencil-only paths remain
separate. See the [device readback check](../../../tests/metal_split_readback.m).

### Device check for slice 20

On the target Mac, pass the absolute path of a trusted local XeMTLDriver build. The
matching AIR runtime needs to be available next to it. Run in a separate process
with a fresh output path. This check never registers the driver with macOS.

```sh
xcrun clang -arch x86_64 -O2 -fobjc-arc -Wall -Wextra -Werror \
    tests/metal_split_readback.m -framework IOKit -framework Metal -framework Foundation \
    -o "$OUT/metal_split_readback"
"$OUT/metal_split_readback" "$OUT/XeMTLDriver"
```

The eight comparisons check stencil clipping, depth rejection and persistence
across command buffers at 1x and 4x. Each uses a geometric reference away from
the diagonal plus an exact comparison of the complete resolved color image
against the packed path. Exit 1 indicates a pixel mismatch. Larger exit codes
indicate setup or GPU errors. Keep the failed results when comparing candidates.

### Device check for slice 21

Slice 21 measures buffer rows in texels of the selected aspect. It copies
compatible linear and sRGB views as raw bytes, uses a common layout for
disjoint regions of the same image, and reports recording failures through
the command buffer. Manual mip writes are tracked per submission part.
Explicit mip generation uses the visible level and slice range of the view.
It requires a single-sample, filterable color format with matching image
storage. Format reinterpretation for mip filtering remains unsupported.

The [device check](../../../tests/metal_blit_readback.m) covers 24 subregion
transfers and five mip ranges. It compares active bytes, neighboring slices
and untouched padding, including prefilled mip levels before generation.
Pass a trusted local candidate as for slice 20, or omit the argument to use
the system Metal device. Run the two builds in separate processes.

```sh
xcrun clang -O2 -fobjc-arc -Wall -Wextra -Werror \
    tests/metal_blit_readback.m -framework IOKit -framework Metal -framework Foundation \
    -o "$OUT/metal_blit_readback"
"$OUT/metal_blit_readback" "$OUT/XeMTLDriver"
```

A passing run reports `total=29 failed=0`. Check the individual cases when
comparing builds. The device check measures correctness only. It does not
exercise a running compositor or measure scrolling latency.

### Function constant translation in slice 22

When the same specialized shader is requested concurrently, the in-process
flight holds the translator result until the last participant finishes copying
it. No cache key, persistent format or public Metal entry point changes. The
first wait is capped at 15 ms. Continued waiting requires observed user CPU
progress on the owner thread, with an eight-second total budget from the
owner's start. Reentry, a full table, a failed CPU sample or stalled work can
still cause a separate translation. An active foreground waiter can request a
temporary user-initiated QoS override. Its lifetime is bounded by overlapping
waiters and the owner. No affinity or global scheduler setting changes.

[Offline comparison](../../../tests/xemtl_fc_compare.m) uses a trusted local
XeMTL build and a real fragment AIR file with one byte-valued function
constant. Supply a known-good SPIR-V reference from the same translator
revision. The input files are local fixtures and are not distributed.
Run each binary in a new process with a fresh private cache. The first pass
can be called cold only if the cache was empty. The second checks reuse.
Optional test builds expose translation and join counters. Production prints
`-1` for unavailable counters. Compare CPU and elapsed time separately.

```sh
xcrun clang -fobjc-arc -O2 -Wall -Wextra -Werror \
    tests/xemtl_fc_compare.m -framework Foundation -o "$OUT/xemtl_fc_compare"
"$OUT/xemtl_fc_compare" "$OUT/XeMTLDriver" "$AIR" "$SPIRV" "$FUNCTION" "$INDEX" "$VALUE"
```

This checks the actual two-caller output. The issue 21 harness in
`test_kms_xemtl.py` still targets the original prewarm slice. Its results
alone do not exercise the new flight lifecycle. No window server or GPU is
required for the offline comparison.

### Mixed binary archive and legacy hold release (slices 23 and 24)

Slice 23 enables mixed `MTLBinaryArchive` capture and lookup by default (`-DFLMH_MIXED_ARCHIVE=0` disables it). Supported compute pipelines and simple `BGRA8Unorm` / `RGBA8Unorm` render descriptors reuse real Vulkan pipeline cache blobs across processes; unsupported pixel formats (such as `RGBA16Float`) and format mismatches fall back safely to standard pipeline creation.

Slice 24 records when an unnumbered legacy `IOSurface` mark finishes while numbered writers are still pending on the same surface. When the final numbered writer releases (on either success or failure), it retires the deferred legacy kernel bit under `nvmtl_ws_lock` before releasing its own sequence token so the legacy bit cannot leak and stall subsequent `nvSurfWaitReadyEx` waits.

Slice 25 updates `nvAccelXeFlipArm` so `gXeBoostLastFrameAbs` is recorded after the mark wait finishes (keeping the pre-wait timestamp on failed waits) rather than before waiting. Because the flip worker is serialized, counting a >25 ms mark wait as an idle frame gap previously suppressed `nvXeBoostLate` during sustained slow frames.

Slice 26 closes seven Vulkan Validation Layer errors observed on Intel Arc ANV: it emits per-encoder default raster dynamic states after `[e nvmtlBuildPass:d]` (so 4x MSAA split depth/stencil gather passes do not invalidate `DEPTH_BIAS_ENABLE`, `POLYGON_MODE_EXT`, `DEPTH_CLIP_ENABLE_EXT`, and `PROVOKING_VERTEX_MODE_EXT`), enables supported Vulkan 1.0 features required by CoreImage and Metal shaders (`shaderInt16`, `fragmentStoresAndAtomics`, `depthClamp`, `depthBiasClamp`, `fillModeNonSolid`, `textureCompressionBC`, `multiDrawIndirect`, `drawIndirectFirstInstance`, and storage/gather image features), and sets `initialLayout = VK_IMAGE_LAYOUT_UNDEFINED` when creating `VK_IMAGE_TILING_DRM_FORMAT_MODIFIER_EXT` or external host-pointer buffer textures.

Slice 27 aligns three native Metal behaviors observed against macOS 25G342 frameworks: `-[XeMTLTexture isDrawable]` tracks the descriptor flag per wrapper (isolated across IOSurface cache aliases and inherited across texture views so CoreImage `CIRenderDestination` receives accurate `flipped` state); `-[XeMTLBlitCommandEncoder copyFromTexture:toTexture:]` copies all overlapping slices and mip levels with dimension-matched starting levels while refusing incompatible texture dimensionalities or buffer-backed nil images (and fixes 3D `layerCount = VK_REMAINING_ARRAY_LAYERS` in `nvmtl_image_transition`); and `nvmtlSamplerPipeline` preserves verified reflection metadata on specialized `XeMTLFunction` variants while keeping `_air = nil`.

## Board parameters

`platform/board/flmh_board_mtl.json` is the single source of truth; `subsystems/display-kms/board/flmh_board_mtl.h`
is the committed C view. Slice 01 adds the matching header to the core and plugin trees and uses
`FLMH_BOARD_DEVICE_ID_MTL*` in `nvmtl_vk.c`. Slice 03 uses `FLMH_BOARD_BOOST_US` for the accelerator's late-frame
boost default. `tests/test_board_config.py` keeps JSON, header and slice literals in sync.

## 120 Hz boost policy

The accelerator now defaults to `debug.xegfxaccel_iop_xe_boost_us=5800` (about 70 % of an 8.3 ms frame at 120 Hz)
inside `XeGfxAccel`; there is no `/Library/LaunchDaemons/com.flmh.gpu-boost.plist` and no boot-time `sysctl`
daemon. The old 3000 us value was tuned for 240 Hz and pinned the iGPU floor almost permanently on this panel.

## Self-sampling snapshot (`#38`)

Slice 39 uses Vulkan attachment feedback loops for eligible targets when the device supports the extension and feature. This lets a pass sample its attachment without a snapshot copy or pass split. For a controlled comparison, launch the test process with `XEMTL_NO_FEEDBACK_LOOP=1` and compare pixel readback and `w3_diag2` counters. Extension availability alone does not prove a draw took this path.

The snapshot fallback works as follows:

1. **lazy** — slice 13 freezes the snapshot at first self-bind, deferring a pending copy until draw when required;
2. **full first copy** — the initial snapshot is a complete surface copy, because a blur shader can sample neighbours
   outside the draw's scissor; marking a partial copy globally valid would expose dirty pixels;
3. **scissor-local refresh** — later barrier copies are narrowed to the union of the scissor writes, so repeated
   self-sampling passes do not copy the whole 3072×2048 surface again;
4. **epoch-validated** — slice 13 checks the recording buffer and segment, invalidates aliases conservatively
   and narrows refreshes only when the draw count accounts for all intervening writes.
5. **redundant barrier copies** — slice 18 can reuse a fresh snapshot after a pass restart when the private
   colour target is isolated, its write epoch and command segment still match, and no draw intervened.
   Fence waits and mixed resource barriers always retain ordering. Untracked aliases, shader writes,
   bindless access and pending uploads disable both this shortcut and partial refreshes.

`/Library/GPUBundles/.xemtl-no-selfsnap` remains only as a temporary A/B switch. The deprecated
`/private/tmp/xemtl-no-selfsnap` sentinel is removed: a debugging file must not survive a reboot as an invisible
performance policy.

## Three-tier GPU QoS

`plugin/NVMTLQoS.{h,m}` classifies the calling process locally, with no filesystem or sysctl contract:

- `WindowServer` → high Vulkan global queue priority, never throttled;
- foreground/interactive app → medium priority, generous submission budget;
- `mediaanalysisd` / `photoanalysisd` / `mds*` / `backupd*` / `corespotlightd` / `spotlightknowledged` → low priority and a
  60 submits/s token bucket (4 burst), so a Photos or Spotlight batch cannot starve the compositor.

Slice 38 excludes the interactive Spotlight UI from background classification. Explicit low queue priority also enters the gate, subject to interactive thread overrides. The gate runs at command-buffer commit. Offline tests compile the same classification/token model from
`subsystems/graphics-metal/xemtl_qos_model.h`.

## Submit-ahead sync and frame-pacing observation (slices 06 and 12–16)

- Slice 12 replaces the slice 06 pass-wide mutex. The serial picker reserves capacity under the class lock.
  A second serial queue calls Vulkan outside both locks, publishes the result under the class lock, then
  advances the ticket and wakes waiters under the ticket mutex. A flush waits for its queue prefix.
  Scheduled callbacks may return before GPU completion. Same-queue presentations can reenter safely.
- With slices 13 and 14, selector 13 op 3 must acknowledge the capability probe before a failed numbered
  write can be reported. Failure is not proof of GPU retirement. Timeout keeps the current scanout.
  Slice 15 treats unknown access as a write. Slice 16 reports cumulative `debug.xegfx_rq_totals`.
  Compare interval deltas. Request priorities and CPU timing do not measure hardware execution.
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

- **Swap the Metal plugin**: `sudo bash subsystems/graphics-metal/xemtl-swap.sh install <XeMTLDriver>`; it backs up
  the old binary (3 copies), replaces atomically and runs `nmtrust-sync.sh`. A new CDHash needs a reboot (never
  automatic). Rollback: `sudo bash subsystems/graphics-metal/xemtl-swap.sh rollback`, then reboot.
- **Build**: `./flmh build --src TREE --out OUT` or `--xemtl-src TREE`. A build without install is described in
  `subsystems/graphics-metal/selfsnap_test.m`.
- **Observe**: `bash platform/tools/smooth.sh` reports frame interval, composite time, vblank waits, late frames and
  GPU frequency; `bash platform/tools/smooth.sh bench` measures steady-state and animation frame rate.
- **Bootguard**: `/usr/local/xegfx/m4a2-bootguard.sh` (slice 03, `tools/m4a2-bootguard.sh`) logs to
  `/Library/XeGfxTrial/boot-stage.log`. A normal shutdown/restart after WindowServer presented is recorded as
  `shutdown=clean` and does not trip the IntelFB fallback.

## Gates

For strict offline replay, set `FLMH_CANARY_PINS` to a directory of local Git repositories (symlinks
are fine) named `wtl_nvidia_gfx_core`, `wtl_nvidia_gfx_plugin`, `arrow_whatever`, `drm_kmod` and
`s0ixstandby`. Each must contain its manifest commit. The canary exports clean trees, applies the pinned
ArrowWhatever component chains before the FLMH stack and fails on missing inputs or conflicts.
Without this variable the weekly canary reports drift against raw remote HEAD.

```bash
python3 platform/tools/check_invariants.py repo .
python3 subsystems/display-kms/builders/stack_build.py check
python3 tests/test_kms_xemtl.py
python3 tests/test_board_config.py
python3 tests/test_patch_slices.py
python3 tests/test_submit_ahead.py
python3 tests/test_vk_pcache.py
FLMH_CANARY_PINS=/path/to/local/repos python3 platform/tools/upstream_canary.py
```
