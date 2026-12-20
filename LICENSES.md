# 许可证对照（License map）

本仓库按目录分许可证：**自己写的部分用 [BSD-2-Clause](LICENSE)**；在上游代码上做的补丁，以及随仓库附带的第三方文件，**沿用上游自己的许可证**，见下表。一个文件头部有 `SPDX-License-Identifier` 时，以文件头为准。一个文件同时匹配多行时，以写得更具体的那一行为准（例如 `subsystems/display-kms/patches/slices/03-boot-display-handoff.patch` 里的 `drivers/gpu/drm/i915/**` 部分归 drm-kmod 那行，其余部分归 XeGfx 那行）。

This repository is licensed per directory. Original work is under [BSD-2-Clause](LICENSE). Patches against upstream code
and bundled third-party files keep the upstream licence listed below; an `SPDX-License-Identifier` header in a file wins.

| 路径 | 内容 | 许可证 | 说明 |
| --- | --- | --- | --- |
| 下表没有列出的所有文件（`platform/` 脚本与文档、`subsystems/` 原创构建器/脚本与测试、`tests/`、`flmh`、`workspace/`、`subsystems/acpi/sources/`、`efi/reference/OC/config.plist`） | 本仓库原创 | **BSD-2-Clause** | 随便用、改、商用，保留版权声明即可 |
| `subsystems/display-kms/patches/**/*.patch`（含 `slices/` 下的正交切片与 `kernel/xegfx-*.patch`） | XeGfx 内核驱动、XeGfxDisplay/Accel/AGDC/IntelFB、XeMTL/NVMTL Metal 插件补丁（基于 NullMoth 驱动，经 WTLNvidiaGfx / WTLIntelGfx / ArrowWhatever） | **PolyForm Noncommercial 1.0.0**（[全文](licenses/POLYFORM-NONCOMMERCIAL-1.0.0.txt)） | 只能非商业使用。Required Notice: Copyright (c) 2026 NullMoth Systems (<https://nullmothsystems.com>) |
| `subsystems/display-kms/patches/kernel/xegfx-drm-shmem-multipage.patch`、`subsystems/display-kms/patches/slices/03-boot-display-handoff.patch` | freebsd/drm-kmod（drm / i915）补丁 | 与被修改文件相同（drm/i915 为 MIT） | |
| `subsystems/display-kms/patches/slices/49-kernel-rcu-grace-period.patch` 中的 `gpu/xkpi/src/lkpi/linux_rcu.c` | FreeBSD `sys/compat/linuxkpi/common/src/linux_rcu.c`（6c2e1cd39ed5） | BSD-2-Clause | 文件内保留原始声明和许可 |
| `subsystems/display-kms/patches/translator/*.patch` | metal2vulkan，Copyright (C) Anees Iqbal | **LGPL-3.0-or-later** | 2026-12-18 移植 [intel-gpu-macos-driver #16](https://github.com/yuanshuai2017/intel-gpu-macos-driver/pull/16)（786b3500），保留 AIR 内联 splat，复用可证明为零索引的单元素采样器绑定。分发时保留声明、许可证和对应源码，允许替换动态库。 |
| `subsystems/graphics-metal/patches/*.patch` | Mesa ANV 补丁 | **MIT** | |
| `subsystems/media/patches/videotoolbox-*.patch` | yusufklncc/intel-gpu-macos-driver 的 VideoToolbox 编解码器补丁 | **MIT** | |
| `subsystems/wireless/patches/tahoe-ax201*.patch` | OpenIntelWireless/itlwm（AirportItlwm）补丁 | **GPL-2.0** | 改过再发布必须同样以 GPL-2.0 开源 |
| `subsystems/input/touchpad/*.patch` | VoodooI2C / VoodooI2CHID 补丁 | **GPL-3.0**（同 VoodooI2C） | 同上 |
| `subsystems/input/touchpad/voodoogpio-mtl/` | VoodooGPIO Meteor Lake 插件（参照 Linux pinctrl-intel） | **GPL-2.0**（见文件头） | |
| `subsystems/power-s0ix/patch/s0ix-mtl-flmh.patch` | labrouss/S0ixStandby 补丁 | **BSD-3-Clause** | |
| `subsystems/wireless/firmware/iwlwifi-ma-b0-hr-b0-83.ucode` | Intel Wi-Fi 固件（来自 linux-firmware） | Intel 固件许可（[全文](licenses/LICENCE.iwlwifi_firmware)） | 只允许原样再分发，不得修改或逆向 |
| `subsystems/acpi/artifacts/dump/*.aml` | 本机 BIOS 导出的原厂 ACPI 表 | 华为原厂固件数据，**不在本仓库许可范围内** | 仅为兼容性参考 |
| `platform/reports/` | 本仓库原创报告 | BSD-2-Clause | |
| 上游构建：`rodgod-rr/IntelHybridCores`（仅在 `platform/manifest.json` 锁定 SHA，不随仓分发源码/二进制） | Intel 大小核 QoS 调度与 `hw.perflevel` Lilu 插件 | **MIT** | 按 `platform/manifest.json` 锁定基点从上游构建 |

## 想复用这里的东西

- **思路、方案、测量数据**：随便参考，不受上面任何限制。
- **BSD-2-Clause 部分**：复制时保留 `LICENSE` 里的版权声明。
- **补丁**：先看它属于哪个上游，按那个上游的规则用。PolyForm 那部分不能商用，GPL 那部分改了再发布要开源。

## 本仓库引入第三方代码时

新补丁一律写明上游仓库、基点提交与许可证（`platform/manifest.json` 记录上游与 SHA）。不复制许可证不兼容的代码，比如把 GPL 代码粘进 BSD 文件。
