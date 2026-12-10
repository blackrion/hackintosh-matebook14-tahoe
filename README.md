# hackintosh-matebook14-tahoe

华为 MateBook 14 2024（`FLMH-XX-PCB`，Core Ultra 5 125H / Arc Xe-LPG `8086:7D55` / `2880×1920@120Hz` OLED / AX201 `8086:7E40`）× macOS 26.7.3 Tahoe 与 Windows 11 双系统配置与源码仓库。

协作目标、边界与硬件事实见 [AGENTS.md](./AGENTS.md)，四层对齐白果架构与唯一真源清单见 [docs/architecture.md](./docs/architecture.md) 和 [docs/manifest.json](./docs/manifest.json)。实测记录保存在 `git log` 与本机 `~/Library/Logs/flmh-kpi/`。

> **克隆提示**：`efi_reference/OC/config.plist` 中的 SMBIOS 三码已零化（`MLB`、`SystemSerialNumber`、`SystemUUID`、`ROM`），首次引导前请用 [GenSMBIOS](https://github.com/corpnewt/GenSMBIOS)（`MacBookPro16,1`）自行生成。

## 常用命令

```bash
bash macos/macos-dev.sh doctor                          # 四层白果架构离线+实机体检
bash macos/macos-dev.sh status                          # 查看显卡、Wi-Fi、内存、kext 与策略状态
bash macos/smooth.sh                                    # 桌面流畅度体检：帧间隔、合成耗时、迟到帧、GPU 频率、缩放模式与建议
bash macos/smooth.sh display 1440                       # 切到原生 2x HiDPI（不缩放，合成 GPU 耗时约 -40%）
bash macos/macos-dev.sh nmtrust status                  # 查看原生 AMFI / NMTrust 状态（亦支持 sync/on/off）
sudo bash macos/macos-dev.sh verify-esp                 # 写入 OC_ESP 前的完整校验
sudo bash /Volumes/OC_ESP/TahoeXeGfx/rollback-auxkc.sh  # 一键回滚 AuxKC（仅限 Track-1 回退）
python3 macos/check_invariants.py repo .                # 离线仓库门禁（与 CI 一致）
```

## 目录说明

- `efi_reference/` — 公开 OpenCore 基线（`-xedisp=1`、原生 `NMTrust` AMFI、`SimpleHDA 1.0.3` `layout-id=95`、KMS `XeGfx 0.0.44`）与 14 份 ACPI 表（kext 均由 CI 或本地构建复现）。
- `docs/` — 四层对齐白果架构（[docs/architecture.md](./docs/architecture.md)）、机器校验的唯一真源清单（[docs/manifest.json](./docs/manifest.json)）以及活跃 i915 KMS / XeMTL 补丁与运行时配置（见 [docs/kms/README.md](./docs/kms/README.md)）。
- `ci_wifi_repo/` — 按组件独立触发 CI 的构建配方（Wi-Fi、触控板 `VoodooI2C`、`libdrm`、`Mesa ANV`、`VideoToolbox`）及归档的旧版 Track-1 手动配方。
- `macos/` — 共享运行时库（`_lib.sh`）、本机运维与门禁脚本（主入口 `macos-dev.sh`、`perf-kpi.sh`、`smooth.sh`、`check_invariants.py`、`nmtrust-*.sh`）及模块补丁。
- `acpi/` — OEM ACPI dump（`out/dump/`）与自研 Darwin 专用 SSDT 源码（`custom/`）。

## 当前探索中的能力

- **KMS 原生视频硬解（VideoToolbox，✅ 已验证）**：`xegfx-media-gt=3` 常驻开启 Media GT1（6 引擎 + HuC），`H.264 / HEVC 8&10-bit / AV1 / VP9` 零拷贝 `IOSurface` 硬件解码实机全通。
- **S0ix 待机与显示恢复**：日常先维持 `pmset sleep 0 disablesleep 1`，同步追踪合盖唤醒与上游 KMS 显示恢复链路。
- **USB-C DP 外接显示 / AirDrop（AWDL）/ 内置数字麦克风**：持续单点验证，成熟后再并入日常基线。

## 许可证

自己写的部分用 [BSD-2-Clause](LICENSE)；基于上游代码的补丁沿用各上游许可证（NullMoth 系显卡补丁为 PolyForm 非商业，itlwm/VoodooI2C 补丁为 GPL，Mesa/VideoToolbox 补丁为 MIT 等），逐目录对照见 [LICENSES.md](LICENSES.md)。
