# hackintosh-matebook14-tahoe

华为 MateBook 14 2024（`FLMH-XX-PCB`，Core Ultra 5 125H / Arc Xe-LPG `8086:7D55` / `2880×1920@120Hz` OLED / AX201 `8086:7E40`）× macOS 26.7.3 Tahoe（`25G342`）与 Windows 11 双系统的配置与源码仓库。

- 最高原则、核心安全红线与按需导航见 [AGENTS.md](AGENTS.md)，工程协作与门禁规范见 [docs/engineering.md](docs/engineering.md)，质量与验证矩阵见 [docs/quality.md](docs/quality.md)
- 系统运行路径、清单约束与硬件边界见 [platform/architecture.md](platform/architecture.md)，版本与补丁真源见 [platform/manifest.json](platform/manifest.json)
- 写前快照核验、EFI 备份、带写权限的部署回滚与故障恢复统一见 [docs/runbooks/recovery.md](docs/runbooks/recovery.md)
- 显卡栈 39 份主题切片（跨源码树去重）的应用顺序与运行时开关见 [subsystems/display-kms/patches/README.md](subsystems/display-kms/patches/README.md)
- 实测记录在 `git log`、[Issues](https://github.com/blackrion/hackintosh-matebook14-tahoe/issues) 与[分场景验证矩阵](docs/quality.md)

> **克隆提示**，`efi/reference/OC/config.plist` 里的 SMBIOS（`MLB`、`SystemSerialNumber`、`SystemUUID`、`ROM`）已经清零，首次引导前请用 [GenSMBIOS](https://github.com/corpnewt/GenSMBIOS)（`MacBookPro16,1`）自行生成。
>
> macOS 27 起只支持 Apple Silicon，**Tahoe 26.7.x 是这台机器能用的最后一个大版本**。本仓库固定在 `25G342`，小版本更新先在 U 盘 EFI 上验证。

## 现在能用什么

| 功能 | 状态 | 说明 |
| --- | --- | --- |
| 显卡加速（Metal / Vulkan，i915 KMS） | ✅ | `XeGfx 0.0.44`（动态 PSR1 `SRDENT`/`LINK_FULL_OFF` + DMC DC5 实测跑通、`debug.xegfx_pm_diag`）+ `XeGfxAccel`（120 Hz `boost_us=5800`）+ XeMTL 插件（WindowServer 自采样跳过冗余快照拷贝），K4 保留启动画面并拦截初始全黑线性帧，U 盘短测通过，内盘多轮冷启待验证，异常时由开机保护兜底回退 IntelFB，分场景状态见 [质量与验证矩阵](docs/quality.md) |
| 120 Hz OLED、DPCD 背光、3:2 HiDPI | ✅ | 流畅度建议见下文 |
| 视频硬解（H.264 / HEVC 8&10-bit / AV1 / VP9） | ⚠️ | 先初始化 Metal 设备后五组各解出 60/60 帧。新进程直接请求强制硬解失败（`-12906`），见 [VideoToolbox 冷启动](subsystems/media/README.md) |
| 视频硬编（HEVC） | ⚠️ | 先初始化 Metal 设备后，1080p 编码和回解各 60/60 帧。直接冷启强制硬编失败（`-12908`） |
| QuickTime 全屏 / WPS PDF | ⚠️ | QuickTime 两段 1080p60 样本进出全屏通过。WPS 12.1.30324 窗口就绪后翻页、缩放通过，旧版崩溃仍待同版复验。见[应用验证记录](docs/quality.md) |
| 触控板（`INTC1083` 原生 GPIO 中断） | ✅ | VoodooI2C 2.9.2 |
| Wi-Fi 6（AX201，160 MHz）/ 蓝牙与 BLE 扫描 | ✅ | 已验证 160 MHz 链路和 BLE 扫描，吞吐及跨设备接力待验证。自研 `AirportItlwm-Tahoe`（AX201 API83 开启蓝牙与 Wi-Fi 硬件共存仲裁）+ `BlueToolFixup` + `BTLEAdvFixup 0.9.13`（BLE 广播/IRK/本地密钥，含 AX201 EP0 限流修复，磁盘保留禁用态 `IntelBTPatcher` 回退槽） |
| 扬声器 | ✅ | SimpleHDA，ALC256 `layout-id=95` |
| CPU 大核满睿频、大小核调度与散热控制 | ✅ | [FLMHHybridPM 0.4.0](subsystems/cpu-pm/hybridpm/README.md)（大核按比例换算频率请求，插电和电池分别设置能耗偏好，保留系统限频、实时封装温度/双 RAPL `MSR 0x610`、华为原生 `WMI1.WMAA` 双风扇与充电上限、`subsystems/cpu-pm/flmh-perf.sh`）+ 上游 `IntelHybridCores`（实机已验证 `0.5.0`，参考升级目标 `0.5.1` 待 USB 验证；`hcpower=4,4 hcboost=8 -hctput`、前台大核/后台小核 QoS 分流、`hw.nperflevels=2`） |
| 原生 AMFI（不关系统安全） | ✅ | NMTrust CDHash 白名单，`/System` 保持封存 |
| 睡眠（S0ix） | 🔄 | 2026-12-17 [生产版 U 盘测试](subsystems/power-s0ix/patch/README.md) 连续六轮短睡唤醒通过，PC10 89%–99%，末轮 SLP_S0 99.8%。外置盘留插曾触发周期性 DarkWake。整夜掉电与内盘推广待验证，日常维持 `disablesleep=1`，见 [#27](https://github.com/blackrion/hackintosh-matebook14-tahoe/issues/27) |
| 内置麦克风 | ❌ | [#30](https://github.com/blackrion/hackintosh-matebook14-tahoe/issues/30)（ACE 1.5 `sof-mtl.ri` 引导与全双工扬声器桥已验证，但本机 Windows 11 下同样无收音，暂跳过） |
| USB-C 外接显示 | ❌ | [#29](https://github.com/blackrion/hackintosh-matebook14-tahoe/issues/29) |
| AirDrop / AWDL（Wi-Fi 侧） | ❌ | 蓝牙 BLE 广播/IRK 已由 `BTLEAdvFixup 0.9.13` 打通，Wi-Fi 侧需 MLD API 83 版 `awdl0`，见 [#28](https://github.com/blackrion/hackintosh-matebook14-tahoe/issues/28) |
| 指纹 | ❌ | 没有 macOS 驱动，本机没有物理 SD 读卡器 |

## 常用检查与测试

排查问题时，先记录能复现的应用操作、预期行为和实际结果，再按[工程指南](docs/engineering.md)选择工具。判断与原生 Mac 的差距时，按[质量矩阵](docs/quality.md)分别记录构建结果、实机表现和同条件对照。以下仓库命令无需个人 Agent 配置。

下文命令默认在**仓库根目录**执行，而 `make help`、`make test` 等入口须在**外层工作区根目录**（仓库的上一级，存放 `firmware/`、`build/` 等不入 Git 的目录，见 [workspace/README.md](workspace/README.md)）运行。不要将本节笼统视为纯只读，`nmtrust status` 读取已挂载的 ESP 配置，`smooth.sh bench` 会打开动画窗口并写入本地缓存，`make test` 会在临时目录生成缓存文件。涉及写盘的插件替换、`OC_ESP` 校验刷写或回滚步骤，须先完成写前快照与备份核验，统一见 [docs/runbooks/recovery.md](docs/runbooks/recovery.md)，此处不再提供 `sudo` 快捷写盘命令。

```bash
# 仓库根目录执行的体检、压测与状态检查
bash platform/tools/macos-dev.sh doctor                 # 四层离线 + 实机体检
bash platform/tools/macos-dev.sh status                 # 显卡、Wi-Fi、内存、kext 与策略状态
bash platform/tools/macos-dev.sh nmtrust status         # 原生 AMFI / NMTrust 状态（仅查看已挂载的 ESP）
bash platform/tools/smooth.sh                           # 帧间隔、合成耗时、迟到帧、GPU 频率与建议
bash platform/tools/smooth.sh bench                     # 稳态与神奇效果动画帧率（会开窗口并写缓存）

# 门禁、巡检与测试
python3 platform/tools/check_invariants.py repo .       # 离线仓库门禁（仓库根目录，与 CI 一致）
make test                                               # 全部测试套件（外层工作区根目录，会生成临时文件）
python3 platform/tools/upstream_watch.py                # 对比各上游与锁定版本差异（仓库根目录）
```

## 流畅度建议

2026-12-17 原模式稳态约 120 fps，神奇效果动画仍出现超过 100 ms 的帧间隔。下面的分辨率和透明度数据来自 12 月 10 日，仅供对照。

- **原生 2 倍分辨率更顺**，执行 `bash platform/tools/smooth.sh display 1440` 后合成 GPU 耗时约降 40%（3.7 → 2.2 ms），界面略大 7%，切回用 `display 1536`。
- **铺满屏幕的半透明窗口**持续重绘时，每帧重算整屏模糊约占 5 ms，可在 系统设置 → 辅助功能 → 显示 开启降低透明度。
- XeMTL 在支持反馈环的目标上可直接读取当前渲染附件，减少快照拷贝和渲染中断。其他目标保留按需快照路径，见[自采样与回退条件](subsystems/display-kms/patches/README.md)。
- CCS 瞬态锁死已在 [#37](https://github.com/blackrion/hackintosh-matebook14-tahoe/issues/37) 修复，120 Hz 迟到帧阈值默认 5800 us，不再靠开机 LaunchDaemon 改 sysctl。

## 目录说明

| 路径 | 内容 |
| --- | --- |
| `flmh` | 统一入口，覆盖 `check`、`docs`、`build`、`deploy`、`usb` |
| `platform/` | 板级规格、`manifest.json`、Tahoe ABI 基线（`abi/`）、归档报告（`reports/`）与跨域工具（`tools/`） |
| `subsystems/acpi/` | 自写 Darwin SSDT 源码（`sources/`） |
| `subsystems/cpu-pm/` | CPUFriend / `FLMHHybridPM 0.4.0` 构建、HWP/RAPL 单测与 `flmh-perf.sh` 性能温控工具 |
| `subsystems/display-kms/` | XeGfx 0.0.44 补丁（`patches/`）、四件套构建器（`builders/`） |
| `subsystems/graphics-metal/` | Mesa ANV / libdrm 构建与补丁（`patches/`）、XeMTLDriver 交换与直连测试 |
| `subsystems/media/` | IntelXe VideoToolbox 编解码构建与补丁（`patches/`）、SidecarFix-Xe / GT_MEDIA 实验契约（#29） |
| `subsystems/power-s0ix/` | S0ixStandby 构建器、补丁与 U 盘实验配置（`lab-s0ix` 槽位） |
| `subsystems/security/` | NMTrust 构建、信任列表同步与 GPU 插件白名单 |
| `subsystems/wireless/` | AirportItlwm AX201 构建器、固件、补丁（`patches/`）与设计文档（`docs/`） |
| `subsystems/input/` | VoodooI2C/VoodooGPIO 触控板补丁与构建 |
| `efi/` | 脱敏 OpenCore 模板（`reference/`）、`OC-GOLDEN` 救生舱模板与 `daily-lts` / `lab-*` 槽位 |
| `tests/` | 全部单元测试（Python 与 shell），可直接运行 `python3 tests/...` |
| `workspace/` | 工作区 `Makefile` 与入口 |

## `flmh` 统一入口

```sh
./flmh check                                            # 门禁 + manifest/补丁 + 构建器离线检查 + Tahoe ABI
./flmh docs                                             # 检查 Markdown 相对链接及行号范围
./flmh build --src <core-tree> --out build/out
./flmh deploy --slot daily-lts --dry-run
./flmh usb --slot lab-graphics --target /Volumes/LAB --esp /Volumes/OC_ESP --dry-run
./flmh usb --slot lab-x2apic-nmi --target /Volumes/LAB --dry-run
./flmh usb --slot lab-security-tighten --target /Volumes/LAB --dry-run
```

`deploy` 面向 EFI 槽位（Tier 1 高危层），拒绝在同一次调用里混装内核层与用户态层，写入须传 `--yes`，且快照列表必须新增一条有效记录。改任何 `/Library`、`/usr/local/xegfx`、`AuxKC` 或内置 `OC_ESP` 前均须核验 APFS 新快照，改内置 `OC_ESP` 前还须另做并核验独立 EFI 备份；不动 `OC_ESP` 的图形栈迭代（Tier 2）允许在单次重启内合装，完整风险分级与恢复流程见 [docs/runbooks/recovery.md](docs/runbooks/recovery.md)。`usb` 仅写入目标目录，真实 SMBIOS 从已挂载的 `OC_ESP` 只读继承，绝不回写仓库。

## GitHub 上的自动化

- [FLMH CI](.github/workflows/lint-and-test.yml) 在 PR、`main` 推送和标签上校验仓库、构建器、Tahoe ABI 和全部离线测试。同一 PR 再次推送会取消前一轮未完成的检查，开 PR 前可在本机先跑 `make test`。
- 校验通过后，[构建选择脚本](platform/tools/ci_builds.py) 根据变更文件、补丁顺序和上游版本决定编译组件。修改共享构建工具、CI 定义或打标签会构建全部五项，只改文档或状态说明则省去驱动编译。
- 手动构建在 **Actions → FLMH CI → Run workflow** 选择 `tests`、`all` 或单个组件（`wifi`、`touchpad`、`libdrm`、`mesa`、`videotoolbox`）。PR 产物保留 7 天，主分支、标签与手动构建保留 90 天。Wi-Fi 继续用 `bash platform/tools/macos-dev.sh fetch-ci <run_id> --commit <sha>` 核对来源。
- [上游巡检](.github/workflows/upstream-watch.yml) 每周一对照锁定版本并把补丁兼容性写入摘要，变化时更新 [#36](https://github.com/blackrion/hackintosh-matebook14-tahoe/issues/36)。[Dependabot](.github/dependabot.yml) 每周将 Actions 更新归入同一份 PR。
- 主题分支 PR 通过 CI 后自动 squash 合并回 `main`；实机部署与硬件验收按 [docs/runbooks/recovery.md](docs/runbooks/recovery.md) 的风险分级作为独立关口把关。

## 许可证

自研部分采用 [BSD-2-Clause](LICENSE)，基于上游代码的补丁沿用各上游许可证（NullMoth 系显卡补丁为 PolyForm 非商业，itlwm 与 VoodooI2C 补丁为 GPL，Mesa 与 VideoToolbox 补丁为 MIT 等），逐目录对照见 [LICENSES.md](LICENSES.md)。
