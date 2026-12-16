# hackintosh-matebook14-tahoe

华为 MateBook 14 2024（`FLMH-XX-PCB`，Core Ultra 5 125H / Arc Xe-LPG `8086:7D55` / `2880×1920@120Hz` OLED / AX201 `8086:7E40`）× macOS 26.7.3 Tahoe（`25G342`）与 Windows 11 双系统的配置与源码仓库。

- 最高原则、核心安全红线与按需导航见 [AGENTS.md](AGENTS.md)，工程协作与门禁规范见 [docs/engineering.md](docs/engineering.md)，质量与验证矩阵见 [docs/quality.md](docs/quality.md)
- 系统运行路径、清单约束与硬件边界见 [platform/architecture.md](platform/architecture.md)，版本与补丁真源见 [platform/manifest.json](platform/manifest.json)
- 写前快照核验、EFI 备份、带写权限的部署回滚与故障恢复统一见 [docs/runbooks/recovery.md](docs/runbooks/recovery.md)
- 显卡栈 19 份切片的应用顺序与运行时开关见 [subsystems/display-kms/patches/README.md](subsystems/display-kms/patches/README.md)
- 实测记录在 `git log`、[Issues](https://github.com/blackrion/hackintosh-matebook14-tahoe/issues) 与本机 `~/Library/Logs/flmh-kpi/`

> **克隆提示**，`efi/reference/OC/config.plist` 里的 SMBIOS（`MLB`、`SystemSerialNumber`、`SystemUUID`、`ROM`）已经清零，首次引导前请用 [GenSMBIOS](https://github.com/corpnewt/GenSMBIOS)（`MacBookPro16,1`）自行生成。
>
> macOS 27 起只支持 Apple Silicon，**Tahoe 26.7.x 是这台机器能用的最后一个大版本**。本仓库固定在 `25G342`，小版本更新先在 U 盘 EFI 上验证。

## 现在能用什么

| 功能 | 状态 | 说明 |
| --- | --- | --- |
| 显卡加速（Metal / Vulkan，i915 KMS） | ✅ | `XeGfx 0.0.44`（动态 PSR1 `SRDENT`/`LINK_FULL_OFF` + DMC DC5 实测跑通、`debug.xegfx_pm_diag`）+ `XeGfxAccel`（120 Hz `boost_us=5800`）+ XeMTL 插件（WindowServer 自采样跳过冗余快照拷贝），支持启动画面接管，K4 无闪黑仍待冷启验证，异常时由开机保护兜底回退 IntelFB，分场景状态见 [质量与验证矩阵](docs/quality.md) |
| 120 Hz OLED、DPCD 背光、3:2 HiDPI | ✅ | 流畅度建议见下文 |
| 视频硬解（H.264 / HEVC 8&10-bit / AV1 / VP9） | ✅ | VideoToolbox 零拷贝 |
| 视频硬编（HEVC） | ✅ | 0 错误，122.5 fps |
| 触控板（`INTC1083` 原生 GPIO 中断） | ✅ | VoodooI2C 2.9.2 |
| Wi-Fi 6（AX201，160 MHz）/ 蓝牙与 BLE 接力 | ✅ | 自研 `AirportItlwm-Tahoe`（AX201 API83 开启蓝牙与 Wi-Fi 硬件共存仲裁）+ `BlueToolFixup` + `BTLEAdvFixup 0.9.13`（BLE 广播/IRK/本地密钥，含 AX201 EP0 限流修复，磁盘保留禁用态 `IntelBTPatcher` 回退槽） |
| 扬声器 | ✅ | SimpleHDA，ALC256 `layout-id=95` |
| CPU 大核满睿频、大小核调度与散热控制 | ✅ | `FLMHHybridPM 0.4.0`（`flmhpmepp=48 flmhpmcst=1`、实时封装温度/双 RAPL `MSR 0x610`、华为原生 `WMI1.WMAA` 双风扇与充电上限、`subsystems/cpu-pm/flmh-perf.sh`）+ 上游 `IntelHybridCores`（实机已验证 `0.5.0`，参考升级目标 `0.5.1` 待 USB 验证；`hcpower=4,4 hcboost=8 -hctput`、前台大核/后台小核 QoS 分流、`hw.nperflevels=2`） |
| 原生 AMFI（不关系统安全） | ✅ | NMTrust CDHash 白名单，`/System` 保持封存 |
| 睡眠（S0ix） | 🔄 | 2026-12-14 [U 盘 Run 7](subsystems/power-s0ix/patch/README.md) 诊断版短睡通过。XeGfx s2idle RC6 + SN740 D0 L1.2 + `s0ixltrignore=0x02000000` 下，PC10 99%，SLP_S0 99.89%（128.43 s），SOC-M 和 IOE-P 的 S0i2.1 均为 99.95%，误醒 0 次。仅 [lab-s0ix](efi/slots/lab-s0ix.json) 槽添加该 LTR 参数，公共参考配置不带此参数。精简版复测、整夜掉电率（mAh/h）和内盘推广待完成，日常保留 `disablesleep=1`。见 [#27](https://github.com/blackrion/hackintosh-matebook14-tahoe/issues/27) |
| 内置麦克风 | ❌ | [#30](https://github.com/blackrion/hackintosh-matebook14-tahoe/issues/30)（ACE 1.5 `sof-mtl.ri` 引导与全双工扬声器桥已验证，但本机 Windows 11 下同样无收音，暂跳过） |
| USB-C 外接显示 | ❌ | [#29](https://github.com/blackrion/hackintosh-matebook14-tahoe/issues/29) |
| AirDrop / AWDL（Wi-Fi 侧） | ❌ | 蓝牙 BLE 广播/IRK 已由 `BTLEAdvFixup 0.9.13` 打通，Wi-Fi 侧需 MLD API 83 版 `awdl0`，见 [#28](https://github.com/blackrion/hackintosh-matebook14-tahoe/issues/28) |
| 指纹 | ❌ | 没有 macOS 驱动，本机没有物理 SD 读卡器 |

## 常用检查与测试

下文命令默认在**仓库根目录**执行，而 `make help`、`make test` 等入口须在**外层工作区根目录**（仓库的上一级，存放 `firmware/`、`build/` 等不入 Git 的目录，见 [workspace/README.md](workspace/README.md)）运行。不要将本节笼统视为纯只读，`nmtrust status` 可能挂载 ESP 检查状态，`smooth.sh bench` 会打开动画窗口并写入本地缓存，`make test` 会在临时目录生成缓存文件。涉及写盘的插件替换、`OC_ESP` 校验刷写或回滚步骤，须先完成写前快照与备份核验，统一见 [docs/runbooks/recovery.md](docs/runbooks/recovery.md)，此处不再提供 `sudo` 快捷写盘命令。

```bash
# 仓库根目录执行的体检、压测与状态检查
bash platform/tools/macos-dev.sh doctor                 # 四层离线 + 实机体检
bash platform/tools/macos-dev.sh status                 # 显卡、Wi-Fi、内存、kext 与策略状态
bash platform/tools/macos-dev.sh nmtrust status         # 原生 AMFI / NMTrust 状态（可能挂载 ESP）
bash platform/tools/smooth.sh                           # 帧间隔、合成耗时、迟到帧、GPU 频率与建议
bash platform/tools/smooth.sh bench                     # 稳态与神奇效果动画帧率（会开窗口并写缓存）

# 门禁、巡检与测试
python3 platform/tools/check_invariants.py repo .       # 离线仓库门禁（仓库根目录，与 CI 一致）
make test                                               # 全部测试套件（外层工作区根目录，会生成临时文件）
python3 platform/tools/upstream_watch.py                # 对比各上游与锁定版本差异（仓库根目录）
```

## 流畅度建议（2026-12-10 实测）

- **原生 2 倍分辨率更顺**，执行 `bash platform/tools/smooth.sh display 1440` 后合成 GPU 耗时约降 40%（3.7 → 2.2 ms），界面略大 7%，切回用 `display 1536`。
- **铺满屏幕的半透明窗口**持续重绘时，每帧重算整屏模糊约占 5 ms，可在 系统设置 → 辅助功能 → 显示 开启降低透明度。
- 自采样快照已改为按需触发加按 scissor 局部拷贝并默认开启，`/Library/GPUBundles/.xemtl-no-selfsnap` 仅留作临时 A/B 开关，`/tmp` 哨兵已删，见 [#38](https://github.com/blackrion/hackintosh-matebook14-tahoe/issues/38)。
- CCS 瞬态锁死已在 [#37](https://github.com/blackrion/hackintosh-matebook14-tahoe/issues/37) 修复，120 Hz 迟到帧阈值默认 5800 us，不再靠开机 LaunchDaemon 改 sysctl。

## 目录说明

| 路径 | 内容 |
| --- | --- |
| `flmh` | 统一入口，覆盖 `check`、`docs`、`evidence`、`preflight`、`build`、`deploy`、`usb`、`foz`、`golden`、`longevity` |
| `platform/` | 板级规格、`manifest.json`、Tahoe ABI 基线（`abi/`）、归档报告（`reports/`）与跨域工具（`tools/`） |
| `subsystems/acpi/` | 自写 Darwin SSDT 源码（`sources/`）与原厂 ACPI dump（`artifacts/dump/`） |
| `subsystems/cpu-pm/` | CPUFriend / `FLMHHybridPM 0.4.0` 构建、HWP/RAPL 单测与 `flmh-perf.sh` 性能温控工具 |
| `subsystems/display-kms/` | XeGfx 0.0.44 补丁（`patches/`）、四件套构建器（`builders/`）与 OLED 护屏 / EDO142 ICC 工具 |
| `subsystems/graphics-metal/` | Mesa ANV / libdrm 构建与补丁（`patches/`）、XeMTLDriver 交换与直连测试 |
| `subsystems/media/` | IntelXe VideoToolbox 编解码构建与补丁（`patches/`）、SidecarFix-Xe / GT_MEDIA 实验契约（#29） |
| `subsystems/power-s0ix/` | S0ixStandby 构建器、补丁与 U 盘分阶段脚本（`lab-s0ix` 槽位） |
| `subsystems/platform-ec/` | 华为 WMI/EC 充电阈值、VirtualSMC 遥测映射与双系统 UTC/蓝牙同步（当前仅为只读计划） |
| `subsystems/security/` | NMTrust 构建、同步/恢复与 GPU 插件白名单 |
| `subsystems/wireless/` | AirportItlwm AX201 构建器、固件、补丁（`patches/`）与设计文档（`docs/`） |
| `subsystems/input/` | VoodooI2C/VoodooGPIO 触控板补丁与构建 |
| `efi/` | 脱敏 OpenCore 模板（`reference/`）、`OC-GOLDEN` 救生舱模板与 `daily-lts` / `lab-*` 槽位 |
| `tests/` | 全部单元测试（Python 与 shell），可直接运行 `python3 tests/...` |
| `workspace/` | 工作区 `Makefile` 与入口 |

## `flmh` 统一入口

```sh
./flmh check                                            # 门禁 + manifest/补丁 + 构建器离线检查 + Tahoe ABI
./flmh docs                                             # 检查文档结构与相对链接
./flmh evidence                                         # 输出仓库参考配置哈希 JSON（只读，可加 --artifact 文件路径）
./flmh preflight --target /tmp/flmh-example-usb         # 只读预检示例实验目录（非真实目标，可加 --backup 独立备份目录）
./flmh build --src <core-tree> --out build/out
./flmh deploy --slot daily-lts --dry-run
./flmh usb --slot lab-graphics --target /Volumes/LAB --esp /Volumes/OC_ESP --dry-run
./flmh golden verify --target /Volumes/LAB
./flmh longevity plan
./flmh usb --slot lab-x2apic-nmi --target /Volumes/LAB --dry-run
./flmh usb --slot lab-security-tighten --target /Volumes/LAB --dry-run
```

新增的三项只读入口各有明确边界。`./flmh docs` 仅检查仓库文档结构与链接。`./flmh evidence`（可选 `--artifact` 指定单个本地文件）仅输出仓库参考配置与可选本地文件的哈希，不证明当前实机正在加载的版本。`./flmh preflight`（须通过 `--target` 指定实验目录，上述 `/tmp/flmh-example-usb` 仅为示例实验目录而非真实目标，可选 `--backup` 指定独立备份目录）仅只读检查实验目录的 EFI 文件布局以及可选 `seal-golden.sh` 独立备份的 EFI 哈希，不核验 APFS 快照，也不代表目标目录能够实际启动。

`deploy` 面向 EFI 槽位（Tier 1 高危层），拒绝在同一次调用里混装内核层与用户态层，写前虽会调用快照命令但仍须确保新快照已落地。改任何 `/Library`、`/usr/local/xegfx`、`AuxKC` 或内置 `OC_ESP` 前均须核验 APFS 新快照，改内置 `OC_ESP` 前还须另做并核验独立 EFI 备份；不动 `OC_ESP` 的图形栈迭代（Tier 2）允许在单次重启内合装，完整风险分级与恢复流程见 [docs/runbooks/recovery.md](docs/runbooks/recovery.md)。`usb` 仅写入目标目录，真实 SMBIOS 从已挂载的 `OC_ESP` 只读继承，绝不回写仓库。

## GitHub 上的自动化

- [FLMH CI](.github/workflows/lint-and-test.yml) 在 PR、`main` 推送和标签上校验仓库、构建器、Tahoe ABI 和全部离线测试。同一 PR 再次推送会取消前一轮未完成的检查，开 PR 前可在本机先跑 `make test`。
- 校验通过后，[构建选择脚本](platform/tools/ci_builds.py) 根据变更文件、补丁顺序和上游版本决定编译组件。修改共享构建工具、CI 定义或打标签会构建全部五项，只改文档或状态说明则省去驱动编译。
- 手动构建在 **Actions → FLMH CI → Run workflow** 选择 `tests`、`all` 或单个组件（`wifi`、`touchpad`、`libdrm`、`mesa`、`videotoolbox`）。PR 产物保留 7 天，主分支、标签与手动构建保留 90 天。Wi-Fi 继续用 `bash platform/tools/macos-dev.sh fetch-ci <run_id> --commit <sha>` 核对来源。
- [上游巡检](.github/workflows/upstream-watch.yml) 每周一对照锁定版本并把补丁兼容性写入摘要，变化时更新 [#36](https://github.com/blackrion/hackintosh-matebook14-tahoe/issues/36)。[Dependabot](.github/dependabot.yml) 每周将 Actions 更新归入同一份 PR。
- 主题分支 PR 通过 CI 后自动 squash 合并回 `main`；实机部署与硬件验收按 [docs/runbooks/recovery.md](docs/runbooks/recovery.md) 的风险分级作为独立关口把关。

## 许可证

自研部分采用 [BSD-2-Clause](LICENSE)，基于上游代码的补丁沿用各上游许可证（NullMoth 系显卡补丁为 PolyForm 非商业，itlwm 与 VoodooI2C 补丁为 GPL，Mesa 与 VideoToolbox 补丁为 MIT 等），逐目录对照见 [LICENSES.md](LICENSES.md)。
