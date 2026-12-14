---
name: flmh-safe-deployment
description: 在规划或审阅 FLMH-XX-PCB 的 EFI、ACPI、驱动、Metal 插件、/Library 与 AuxKC 部署方案时触发，用于核对分层隔离、写前保护、U 盘实验与回滚链路。
---

## 触发场景

- 准备更新 `OC_ESP`、ACPI 表、kext、`AuxKC`、`/Library/GPUBundles` 或 `/usr/local/xegfx`
- 准备制作外部实验 U 盘或核对 `OC-GOLDEN` 救援切换流程

## 核心红线与核对

- **SSV 封存边界** `/System` 始终保持 100% SSV 封存，绝不称向系统卷部署，也不建议解除 SSV。系统侧安装仅针对数据卷 `/Library`、`/usr/local/xegfx` 与 `AuxKC`。
- **单层隔离** 同一轮重启只允许内核与引导层（EFI/ACPI/kext/AuxKC）或用户态层（XeMTLDriver/Mesa/FOZ）二选一，绝不混装。
- **验证先于写入** 修改 `/Library`、`/usr/local/xegfx` 或 `AuxKC` 前，须先建快照并用 `tmutil listlocalsnapshots /` 核验新快照落地。写入内置 FAT32 `OC_ESP` 前，必须同时完成并核验 APFS 新快照与独立 EFI 备份两项并确认备份可读，两者缺一不可且互不替代，原厂 Windows 11 的 `disk0s1` 与 `EFI/Microsoft` 绝不触碰。
- **只读预检边界** 部署前可运行只读 `./flmh preflight --target DIR [--backup DIR]`，它仅检查 EFI 文件结构及可选 `seal-golden.sh` 生成的 `SHA256SUMS` 备份，不等于 APFS 快照已核验、不证明目标可引导，也不代表允许安装。
- **U 盘基底与救援限制** 空白 U 盘须基于完整可引导基底叠加目标槽并通过 `ocvalidate`，真实三码仅由机主在本地介质只读继承。`OC-GOLDEN` 仅解决引导故障，无法恢复数据卷 `/Library` 或 `AuxKC`，且尚待实机 `Option` 冷启验收。
- **授权与重启归属** 先运行 `./flmh check`、`./flmh docs` 与 `--dry-run`，`./flmh evidence` 仅提供仓库参考配置与可选构建文件哈希，主机运行状态须另行核验。所有实机写入必须先获机主明确授权并交付分步清单与回滚方案，严禁擅自写盘，且任何重启只能由机主手动执行。

## 配套文档

- [恢复手册](../../../docs/runbooks/recovery.md)
- [质量与验证矩阵](../../../docs/quality.md)
- [关键技术决策](../../../docs/decisions/README.md)
- [实验交接](../../../docs/plans/handoff.md)
