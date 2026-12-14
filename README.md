# hackintosh-matebook14-tahoe

华为 MateBook 14 2024（`FLMH-XX-PCB`，Core Ultra 5 125H / Arc Xe-LPG `8086:7D55` / `2880×1920@120Hz` OLED / AX201 `8086:7E40`）× macOS 26.7.3 Tahoe（`25G342`）与 Windows 11 双系统的配置与源码仓库。

- 协作目标、安全边界、硬件事实：[AGENTS.md](./AGENTS.md)
- 四层架构与唯一真源清单：[platform/architecture.md](./platform/architecture.md)、[platform/manifest.json](./platform/manifest.json)
- 显卡栈补丁顺序与运行时开关：[subsystems/display-kms/patches/README.md](./subsystems/display-kms/patches/README.md)
- 实测记录在 `git log`、[Issues](https://github.com/blackrion/hackintosh-matebook14-tahoe/issues) 与本机 `~/Library/Logs/flmh-kpi/`

> **克隆提示**：`efi/reference/OC/config.plist` 里的 SMBIOS（`MLB`、`SystemSerialNumber`、`SystemUUID`、`ROM`）已经清零，首次引导前请用 [GenSMBIOS](https://github.com/corpnewt/GenSMBIOS)（`MacBookPro16,1`）自己生成。
>
> macOS 27 起只支持 Apple Silicon，**Tahoe 26.7.x 是这台机器能用的最后一个大版本**。本仓库固定在 `25G342`，小版本更新先在 U 盘 EFI 上验证。

## 现在能用什么

| 功能 | 状态 | 说明 |
| --- | --- | --- |
| 显卡加速（Metal / Vulkan，i915 KMS） | ✅ | `XeGfx 0.0.44`（动态 PSR1 `SRDENT`/`LINK_FULL_OFF` + DMC DC5 实测跑通、`debug.xegfx_pm_diag`）+ `XeGfxAccel`（120 Hz `boost_us=5800`）+ XeMTL 插件，开机无闪屏接管；开机保护会在接管失败时自动退回 IntelFB |
| 120 Hz OLED、DPCD 背光、3:2 HiDPI | ✅ | 流畅度建议见下文 |
| 视频硬解（H.264 / HEVC 8&10-bit / AV1 / VP9） | ✅ | VideoToolbox 零拷贝 |
| 视频硬编（HEVC） | ✅ | 0 错误，122.5 fps |
| 触控板（`INTC1083` 原生 GPIO 中断） | ✅ | VoodooI2C 2.9.2 |
| Wi-Fi 6（AX201，160 MHz）/ 蓝牙与 BLE 接力 | ✅ | 自研 `AirportItlwm-Tahoe` + `BlueToolFixup` + `BTLEAdvFixup 0.9.13`（BLE 广播/IRK/本地密钥，含 AX201 EP0 限流修复；`IntelBTPatcher` 保留禁用回退） |
| 扬声器 | ✅ | SimpleHDA，ALC256 `layout-id=95` |
| CPU 大核满睿频、大小核调度与散热控制 | ✅ | `FLMHHybridPM 0.4.0`（`flmhpmepp=48 flmhpmcst=1`、实时封装温度/双 RAPL `MSR 0x610`、华为原生 `WMI1.WMAA` 双风扇与充电上限、`subsystems/cpu-pm/flmh-perf.sh`）+ 上游 `IntelHybridCores 0.5.0`（`hcpower=4,4 hcboost=8 -hctput`、前台大核/后台小核 QoS 分流、`hw.nperflevels=2`） |
| 原生 AMFI（不关系统安全） | ✅ | NMTrust CDHash 白名单，`/System` 保持封存 |
| 睡眠（S0ix） | 🔄 | 全栈已进正式 EFI，合盖秒醒已打通；日常仍 `disablesleep=1`，见 [#27](https://github.com/blackrion/hackintosh-matebook14-tahoe/issues/27) |
| 内置麦克风 | ❌ | [#30](https://github.com/blackrion/hackintosh-matebook14-tahoe/issues/30)（ACE 1.5 `sof-mtl.ri` 引导与全双工扬声器桥已验证，但本机 Windows 11 下同样无收音，暂跳过） |
| USB-C 外接显示 | ❌ | [#29](https://github.com/blackrion/hackintosh-matebook14-tahoe/issues/29) |
| AirDrop / AWDL（Wi-Fi 侧） | ❌ | 蓝牙 BLE 广播/IRK 已由 `BTLEAdvFixup 0.9.13` 打通；Wi-Fi 侧需 MLD API 83 版 `awdl0`，见 [#28](https://github.com/blackrion/hackintosh-matebook14-tahoe/issues/28) |
| 指纹 | ❌ | 没有 macOS 驱动；本机没有 SD 读卡器 |

## 常用命令

在工作区根目录（仓库的上一级）跑 `make help` 可以看到全部入口，见 [workspace/README.md](./workspace/README.md)。

```bash
# 体检
bash platform/tools/macos-dev.sh doctor                 # 四层离线 + 实机体检
bash platform/tools/macos-dev.sh status                 # 显卡、Wi-Fi、内存、kext 与策略状态
bash platform/tools/smooth.sh                           # 流畅度：帧间隔、合成耗时、迟到帧、GPU 频率、缩放模式与建议
bash platform/tools/smooth.sh bench                     # 稳态与神奇效果动画帧率

# 部署与回滚
sudo bash subsystems/graphics-metal/xemtl-swap.sh install <XeMTLDriver>   # 换 Metal 插件（自动备份 + NMTrust 同步），装完立刻重启
sudo bash subsystems/graphics-metal/xemtl-swap.sh rollback                # 换回上一版插件，然后重启
sudo bash platform/tools/macos-dev.sh verify-esp               # 写 OC_ESP 前的完整校验
bash platform/tools/macos-dev.sh nmtrust status                # 原生 AMFI / NMTrust 状态（也支持 sync/on/off）

# 门禁
python3 platform/tools/check_invariants.py repo .       # 离线仓库门禁（和 CI 一致，推送前 hook 也会跑）
make test                                      # 全部测试套件（在工作区根目录）
python3 platform/tools/upstream_watch.py                # 看各上游比锁定版本新了多少
```

## 流畅度建议（2026-12-10 实测）

- **想要更顺就用原生 2 倍分辨率**：`bash platform/tools/smooth.sh display 1440`，合成 GPU 耗时约少 40%（3.7 → 2.2 ms），界面会大约 7%。换回来用 `display 1536`。
- **铺满屏幕的半透明窗口**一直重绘时，系统每帧要重新模糊整屏，大约占掉 5 ms。可以打开 系统设置 → 辅助功能 → 显示 → 降低透明度。
- 自采样快照在 Phase 3B 改成按需触发 + 按 scissor 局部拷贝，默认开启；`/Library/GPUBundles/.xemtl-no-selfsnap` 只留作临时 A/B 开关，`/tmp` 哨兵已删除。详见 [#38](https://github.com/blackrion/hackintosh-matebook14-tahoe/issues/38)。
- CCS 瞬态锁死已在 [#37](https://github.com/blackrion/hackintosh-matebook14-tahoe/issues/37) 修复；120 Hz 迟到帧阈值默认 5800 us，不再靠开机 LaunchDaemon 改 sysctl。

## 目录说明

| 路径 | 内容 |
| --- | --- |
| `flmh` | 统一入口：`check` / `build` / `deploy` / `usb` / `foz` / `golden` / `longevity`（Python 3 + bash） |
| `platform/` | 板级规格、`manifest.json`、Tahoe ABI 基线（`abi/`）、归档报告（`reports/`）与跨域工具（`tools/`：门禁、巡检、部署 CLI） |
| `subsystems/acpi/` | 自写 Darwin SSDT 源码（`sources/`）与原厂 ACPI dump（`artifacts/dump/`） |
| `subsystems/cpu-pm/` | CPUFriend / `FLMHHybridPM 0.4.0` 构建、HWP/RAPL 单测与 `flmh-perf.sh` 性能/散热档位工具 |
| `subsystems/display-kms/` | XeGfx 0.0.44 补丁（`patches/`）、四件套构建器（`builders/`）与 OLED 护屏/EDO142 ICC 工具 |
| `subsystems/graphics-metal/` | Mesa ANV / libdrm 构建与补丁（`patches/`）、XeMTLDriver 交换与直连测试（`xemtl-swap.sh`、`foz_bake.py`、`selfsnap_test.m`、`latency/`） |
| `subsystems/media/` | IntelXe VideoToolbox 编解码构建与补丁（`patches/`）、SidecarFix-Xe / GT_MEDIA 实验契约（#29） |
| `subsystems/power-s0ix/` | S0ixStandby 构建器、补丁与 U 盘分阶段脚本（S0ixStandby 0.10.0，`lab-s0ix` 槽位） |
| `subsystems/platform-ec/` | 华为 WMI/EC 充电阈值、VirtualSMC 遥测映射与双系统 UTC/蓝牙同步（只读计划） |
| `subsystems/security/` | NMTrust 构建、同步/恢复与 GPU 插件白名单 |
| `subsystems/wireless/` | AirportItlwm AX201 构建器、固件、补丁（`patches/`）与设计文档（`docs/`） |
| `subsystems/input/` | VoodooI2C/VoodooGPIO 触控板补丁与构建 |
| `efi/` | 脱敏 OpenCore 模板（`reference/`）、`OC-GOLDEN` 救生舱模板与 `daily-lts` / `lab-*` 槽位 |
| `tests/` | 全部单元测试（Python 与 shell），`python3 tests/…` 直接运行 |
| `workspace/` | 工作区 `Makefile` 与入口 |

## `flmh` 统一入口

```sh
./flmh check                    # 门禁 + manifest/补丁 + 构建器离线检查 + Tahoe ABI
./flmh build --src <core-tree> --out build/out
./flmh deploy --slot daily-lts --dry-run
./flmh usb --slot lab-graphics --target /Volumes/LAB --esp /Volumes/OC_ESP --dry-run
./flmh golden verify --target /Volumes/LAB
./flmh longevity plan
./flmh usb --slot lab-x2apic-nmi --target /Volumes/LAB --dry-run
./flmh usb --slot lab-security-tighten --target /Volumes/LAB --dry-run
```

`deploy` 永远先规划 `tmutil localsnapshot`，并拒绝在同一次调用里混装内核层与用户态层；
`usb` 只向目标目录写入，真实三码从已挂载的 `OC_ESP` 只读继承，绝不写回仓库。

## GitHub 上的自动化

- [FLMH CI](.github/workflows/lint-and-test.yml) 在 PR、`main` 推送和标签上校验仓库、构建器、Tahoe ABI 和全部离线测试。同一个 PR 再推送会取消前一轮未完成的检查。普通开发分支开 PR 前可在本机跑 `make test`。
- 校验通过后，[构建选择脚本](platform/tools/ci_builds.py) 根据变更文件、补丁顺序和上游版本决定构建哪些组件。修改共享构建工具、CI 定义或打标签会构建全部五项。只改文档或清单中的状态描述会保留检查，省去驱动编译。
- 手动构建在 **Actions → FLMH CI → Run workflow** 选择 `tests`、`all` 或单个组件（`wifi`、`touchpad`、`libdrm`、`mesa`、`videotoolbox`）。产物名称和压缩包布局保持不变。PR 产物保留 7 天，主分支、标签及手动构建保留 90 天。Wi-Fi 继续用 `bash platform/tools/macos-dev.sh fetch-ci <run_id> --commit <sha>` 核对来源。
- [上游巡检](.github/workflows/upstream-watch.yml) 每周一对照锁定版本，补丁兼容性写入运行摘要。内容变化时更新 [#36](https://github.com/blackrion/hackintosh-matebook14-tahoe/issues/36)。[Dependabot](.github/dependabot.yml) 将每周 Actions 版本更新归入同一份 PR。
- PR 通过 CI 后还需机主按 [AGENTS.md](AGENTS.md) 实机验收，确认后再 squash 合并。

## 许可证

自己写的部分用 [BSD-2-Clause](LICENSE)；基于上游代码的补丁沿用各上游的许可证（NullMoth 系显卡补丁为 PolyForm 非商业，itlwm / VoodooI2C 补丁为 GPL，Mesa / VideoToolbox 补丁为 MIT 等），逐目录对照见 [LICENSES.md](LICENSES.md)。
