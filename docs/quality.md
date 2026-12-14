# 质量等级与场景验证矩阵

本页统一 `FLMH-XX-PCB`（macOS Tahoe `26.7.3` `25G342`）的证据深度与场景状态口径，避免把源码设计、静态检查、历史说明或他机结果直接当作本机当前通过。相关入口见 [文档总览](index.md)、[关键技术决策](decisions/README.md)、[实验交接](plans/handoff.md) 与 [恢复手册](runbooks/recovery.md)。文档一致性由 `./flmh docs` 校验，`./flmh evidence` 仅输出仓库参考配置与可选构建文件哈希，绝非系统运行数据，主机实际加载版本与构建号须另行核验，原始日志不公开。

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
| 120 Hz OLED / 背光 / HiDPI | `M4` | 历史通过待复测 | [README](../README.md)、[architecture.md](../platform/architecture.md) | 复核 `1536×1024` 与 `1440×960` 120 Hz 及 DPCD 背光 |
| K4 开机桌面交接 | `M1` | 待验证 | [03 切片](../subsystems/display-kms/patches/slices/03-boot-display-handoff.patch)、[原生体验审查](../platform/reports/2026-12-14-native-macos-review.md)、[desktop-ready-probe.sh](../platform/tools/desktop-ready-probe.sh)、[desktop_ready.m](../platform/tools/desktop_ready.m) | 工具变更基于 `main c0a2803` 待实机验证，不等于整机验收，需至少 3 次同条件冷启分项观察桌面出现、Dock/Finder 首次可操作、设置页控件首次响应与首次滚动，热切换另测，区分 AX 控件就绪与屏幕呈现且不由探针自动断言 K4 |
| 四类硬解与 HEVC 硬编 | `M4` | 历史通过待复测 | [README](../README.md)、[media README](../subsystems/media/README.md) | 逐类核对 VideoToolbox 硬件会话与画面，不看 `media-gt-on` |
| QuickTime 全屏切换与视频层合成 | `M3` | 已知失败 | [故障记录与隔离测试](../subsystems/media/README.md) | 旧版 A 在全屏时段发生 WindowServer 崩溃。B 已通过独立像素测试，全屏仍待验证。暂不在日用桌面复现。 |
| 图形 QoS 调度 | `M1` | 待验证 | [08 切片](../subsystems/display-kms/patches/slices/08-xemtl-safety-video-qos.patch)、[原生体验审查](../platform/reports/2026-12-14-native-macos-review.md)、[smooth.sh](../platform/tools/smooth.sh) | 工具变更待实机验证，先以 `bash platform/tools/smooth.sh report` 核对 `p95` 与有效样本并分开静止与连续动画，后续改写 QoS 信号再测后台负载下前台 `p95` 与后台进度 |
| WPS PDF 渲染 | `M3` | 已知失败 | [图形补丁切片说明](../subsystems/display-kms/patches/README.md)、[06 切片](../subsystems/display-kms/patches/slices/06-xemtl-buffer-pool.patch)、[indexed_draw.py](../platform/tools/indexed_draw.py)、[indexed_draw_probe.c](../subsystems/graphics-metal/indexed_draw_probe.c) | 旧版 A（对应 `18f2134`）打开 WPS `12.1.30313` PDF 实测崩溃，本机当前 B 版 `25G342` 仅通过四项无窗口 OpenGL 合成用例，B 版与候选驱动均未做真实 WPS 验收，后续须按补丁说明仅用合成 PDF 单变量验收并在出现一次异常时立即停止 |
| CPU 混合调度与功耗散热 | `M4` | 历史通过待复测 | [README](../README.md)、[FLMHHybridPM.cpp](../subsystems/cpu-pm/hybridpm/FLMHHybridPM.cpp) | 将 `FLMHHybridPM` 补登 `active_builders` 并复测低负载功耗与风扇 |
| CPU 0 NMI 汇合稳定性（现行 Type 0 实测失败，Type 9 假说为 `M1`） | `M3` | 已知失败 | [CPU 0 排查报告](../platform/reports/2026-12-10-cpu0-rendezvous-panics.md)、[lab-x2apic-nmi.json](../efi/slots/lab-x2apic-nmi.json) | 现行配置有本机实测失败，Type 9 x2APIC 对照仅为 `M1` 待验证假说，根因查明且修复前禁用 stackshot 工具并在 U 盘单变量排查 |
| 触控板（INTC1083 GPIO） | `M4` | 历史通过待复测 | [README](../README.md)、[触控板补丁](../subsystems/input/touchpad/VoodooI2CHID-glitch-guard.patch) | 实测冷启与唤醒后首触即响、无跳指针及多指手势 |
| 顶部功能键（亮度/音量/静音） | `M0` | 待验证 | [原生体验审查](../platform/reports/2026-12-14-native-macos-review.md) | 本机逐键复核冷启与唤醒后的响应 |
| 扬声器输出（ALC256） | `M4` | 历史通过待复测 | [audio README](../subsystems/audio/README.md)、[README](../README.md) | 复核唤醒后无静音失联且维持 SSV 封存 |
| 有线与蓝牙耳机切换 | `M0` | 待验证 | [原生体验审查](../platform/reports/2026-12-14-native-macos-review.md) | 实测扬声器、有线与蓝牙耳机热切换及唤醒恢复 |
| 内置麦克风（ACE 1.5 DMIC） | `M3` | 已知失败 | [audio README](../subsystems/audio/README.md) | 历史记录 DSP 已引导但收音仅悬空噪声且 Win11 同无声，待硬件恢复再测 `#30` |
| 摄像头与通话（USB UVC） | `M0` | 待验证 | [architecture.md](../platform/architecture.md) | 实测长时预览、唤醒重连及配合耳机通话 |
| Wi-Fi 6（AX201 160 MHz） | `M4` | 历史通过待复测 | [README](../README.md)、[AX201 构建脚本](../subsystems/wireless/patch_and_build_tahoe_ax201.py) | 补齐唤醒重连、长时吞吐与漫游复测 |
| 蓝牙与 BLE 连续性 | `M4` | 历史通过待复测 | [manifest.json](../platform/manifest.json)、[README](../README.md) | 核对锁屏与唤醒后外设重连、音频及 BLE 广播 |
| AirDrop 与 AWDL（Wi-Fi 侧） | `M1` | 未支持 | [lab-awdl.json](../efi/slots/lab-awdl.json)、[README](../README.md) | 待 API83 版 `awdl0` 成熟后在 U 盘测双向传输与日常 Wi-Fi 影响 |
| USB-C 外接显示（DP） | `M0` | 未支持 | [media README](../subsystems/media/README.md)、[README](../README.md) | 当前仅占位目录，后续 U 盘按热插拔、EDID、独立输出逐级验收（`#29`） |
| Sidecar 有线桥接 | `M1` | 待验证 | [media README](../subsystems/media/README.md) | 仅用户态实验契约，对齐构建产物后在 U 盘单独验收（`#29`） |
| 合盖快醒 | `M4` | 历史通过待复测 | [README](../README.md) | 多轮合盖开盖复核亮屏无闪黑、触控板首触与无线恢复 |
| S0ix 驱动加载（S0ixStandby） | `M3` | 历史通过待复测 | [S0ix 补丁说明](../subsystems/power-s0ix/patch/README.md) | 复核日常槽与 `lab-s0ix` 下 D3 设备列表及音频不静音 |
| 深度睡眠与整夜掉电 | `M1` | 待验证 | [S0ix 补丁说明](../subsystems/power-s0ix/patch/README.md)、[lab-s0ix.json](../efi/slots/lab-s0ix.json)、[sleep_evidence.py](../platform/tools/sleep_evidence.py) | 工具变更待实机验证，本地用 [sleep_evidence.py](../platform/tools/sleep_evidence.py) 读 `pmset -g log` 仅统计区间掉电（原始日志不公开），不能证明 `PC10`、`SLP_S0`、开盖可用或稳定，仍需 U 盘分变量实测，未过维持 `disablesleep=1` |
| 驱动信任（SSV / NMTrust） | `M4` | 历史通过待复测 | [README](../README.md)、[nmtrust-sync.sh](../subsystems/security/nmtrust-sync.sh) | 补齐 `flmh deploy` 与 `xemtl-swap.sh` 写前快照核验并复核 AuxKC 漂移 |
| 救援启动（OC-GOLDEN / U 盘） | `M1` | 待验证 | [oc_golden.py](../platform/tools/oc_golden.py)、[recovery.md](runbooks/recovery.md) | 补齐 U 盘基底复制与 `ocvalidate` 后实机演练空白 U 盘冷启与 `Option` 进 `OC-GOLDEN` |
| 指纹识别（SPI SIL6250） | `M0` | 未支持 | [architecture.md](../platform/architecture.md) | 无 macOS 驱动，保持非支持边界记录 |
| SD 读卡器 | — | 不适用 | [architecture.md](../platform/architecture.md) | 本机无物理硬件，不适用 |
