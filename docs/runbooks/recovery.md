# 故障恢复、风险分级部署与写前保护手册

本文是本仓库唯一的写前核验、风险分级部署、受控写盘与故障恢复手册，覆盖风险分级策略、APFS 快照、独立 EFI 备份、`OC-GOLDEN` 边界及 `m4a2-bootguard` KMS 人工特批恢复。所有写盘均以机主授权为前提，重启永远由机主手动执行，红线见 [AGENTS.md](../../AGENTS.md)。

## 0. 风险分级部署策略

部署不再一刀切要求所有改动都「一次重启仅换一层」，而是按爆炸半径与可恢复性分两级执行：

| 级别 | 涉及范围 | 隔离与验证要求 | 回退兜底 |
| --- | --- | --- | --- |
| **Tier 1（高危：引导与核心内核）** | 内置 `OC_ESP`、OpenCore `config.plist`、ACPI（DSDT/SSDT/APIC）、启动关键驱动（如 `XeGfx.kext`）及高风险内核/quirk 实验 | **强制 USB-first** 单变量冷启验证；写内置 `OC_ESP` 前须同时核验 **APFS 新快照 + 独立 FAT32 EFI 备份**；**禁止与用户态混装在同一次重启**（`./flmh deploy` 针对 EFI 槽位继续硬拒混装） | 拔掉实验 U 盘即回内置稳态；内置 `OC_ESP` 保留 `EFI/OC-GOLDEN/OpenCore.efi` 与外部备份 |
| **Tier 2（中低危：图形栈与用户态迭代）** | 不动 `OC_ESP`，仅更新 `/Library/Extensions/XeGfxAccel.kext`、`/Library/GPUBundles/XeMTLDriver.bundle`、`/usr/local/xegfx`（Mesa / libdrm）等已过离线构建与单测的图形栈组件 | 写前**必须创建并增量核验 APFS 本地快照**；**允许在同一次重启内合装**，装完后统一执行一次 `nmtrust-sync.sh` 重编 `AuxKC` 并只读核验，然后手动重启 | 写前 APFS 快照 + `.xemtl-backup` / kext 备份 + `m4a2-bootguard` 90s 兜底；排错时看 `/tmp/xemtl.log` 与 panic 日志区分内核或用户态 |

- **精密 A/B 对比（可选）**：需要单独量化某一项改动（内核或用户态）对帧率/功耗的贡献时，可主动按单层分两次重启验收。
- **保留磁盘非 USB 救援件**：磁盘始终保留禁用态的 `AMFIPass.kext` 与 `VoodooHDA_BL.kext`（仅作应急备选，默认禁用），保留内置 `OC_ESP` 的 `EFI/OC-GOLDEN/OpenCore.efi`；隐藏引导菜单（`ShowPicker=False`，按住 `Option` 进 Windows 11 或 `OC-GOLDEN`）须在日常长期稳定验证并获机主明确批准后才可启用。

## 1. 现状与目标边界

以下区分当前工具已实现能力与目标状态，不把计划当成现有自动保护。

| 保护项 | 当前已实现 | 目标状态（尚未全自动） |
| --- | --- | --- |
| APFS 本地快照 | `./flmh deploy` 拒绝 EFI 槽位混装内核与用户态、要求显式 `--yes`，写前调用快照命令并核验前后快照列表新增条目；`xemtl-swap.sh` 亦在 `install` / `rollback` 写盘前自动创建并增量核验 APFS 本地快照 | 所有写盘路径统一内建写前快照增量核验 |
| 内置 `OC_ESP` 独立 EFI 备份 | 手工备份到独立介质，`./flmh usb` 拒绝写入 `/Volumes/OC_ESP` | 修改内置 `OC_ESP` 前自动核验 APFS 新快照与独立 FAT32 EFI 备份，缺一则阻断 |
| `OC-GOLDEN` 救援入口 | 在外部介质核对救援副本与已知可启动版本的哈希 | 内置 `OC_ESP` 实际落盘并经实机冷启验证可用后，才将其作为可选救援项 |
| 用户态 GPU 插件回退 | `subsystems/graphics-metal/xemtl-swap.sh` 在 `/Library/GPUBundles/.xemtl-backup` 留存最近 3 份旧二进制并同步 `NMTrust`，支持 `rollback` | 配合写前核验的 APFS 快照形成双层回退 |
| 开机显示兜底 | `m4a2-bootguard` 在开机后 90 秒稳定观察窗口内异常时尝试退回 `XeGfxIntelFB`，正常关机写 `shutdown=clean` | 用更准确的状态信号降低误触发概率 |

**Tier 1 实验隔离与 USB-first 硬约束**：严禁把实验槽（`efi/slots/lab-*.json`）、未验证补丁、`subsystems/*/dist/` 临时产物或调试文件直接复制到内置 `OC_ESP`。所有 EFI/ACPI 与启动关键驱动实验须先在可启动外部 U 盘完成冷启动单变量实测，离线的暂存目录检查绝不能替代可启动 U 盘实机验证。

## 2. 写前必做核验与只读工具

以下核验在未实现全自动保护前，均须机主在写盘前手工执行并确认通过。

### 2.1 只读检查入口边界

`./flmh docs` 仅检查文档链接。启动能力、备份独立性和快照都需要另行核验。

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

把当前可启动的 `EFI` 完整复制到独立介质，逐文件比对源和备份的 SHA-256，确认 `EFI/OC/OpenCore.efi`、`EFI/OC/config.plist` 完整可读。备份含机器标识，严禁提交。全过程严禁触碰原厂 Windows 11 分区 `disk0s1` 与 `EFI/Microsoft`。

### 2.4 `OC-GOLDEN` 救援槽核验

在外部目标卷核对救援槽的 `OpenCore.efi`、`config.plist` 与已验证备份的 SHA-256。

`OC-GOLDEN` 仅在目标磁盘已真实存在且经实机开机按 `Option` 选中并实测可用时，才算可选救援入口，离线的哈希校验不代表能够实际引导。

## 3. 受控写盘与故障恢复步骤

任何写盘或恢复操作完成后均由机主手动重启，严禁自动执行 `reboot`、`shutdown -r` 或自动关机。以下恢复操作均以写前快照和备份有效为前提，不能保证在任意损坏场景下必然成功。

- **外部 U 盘实验无法启动或异常**，系统仍可响应时正常关机（仅在整机完全无响应时才考虑硬关机），拔掉实验 U 盘后从内置 `OC_ESP` 启动回到内置稳态基线。
- **用户态 `XeMTLDriver` 单独替换（Tier 2）**，完成上节 APFS 快照增量核验后，将 `/path/to/XeMTLDriver` 替换为实际构建产物路径再执行单条安装命令（在实时 `NMTrust` 主机上必须跑完无代码 `NMTrustList.kext` CDHash 同步，`XEMTL_SWAP_NO_SYNC=1` 仅限离线测试），完成后立即手动重启：
  ```sh
  sudo bash subsystems/graphics-metal/xemtl-swap.sh install /path/to/XeMTLDriver
  ```
- **XeMTL 与 ANV 配对更新**。仅用于已审校、已通过门禁、与当前 libdrm 一起在本机验证过的候选。准备独立的 `KIT` 目录，放入 `XeMTLDriver`、`xemtl/libvulkan_intel.dylib`、验证时配套的 `xemtl/libdrm.2.dylib` 和 `XeMTLDriver.anv.sha256.json`。回执是三个相对文件名到小写 SHA-256 的 JSON 字典，应在验证时固定。安装前独立核验来源和回执，避免把本地文件自报的哈希当作来源证明。只在准备好手动重启时操作。
  ```sh
  sudo bash subsystems/graphics-metal/xemtl-swap.sh install "$KIT/XeMTLDriver" --anv
  ```
  脚本要求已安装的 libdrm 与验证版本相同，只交换 ANV 和插件，在两项都核对后同步一次信任。每个文件或目录单独交换，不能保证运行中的进程同时切换，避免期间启动新应用。配对回执与 `--anv` 必须同时出现。新 ANV 可能改变管线缓存标识，保留旧缓存供回退，禁止改标识冒用旧缓存。按下方 `rollback` 命令用支持配对备份的脚本恢复最近一组。若 libdrm 已变化，先核查匹配的备份与快照，切勿强行覆盖。若 Preboot 复制或补偿同步失败，先保留暂存目录、恢复标记和快照；在磁盘文件、信任清单、AuxKC 及 Preboot 一致性恢复前不要重启。
- **图形栈同批部署（Tier 2，`XeGfxAccel.kext` + `XeMTLDriver`，不动 `OC_ESP`）**，当同一轮修复同时涉及图形加速 kext 与用户态插件且离线构建、单测全绿时：先完成 APFS 快照增量核验并备份现有 `/Library/Extensions/XeGfxAccel.kext`；将新 `XeGfxAccel.kext` 落盘到 `/Library/Extensions/`（保持 `root:wheel` 权限）并执行 `xemtl-swap.sh install <XeMTLDriver>`（其内部的 `nmtrust-sync.sh` 会一次性把新 kext 与新 `NMTrustList.kext` 编入 `AuxKC` 并同步 Preboot）；只读核验 `xemtl-swap.sh status` 与 kext 签名/哈希后，单次手动重启即可同时验收两层。若单换 `XeGfxAccel.kext` 而不换插件，备份落盘后运行 `sudo bash subsystems/security/nmtrust-sync.sh` 刷新 `AuxKC` 再重启。
- **用户态 `XeMTLDriver` 回退（含已配对的 ANV）**，仅在需要退回上一版并同步 `NMTrust` 时单独执行下方命令，切勿与安装命令连续运行，完成后手动重启。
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

若重启后再次回退到 `XeGfxIntelFB`，停止重试该命令，转入可启动外部 U 盘单变量排查。严禁将本机原始日志直接贴入公共文档，仅可在脱敏去除个人路径、序列号、MAC 地址与主机标识后记录排查结论。
