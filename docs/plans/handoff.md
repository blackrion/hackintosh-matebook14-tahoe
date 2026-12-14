# 跨会话与跨重启实验交接

本页用于衔接跨会话或跨重启的单变量实机验证，确保失败有停止线且公开记录不夹带私有日志或推测。配套见 [质量与验证矩阵](../quality.md)、[关键技术决策](../decisions/README.md) 与 [恢复手册](../runbooks/recovery.md)。

## 交接示例（`#33` 登录后桌面就绪测量）

- **版本基线** 公开基线 `main c0a2803`（macOS Tahoe `26.7.3` `25G342`），本轮涉及 [desktop-ready-probe.sh](../../platform/tools/desktop-ready-probe.sh)、[desktop_ready.m](../../platform/tools/desktop_ready.m)、[smooth.sh](../../platform/tools/smooth.sh) 与 [sleep_evidence.py](../../platform/tools/sleep_evidence.py)，关联 [03 切片](../../subsystems/display-kms/patches/slices/03-boot-display-handoff.patch)。`./flmh evidence` 仅输出仓库参考配置与可选构建文件哈希，绝非系统运行数据，主机实际加载版本与系统构建号须在本机另行核验。
- **单一变量** 本轮只改动上述仓内测量工具与配套说明，不动 `XeGfx.kext`、`XeMTLDriver`、OpenCore、电源策略或 Bootguard 信号。移除 `/private/tmp/xemtl-ws-nowait` 留在后续独立重启周期。
- **已试与未知** `#33` 已改进探针测量方式，但不等于完成整机验收，工具变更均待本机实测，K4、图形 QoS 与深度睡眠维持原等级与 `待验证`。探针测得的是辅助功能（AX）控件就绪，不等同于屏幕实际呈现，不能由探针自动断言 K4 交接通过。
- **可复现反例** 遇到辅助功能权限不足时，探针不弹窗申请权限而直接停止，不得将无权限、错页、空操作或超时记作通过。运行 `bash platform/tools/smooth.sh report` 须同时核对 `p95` 与有效样本数，且静止桌面与连续动画分开采样，样本不足或静止画面不代表流畅。`#27` 仅通过 `pmset -g log | python3 platform/tools/sleep_evidence.py` 在本地读日志统计区间掉电，不能证明 `PC10`、`SLP_S0`、开盖可用或长睡稳定。
- **下一个实验** 驱动与电源策略保持不变，由机主先跑 `bash platform/tools/desktop-ready-probe.sh --dry-run` 核对基线信息与探针行为。登录首开实测用 `bash platform/tools/desktop-ready-probe.sh --no-quit --warm-switches 0`，默认模式未加 `--no-quit` 时会退出系统设置，加 `--no-quit` 则保留已开的系统设置。在相同显示模式与启动条件下由机主手动冷启至少 3 次，分别观察并记录桌面出现、Dock 与 Finder 首次可操作、设置页控件首次响应与首次滚动，热切换另行单独测试。另在静止与连续动画两种场景下分别运行 `bash platform/tools/smooth.sh report` 记录 `p95` 与有效样本。
- **失败停止与回退** 若辅助功能权限不足、页面不匹配或探针异常，直接停止记录反例，仓内工具异常直接 `git revert`。严禁为跑通测量改写系统配置、开启自动重启或改动 `disablesleep=1` 策略。后续若改造 Bootguard 信号，触发 90 秒回退或误杀 WindowServer 立即停止，按 [恢复手册](../runbooks/recovery.md) 核对 `/Library/XeGfxTrial/boot-stage.log` 并回退。
- **跨重启前后核对** 重启前固定显示模式（如 `1536×1024@120Hz`），运行 `./flmh docs` 与 `./flmh evidence` 记录仓库基线，并单独核验本机系统构建号与已加载驱动版本。每次由机主手动重启登录后先核对 WindowServer 与 Bootguard 日志，再按冷启与热切换拆分流程采集数据，`CPU 0` NMI 根因未解前继续禁用 stackshot 类工具。
- **证据脱敏** 探针与 `pmset -g log` 原始日志均留在本地（如 `~/Library/Logs/flmh-kpi/`）且绝不公开。公开回写仅保留脱敏后的指标、有效样本数、版本号与结论，剔除绝对路径、三码、`ROM` 与 MAC 地址。

## 轻量交接模板

```markdown
## 实验名称（关联 Issue 编号）

- **版本基线** 仓库 commit、`./flmh evidence` 摘要（仅仓库参考配置与可选构建哈希），以及另行核验的主机系统构建号与加载驱动版本
- **单一变量** 本次仅改动的层（工具脚本 / 内核与引导 / 用户态图形三选一）及文件
- **已试与未知** 已核实的源码或实测结论，以及当前缺资料项（`M0`）与状态分类
- **可复现反例** 明确失败判据，排除假成功与不可观测误判
- **下一个实验** 最小可执行验证步骤与预期可观察输出
- **失败停止与回退** 触发即停的条件，以及 U 盘拔盘、APFS 快照或独立 EFI 备份回退路径
- **跨重启前后核对** 重启前记录项与机主手动重启后必须复核的状态项
- **证据脱敏** 原始日志留在本机不公开，公开摘要剔除个人路径、三码与硬件标识
```
