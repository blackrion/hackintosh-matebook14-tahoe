---
name: flmh-hardware-validation
description: 在评估 FLMH-XX-PCB 硬件子系统状态、设计单变量实机验收或撰写跨重启实验交接时触发，用于区分证据层级、防范假成功并校准 M0 到 M7 结论。
---

## 触发场景

- 给图形、CPU、S0ix、无线、音频、输入、外接或救援子系统定级与更新状态
- 设计单变量实机验收、审查探针脚本或编写跨重启交接记录

## 核心核对规则

- **等级与状态分离** `M0` 为无资料，`M1` 为设计或他机证据，`M2` 须有真实构建证据（静态检查与模拟不算），`M3` 为实机加载，`M4` 为功能通过，`M5` 至 `M7` 依次为原生语义、指标达标与长期稳定恢复。当前状态另列为 `历史通过待复测`、`待验证`、`已知失败`、`未支持` 或 `不适用`，已知失败不得当成未知，无硬件记为 `不适用`。
- **反例与探针约束** 源码存在、配置开启、窗口尺寸达标、固定 `sleep` 等待或 `media-gt-on` 标志都不等于实机通过，验收须同时列出可复现反例与不可观测分类。基线 `main c0a2803` 下的三个测量工具变更均待实机验证，不得据此抬升子系统等级。
- **测量工具边界** [desktop-ready-probe.sh](../../../platform/tools/desktop-ready-probe.sh) 与 [desktop_ready.m](../../../platform/tools/desktop_ready.m) 改进了 `#33` 测量但不等于整机验收，默认模式会退出系统设置，登录首开须用 `--no-quit --warm-switches 0` 并先跑 `--dry-run` 确认，遇到 AX 权限不足时直接非弹窗停止，且须区分 AX 控件就绪与屏幕呈现，不能由探针自动断言 K4，冷启至少 3 次同条件分项观察且与热切换分开。[smooth.sh](../../../platform/tools/smooth.sh) 的 `bash platform/tools/smooth.sh report` 须同时看 `p95` 与有效样本，静止与连续动画分开。[sleep_evidence.py](../../../platform/tools/sleep_evidence.py) 仅通过 `pmset -g log | python3 platform/tools/sleep_evidence.py` 在本地读日志统计 `#27` 区间掉电，不能证明 `PC10`、`SLP_S0`、开盖可用或稳定，也不改变电源策略。
- **单变量拆场** 每次实机实验只改一个变量，并分开验收 120 Hz 与 K4 交接、触控板与功能键、扬声器与耳机、USB-C 与 Sidecar、S0ix 驱动与深睡掉电、驱动信任与救援启动。`CPU 0` NMI 根因未解前禁用 `spindump` 等 stackshot 类工具。
- **基线核验与脱敏** `./flmh evidence` 仅输出仓库参考配置与可选构建文件哈希，绝非系统运行数据，主机实际加载版本与系统构建号须另行核验。原始日志留在本机不公开，公开摘要剔除绝对家目录、三码、`ROM` 与 MAC 地址，始终由机主本人执行实机验收与手动重启。

## 配套文档

- [质量与验证矩阵](../../../docs/quality.md)
- [实验交接](../../../docs/plans/handoff.md)
- [关键技术决策](../../../docs/decisions/README.md)
- [恢复手册](../../../docs/runbooks/recovery.md)
