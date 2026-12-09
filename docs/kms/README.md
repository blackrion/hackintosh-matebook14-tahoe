# FLMH-XX-PCB 活跃 i915 KMS 补丁清单

本文件是华为 MateBook 14 2024（`8086:7D55` Meteor Lake Xe-LPG + `EDO142` 2880×1920@120Hz OLED，macOS 26 Tahoe）活跃 i915 KMS 图形栈的上游基线 SHA 与补丁应用顺序**单一真源**。

## 1. 内核 / 显示 / 加速层（`XeGfx 0.0.44` + `XeGfxDisplay 0.5` + `XeGfxAGDC 0.1` + `XeGfxAccel 0.1`）

1. **上游基线仓库**：`watchthelight-labs/WTLNvidiaGfx` @ `5a19a73f36249efb99c44c3f9cb34603ef0c0eb8`（`XeGfx 0.0.44`）
2. **上游补丁叠加**：`Mountainatic/ArrowWhatever` @ `555fbb2f3c29a1a1b2c5a298ee2107222d28baf4` — 按编号顺序应用 29 个核心/显示/工具补丁：
   `0001..0004`、`0008..0012`、`0013`（带 `-E`）、`0014..0025`、`0027..0030`、`0034..0036`
3. **FLMH 本地补丁（在源码根目录按序执行 `patch -p1`）**：
   1. `docs/kms/flmh-mtl-core.patch` — Meteor Lake `8086:7D55` / `EDO142` OLED / GGTT 引导帧缓冲搬移（`xg_fbreloc.h`）
   2. `docs/kms/fromnowon-core-flmh.patch` — 适配 FLMH 的 Fromnowon 核心/显示/加速补丁
   3. `docs/kms/xegfx-31-boot-handoff-event.patch` — 事件驱动的 `XeGfxDisplay` L0Ready 发布与 `XeGfxAccel` boot-armed 早期依赖检查（`#31`）
   4. `docs/kms/xegfx-32-boot-fb-preserve.patch` — 零拷贝预分配 stolen 内存保留 EFI 开机帧缓冲（遵循 MTL `Wa_22018444074`，不从 CPU 读 BAR2）、`XeGfxDisplay`/`XeGfxAccel` 首次握手不覆写黑帧、GOP 匹配目标时序时的无闪屏 `fastset`/`initial_commit` 接管，以及 `A1 setPlane` 延迟提交 + `xgPlaneConfig` 真实帧 `PLANE_SURF` 原子交接（`#32`，支持 `xegfx_bootfb_preserve=0`、`xegfx_fastset=0`、`xegfx_atomic_handoff=0` 一键回退；配套 `drm-kmod` 4 行补丁见 `docs/kms/xegfx-32-drm-plane-surf-override.patch`）
4. **Bootguard 脚本补丁**（应用于 `m4a2-bootguard.sh`）：
   - `docs/kms/m4a2-bootguard-fast.patch` — 快速阶段轮询、有界首帧等待、主动 handoff / 崩溃分账、已登录会话免杀与 settle 期自动清理 `xemtl-ws-nowait`（`#31` / `#33`）

## 2. 用户态 Metal 插件（`XeMTLDriver.bundle`）

1. **上游基线仓库**：`watchthelight-labs/WTLNvidiaGfx` @ `497d521e925bd760c8cde5bbc17d9bf96d2ee2b4`
2. **上游补丁叠加**：`Mountainatic/ArrowWhatever` @ `555fbb2f3c29a1a1b2c5a298ee2107222d28baf4` — 按编号顺序应用 6 个插件补丁：
   `0005`（带 `-E`）、`0006`、`0007`、`0026`、`0031`、`0037`
3. **FLMH 本地补丁（在源码根目录按序执行 `patch -p1`）**：
   1. `docs/kms/flmh-mtl-plugin.patch` — 放行 Meteor Lake `8086:7D55` / `8086:7D51` PCI ID
   2. `docs/kms/fromnowon-14-flmh.patch` — 适配 FLMH 的 Fromnowon XeMTL 补丁（含异步缓存 I/O、前台优先的有界 `.fcwarm.v1` 预热与 IntelXe VideoToolbox 解码器注册）
   3. `docs/kms/xemtl-mem-and-cpu-opt.patch` — 纹理子分配器分块、VkFence 复用池与有界延迟回收（#19）、2Q IOSurface 缓存与停放图像复用（#17）、共享只读 metallib / Mesa FOZ 着色器缓存，以及已合入的 buffer `mtype1` 追踪

> **仅作溯源参考（请勿重复应用）**：`docs/kms/xemac-0044-mtype1.patch` 的 7 行 `mtype1` 代码改动已完整合入 `docs/kms/xemtl-mem-and-cpu-opt.patch`，无需再单独打一遍。

## 3. 用户态 Vulkan / DRM（`libdrm` + `Mesa ANV`）

由独立按组件触发的 CI workflow（`.github/workflows/build-libdrm.yml`、`.github/workflows/build-mesa-anv.yml`）自动构建：
- `libdrm`（`2.4.134` @ `b97cbde15c5c3abfe44d78e8f57139e50f612fec`）— `ci_wifi_repo/build_libdrm_flmh.py`
- `Mesa ANV`（`26.3.0-devel` @ `bffd91947efc1932da99aca69fc540d6d4201b0c`）— `ci_wifi_repo/build_mesa_anv_flmh.py`

## 4. 运行时配置与回归测试

- 运行时与校验文件：`nvrm610.conf`、`DisplayProductID-142.plist`、`com.flmh.disablesleep.plist`、`metal_0033_test.m`
- 活跃 KMS 回归测试（CI `lint-and-test.yml` 与本地共用）：
  ```bash
  python3 macos/modules/metal-renderfix/test_nvmtl.py --ci
  ```
