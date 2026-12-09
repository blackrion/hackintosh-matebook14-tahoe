# FLMH-XX-PCB S0ix 实验性 ACPI 表（仅限独立 U 盘测试）

本目录保存按华为 MateBook 14 2024（`FLMH-XX-PCB`）原厂 [DSDT.aml](../../out/dump/DSDT.aml) 与实时 `IOACPIPlane` 精确核对后的 S0ix ACPI 源码。**不放入日常 `efi_reference/OC/config.plist`**，在 KMS 显示唤醒与 DarkWake 门禁实机闭环前，日常系统继续保持 `pmset sleep 0 disablesleep 1`。

## 实机核对结果（2026-12-09）

- `PEPD`（`PNP0D80`）：`\_SB.PEPD`（原生存在，无需 `SSDT-PEPFWD`）
- `HWEC`（`PNP0C09`）：`\_SB.PC00.LPCB.HWEC`，`_GPE = 0x6E`
- `LID`（`PNP0C0D`）：`\_SB.PC00.LPCB.HWEC.LID`（无原厂 `_PRW`）
- `PWRB`（`PNP0C0C`）：`\_SB.PC00.LPCB.HWEC.PWRB`（无原厂 `_PRW`）
- 电池读写：`acpi/custom/SSDT-BAT0.dsl` 已重构为原生 8-bit `NoLock` 拆字节读写（不再依赖 `ECEnabler.kext`），且本机实测无 `AE_NO_MEMORY` 风暴，无需侵入性重命名 `_QA*`/`BPNT`。

## 单变量 U 盘验证顺序

1. **前置**：将可启动的 `OC_ESP` 复制到独立 FAT32 U 盘，用新编 `SSDT-BAT0.aml` 确认禁用 `ECEnabler.kext` 后电池/AC/合盖状态 100% 正常。
2. **步骤 1（仅换 CPUID）**：将 U 盘 `config.plist` 的 `Cpuid1Data` 从 Comet Lake（`0x000A0655`）换为 Ice Lake（`0x000706E5`，Base64 `5QYHAAAAAAAAAAAAAAAAAA==`），验证系统启动与 `PC10` 驻留。
3. **步骤 2（加载 `S0ixStandby`）**：在 U 盘启用 `SSDT-DEEPIDLE.aml` + `S0ixStandby.kext`（`>= 0.6.29`，置于 `Lilu.kext` 之后）+ `-s0ixpwrbtnwake`，先跑 `check-deepidle.sh` / `s0ix-status.sh`。
4. **步骤 3（按需补齐开盖/电源键唤醒）**：仅在合盖或电源键无法唤醒时，依次在 U 盘单变量加入 `SSDT-LID-PRW0.aml`（必要时再加 `SSDT-PWRB-PRW0.aml`），并在 KMS 端补齐 DarkWake 门禁（防重复 `WillSleep` 与 D3 MMIO 误触）后再做纯电池短睡/过夜测试。
