# hackintosh-matebook14-tahoe

华为 MateBook 14 2024（`FLMH-XX-PCB`，Core Ultra 5 125H / Arc Xe-LPG `8086:7D55` / `2880×1920@120Hz` OLED / AX201 `8086:7E40`）× macOS 26.7.3 Tahoe（`25G342`）与 Windows 11 双系统的配置与源码仓库。

- 协作目标、安全边界、硬件事实：[AGENTS.md](./AGENTS.md)
- 四层架构与唯一真源清单：[docs/architecture.md](./docs/architecture.md)、[docs/manifest.json](./docs/manifest.json)
- 显卡栈补丁顺序与运行时开关：[docs/kms/README.md](./docs/kms/README.md)
- 实测记录在 `git log`、[Issues](https://github.com/blackrion/hackintosh-matebook14-tahoe/issues) 与本机 `~/Library/Logs/flmh-kpi/`

> **克隆提示**：`efi_reference/OC/config.plist` 里的 SMBIOS（`MLB`、`SystemSerialNumber`、`SystemUUID`、`ROM`）已经清零，首次引导前请用 [GenSMBIOS](https://github.com/corpnewt/GenSMBIOS)（`MacBookPro16,1`）自己生成。
>
> macOS 27 起只支持 Apple Silicon，**Tahoe 26.7.x 是这台机器能用的最后一个大版本**。本仓库固定在 `25G342`，小版本更新先在 U 盘 EFI 上验证。

## 现在能用什么

| 功能 | 状态 | 说明 |
| --- | --- | --- |
| 显卡加速（Metal / Vulkan，i915 KMS） | ✅ | `XeGfx 0.0.44` + XeMTL 插件，开机无闪屏接管；开机保护会在接管失败时自动退回 IntelFB |
| 120 Hz OLED、DPCD 背光、3:2 HiDPI | ✅ | 流畅度建议见下文 |
| 视频硬解（H.264 / HEVC 8&10-bit / AV1 / VP9） | ✅ | VideoToolbox 零拷贝 |
| 视频硬编（HEVC） | ✅ | 0 错误，122.5 fps |
| 触控板（`INTC1083` 原生 GPIO 中断） | ✅ | VoodooI2C 2.9.2 |
| Wi-Fi 6（AX201，160 MHz）/ 蓝牙 | ✅ | 自研 `AirportItlwm-Tahoe` |
| 扬声器 | ✅ | SimpleHDA，ALC256 `layout-id=95` |
| CPU 大核满睿频与大小核调度 | ✅ | `FLMHHybridPM` 修正 XCPM HWP 单位（单线程 3.4 → 4.45 GHz）+ 上游 `IntelHybridCores 0.4.2`（`hcpower=4,2`，前台大核/后台小核 QoS 分流、`hw.nperflevels=2`、活动监视器大小核标签） |
| 原生 AMFI（不关系统安全） | ✅ | NMTrust CDHash 白名单，`/System` 保持封存 |
| 睡眠（S0ix） | 🔄 | 全栈已进正式 EFI，合盖秒醒已打通；日常仍 `disablesleep=1`，见 [#27](https://github.com/blackrion/hackintosh-matebook14-tahoe/issues/27) |
| 内置麦克风 | ❌ | [#30](https://github.com/blackrion/hackintosh-matebook14-tahoe/issues/30) |
| USB-C 外接显示 | ❌ | [#29](https://github.com/blackrion/hackintosh-matebook14-tahoe/issues/29) |
| AirDrop / 接力（AWDL） | ❌ | [#28](https://github.com/blackrion/hackintosh-matebook14-tahoe/issues/28) |
| 指纹 | ❌ | 没有 macOS 驱动；本机没有 SD 读卡器 |

## 常用命令

在工作区根目录（仓库的上一级）跑 `make help` 可以看到全部入口，见 [workspace/README.md](./workspace/README.md)。

```bash
# 体检
bash macos/macos-dev.sh doctor                 # 四层离线 + 实机体检
bash macos/macos-dev.sh status                 # 显卡、Wi-Fi、内存、kext 与策略状态
bash macos/smooth.sh                           # 流畅度：帧间隔、合成耗时、迟到帧、GPU 频率、缩放模式与建议
bash macos/smooth.sh bench                     # 稳态与神奇效果动画帧率

# 部署与回滚
sudo bash macos/xemtl-swap.sh install <XeMTLDriver>   # 换 Metal 插件（自动备份 + NMTrust 同步），装完立刻重启
sudo bash macos/xemtl-swap.sh rollback                # 换回上一版插件，然后重启
sudo bash macos/macos-dev.sh verify-esp               # 写 OC_ESP 前的完整校验
bash macos/macos-dev.sh nmtrust status                # 原生 AMFI / NMTrust 状态（也支持 sync/on/off）

# 门禁
python3 macos/check_invariants.py repo .       # 离线仓库门禁（和 CI 一致，推送前 hook 也会跑）
make test                                      # 全部测试套件（在工作区根目录）
python3 tools/upstream_watch.py                # 看各上游比锁定版本新了多少
```

## 流畅度建议（2026-12-10 实测）

- **想要更顺就用原生 2 倍分辨率**：`bash macos/smooth.sh display 1440`，合成 GPU 耗时约少 40%（3.7 → 2.2 ms），界面会大约 7%。换回来用 `display 1536`。
- **铺满屏幕的半透明窗口**一直重绘时，系统每帧要重新模糊整屏，大约占掉 5 ms。可以打开 系统设置 → 辅助功能 → 显示 → 降低透明度。
- 插件里的自采样快照修复开着会让合成慢 4–7 倍，本机放了 `/Library/GPUBundles/.xemtl-no-selfsnap` 常关，详见 [#38](https://github.com/blackrion/hackintosh-matebook14-tahoe/issues/38)。
- 还没兑现的收益：渲染压缩扫描（CCS）没生效 [#37](https://github.com/blackrion/hackintosh-matebook14-tahoe/issues/37)；GPU 被迟到帧阈值钉在最高频 [#39](https://github.com/blackrion/hackintosh-matebook14-tahoe/issues/39)。

## 目录说明

| 路径 | 内容 |
| --- | --- |
| `efi_reference/` | 公开的 OpenCore 基线（`-xedisp=1`、NMTrust、SimpleHDA、S0ix 全栈）与 14 份 ACPI 表；kext 都由 CI 或本地构建复现 |
| `docs/` | 架构、清单、显卡栈补丁（`kms/`）、S0ix（`s0ix/`）、Wi-Fi 规划（`wifi/`）与归档报告（`reports/`） |
| `ci_wifi_repo/` | 按组件构建的配方（Wi-Fi、触控板、libdrm、Mesa ANV、VideoToolbox、NMTrust）与公共库 `_ci_lib.py` |
| `macos/` | 本机运维、部署与门禁脚本（入口 `macos-dev.sh`，公共库 `_lib.sh`）及模块补丁和测试 |
| `acpi/` | 原厂 ACPI dump（`out/dump/`）与自写的 Darwin 专用 SSDT（`custom/`） |
| `tools/` | 上游巡检（`upstream_watch.py`）与 XeMTL 插件直连测试（`xemtl/selfsnap_test.m`） |
| `workspace/` | 工作区 `Makefile` 与门禁脚本，工作区根目录里同名的入口都链接到这里 |

## GitHub 上的自动化

- **CI**（Actions）：每次推送跑门禁和单元测试；改到对应组件时自动构建 Wi-Fi、触控板、libdrm、Mesa ANV、VideoToolbox，产物在各次运行的 Artifacts 里下载。
- **每周上游巡检**：周一自动对比所有锁定的上游，结果更新在 [#36](https://github.com/blackrion/hackintosh-matebook14-tahoe/issues/36)。它只报告，升级仍按 AGENTS.md 单变量、可回滚的方式人工评估。
- **Dependabot**：每周给 GitHub Actions 的版本升级开 PR，构建跑过再合并。
- **Issues**：待办和实测都记在这里，按 `kms` / `perf` / `power` / `infra` 标签分类。

## 许可证

自己写的部分用 [BSD-2-Clause](LICENSE)；基于上游代码的补丁沿用各上游的许可证（NullMoth 系显卡补丁为 PolyForm 非商业，itlwm / VoodooI2C 补丁为 GPL，Mesa / VideoToolbox 补丁为 MIT 等），逐目录对照见 [LICENSES.md](LICENSES.md)。
