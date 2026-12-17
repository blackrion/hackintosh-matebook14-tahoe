# 质量等级与场景验证矩阵

本页统一 `FLMH-XX-PCB`（macOS Tahoe `26.7.3` `25G342`）的证据深度与场景状态口径，避免把源码设计、静态检查、历史说明或他机结果直接当作本机当前通过。相关入口见 [README](../README.md)、[架构说明](../platform/architecture.md) 与 [恢复手册](runbooks/recovery.md)。`./flmh docs` 用于按需检查文档相对链接，主机实际加载版本与构建号须另行核验，原始日志不公开。

## 成熟度等级与状态口径

成熟度等级只标示**证据深度**，**当前状态**另列为 `已验证通过`、`历史通过待复测`、`待验证`、`已知失败`、`未支持` 或 `不适用`。`已验证通过` 专用于本机新近实测通过的场景，复测或新验记录须同时写明系统与驱动版本、测试时间及脱敏证据依据。已知失败不得当成未知，没有对应物理硬件记为 `不适用` 且等级记为 `—`。

| 等级 | 名称 | 证据深度标准 |
| --- | --- | --- |
| `M0` | 无资料 | 缺乏设计、构建或本机证据，不可推断可用 |
| `M1` | 设计与他机 | 仅有规范、ACPI 表、源码设计、讨论或他机证据 |
| `M2` | 真实构建 | 有实际编译产物或 CI 构建证据，静态检查与模拟本身不能证明能编译 |
| `M3` | 实机加载 | 已在本机或外部 U 盘加载驱动或服务，核心功能尚未验证或验证失败 |
| `M4` | 功能通过 | 本机跑通核心功能，但缺边界反例、量化指标或近期复测 |
| `M5` | 原生语义 | 行为、接口与边界反例对齐原生 macOS 预期，保持 SSV 封存与运行时零写 NVRAM |
| `M6` | 指标达标 | 帧时延、硬件会话、功耗、`PC10 / SLP_S0`、重连成功率等关键指标可复现达标 |
| `M7` | 长期稳定恢复 | 经多轮冷启、休眠与长时负载无回归，且实测验证过异常恢复链路 |

## 独立场景验证矩阵

| 场景 | 等级 | 当前状态 | 依据 | 下一步 |
| --- | --- | --- | --- | --- |
| 120 Hz OLED / 背光 / HiDPI | `M6` | 已验证通过 | 2026-12-17，Tahoe `26.7.3`（`25G342`），内盘 `OC_ESP` + [32 切片](../subsystems/display-kms/patches/slices/32-kernel-ccs-ggtt-cache.patch) + [34–36 切片](../subsystems/display-kms/patches/slices/36-xemtl-pass-sample-final-layout.patch) 实机验证 `1440×960`（`2880×1920@120 Hz`）：CCS GGTT 槽位缓存使 `mark->arm` 降至 `p50=4 µs / p95=7 µs / max=11 µs`；同 encoder IOSurface 局部 selfsnap + 非阻塞 `aheadFallback` + 单色 pass 采样终态布局使 `smooth.sh bench 5` 实测 **`steady 119.9 fps`**（576 帧零掉帧，`p50=8.27 ms / p99=8.94 ms / max=9.0 ms`，`composite p50=7 µs`，`0.0%` 超预算），Genie 达 **`60.1 fps`**（平均最长间隔 `52.2 ms`、`200 ms mark_timeouts = 0`、`splits prep / copy` 比值由 `1.31` 降至 `0.21`） | 补测 `1536×1024` 与 DPCD 背光；日常持续观察透明窗口、毛玻璃与截图无残影 |
| K4 开机桌面交接 | `M4` | 已验证通过 | 2026-12-17，Tahoe `26.7.3`（`25G342`），U 盘 `TAHOE_OC` + [03 切片](../subsystems/display-kms/patches/slices/03-boot-display-handoff.patch) + [37 切片](../subsystems/display-kms/patches/slices/37-kernel-boot-handoff-seamless.patch) 实机通过：`xegfx_bootmode=2880x1920@120` 覆盖陈旧 NVRAM 直接以 `2880×1920@120 Hz` 原生 fastset 启动（`stage 4 = 291 ms`、`boot-fb preserved`），登录进桌面 **0 次二次 `Reconfiguration`**；`XeGfxAccel` 拦截 3 帧 WindowServer 纯黑首帧（`debug.nvaccel_boot_hold_frames=3`、`+1315 ms`），待 `Installer Progress` 首帧有画面 `latch` 后一次性原子切面，消除 1.26 s 中途黑屏与 2.40 s/16.7 ms 二次重配闪黑 | 补齐 3 次同条件内盘冷启的 240 fps 慢动作复测与 Dock/Finder/设置页首次响应计时后升至 `M5/M6` |
| 四类硬解与 HEVC 硬编 | `M5` | 已验证通过 | 2026-12-17，Tahoe `26.7.3`（`25G342`），原生 `VideoToolbox`（`RequireHardwareAcceleratedVideoDecoder/Encoder=YES`）实机硬件会话验证通过：`H.264 / HEVC / VP9 / AV1` 4/4 解码 `UsingHardwareAcceleratedVideoDecoder=1`，各解出 30/30 非零有效帧（亮度均值 `124.9`、标准差 `56.1`）；`HEVC` 硬编 `UsingHardwareAcceleratedVideoEncoder=1` 产出 30 帧有效码流并经硬件 HEVC 解码回环还原 30/30 帧（亮度 `[13..236]`、均值 `125.0`、标准差 `63.2`） | 保持每次 VideoToolbox / Mesa 变更后复跑 5 项硬件会话回归 |
| QuickTime 全屏切换与视频层合成 | `M3` | 已知失败 | [故障记录与隔离测试](../subsystems/media/README.md) | 25G342 反汇编已坐实根因（`SkyLight` 按设备名含 `Intel` 分流至 `AppleGVACore`，`NMXAccel` 缺 `IODVDBundleName` 触发 `CFRelease(NULL)`）；HEAD 已含 WindowServer 中性设备名修复，仍待受控实机全屏验收，暂不在日用桌面复现 |
| 图形 QoS 调度 | `M1` | 待验证 | [08 切片](../subsystems/display-kms/patches/slices/08-xemtl-safety-video-qos.patch)、[smooth.sh](../platform/tools/smooth.sh) | 工具变更待实机验证，先以 `bash platform/tools/smooth.sh report` 核对 `p95` 与有效样本并分开静止与连续动画，后续改写 QoS 信号再测后台负载下前台 `p95` 与后台进度 |
| WPS PDF 渲染 | `M3` | 已知失败 | [图形补丁切片说明](../subsystems/display-kms/patches/README.md)、[06 切片](../subsystems/display-kms/patches/slices/06-xemtl-buffer-pool.patch) | 旧版 A（对应 `18f2134`）打开 WPS `12.1.30313` PDF 实测崩溃，#70 已合入命令池隔离修复待装机实测，后续须按补丁说明单变量验收并在出现一次异常时立即停止 |
| Metal 原生语义与 Vulkan 校验（36 切片） | `M5` | 已验证通过 | 2026-12-17，Tahoe `26.7.3`（`25G342`），[26–36 切片](../subsystems/display-kms/patches/README.md) 实机 Arc GPU + `VK_LAYER_KHRONOS_validation`（Core+Sync）核心、双队列共享 `BytesNoCopy` 并发回写、IOSurface 局部 selfsnap 及单色 pass 采样终态布局套件全通过（0 VUID / 0 SYNC-HAZARD）；实机 WindowServer 加载 0 `SPI-STUB`、0 `has no AIR`、0 `REFUSED` | 保持每次切片变更过 Vulkan 校验与实机回归 |
| CPU 混合调度与功耗散热 | `M5` | 已验证通过 | 2026-12-17，Tahoe `26.7.3`（`25G342`），[FLMHHybridPM.cpp](../subsystems/cpu-pm/hybridpm/FLMHHybridPM.cpp) 比例缩放（`turbo_max=45`、`highest=57`）+ `IOPMPowerSource` 事件驱动 AC/电池自适应 EPP 内盘实机通过：插电 `ac=1`、`epp=48`，拔电实时切 `ac=0` 并保留 XCPM 电池上限（`max=26` 等比例映射至 `33`、`epp=128`，包温 `68°C`、`ia_act=0`）；[28 切片](../subsystems/display-kms/patches/slices/28-kernel-irq-boost-restore.patch) GPU 升频恢复正常 | 补测长时低负载功耗与风扇曲线 |
| CPU 0 NMI 汇合稳定性（现行 Type 0 实测失败；Type 9 已被 25G342 KDK 证伪） | `M3` | 已知失败 | [CPU 0 排查报告](../platform/reports/2026-12-10-cpu0-rendezvous-panics.md)、[28 切片](../subsystems/display-kms/patches/slices/28-kernel-irq-boost-restore.patch)、[lab-x2apic-nmi.json](../efi/slots/lab-x2apic-nmi.json) | 25G342 KDK 证实内核与 `AppleACPIPlatform` 均忽略 MADT Type 9，暂停该实验；28 切片已消除 XeGfx 硬中断上下文分配；最终根因复测通过前继续禁用 stackshot 工具 |
| 触控板（INTC1083 GPIO） | `M5` | 已验证通过 | 2026-12-17，Tahoe `26.7.3`（`25G342`），`VoodooI2CHIDDevice`（`VID 0x27C6 / PID 0x01E0`）+ [触控板补丁](../subsystems/input/touchpad/VoodooI2CHID-glitch-guard.patch) 冷启及连续 6 轮 U 盘 S0ix（LPSS `00:15.0` D3）唤醒后在位、0 报告错误 | 日常持续观察多指手势与防误触 |
| 顶部功能键（亮度/音量/静音） | `M0` | 待验证 | [architecture.md](../platform/architecture.md) | 本机逐键复核冷启与唤醒后的响应 |
| 扬声器输出（ALC256） | `M5` | 已验证通过 | 2026-12-17，Tahoe `26.7.3`（`25G342`），`Built-in Output`（`Internal Speakers`，2ch 44.1 kHz）冷启及连续 6 轮 U 盘 S0ix（HDA `00:1f.3` D3）唤醒后保持默认输出在线、无静音失联，SSV 封存，详见 [audio README](../subsystems/audio/README.md) | 补测有线与蓝牙耳机热切换 |
| 有线与蓝牙耳机切换 | `M0` | 待验证 | [audio README](../subsystems/audio/README.md) | 实测扬声器、有线与蓝牙耳机热切换及唤醒恢复 |
| 内置麦克风（ACE 1.5 DMIC） | `M3` | 已知失败 | [audio README](../subsystems/audio/README.md) | 历史记录 DSP 已引导但收音仅悬空噪声且 Win11 同无声，待硬件恢复再测 `#30` |
| 摄像头与通话（USB UVC） | `M3` | 待验证 | 2026-12-17，Tahoe `26.7.3`（`25G342`），`FHD Camera`（USB UVC）系统枚举就绪，详见 [architecture.md](../platform/architecture.md) | 实测长时预览、唤醒重连及配合耳机通话 |
| Wi-Fi 6（AX201 160 MHz） | `M5` | 已验证通过 | 2026-12-17，Tahoe `26.7.3`（`25G342`），`AirportItlwm 2.4.0` + [AX201 构建脚本](../subsystems/wireless/patch_and_build_tahoe_ax201.py) 实机实测 `802.11ax` 5 GHz `160 MHz`（Ch 44），协商速率 `1729–1921 Mbps`（`MCS 8–9`）；连续 6 轮 U 盘 S0ix（`00:14.3` D3）唤醒后均自动重连 160 MHz | 补测跨 AP 漫游稳定性 |
| 蓝牙与 BLE 连续性 | `M5` | 已验证通过 | 2026-12-17，Tahoe `26.7.3`（`25G342`），`IntelBluetoothFirmware 2.5.4` + [manifest.json](../platform/manifest.json) 实机控制器在线（`HFP/AVRCP/A2DP/HID/LEA/AACP/GATT`），BLE 鼠标在冷启及连续 6 轮 U 盘 S0ix 唤醒后均自动回连 | 补测蓝牙音频通话切换 |
| AirDrop 与 AWDL（Wi-Fi 侧） | `M1` | 未支持 | [README](../README.md) | 待 API83 版 `awdl0` 成熟后在 U 盘测双向传输与日常 Wi-Fi 影响 |
| USB-C 外接显示（DP） | `M1` | 未支持 | [media README](../subsystems/media/README.md)、[README](../README.md) | 实机 VBT 已解出 TC2（DP-G）与 TC3（HDMI-H），第一处代码阻断位于 `intel_bios.c` 删除非内屏设备；后续 U 盘先单变量放行 TC2 验收 PHY/HPD/EDID（`#29`） |
| Sidecar 有线桥接 | `M1` | 待验证 | [media README](../subsystems/media/README.md) | 仅用户态实验契约，对齐构建产物后在 U 盘单独验收（`#29`） |
| 合盖快醒 | `M5` | 已验证通过 | 2026-12-17，Tahoe `26.7.3`（`25G342`），U 盘 `lab-s0ix` 实测 `Clamshell Sleep` → `Wake from Deep Idle [CDNVA] : due to LID/Lid Open`，实测 **`WakeTime 1.250–1.252 s`**，开盖即亮无闪黑，连续 6 轮睡眠唤醒后触控板、扬声器、Wi-Fi 6、蓝牙外设、摄像头与 `XeGfx`/`XeMTL` 均完整恢复 | 补测无外置 USB 设备长时合盖与多轮日常复核 |
| S0ix 短睡驻留（U 盘 Run 7） | `M4` | 已验证通过 | 2026-12-14，Tahoe 26.7.3（25G342），XeGfx s2idle RC6 + S0ixStandby 0.10.0-flmh 诊断版（SN740 D0 L1.2）+ `s0ixltrignore=0x02000000`。[硬件计数器](../subsystems/power-s0ix/patch/README.md) 显示 PC10 99%，SLP_S0 99.89%（128.43 s），SOC-M 与 IOE-P 的 S0i2.1 均为 99.95%，误醒 0 次 | 已被 2026-12-17 生产版 6 轮实测覆盖，保留作历史诊断基线 |
| S0ixStandby 生产版（去双 PMC 诊断） | `M6` | 已验证通过 | 2026-12-17，Tahoe `26.7.3`（`25G342`），U 盘 `lab-s0ix` + 完整 5 补丁 `XeGfx 0.0.44`（含 `s2idle RC6` + 32 切片）+ [生产版 S0ixStandby 0.10.0-flmh](../subsystems/power-s0ix/patch/README.md) 实测连续 6 轮 Deep Idle 睡眠/唤醒全通过：单轮 **`PC10 89%–99%`**、`SLP_S0` 累计 **`118.90 s`（`974,642 ticks`）**、末轮 `SLP_S0` 驻留 **`99.8%`**；`SN740 PCI-PM L1.2` 连续 6 轮 `D0 verified → D0 restored`；`LTR_IGNORE 0x02000000` 与 7 项无驱端点/Wi-Fi/HDA/LPSS `D3` 全部生效；0 次 EC 误唤醒（注：外置 USB 盘留插 `SS02` 时会周期触发 `XHCI` DarkWake，拔盘实测 127 s 期间 0 次 DarkWake） | 拔除外置 USB 盘后完成整夜电池掉电率（mAh/h）复测，再评估推广进内盘 `OC_ESP` |
| 整夜掉电与内盘推广 | `M1` | 待验证 | 睡眠前后电池容量与唤醒日志 | 日常维持 `disablesleep=1`。先在 U 盘实测整夜电池掉电率（mAh/h）、误醒与开盖恢复，内盘推广另行审批与验证 |
| 驱动信任（SSV / NMTrust） | `M5` | 已验证通过 | 2026-12-17，Tahoe `26.7.3`（`25G342`），[xemtl-swap.sh](../subsystems/graphics-metal/xemtl-swap.sh) 写前 APFS 本地快照增量门禁 + [nmtrust-sync.sh](../subsystems/security/nmtrust-sync.sh) 实机通过（`AuxKC WTL=4/4`、`NMTrustList=25/25`、SSV 封存） | 保持每次 `/Library` 写盘前增量快照与 AuxKC 核验 |
| 救援启动（OC-GOLDEN / U 盘） | `M1` | 待验证 | [recovery.md](runbooks/recovery.md) | 补齐 U 盘基底复制与 `ocvalidate` 后实机演练空白 U 盘冷启与 `Option` 进 `OC-GOLDEN` |
| 指纹识别（SPI SIL6250） | `M0` | 未支持 | [architecture.md](../platform/architecture.md) | 无 macOS 驱动，保持非支持边界记录 |
| SD 读卡器 | — | 不适用 | [architecture.md](../platform/architecture.md) | 本机无物理硬件，不适用 |
