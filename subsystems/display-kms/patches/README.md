# FLMH-XX-PCB 活跃 i915 KMS 补丁清单

本文件是华为 MateBook 14 2024（`8086:7D55` Meteor Lake Xe-LPG + `EDO142` 2880×1920@120Hz OLED，macOS 26 Tahoe）活跃 i915 KMS 图形栈的补丁应用顺序说明。所有上游基线 SHA 与补丁路径均以 [platform/manifest.json](../manifest.json) 为机器校验的唯一真源（由 `platform/tools/check_invariants.py repo .` 强校验），整体四层架构见 [platform/architecture.md](../architecture.md)。

## 1. 内核 / 显示 / 加速层（`XeGfx 0.0.44` + `XeGfxDisplay 0.5` + `XeGfxAGDC 0.1` + `XeGfxAccel 0.1`）

1. **上游基线**：`watchthelight-labs/WTLNvidiaGfx` @ `5a19a73f36249efb99c44c3f9cb34603ef0c0eb8`（`XeGfx 0.0.44`）
2. **上游补丁叠加**：`Mountainatic/ArrowWhatever` @ `555fbb2f3c29a1a1b2c5a298ee2107222d28baf4` — 按序应用 29 个核心/显示/工具补丁：
   `0001..0004`、`0008..0012`、`0013`（`-E`）、`0014..0025`、`0027..0030`、`0034..0036`
3. **FLMH 本地核心补丁（按 `manifest.json` `patches.kms_core` 顺序执行 `patch -p1`）**：
   1. `subsystems/display-kms/patches/flmh-mtl-core.patch` — Meteor Lake `8086:7D55` / `EDO142` OLED / GGTT 引导帧缓冲搬移（`xg_fbreloc.h`）
   2. `subsystems/display-kms/patches/fromnowon-core-flmh.patch` — 沙盒 `XGDR` 虚拟 renderD 与内核级跨进程 `IOSurface` 隐式 GPU 栅栏 `xg_surf_sync`
   3. `subsystems/wireless/ci_wifi_repo/patches/xegfx-kms-shmem-multipage-and-lowmem.patch` — 默认 `16` 页（`64 KiB`）连续 shmem 自适应退避（保留 `512/128/16/4` 阶梯与 `50 ms` 慢扫描退避）+ 水位触发 `vm_lowmem` shrinker + 多页 `vmap` 预缺页
   4. `subsystems/wireless/ci_wifi_repo/patches/xegfx-kms-mtl-pg-and-mediagt.patch` — MTL Render PG、SLPC Balancer/DCC 与 `xegfx-media-gt` 一次性 NVRAM 熔断控制的 Media GT1（VCS/VECS/GSC + HuC）
   5. `subsystems/display-kms/patches/xegfx-31-boot-handoff-event.patch` — 事件驱动的 `XeGfxDisplay` L0Ready 发布与 `XeGfxAccel` boot-armed 早期依赖检查（`#31`）
   6. `subsystems/display-kms/patches/xegfx-32-boot-fb-preserve.patch` — 零拷贝保留 EFI 开机帧缓冲（遵循 MTL `Wa_22018444074`）、无闪屏 `fastset` 接管与原子真实帧 `PLANE_SURF` 交接（`#32`，支持 `xegfx_bootfb_preserve=0` / `xegfx_fastset=0` / `xegfx_atomic_handoff=0` 一键回退）
   7. `subsystems/display-kms/patches/xegfx-s0ix-dup-willsleep-guard.patch` — 移植 `Fromnowon 0007`：`NVDisplayMachine::display_mode_will_change` 拦截 `DarkWake -> Maintenance Sleep` 重复 `WillSleep` 导致 `fModeChangeCount` 失配黑屏，并暴露只读 `debug.xegfxaccel_dm_dup_sleep_skip` / `debug.xegfxaccel_dm_state` 诊断 sysctl
   8. `subsystems/display-kms/patches/xegfx-s0ix-pm-suspend-resume.patch` — 默认关闭、由 `xegfx.s0ix_pm=1` boot-arg 门控的 `XeGfx` L3 S0ix 电源桥接：`XeGfxResident` 挂入 `GFX0@2` PM 树并驱动 Linux `i915_pm_ops`（display DC9 + GT/GuC 停泊 + PCI D3hot / 唤醒 D0 + 持久化 scanout/cursor GGTT PTE 重绑 + `Fromnowon 0005` 硬件光标重放），同时内置 `Fromnowon 0008` D3 ioctl/sysctl 闸门与只读 `debug.xegfx_pm_state` 诊断 sysctl
   9. `subsystems/display-kms/patches/xegfx-malloc-critnest-nowait.patch` — 修复 `XeGfx` FreeBSD shim 临界区阻塞分配内核崩溃：`sched_pin()`（如 `linux_idr.c::idr_preload(GFP_KERNEL)`）通过 `critical_enter()` 持有每线程 XNU `lck_spin`（`td_critnest > 0` / `preemption_level >= 1`），`xg_mem.c::malloc()` 原仅对 `M_NOWAIT` 走无锁预留池 `xg_nw`；补充 `td_critnest != 0` 判定，避免 `IOMallocZero` 触发 `thread_invoke: preemption_level 1` panic
   10. `subsystems/display-kms/patches/xegfxdisplay-s0ix-pm-and-oled-blank.patch` — 由 `xegfx.s0ix_pm=1` 门控的 `XeGfxDisplay` 电源管理补齐与 OLED 熄屏修复：`startS3()` 注册 `registerPowerDriver(2 states)` 与 `addFramebufferNotification(sleepTap)`，实现 `setPowerState(0/1)`、`setAttribute(kIOPowerAttribute)` 与 `familyDidWake()`（对齐 `NVRMFB` 唤醒链路），同时在 PM 熄屏路径允许 DPCD 背光下探至 `0%`（用户滑块/快捷键仍保留 `5%` 防黑屏下限），消除休眠前 `WindowServer` 30s + `IOGraphicsFamily` 90s 超时与合盖亮屏问题
   11. `subsystems/display-kms/patches/xegfxdisplay-wait-accel-before-fb-start.patch` — 修复 `WindowServer` 首次启动 `CA::OGL::Context::push_surface` 崩溃竞态：`XeGfxFramebuffer::start()` 在调用 `IOFramebuffer::start()` 前有界等待 `XeGfxAccel`（`NMXAccel`）完成 `registerService()`（上限 `4000 ms`，默认启用、支持 `xegfx.wait_accel=0` 回退，跳过 `-nvoff`/`nullmoth-remove`），确保 `GPUWrangler` 首次扫描 `GFX0` 时即可见加速器（`isAcc=YES`），消除 `70–210 ms` 发布顺序竞态导致的 `CompositorSW` 软渲染回退与首次启动闪退
   12. `subsystems/display-kms/patches/xegfxintelfb-guard-clear-per-start.patch` — 移植上游 WTLIntelGfx `816a235`（I-141）：`XeGfxIntelFB` 每次 start 各自安排 120 s 开机守护清零，修复同一次开机第二次 start 残留计数导致回退帧缓冲被永久静默禁用（仅影响去掉 `-xedisp=1` 的回退路径）
4. **配套 `drm-kmod` 补丁（`manifest.json` `patches.kms_drm`）**：
   1. `subsystems/wireless/ci_wifi_repo/patches/xegfx-drm-shmem-multipage.patch` — `i915_gem_shmem` 批量连续页接入与 4K 计数
   2. `subsystems/display-kms/patches/xegfx-32-drm-plane-surf-override.patch` — `PLANE_SURF` 原子交接 4 行覆写
5. **Bootguard 脚本补丁（`manifest.json` `patches.kms_bootguard`）**：
   - `subsystems/display-kms/patches/m4a2-bootguard-fast.patch` — 快速阶段轮询、有界首帧等待、主动 handoff / 崩溃分账与已登录会话免杀（`#31` / `#33`）；WindowServer 已出帧后在 90 s settle 窗口内正常关机/重启（launchd SIGTERM）会在票据记 `shutdown=clean`，下次开机不再误判为卡死而回退 IntelFB（2026-12-10 实机误报修复）

## 2. 用户态 Metal 插件（`XeMTLDriver.bundle`）

1. **上游基线**：`watchthelight-labs/WTLNvidiaGfx` @ `497d521e925bd760c8cde5bbc17d9bf96d2ee2b4`
2. **上游补丁叠加**：`Mountainatic/ArrowWhatever` @ `555fbb2f3c29a1a1b2c5a298ee2107222d28baf4` — 按序应用 6 个插件补丁：`0005`（`-E`）、`0006`、`0007`、`0026`、`0031`、`0037`
3. **FLMH 本地插件补丁（`manifest.json` `patches.kms_plugin`）**：
   1. `subsystems/display-kms/patches/flmh-mtl-plugin.patch` — 放行 Meteor Lake `8086:7D55` / `8086:7D51` PCI ID
   2. `subsystems/display-kms/patches/fromnowon-14-flmh.patch` — 分级显存池、Tile4 `(id, w, h, row)` 四元组回收门禁、异步缓存 I/O、前台优先有界 `.fcwarm.v1` 预热与 IntelXe VideoToolbox 解码器注册
   3. `subsystems/display-kms/patches/xemtl-mem-and-cpu-opt.patch` — 纹理子分配器紧缩分块、`VkFence` 复用池与有界延迟回收（`#19`）、2Q IOSurface 缓存与停放图像复用（`#17`）、共享只读 metallib / Mesa FOZ 着色器缓存与 `mtype1` 显存类型追踪
   4. `subsystems/display-kms/patches/xemtl-safe-objc-forward.patch` — 移植 NullMoth 3.4 `#708` 安全类索引修复：移除 `NVMTLForward.m` 全进程 `objc_copyClassList(&n)` 枚举，改为基于 dyld 图形框架镜像的 `objc_copyClassNamesForImage` + `objc_lookUpClass` 白名单索引与空/元类安全边界，消除「信息（Messages）」等大量 ObjC 类 App 的启动崩溃风险
   5. `subsystems/display-kms/patches/xemtl-video-encode-register.patch` — 在 `XeMTLDevice.m` 初始化与 `VTEncoderXPCService` 构造函数中注册 `/Library/GPUBundles/xemtl/libintelxevenc.dylib`（`IntelXeVEnc_Register()`，HEVC / H.264 / AV1 VideoToolbox 硬件编码，受 `XeGfxResident` Media GT 就绪与 `XEMTL_NO_VIDEOENC` 开关保护）
   6. `subsystems/display-kms/patches/xemtl-self-sample-snapshot.patch` — 移植上游 WTLIntelGfx `3d35d48` / `6290196` / `02ca433`（jxy333967 修复，`8086:7D55` 实测）：在本 pass 内采样自身渲染目标时改读 pass 开始前的快照，`textureBarrier` / `memoryBarrierWithScope(RenderTargets)` 时刷新快照，消除重影、窗口圆角被裁、半透明区域画成全透明；`/Library/GPUBundles/.xemtl-no-selfsnap` 或 `/private/tmp/xemtl-no-selfsnap` 运行时关闭（每秒重读，免重启 WindowServer）。**实测（2026-12-10，25G342，3072×2048 HiDPI）：开启时 WindowServer 合成 p50 从 4.6 ms 涨到 17–34 ms（毛玻璃/模糊 pass 大量自采样，每个都多一次整屏拷贝），本机部署默认放置 `/Library/GPUBundles/.xemtl-no-selfsnap` 关闭；只在确实看到重影/透明区域异常时再临时打开验证。**（2026-12-10 已重写为按需拷贝/epoch 跳过/scissor 收窄版，见 #38）
   7. `subsystems/display-kms/patches/xemtl-ccs-retry-promote.patch` — 修复渲染压缩扫描（CCS）间歇性失灵（`#37`）：登录分辨率切换期间若扫描面首帧短暂存在第二个 root 或残留 `g_po_deny`，原逻辑直接锁死 `_ccsTried = YES` 导致整次开机退回未压缩 Tile4；改为与 page-off 一致的忽略陈旧 `g_po_deny`、每 32 帧重试（上限 512 帧，等待期间照常走 Tile4）及受控降级恢复（最多 4 次）

## 3. 用户态 Vulkan / DRM / VideoToolbox

由独立 CI workflow 构建，锁定 SHA 与补丁清单统一维护在 [platform/manifest.json](../manifest.json)：
- `libdrm`（`subsystems/wireless/ci_wifi_repo/build_libdrm_flmh.py`）
- `Mesa ANV`（`subsystems/wireless/ci_wifi_repo/build_mesa_anv_flmh.py`）
- `VideoToolbox`（`subsystems/wireless/ci_wifi_repo/build_videotoolbox_flmh.py`）

## 4. 部署、开关与观测

- **换 Metal 插件**：`sudo bash subsystems/graphics-metal/xemtl-swap.sh install <XeMTLDriver>`，会备份旧二进制（保留 3 份）、原子替换并跑 `nmtrust-sync.sh`；新 CDHash 要**重启**后才受信任。回滚：`sudo bash subsystems/graphics-metal/xemtl-swap.sh rollback`，然后重启。
- **插件构建**：在 `<workspace>/build/xegfx/src-xemtl/WTLNvidiaGfx/plugin` 已打好补丁的树上，以 `XeMTLDevice.m` 为入口做 unity 构建（`-O2`）；不安装也能测，见 `subsystems/graphics-metal/selfsnap_test.m` 的说明。
- **运行时开关**（都是哨兵文件，大多每秒重读一次）：`/Library/GPUBundles/.xemtl-no-selfsnap` 关掉自采样快照（本机默认放着，#38）；`.xemtl-ccs` 请求压缩扫描（#37 已修瞬态锁死，命中时合成 p50 ~2.2 ms）；其余开关见插件里的 `/private/tmp/xemtl-*` 字符串。
- **观测**：`bash platform/tools/smooth.sh` 报帧间隔、合成耗时、等 vblank、迟到帧与 GPU 频率；`bash platform/tools/smooth.sh bench` 测稳态与神奇效果动画帧率。
- **开机保护**：`/usr/local/xegfx/m4a2-bootguard.sh`（源码 = 上游 tools + `subsystems/display-kms/patches/m4a2-bootguard-fast.patch`），日志 `/Library/XeGfxTrial/boot-stage.log`。WindowServer 出帧后在 90 s 稳定窗口内正常关机不算失败。

## 5. 运行时配置与回归测试

- 运行时与校验文件：`nvrm610.conf`、`DisplayProductID-142.plist`、`com.flmh.disablesleep.plist`、`com.flmh.gpu-boost.plist`、`metal_0033_test.m`
- **迟到帧提频阈值（`#39`）**：`XeGfxAccel` 默认 `debug.xegfxaccel_iop_xe_boost_us=3000`（按 240 Hz 设），在本机 120 Hz 下核显下限几乎一直钉在 2200 MHz。`com.flmh.gpu-boost.plist`（装到 `/Library/LaunchDaemons/`）开机后把它设为 `5800`（约为 8.3 ms 帧预算的 70%）。实测（2026-12-10，CCS 开，三轮交替中位数）：整机 14.4 → 13.4 W，下限被抬高的时间 100% → 约 40%，稳态动画仍约 120 fps；完全关掉提频（`0`）是 12.6 W，但最小化动画最长卡顿从约 50 ms 升到 89 ms。安装：`sudo install -m 644 -o root -g wheel subsystems/display-kms/patches/com.flmh.gpu-boost.plist /Library/LaunchDaemons/ && sudo launchctl bootstrap system /Library/LaunchDaemons/com.flmh.gpu-boost.plist`；撤销：`sudo launchctl bootout system/com.flmh.gpu-boost && sudo rm /Library/LaunchDaemons/com.flmh.gpu-boost.plist`（重启后回到 3000）。
- 门禁与回归测试：
  ```bash
  python3 platform/tools/check_invariants.py repo .
  python3 tests/test_kms_xemtl.py
  ```
