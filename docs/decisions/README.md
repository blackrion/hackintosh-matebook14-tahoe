# 关键技术决策（ADR）

本页以公开仓库 `a52560c`（PR `#64`）为历史基线，记录 `FLMH-XX-PCB`（macOS Tahoe `26.7.3` `25G342`）六条核心链路的选型取舍。组件本身可按原生体验实测替换，配套见 [文档总览](../index.md)、[质量与验证矩阵](../quality.md) 与 [恢复手册](../runbooks/recovery.md)。

## ADR-001 图形栈选型（XeGfx KMS + XeMTLDriver + Mesa ANV）

- **选型取舍** 采用 `XeGfx 0.0.44` 四件套配 `XeMTLDriver`、Mesa ANV、libdrm 与只读 FOZ，以 9 组正交切片隔离板级差异，换取 120 Hz OLED、DPCD 背光、3:2 HiDPI 与硬件视频编解码，代价是需同步维护 Tahoe ABI 与补丁切片。
- **替代与重选** 备选为退回 `XeGfxIntelFB` 基础帧缓冲或改用未裁剪上游分支，不推荐 `UEFIGraphicsFB` 与现有 `S0ix` 并用。上游合并同类 K4 接管、PSR1/DC5 或更贴近原生优先级的 QoS，或小版本更新引发频繁 GPU 挂起时重选。
- **验证与回退** 在 `1536×1024@120Hz` 与 `1440×960@120Hz` 分开核对冷启接管、动效与四路硬解。用户态经 [xemtl-swap.sh](../../subsystems/graphics-metal/xemtl-swap.sh) 配合写前核验 APFS 快照回退，内核显示故障靠 Bootguard 90 秒自动回退至 `XeGfxIntelFB` 或 [恢复手册](../runbooks/recovery.md)。
- **依据** [manifest.json](../../platform/manifest.json)、[补丁切片说明](../../subsystems/display-kms/patches/README.md)、[原生体验审查](../../platform/reports/2026-12-14-native-macos-review.md)。

## ADR-002 CPU 混合调度、功耗与 MADT 表

- **选型取舍** 采用自定义 Type 0 MADT（`APIC-FLMH-BSP0.aml`，`BSP=32`，屏蔽 LP-E 核 `64`、`66`），由 `FLMHHybridPM 0.4.0` 接管 HWP、温度/RAPL 与华为 WMI 双风扇/充电上限，`IntelHybridCores 0.5.0` 负责大小核 QoS 分流，以板级维护成本换取大核满睿频与原厂散热控制。
- **替代与重选** 备选为原生 Type 9 x2APIC（[lab-x2apic-nmi.json](../../efi/slots/lab-x2apic-nmi.json)）或仅用 `CPUFriend` 放弃异构调度。若 U 盘单变量实测确认 Type 9 改善 `CPU 0` NMI 失联，或上游出现更稳实现，或与系统更新冲突时重选。
- **验证与回退** 分开核验冷启、前台响应、后台吞吐与 NMI 稳定性，禁用 `spindump` 等 stackshot 类工具。ACPI 与调度实验只走外部 U 盘槽，异常拔盘回内置 `OC_ESP`。
- **依据** [FLMHHybridPM.cpp](../../subsystems/cpu-pm/hybridpm/FLMHHybridPM.cpp)、[stage_hybridcores.py](../../subsystems/cpu-pm/stage_hybridcores.py)、[CPU 0 排查报告](../../platform/reports/2026-12-10-cpu0-rendezvous-panics.md)。

## ADR-003 睡眠与待机策略（S0ixStandby + 日常 disablesleep=1）

- **选型取舍** 平台仅支持 S0ix。正式配置集成 `S0ixStandby 0.10.0` 本地补丁（保护 `SimpleHDA`、开放 SN740 NVMe `L1.2`、补齐 MTL PMC LTR 诊断并带 `-s0ixtpmidle`），但尚缺已核验的 `PC10 / SLP_S0` 低功耗驻留与整夜掉电达标证据，日常维持 `pmset sleep 0 disablesleep 1`。
- **替代与重选** 不建议提前放开日常睡眠，备选为移除 `S0ixStandby` 仅保持亮屏防休眠，或在外部 U 盘继续隔离实验。仅当低功耗驻留、整夜掉电与开盖即用三项在 U 盘全部验收后，再评估放开日常睡眠。
- **验证与回退** 注意 [lab-s0ix.json](../../efi/slots/lab-s0ix.json) 默认会同时增加 `-s0ixlpssd3` 与 `-s0ixecfilter` 两个参数，不能直接用于单变量归因，须先通过 [stage-s0ix-usb.sh](../../subsystems/power-s0ix/stage-s0ix-usb.sh) 或独立 U 盘配置拆成单参数对照，再核对 PMC LTR 与唤醒后外设恢复。异常拔盘回内置 `OC_ESP` 或维持 `disablesleep=1`。
- **依据** [S0ix 补丁说明](../../subsystems/power-s0ix/patch/README.md)、[lab-s0ix.json](../../efi/slots/lab-s0ix.json)、[原生体验审查](../../platform/reports/2026-12-14-native-macos-review.md)。

## ADR-004 无线与蓝牙连续性（AirportItlwm-Tahoe + BTLEAdvFixup）

- **选型取舍** 针对 Intel AX201 CNVi，Wi-Fi 选 `AirportItlwm-Tahoe.kext`（`itlwm_he=1` 160 MHz）对齐原生网络栈，蓝牙选 `BlueToolFixup` 配 `BTLEAdvFixup 0.9.13` 补齐 BLE 广播、IRK 与本地密钥，`IntelBTPatcher` 留作禁用回退槽。Wi-Fi 侧 AWDL 待 API83 版 `awdl0` 成熟，暂留实验槽。
- **替代与重选** Wi-Fi 备选为 `itlwm` 配 `HeliPort`，蓝牙备选为切换至 `IntelBTPatcher` 禁用槽。`BTLEAdvFixup` 与 `IntelBTPatcher` 禁止并用，切换时须同步核验对应启动参数（如 `-btleadv -btleadvnodupfilter -btleadvlocalkeys -btleadvirklist`）。API83 版 AWDL 实测通过且不影响日常 Wi-Fi，或蓝牙出现回归时重选。
- **验证与回退** 日常 Wi-Fi、BLE 连续性与 AWDL 分开对照，不与 S0ix 实验混测。AWDL 仅走 [lab-awdl.json](../../efi/slots/lab-awdl.json) 拔盘回退，蓝牙通过配置互斥切换回退槽。
- **依据** [patch_and_build_tahoe_ax201.py](../../subsystems/wireless/patch_and_build_tahoe_ax201.py)、[lab-awdl.json](../../efi/slots/lab-awdl.json)、[manifest.json](../../platform/manifest.json)。

## ADR-005 原生 AMFI 与信任机制（SSV 封存 + NMTrust）

- **选型取舍** 始终保持 `/System` 100% SSV 封存与原生 AMFI 语义，绝对禁止全局禁用 AMFI 或解除 SSV。`NMTrust.kext` 与 [nmtrust-sync.sh](../../subsystems/security/nmtrust-sync.sh) 负责向内核原生 AMFI 注册 `/Library/GPUBundles` 的 Mach-O CDHash，[nvmtl-allow.txt](../../subsystems/security/nvmtl-allow.txt) 负责用户态按进程控制白名单策略，两者用途不同、各自独立。
- **替代与重选** 安全替代方案是在验证过的外部环境回退到已知可用的签名与信任组合。收紧用户态进程白名单 `nvmtl-allow.txt` 仅用于收敛渲染进程范围，不能作为内核原生 AMFI 的替代方案。磁盘保留禁用态 `AMFIPass.kext` 槽位但不建议直接切换，未经机主明确批准绝不启用 `AMFIPass.kext`。系统更新改变 AuxKC 与 CDHash 机制导致 `NMTrust` 失效时，应先在外部介质回退已知可用组合或单变量验证新的原生兼容方案。
- **验证与回退** 安全收紧参数拆为 `lab-sec-csr`、`lab-sec-exitbs`、`lab-sec-advise` 单变量 U 盘槽验证（合测见 [lab-security-tighten.json](../../efi/slots/lab-security-tighten.json)）。信任列表或 `/Library` 异常靠写前核验过的 APFS 快照与 `xemtl-swap.sh rollback` 恢复，救援 EFI 仅处理引导故障，无法恢复数据卷上的 `/Library`、`/Library/GPUBundles` 或 `AuxKC`。
- **依据** [nmtrust-sync.sh](../../subsystems/security/nmtrust-sync.sh)、[nvmtl-allow.txt](../../subsystems/security/nvmtl-allow.txt)、[efi/README.md](../../efi/README.md)。

## ADR-006 EFI 管理与双层非 U 盘回滚

- **选型取舍** 仓内 [config.plist](../../efi/reference/OC/config.plist) 保持三码清零，高风险改动先走外部 U 盘实验槽。写前保护拆成两层——改动 `/Library`、`/usr/local/xegfx` 或 `AuxKC` 前先建并核验 APFS 快照，写入固件区内置 `OC_ESP` 前除核验 APFS 快照外还须另做独立 FAT32 EFI 备份，两套保护互不替代，且单轮重启不混装内核层与用户态层。
- **替代与重选** 安全备选为长期保留经实机验证的外部救援 U 盘而不内置 `OC-GOLDEN`，或在 `./flmh usb` 补齐完整基底克隆与 `ocvalidate` 后收敛 `stage-s0ix-usb.sh` 等独立脚本。待写前快照核验、独立 EFI 备份与空白 U 盘自检闭环后再统一工具并评估 Picker。
- **验证与回退** 变更前运行 `./flmh check`、`./flmh docs` 与只读 `./flmh preflight --target DIR [--backup DIR]`。内置 `OC-GOLDEN` 救援入口属于目标态，目前仅具备外部生成与 `SHA256SUMS` 校验能力，尚待实机 `Option` 冷启验收，完成前须依赖独立 EFI 备份与外部救援 U 盘，数据卷变更靠 APFS 快照回滚并见 [恢复手册](../runbooks/recovery.md)。
- **依据** [flmh](../../flmh)、[oc_golden.py](../../platform/tools/oc_golden.py)、[daily-lts.json](../../efi/slots/daily-lts.json)、[原生体验审查](../../platform/reports/2026-12-14-native-macos-review.md)。
