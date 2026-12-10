# AGENTS.md — 华为 MateBook 14 2024（FLMH-XX-PCB）× macOS 26 Tahoe

## 目标与完成标准

目标机型为华为 MateBook 14 2024（Core Ultra 5 125H / Arc Xe-LPG `8086:7D55` / `2880×1920@120Hz` OLED `EDO142` / AX201 `8086:7E40`），macOS 26 Tahoe 与 Windows 11 单盘双系统。

长期目标是**逼近真 Mac 体验**（视频硬解、S0ix 睡眠与显示恢复、外接显示、AirDrop/接力、内置麦、低功耗与高帧率）。当前稳定运行态只是随时可退回的基线，而不是上限。macOS 27 起只支持 Apple Silicon，Tahoe 26.7.x 是终点版本：基线固定在 `25G342`，小版本更新先在 U 盘 EFI 上验证。

判断一项改动是否完成，看两件事：
1. 对应的功能或实机问题有可复现的证据（回归测试通过，或实机探针数据证实效果，具体测试手段按任务自选）；
2. 收尾时跑通相关门禁：`python3 macos/check_invariants.py repo .`（改代码/配置后）、`make test`（跨模块改动后，在工作区根目录跑，入口见 [workspace/README.md](./workspace/README.md)）、`sudo bash macos/macos-dev.sh verify-esp`（写入 `OC_ESP` 前）。
3. 改到显示或流畅度相关的地方，用 `bash macos/smooth.sh`（必要时加 `bench`）给出前后对比数字，不凭感觉下结论。

## 工作方式

- **自行决定实现路径**：只要不触发下方边界，具体方案、工具选择（优先用 shell / Python / clang / `ioreg` / `sysctl` 等通用工具）、代码风格（匹配周边文件）、探针编写与隔离实验都可以直接推进。
- **开发工具选择**：系统默认的 `xcode-select` 保持指向 `/Library/Developer/CommandLineTools`。开机保护、NMTrust 看门狗这些开机脚本调用的 `/usr/bin/python3` 是转发程序，默认指向 Xcode 时每次开机要先跑 `xcodebuild` 首启检查，开机保护会因此卡 40–55 s（2026-12-10 实测）。要用 Xcode（26.6 Universal，最后一个支持 Intel 的版本）的工具时，在命令前加 `DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer`。
- **区分日常基线与隔离实验**：未完善的能力（VideoToolbox 硬解、S0ix 唤醒、AWDL/AirDrop、USB-C DP、SOF 麦克风等）都可以放手验证；高风险实验通过一次性 NVRAM 熔断、独立测试目录或临时配置与日常 EFI 隔离。
- **Upstream-first（上游优先）**：优先对齐 `watchthelight-labs/WTLIntelGfx`、`ArrowWhatever` + `Fromnowon`、`OpenIntelWireless/itlwm`、`samwu07` 等上游方案，避免重造难以维护的底层轮子（如手写内核显示缩放器）；针对 FLMH 特有硬件缺口，写小而清晰、带测试的可逆本地补丁即可。
- **按风险控制变更粒度**：脚本、文档、CI 和独立模块改动可以一次批量完成；涉及内核、显示栈或引导链且需要重启（reboot）的高风险切换，优先保持单变量（single-variable），方便出问题时定位回滚。
- **用 GitHub 记账**：新发现的问题、实测结论与待办写进 Issues（标签 `kms` / `perf` / `power` / `infra`），每周的上游变化看 #36（`tools/upstream_watch.py` 自动更新）；Dependabot 的 Actions 升级 PR 需要机主批准才合并。
- **反馈环境与门禁问题**：如果遇到过时的校验规则、静默失败的脚本、缺失依赖或文档与实机不符，直接指出并连同证据一并校准，不必迁就失效的约束。

## 保留的边界（适用场景与原因）

- **不触碰 `disk0s1`**（涉及磁盘/EFI 操作时）：那是 Windows 11 的原厂引导分区，所有 OpenCore 读写仅限 `OC_ESP`。
- **不自动执行重启**（需要重启生效时）：由机主自行决定时机，避免打断当前桌面或丢失未保存内容。
- **重编 `/Library/GPUBundles` 后运行 `sudo bash macos/nmtrust-sync.sh`**（启用原生 AMFI `NMTrust` 时）：未同步新二进制的 CDHash 会导致开机图形插件被 AMFI 拦截。换 XeMTL 插件统一用 `sudo bash macos/xemtl-swap.sh install <binary>`（自动备份 + 同步）；新 CDHash 要重启后才受信任，装完到重启前新启动的 Metal 进程会拿不到插件，所以要提醒机主尽快重启。
- **保留现有回滚路径**（调整显示、AuxKC、AMFI 或音频栈时）：
  - KMS 显示：去掉 `-xedisp=1` 退回 `XeGfxIntelFB`，加 `-xeintelfboff` 退回 UEFI；AuxKC 用 `sudo bash /Volumes/OC_ESP/TahoeXeGfx/rollback-auxkc.sh`。
  - 原生 AMFI：`sudo bash macos/nmtrust-ctl.sh off` 退回，磁盘保留禁用态 `AMFIPass.kext` 与恢复看门狗 `com.flmh.nmtrust-recover`。
  - 音频：磁盘保留禁用态 `VoodooHDA_BL.kext` 作为 `SimpleHDA` 回退。
- **公开仓库零隐私与已知炸机雷区**（由 [macos/check_invariants.py](./macos/check_invariants.py) 自动守门）：模板 `config.plist` 零化 SMBIOS、不提交密钥/硬件 MAC/个人绝对路径、保持 `WriteFlash=False`（不写主板 SPI Flash）；以下历史雷区在无上游根治前不启用：`CpuTopologyRebuild`（BSP=32 卡死）、`spindump`、`IntelSpeedShiftEPP`。后两者的 CPU0 NMI / `mp_rv_action` panic 已于 2026-12-10 查清：根因是**运行时写 NVRAM**（华为固件在 SMM 里擦写 flash，期间 CPU 0 连 NMI 都不应答，一次写入就让整机停顿约 11 ms），`xegfx.nvram_trace=1` 每 250 ms 写一次，它们只是撞上的触发者，见 [docs/reports/2026-12-10-cpu0-rendezvous-panics.md](./docs/reports/2026-12-10-cpu0-rendezvous-panics.md)。所以**任何运行时代码都不要写 NVRAM**，诊断数据写磁盘或内核日志。但 11:43 的受控实测证明 NVRAM 不是唯一原因：零 NVRAM 写入时 spindump 依然让 CPU 0 失联、panic 后整机卡死，所以**spindump / fs_usage / 任何 stackshot 工具继续禁用**，根因还在查。

## 硬件事实与当前基线

- **CPU / ACPI**：`4P+8E` 16T；自定义 MADT（`APIC-FLMH-BSP0.aml`）屏蔽无缓存 LP-E 核（APIC `64, 66`），BSP=`32`。XCPM 用 HWP 包级请求、按 100 MHz 一档下发，大核按 80 MHz 一档执行，`FLMHHybridPM`（`-flmhpm flmhpmepp=0`，见 `macos/modules/power/hybridpm/`）把大核请求改写到真实最高档（单线程 3.4 → 4.45 GHz）；大小核 QoS 调度、动态避让超线程、`hw.nperflevels=2`（12 物理核）与活动监视器大小核标签由上游 `IntelHybridCores 0.4.2`（`hcpower=4,2`，插电均衡/电池后台锁小核，已锁定在 `docs/manifest.json`）负责，与 `FLMHHybridPM` 分工互补。
- **图形栈（活跃 i915 KMS）**：`XeGfx 0.0.44`（ESP-only，含 GGTT reloc、默认 `16` 页自适应退避多页 shmem、`vm_lowmem` shrinker 与常驻 Media GT1 `xegfx-media-gt=3` 4 路 VideoToolbox 零拷贝硬解）+ `XeGfxDisplay 0.5` + `XeGfxAGDC 0.1` + `XeGfxAccel 0.1` + `XeMTLDriver.bundle`（分级显存池 + Tile4 四元组门禁）+ `Mesa ANV 0033` + `libdrm 0032`；`EDO142` OLED 使用 `DisplayProductID-142` 3:2 HiDPI（逻辑宽度需满足 `W % 32 == 0` 以对齐 256B Tile4 pitch）。四层白果架构与唯一真源清单见 [docs/architecture.md](./docs/architecture.md) 与 [docs/manifest.json](./docs/manifest.json)，KMS 补丁顺序见 [docs/kms/README.md](./docs/kms/README.md)。
- **外设**：`INTC1083` 原生 GPIO 触控板（pin `0x0049`，`VoodooI2C 2.9.2` + `VoodooI2CHID`）；AX201 Wi-Fi 6（`8086:7E40` MA-B API83，`itlwm_he=1` 160MHz）+ `IntelBTPatcher >= 2.5.3`；`SimpleHDA 1.0.3`（ALC256 `layout-id=95`）。本机无物理 SD 读卡器，指纹无 macOS 驱动。
- **睡眠**：硬件仅支持 S0ix（无 S3）。S0ix 全栈（`S0ixStandby 0.8.2-flmh`、`SSDT-LIDWAKE`、`xegfx.s0ix_pm=1`）已随正式 EFI 部署（`2746435`），但整机 `PC10 / SLP_S0` 仍为 `0%`，日常继续 `pmset sleep 0 disablesleep 1`，直到长睡稳定、PMC 阻塞项清掉（#27）。
- **开机保护（`m4a2-bootguard`）**：KMS 接管后 WindowServer 要稳定 90 s 才算成功；没成功就退回 `XeGfxIntelFB` 并自动重启一次，看起来像安全模式，实际是 `kern.safeboot=0`、没有 GPU 加速。WindowServer 已出帧后的正常关机或重启会在票据里记 `shutdown=clean`，不算失败（`735cff0`）。日志在 `/Library/XeGfxTrial/boot-stage.log`；确认是误判后，重新打开接管：`sudo nvram xegfx-disp-phase=%02%00%00%00 xegfx-disp-trial=%01%00%00%00 xegfx-disp-starts=%00%00%00%00 xegfx-disp-fail=%00%00%00%00`（工作区 `build/xegfx/src-core-32/tools/m3c-gates.sh` 的 `arm-trial` 做的是前两项），然后重启。
- **流畅度现状（2026-12-10）**：WindowServer 合成每帧 3–8 ms，主要花在全屏模糊上。缩放 HiDPI（1536×1024）比原生 2 倍（1440×960）多约 40% 合成耗时。插件的自采样快照补丁默认靠 `/Library/GPUBundles/.xemtl-no-selfsnap` 关闭，因为开着会慢 4–7 倍（#38）。

## 目录地图

`docs/architecture.md` 现代四层对齐白果架构（Manifest-Driven v2） · `docs/manifest.json` 上游 URL/SHA、补丁链、组件与 OpenCore 唯一真源 · `efi_reference/` 公开 OpenCore 基线与 ACPI · `docs/kms/` KMS 补丁与清单（升级评估见 `upgrade-0.0.48-assessment.md`） · `docs/reports/` 归档报告 · `ci_wifi_repo/` 清单驱动的组件构建配方（公共库 `_ci_lib.py`） · `macos/` 共享运行时 `_lib.sh`、运维脚本与测试（入口 `macos-dev.sh`） · `acpi/` OEM dump 与自定义 SSDT · `tools/` 上游巡检与插件直连测试 · `workspace/` 工作区 `Makefile` 与门禁脚本 · `LICENSES.md` 逐目录许可证（新增补丁要写明上游与许可证）。
