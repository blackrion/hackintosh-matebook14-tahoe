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

## 3. 本机工具链注意点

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
