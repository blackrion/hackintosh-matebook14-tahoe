# FLMH-XX-PCB graphics patch slices (Phase 3B)

The active i915 KMS + XeMTL graphics stack is applied from **nine orthogonal topic slices** under
[`slices/`](slices/). `platform/manifest.json` is the machine-checked source of truth: `patches.kms_core`,
`patches.kms_drm` and `patches.kms_plugin` give the per-tree application order, and `patch_slices` maps each
slice to the trees it touches.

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

Some slices carry hunks for more than one tree (board identity: core + plugin; boot handoff: core + drm +
bootguard). `./flmh build` routes them with `git apply --include`, so one file stays one topic without being
split again. `python3 subsystems/display-kms/builders/stack_build.py check` and
`python3 platform/tools/upstream_canary.py` validate the same routing.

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

A pass that samples its own render target reads the pixels the pass started with. The snapshot copy is now:

1. **lazy** — taken at the first self-sampling draw, never for passes that do not self-sample;
2. **full first copy** — the initial snapshot is a complete surface copy, because a blur shader can sample neighbours
   outside the draw's scissor; marking a partial copy globally valid would expose dirty pixels;
3. **scissor-local refresh** — later barrier copies are narrowed to the union of the scissor writes, so repeated
   self-sampling passes do not copy the whole 3072×2048 surface again;
4. **epoch-validated** — a snapshot that is still exact after a barrier refresh is reused without a copy.

`/Library/GPUBundles/.xemtl-no-selfsnap` remains only as a temporary A/B switch. The deprecated
`/private/tmp/xemtl-no-selfsnap` sentinel is removed: a debugging file must not survive a reboot as an invisible
performance policy.

## Three-tier GPU QoS

`plugin/NVMTLQoS.{h,m}` classifies the calling process locally, with no filesystem or sysctl contract:

- `WindowServer` → high Vulkan global queue priority, never throttled;
- foreground/interactive app → medium priority, generous submission budget;
- `mediaanalysisd` / `photoanalysisd` / `mds*` / `backupd*` / Spotlight-like daemons → low priority and a
  60 submits/s token bucket (4 burst), so a Photos or Spotlight batch cannot starve the compositor.

The gate runs at command-buffer commit. Offline tests compile the same classification/token model from
`subsystems/graphics-metal/xemtl_qos_model.h`.

## Offline system shader cache (Mesa FOZ)

`subsystems/graphics-metal/foz_bake.py` collects read-only Mesa FOZ cache objects, bakes a deterministic
`.fozpack` (manifest + **both** `shared.foz` and `shared_idx.foz`, the files the plugin reads), verifies hashes and
prints the `/Library/GPUBundles/xemtl/mesa-ro/` install plan. It never writes outside its output path:

```sh
python3 subsystems/graphics-metal/foz_bake.py bake --cache DIR --out shared.fozpack
python3 subsystems/graphics-metal/foz_bake.py verify shared.fozpack
python3 subsystems/graphics-metal/foz_bake.py plan shared.fozpack
./flmh foz verify shared.fozpack
```

## Submit-ahead sync and frame-pacing observation (slice 06)

- **Concurrency fix**: Slice 06 fixes XeMTL submit-ahead races (pre-submit request lost between final check and unlock;
  `inflight` published before counting). Dedicated serial-queue waits run outside the class lock while preserving
  synchronous flush and the in-flight cap.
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
诊断工具 `python3 -B platform/tools/indexed_draw.py` 默认只输出计划而不编译或执行，显式传入完整 `--run` 后才在无窗口 OpenGL 环境下依次运行四项合成用例，并逐项校验离屏渲染像素以及动态库镜像状态（确认 `AppleMetalOpenGLRenderer` 已加载且仅加载单份 `XeMTLDriver`，同时核对 WindowServer 与超时计数未变化）。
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

```bash
python3 platform/tools/check_invariants.py repo .
python3 subsystems/display-kms/builders/stack_build.py check
python3 tests/test_kms_xemtl.py
python3 tests/test_board_config.py
python3 tests/test_patch_slices.py
python3 tests/test_foz_bake.py
```
