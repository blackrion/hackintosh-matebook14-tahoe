# 文档总索引

本页汇集仓库的治理文档、共用计划与决策入口、操作技能、事实源、报告归档及各子系统主文档。路径均为仓库内相对路径，版本锁定与驱动参数请直接看事实源，不在此重复。

## 治理、计划与恢复（共用路径）

| 文档 | 用途 |
| --- | --- |
| [AGENTS.md](../AGENTS.md) | 最高技术原则、协作分工与安全红线 |
| [README.md](../README.md) | 项目概览、能力现状、常用检查与 CI 说明 |
| [platform/architecture.md](../platform/architecture.md) | 系统运行路径（System Stack）、清单工程约束（Engineering Invariants）、跨层边界与板级事实 |
| [docs/runbooks/recovery.md](runbooks/recovery.md) | 唯一恢复手册，含写前快照/EFI 核验、`OC-GOLDEN` 边界与 KMS 特批恢复 |
| [docs/quality.md](quality.md) | 成熟度等级、场景验证矩阵与文档/证据口径 |
| [docs/plans/handoff.md](plans/handoff.md) | 复杂任务与跨会话交接状态 |
| [docs/decisions/README.md](decisions/README.md) | 重大技术决策索引（ADR） |
| [workspace/README.md](../workspace/README.md) | 本机工作区编排、`Makefile` 与离线测试入口 |

## 操作技能

| 技能 | 适用场景 |
| --- | --- |
| [flmh-safe-deployment](../.agents/skills/flmh-safe-deployment/SKILL.md) | U 盘暂存、写前快照与备份核验、单层隔离部署与回退 |
| [flmh-hardware-validation](../.agents/skills/flmh-hardware-validation/SKILL.md) | 实机冷启动、显示、功耗、无线与音频等硬件验收 |

## 事实源与统一入口

| 路径 | 职责 |
| --- | --- |
| [platform/manifest.json](../platform/manifest.json) | 上游修订、补丁顺序、9 份正交切片、已登记构建器与 OpenCore 清单真源 |
| [platform/board/flmh_board_mtl.json](../platform/board/flmh_board_mtl.json) | 板级物理参数真源（C 视图在 `subsystems/display-kms/board/flmh_board_mtl.h`） |
| [platform/abi/tahoe-25G342.json](../platform/abi/tahoe-25G342.json) | macOS Tahoe `25G342` ABI 基线，仅校对导出内核 KPI 符号、IOKit 与 XeMTL 类名 |
| [efi/reference/OC/config.plist](../efi/reference/OC/config.plist) | SMBIOS 全零的脱敏 OpenCore 参考模板 |
| [platform/tools/check_invariants.py](../platform/tools/check_invariants.py) | 离线仓库门禁、plist 校验、AuxKC 与 NMTrust 漂移检查 |
| [flmh](../flmh) | 统一入口，覆盖 `check`、`docs`、`evidence`、`preflight`、`build`、`deploy`、`usb`、`golden` |

## 报告与归档

| 报告 | 主题 |
| --- | --- |
| [2026-12-14 原生体验与项目实现审查](../platform/reports/2026-12-14-native-macos-review.md) | 对照原生 macOS 语义的源码核查与整改清单 |
| [2026-12-10 CPU 0 rendezvous/NMI 排查](../platform/reports/2026-12-10-cpu0-rendezvous-panics.md) | CPU 0 失联 panic 排查记录与禁用工具说明（未结项） |
| [2026-12-08 KMS 迁移记录](../platform/reports/2026-12-08-kms-staging/README.md) | KMS 迁移归档，下辖 [Meteor Lake 与 OLED 审计](../platform/reports/2026-12-08-kms-staging/mtl-oled-audit.md) 与 [内核接口和 USB 审计](../platform/reports/2026-12-08-kms-staging/abi-and-usb-audit.md) |

## 子系统文档

| 子系统 | 文档 |
| --- | --- |
| EFI 与实验槽位 | [efi/README.md](../efi/README.md) |
| ACPI S0ix 实验表 | [subsystems/acpi/sources/s0ix/README.md](../subsystems/acpi/sources/s0ix/README.md) |
| 异构 CPU 频率与温控 | [subsystems/cpu-pm/hybridpm/README.md](../subsystems/cpu-pm/hybridpm/README.md) |
| 显示与 KMS 总览 | [subsystems/display-kms/README.md](../subsystems/display-kms/README.md) |
| 图形补丁切片、QoS 与 FOZ | [subsystems/display-kms/patches/README.md](../subsystems/display-kms/patches/README.md) |
| 显卡构建器与固件门禁 | [subsystems/display-kms/builders/README.md](../subsystems/display-kms/builders/README.md) |
| 电源与 S0ix 补丁 | [subsystems/power-s0ix/patch/README.md](../subsystems/power-s0ix/patch/README.md) |
| 音频与 DMIC 实验 | [subsystems/audio/README.md](../subsystems/audio/README.md) |
| 媒体与 VideoToolbox 契约 | [subsystems/media/README.md](../subsystems/media/README.md) |
| 安全、NMTrust 与 RidgeKey | [subsystems/security/README.md](../subsystems/security/README.md) |
| 无线 MLD 评估与 BTLEAdvFixup | [subsystems/wireless/docs/forbiddenitlwm-mtl-mld-blueprint.md](../subsystems/wireless/docs/forbiddenitlwm-mtl-mld-blueprint.md) |

其余未单设 README 的子系统源码与构建脚本位于各自 `subsystems/` 目录，具体代码实现与清单登记状态请直接核对源码和 [platform/manifest.json](../platform/manifest.json)。
