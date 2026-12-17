# 工程协作、补丁规范与门禁校验

本页承接 [AGENTS.md](../AGENTS.md) 的工程执行细则，说明 PR 协作、零胶水补丁纪律与离线校验标准。系统边界见 [platform/architecture.md](../platform/architecture.md)，写盘与回滚见 [docs/runbooks/recovery.md](runbooks/recovery.md)，场景验证状态见 [docs/quality.md](quality.md)。

## 1. 协作与发布节奏

- **禁止直推 `main`**。所有变更走主题分支 → PR → GitHub Actions CI；CI 绿灯后自动 squash merge，失败则修复并重跑直到变绿。
- **实机验证与 PR 合并解耦**。CI 守离线正确性，实机上机验证按 [recovery.md](runbooks/recovery.md) 的风险分级独立把关；汇报时必须严格区分「离线已验证」与「待本机重启/实测」。
- **上游优先但以原生体验为尺**。上游树保持干净，可复现地打补丁；当原生 macOS 语义需要定制实现时，允许以清晰边界替换。
- **小步收敛**。单个 PR 聚焦 1–3 项关联修复；审校聚焦真实 P0/P1 缺陷，P2 建议项列出但不阻断交付。
- **阻塞处理**。遇阻先尝试权限内其他可行方案并完成不受影响的部分；若需改变预期结果则先请示机主。

## 2. 零胶水与薄挂钩（Zero-Glue & Thin-Hook）

1. **禁止新增轮询哨兵与胶水守护**：不要新增 `/tmp` 或 `.xemtl-*` 轮询哨兵文件，也不要为覆盖 `sysctl`/内核默认值新增开机 `LaunchDaemon`。
2. **板级常量就地归口**：平台调优参数与板级特例放进对应子系统的源码或配置（`flmh_board_*`、`IOKitPersonalities`），不散落在 shell 包装脚本里。
3. **跨层状态走原生接口**：驱动与合成器之间优先通过 `IORegistry` 属性或 `IOKitPersonalities` 传态，不用临时文件当信号量。
4. **上游补丁薄挂钩与正交切片**：把 `FLMH-XX-PCB` 板级逻辑隔离在独立 `flmh_board_*` 文件，按主题维护正交切片（见 [图形补丁切片说明](../subsystems/display-kms/patches/README.md)），不在无关主题上层层叠补丁。
5. **真实源码出补丁**：永远在已检出的真实上游源码树修改后用 `git diff` 重新生成 `.patch`，绝不手改 hunk 头或行号。

## 3. 按问题选择工具

先用 `git status --short` 确认已有改动，核对 [manifest](../platform/manifest.json) 锁定的上游版本与实际补丁顺序。有索引时先用 CodeGraph 查调用链，再用 clangd 核对当前构建的定义和引用。下表按需选用，无需安装全部工具。

| 问题 | 先查什么 | 如何验证修复 |
| --- | --- | --- |
| Mesa 或 libdrm 构建失败 | 从首条失败命令核对 Meson 配置、Ninja 编译参数和依赖版本。使用 CMake 的依赖另查其配置日志 | 重新构建原失败目标，确认产物和目标架构 |
| Metal 着色器、黑屏或溢色 | 用 Metal Toolchain 编译原着色器，用 `spirv-val` 和 `spirv-dis` 检查翻译结果。怀疑同步问题时确认目标进程实际加载 Vulkan 校验层 | 对相同输入做像素读回，复测原应用场景。计时前撤掉校验层 |
| 滚动、动画或拖动卡顿 | 用 `bash platform/tools/smooth.sh` 查看帧间隔，结合驱动帧号区分排队、提交、显示锁存与完成 | 重复同一操作，按[质量矩阵](quality.md)比较长帧和可见异常 |
| 内核或框架行为差异 | 用 `dwarfdump --uuid` 核对 KDK 与运行内核，目标 kext 单独匹配 dSYM。用 LLDB 离线查布局，必要时用 ipsw、Ghidra 辅助分析接口 | 用同一输入验证返回值、事件顺序和异常分支，标明尚未实测的推断 |
| 设备挂载或引导配置 | 用 `ioreg` 和 `gfxutil` 核对设备树与 PCI 路径，在隔离目录用 `iasl` 编译 ACPI 表 | 用匹配 OpenCore 版本的 `ocvalidate` 检查参考配置，另行记录实际启动和挂载结果 |

个人脚本、Agent 技能和钩子留在仓库外或本地忽略目录。公开复现步骤用仓库相对路径和通用命令，提交前检查新增行与附件，去除个人路径、设备标识和未脱敏日志。

- 系统默认 `xcode-select` 必须保持在 `/Library/Developer/CommandLineTools`，切到完整 `Xcode.app` 会导致开机 `m4a2-bootguard` 额外延迟 40–55 秒。
- 单条构建命令确实需要完整 Xcode 时，仅对该命令传 `DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer`。

## 4. 测试与门禁口径

- 提交 PR 前运行：
  - `python3 platform/tools/check_invariants.py repo .`（校验隐私清零、LF 换行、脚本禁用项、路径越界、manifest 补丁/构建器存在性与 plist 不变量）
  - `./flmh check`（串联不变量、构建器离线检查与 Tahoe ABI）与 `./flmh docs`（文档相对链接）
  - `python3 platform/tools/run-tests.py`（全量离线单测）
- 涉及上游补丁切片时，同步跑 `python3 platform/tools/upstream_canary.py --strict` 验证干净应用。
- **禁止伪测试**：绝不写脱离生产代码的独立 mock C 假测试，也不要对 `.patch` 文件写脆弱的空白/注释正则来凑覆盖率；单测须从真实源码/真实补丁切片提取或直接编译运行真实路径。
- 回归必修并重跑受影响的检查；绝不削弱或跳过测试凑绿灯。
