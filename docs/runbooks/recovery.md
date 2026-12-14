# 故障恢复与写前保护手册

本文是本仓库唯一的写前核验、受控写盘与故障恢复手册，覆盖 APFS 快照、独立 EFI 备份、`OC-GOLDEN` 边界及 `m4a2-bootguard` KMS 人工特批恢复。所有写盘与恢复操作均须机主明确授权并由机主手动重启，红线见 [AGENTS.md](../../AGENTS.md) 与 [flmh-safe-deployment](../../.agents/skills/flmh-safe-deployment/SKILL.md)。

## 1. 现状与目标边界

以下区分当前工具已实现能力与目标状态，不把计划当成现有自动保护，源码依据见 [项目实现审查](../../platform/reports/2026-12-14-native-macos-review.md)。

| 保护项 | 当前已实现 | 目标状态（尚未全自动） |
| --- | --- | --- |
| APFS 本地快照 | `./flmh deploy` 拒绝混装内核与用户态、要求显式 `--yes`，写前调用快照命令但仅查退出码。`xemtl-swap.sh` 自身不建快照 | 在写盘工具内建写前快照与前后增量核验，未核验通过则中止写入 |
| 内置 `OC_ESP` 独立 EFI 备份 | 工作区 `seal-golden.sh` 与人工流程支持备份到本机 `firmware/` 或独立介质，`./flmh usb` 与 `./flmh golden` 拒绝写入 `/Volumes/OC_ESP` | 修改内置 `OC_ESP` 前自动核验 APFS 新快照与独立 FAT32 EFI 备份，缺一则阻断 |
| `OC-GOLDEN` 救援入口 | `./flmh golden stage\|seal\|verify\|picker` 可在外部目录生成并核验 `EFI/OC-GOLDEN` 的 `SHA256SUMS` | 内置 `OC_ESP` 实际落盘并经实机冷启验证可用后，才将其作为可选救援项 |
| 用户态 GPU 插件回退 | `subsystems/graphics-metal/xemtl-swap.sh` 在 `/Library/GPUBundles/.xemtl-backup` 留存最近 3 份旧二进制并同步 `NMTrust`，支持 `rollback` | 配合写前核验的 APFS 快照形成双层回退 |
| 开机显示兜底 | `m4a2-bootguard` 在开机后 90 秒稳定观察窗口内异常时尝试退回 `XeGfxIntelFB`，正常关机写 `shutdown=clean` | 用更准确的状态信号降低误触发概率 |

**实验隔离与 USB-first 硬约束**，严禁把实验槽（`efi/slots/lab-*.json`）、未验证补丁、`subsystems/*/dist/` 临时产物或调试文件直接复制到内置 `OC_ESP`、`/Library/Extensions`、`/Library/GPUBundles` 或 `/usr/local/xegfx`。所有内核实验须先在可启动外部 U 盘完成冷启动单变量实测，离线的暂存目录检查绝不能替代可启动 U 盘实机验证。内核层与用户态层必须在不同的重启周期隔离变更。

## 2. 写前必做核验与只读工具

以下核验在未实现全自动保护前，均须机主在写盘前手工执行并确认通过。

### 2.1 只读检查入口边界

仓库新增三项只读命令用于辅助核对，但各有清晰边界，切勿高估其证明力。

- `./flmh docs` 仅检查仓库文档结构与相对链接。
- `./flmh evidence`（可选 `--artifact` 指定单个本地文件）仅输出仓库参考配置与可选本地文件的哈希，不证明当前实机正在加载的版本。
- `./flmh preflight`（须传 `--target` 指定实验目录，可选 `--backup` 指定备份目录）仅只读检查实验目录的 EFI 文件布局，以及可选 `seal-golden.sh` 备份里的 EFI 与其自身 `SHA256SUMS` 哈希是否一致，不核验 APFS 快照，也不证明备份物理独立、备份即为当前运行状态、目标可启动或已获得写入授权。

### 2.2 APFS 快照核验（改系统路径或内置 `OC_ESP` 前均必做）

改动 `/Library/Extensions`、`/Library/GPUBundles`、`/usr/local/xegfx`、`AuxKC` 或内置 `OC_ESP` 前，都必须先生成并核验 APFS 本地快照，严禁先写盘后补快照。手工建快照时不带多余参数，通过对比前后两次列表的增量确认新快照落地，不要仅凭输出最后一行判断。

```sh
tmutil listlocalsnapshots /
tmutil localsnapshot
tmutil listlocalsnapshots /
```

只有确认第二次列表相比第一次明确多出了刚刚生成的快照条目，才可继续后续写盘操作。

### 2.3 独立 EFI 备份核验（改内置 `OC_ESP` 前须与 APFS 快照同时完成）

`OC_ESP` 是 FAT32 分区，不受 APFS 快照保护。改动内置 `OC_ESP` 前，除完成并核验上节的 APFS 新快照外，还必须另做并核验独立 EFI 备份，两项缺一不可。

可将当前可启动 `EFI` 完整备份至工作区本机 `firmware/`（如使用 `seal-golden.sh`，绝不提交进 Git）或独立外部介质，并用 `./flmh preflight --target /tmp/flmh-example-usb --backup /path/to/efi-backup`（替换为实际实验目录与备份目录）及实查确认备份里的 `EFI/OC/OpenCore.efi` 与 `EFI/OC/config.plist` 完整可读。全过程严禁触碰原厂 Windows 11 分区 `disk0s1` 与 `EFI/Microsoft`。

### 2.4 `OC-GOLDEN` 救援槽核验

在外部目标卷或暂存卷生成救援槽后，可执行以下命令核对 `OpenCore.efi`、`OC/config.plist` 与 `SHA256SUMS`。

```sh
./flmh golden verify --target /Volumes/LAB
```

`OC-GOLDEN` 仅在目标磁盘已真实存在且经实机开机按 `Option` 选中并实测可用时，才算可选救援入口，离线的哈希校验不代表能够实际引导。

## 3. 受控写盘与故障恢复步骤

任何写盘或恢复操作完成后均由机主手动重启，严禁自动执行 `reboot`、`shutdown -r` 或自动关机。以下恢复操作均以写前快照和备份有效为前提，不能保证在任意损坏场景下必然成功。

- **外部 U 盘实验无法启动或异常**，系统仍可响应时正常关机（仅在整机完全无响应时才考虑硬关机），拔掉实验 U 盘后从内置 `OC_ESP` 启动回到内置稳态基线。
- **用户态 `XeMTLDriver` 受控安装**，完成上节 APFS 快照增量核验并经机主明确授权后，将 `/path/to/XeMTLDriver` 替换为实际构建产物路径再执行单条安装命令，完成后手动重启。
  ```sh
  sudo bash subsystems/graphics-metal/xemtl-swap.sh install /path/to/XeMTLDriver
  ```
- **用户态 `XeMTLDriver` 独立回退**，仅在需要退回上一版并同步 `NMTrust` 时单独执行下方命令，切勿与安装命令连续运行，完成后手动重启。
  ```sh
  sudo bash subsystems/graphics-metal/xemtl-swap.sh rollback
  ```
  若写入后系统出现异常，或 `AuxKC` 与 `/Library/GPUBundles` 同时受损，尝试从写前核验过的 APFS 本地快照恢复相应的数据卷内容（`/Library/GPUBundles`、`/Library/Extensions`、`/usr/local/xegfx`）与信任配置，`/System` 始终保持 SSV 封存。
- **`AuxKC` 或 `NMTrust` 信任漂移**，先用只读命令 `python3 platform/tools/check_invariants.py auxkc` 与 `python3 platform/tools/check_invariants.py nmtrust-drift` 定位缺口，经机主确认并完成写前快照核验后，再运行 `sudo bash subsystems/security/nmtrust-sync.sh` 重建 `NMTrustList.kext` 并刷新 `AuxKC`，完成后手动重启。禁止默认启用 `AMFIPass.kext`，其禁用槽仅保留在磁盘作极少数应急排查备选且须机主另行批准。
- **内置 `OC_ESP` 引导失败**，开机按住 `Option` 选择已知可启动的外部救援 U 盘（或在内置 `OC-GOLDEN` 已存在且曾实测可用时选它）进入系统，用写前核验过的独立 EFI 备份尝试恢复内置 `OC_ESP/EFI/OC`。写回前可用 `sudo bash platform/tools/macos-dev.sh verify-esp` 复核。
- **开机保护脚本延迟 40–55 秒**，检查 `xcode-select -p` 是否被切到完整 `Xcode.app`。须保持系统 `xcode-select` 指向 `/Library/Developer/CommandLineTools`，需要完整 Xcode 时仅对单条命令临时传 `DEVELOPER_DIR`。

## 4. KMS 人工恢复流程（仅限机主手工特批）

`m4a2-bootguard` 日志位于 `/Library/XeGfxTrial/boot-stage.log`。其中的 90 秒是开机后的稳定观察窗口，不等于首帧时限，触发自动退回 `XeGfxIntelFB` 属于兜底保护，并不保证必然进入桌面。

**严格隔离条件**，下方 `nvram` 重置命令是运行时零 NVRAM 写入红线的唯一受控例外，**仅限机主手工特批**，不得附带或要求任何授权以外的改动，且必须同时满足以下全部前提。

1. 已检查 `/Library/XeGfxTrial/boot-stage.log` 与内核日志，排除了真实的 KMS 驱动崩溃、固件缺失或硬件故障。
2. 已确认本次回退属于 `m4a2-bootguard` 误触发（如非显卡原因引起的关机中断或观察窗口误判）。
3. 严禁在正常运行期间、任何仓库脚本、部署流程或自动化任务中调用该命令。

确认满足全部前提后，仅由机主手工执行以下单条命令重新武装 KMS 接管标记，随后手动重启。

```sh
sudo nvram xegfx-disp-phase=%02%00%00%00 xegfx-disp-trial=%01%00%00%00 xegfx-disp-starts=%00%00%00%00 xegfx-disp-fail=%00%00%00%00
```

若重启后再次回退到 `XeGfxIntelFB`，停止重试该命令，转入可启动外部 U 盘单变量排查。严禁将本机原始日志直接贴入公共交接文件 [docs/plans/handoff.md](../plans/handoff.md)，仅可在脱敏去除个人路径、序列号、MAC 地址与主机标识后记录排查结论。
