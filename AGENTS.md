# Agent Operational Charter — MateBook 14 2024 (`FLMH-XX-PCB` / White-Mac LTS)

动手前先读本文件与 [platform/architecture.md](platform/architecture.md)，文档地图见 [docs/index.md](docs/index.md)。

## 0. 最高技术原则

**我们应该坚持的是苹果原生系统的接口、语义、行为和体验，而不是坚持某个社区组件的实现。**

取舍先看目标原生行为与实机验收。现有 kext、补丁、脚本与版本锁定均可按需替换，Upstream-first 只是手段而非目标。所有方案须可验证、可回退并遵守下文安全与单变量要求，详见 [项目实现审查](platform/reports/2026-12-14-native-macos-review.md)。

## 1. 协作分工与授权

- **机主**负责确定目标与优先级，审批高风险操作，授权对外发布与改动实机，执行实机验收与手动重启。
- **Codex**仅作主控与独立审核，拆解任务、把关架构与红线、复核改动与证据。
- **Neon**在隔离分支或工作树做离线实现、研究、测试与 Git 协作。
- 离线研发、单测与文档同步可自主推进，已在原授权范围内的常规操作无需重复授权。重大决策（架构、核心驱动替换、安全边界或高风险实机）须列依据、替代方案、验收与回退并记入 [ADR](docs/decisions/README.md)，跨会话或复杂任务才记 [交接](docs/plans/handoff.md)。

## 2. 物理与安全红线

1. 严禁清空、格式化、覆盖或修改原厂 Windows 11 EFI（`disk0s1`、`EFI/Microsoft`），保留最小维护分区用于 BIOS/EC 更新。
2. 严禁自动执行 `reboot`、`shutdown -r`、自动重启、自动关机或任何无人值守复位。构建、暂存或部署说明完成后停下，由机主手动重启（`reboot`）。
3. `/System` 须 100% 保持 SSV 封存，绝不关闭也不得建议或要求关闭 SSV。OpenCore 保持 `WriteFlash=False`，内核与用户态运行时严禁自动写入 NVRAM，KMS `nvram` 恢复仅限机主特批手动救援，禁止任何普通路径或脚本调用，边界见 [docs/runbooks/recovery.md](docs/runbooks/recovery.md)。
4. `efi/reference/OC/config.plist` 的 SMBIOS 四项（`SystemSerialNumber`、`MLB`、`SystemUUID`、`ROM`）须归零。严禁提交个人路径、真实 MAC、令牌或密钥，外部 U 盘仅从本机 `OC_ESP` 只读继承，绝不回写仓库。
5. `CPU 0` NMI 失联根因查明且修复前，脚本与自动化禁用 `spindump`、`stackshot`、`fs_usage` 等 NMI 采样工具，见 [CPU 0 排查记录](platform/reports/2026-12-10-cpu0-rendezvous-panics.md)。

## 3. 写入、隔离与验证纪律

1. 所有内核实验（EFI、ACPI、APIC、`XeGfx.kext`、OpenCore quirk）须 USB-first，先在外部 U 盘冷启验证再同步内置 `OC_ESP`，拔盘即回内置稳态。
2. 坚持 single-variable 单变量验证，每次实机测试只变一个独立变量。
3. 内核级（所有内核实验、`OC_ESP`、`AuxKC`）与用户态（`XeMTLDriver`、`Mesa`）须分不同重启周期隔离，先推一层验收再推另一层。
4. 改 `/Library/Extensions`、`/Library/GPUBundles`、`/usr/local/xegfx`、`AuxKC` 或内置 `OC_ESP` 前，都须先建 `tmutil localsnapshot` 并核验新快照存在，严禁先写后补。
5. APFS 不覆盖 FAT32，改内置 `OC_ESP` 前须同时完成并核验 APFS 新快照与独立 EFI 备份，两项都要。
6. 未经机主批准，不得改写内置 `OC_ESP`、系统 `/Library` 或 `/usr/local/xegfx`，也不得将实验代码直拷入系统路径，应先暂存或干跑并列快照、备份、安装与回退步骤。

## 4. 工程纪律与回退保护

1. 不新增 `/tmp` 或 `.xemtl-*` 轮询文件哨兵，不新增只改 `sysctl` 或内核默认值的开机 `LaunchDaemon`。常量归口 `flmh_board_*` 或 `IOKitPersonalities`，跨层经 `IORegistry` 与 `IOKitPersonalities` 传递，上游坚持薄补丁按专题正交切片，不做跨专题叠补丁。
2. `xcode-select` 保持 `/Library/Developer/CommandLineTools`（CLT），避免 `/usr/bin/python3` 触发 Xcode 检查拖慢 40–55 秒，仅单条命令临时覆盖 `DEVELOPER_DIR`。
3. 维护内置 `OC_ESP` 的 `EFI/OC-GOLDEN/OpenCore.efi`，磁盘保留禁用态 `AMFIPass.kext`、`VoodooHDA_BL.kext`、`IntelBTPatcher.kext` 回退槽，边界见上文恢复手册。
4. 禁直推 `main`，经专题分支提 PR、过 CI 与离线门禁并由机主验收后 squash 合并，同步校准 `platform/tools/check_invariants.py` 与 [platform/manifest.json](platform/manifest.json)。

## 5. 共用入口

- 质量与工作区见 [docs/quality.md](docs/quality.md)、[workspace/README.md](workspace/README.md)。
- 技能见 [flmh-safe-deployment](.agents/skills/flmh-safe-deployment/SKILL.md)、[flmh-hardware-validation](.agents/skills/flmh-hardware-validation/SKILL.md)。
- 离线检查可按需选用 `./flmh check`（仓库门禁与 ABI）、`./flmh docs`（文档结构与链接）、`./flmh evidence`（只读参考基线清单 JSON）与 `./flmh preflight`（只读实验目录与备份预检）。
