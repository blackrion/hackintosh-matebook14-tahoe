# MateBook 14 平台边界

硬件标识和参数见 [板级配置](board/flmh_board_mtl.json)，上游版本、分层与补丁顺序见 [manifest](manifest.json)。[实机验证记录](../docs/quality.md)单独记录实际加载版本。

## 系统运行路径（System Stack）

| 运行层 | 核心组件 | 职责摘要 |
| --- | --- | --- |
| 用户态图形、媒体与守护 | `XeMTLDriver.bundle`、Mesa ANV（只读共享 FOZ）、`libdrm`、VideoToolbox、`m4a2-bootguard` | Metal/Vulkan 渲染、三档 GPU QoS、按需局部 selfsnap 与无写入时的快照复用、四路硬解与 HEVC 硬编、开机显示观察兜底 |
| 内核图形与显示 | `XeGfx`、`XeGfxDisplay`、`XeGfxAccel`、`XeGfxAGDC`、`XeGfxIntelFB` | GOP `2880×1920` 接管与 `3072×2048` 3:2 HiDPI 原子交接、PSR1 与 DC5 |
| 平台电源、音频、输入与无线 | `FLMHHybridPM`、`IntelHybridCores`、`SimpleHDA`、`VoodooI2C`、`S0ixStandby`、`AirportItlwm-Tahoe`、`BlueToolFixup`、`BTLEAdvFixup` | 异构频率与调度、SSV 封存下音频输出、GPIO 触控板中断、S0ix、Wi-Fi 6 与 BLE 连续性 |
| 固件、ACPI 与 macOS 引导 | 原厂 UEFI/SMM、OpenCore、DSDT/SSDT/APIC、`/System` SSV 封存、`NMTrust`、`OC-GOLDEN` 救援槽 | 引导与 ACPI 注入、原生 AMFI 信任链与救援入口 |

原厂 Windows 11 EFI 位于独立分区 `disk0s1`（`EFI/Microsoft`），独立于 macOS OpenCore 引导链路之外，必须原样保留用于 BIOS 与 EC 维护。`m4a2-bootguard` 属于用户态 `LaunchDaemon` 守护脚本，不算固件层组件。

## 跨层接口

- **内核显示与加速边界**，`XeGfx.kext` 位于 `OC_ESP`，`XeGfxDisplay`、`XeGfxAccel`、`XeGfxAGDC` 与 `XeGfxIntelFB` 位于 `AuxKC`，向上经 `IOFramebuffer`、`IOAcceleratorFamily2`、`AppleGraphicsDeviceControl` 与 `IOSurface` 对接 WindowServer。[tahoe-25G342.json](abi/tahoe-25G342.json) 与 [check_tahoe_abi.py](tools/check_tahoe_abi.py) 仅校对导出内核 KPI 符号、IOKit 类名与 XeMTL Objective-C 类名，不验证结构体偏移。补丁切片组织见 [图形补丁切片说明](../subsystems/display-kms/patches/README.md)。
- **用户态图形与跨层状态边界**，`XeMTLDriver.bundle`、Mesa ANV、`libdrm` 与 VideoToolbox 经 `XGDR` 虚拟 renderD、`IOSurface` GPU fence 和只读共享 FOZ 缓存对接内核，用户态插件通过 `NMTrustList.kext` 写入 `AuxKC` 授权并配合 `subsystems/security/nvmtl-allow.txt` 逐进程放行。用 `IORegistry` 与 `IOKitPersonalities` 传递跨层状态是既定目标，但当前 `m4a2-bootguard` 文件信号与 selfsnap 文件开关轮询仍在服役，尚未彻底退出。部署隔离按风险分级执行：`OC_ESP`/引导核心变更与用户态分重启隔离，不动 `OC_ESP` 的图形栈迭代允许在 APFS 快照核验与单次 `AuxKC` 重编后同批重启验证，细则见 [docs/runbooks/recovery.md](../docs/runbooks/recovery.md)。
- **平台外设与电源边界**，异构调度、电源管理、音频、蓝牙、Wi-Fi 与触控板分别对接 `XCPM`/`IOPlatformPlugin`、`CoreAudio`、`IOBluetooth`、`IO80211`、`IOHID` 与 `IOPM` 原生语义，驱动可按实机表现替换，磁盘保留禁用态回退槽。

## 板级硬件事实与约束（`FLMH-XX-PCB`）

下表仅记录本机固定硬件事实与物理边界，具体启用驱动与 boot-args 参数统一见 [efi/reference/OC/config.plist](../efi/reference/OC/config.plist) 与 [manifest.json](manifest.json)。

| 子系统 | 板级硬件事实与约束 |
| --- | --- |
| 主板与处理器 | 华为 MateBook 14 2024（`FLMH-XX-PCB`），Intel Core Ultra 5 125H（Meteor Lake）。`APIC-FLMH-BSP0.aml` 屏蔽无缓存 LP-E 核心（APIC ID `64`、`66`）后呈 `4P+8E` 共 16 线程，启动处理器固定 `BSP=32`，原生 Type 9 x2APIC 对照在 `lab-x2apic-nmi` 槽位。异构调频与调度参数见 [CPU PM](../subsystems/cpu-pm/hybridpm/README.md) 与参考 `config.plist`（禁用 `IntelSpeedShiftEPP.kext`） |
| 核显与 OLED 面板 | Intel Arc Xe-LPG（`8086:7D55`），`EDO142` `2880×1920@120Hz` OLED 面板，物理尺寸 `300×200 mm`（`3:2`），背光走 eDP DPCD AUX `0x340` 非 PWM，`DisplayProductID-142` 提供 3:2 HiDPI。Tile4 256 字节 pitch 对齐要求逻辑宽度满足 `W % 32 == 0`（如 `1536` 对应 `3072×2048`，原生 2 倍为 `1440`）。保留 4 路硬解（`xegfx-media-gt=3`）与 HEVC 硬编 |
| 固件、NVRAM 与中断 | 强制 `WriteFlash=False` 与运行时零 NVRAM 写入，原厂 Windows 11 EFI（`disk0s1` 与 `EFI/Microsoft`）与维护分区原样保留。NVRAM 写入风险与 `CPU 0` NMI 汇合失联的根因均未下定论，持续排查记录见 [CPU 0 排查记录](reports/2026-12-10-cpu0-rendezvous-panics.md) |
| 无线与蓝牙 | Intel AX201 CNVi，Wi-Fi `8086:7E40`（MA-B0 API 83），蓝牙 `8087:0026`，磁盘保留禁用态 `IntelBTPatcher.kext` 回退槽 |
| 音频与麦克风 | Realtek `ALC256` 扬声器，磁盘保留禁用态 `VoodooHDA_BL.kext` 回退槽。内置 DMIC 麦克风在原厂 Windows 11 下同样无收音，现状见 [音频子系统说明](../subsystems/audio/README.md) |
| 触控板与传感器 | 触控板为 `INTC1083` 原生 GPIO 中断（`\_SB.GPI0` 引脚 `0x0049`，`SSDT-TPDX.aml`）。摄像头为 USB UVC FHD（`0x3277:0x00A0`）。指纹为 SPI `SIL6250`（无 macOS 驱动）。无物理 SD 读卡器 |
| 睡眠与电源策略 | 平台仅支持 S0ix 待机。生产版 U 盘六轮短睡已记录 PC10 和 SLP_S0 驻留。整夜掉电与长睡恢复验证通过前，日常策略维持 `pmset sleep 0 disablesleep 1`，详见 [S0ix 补丁说明](../subsystems/power-s0ix/patch/README.md) |
