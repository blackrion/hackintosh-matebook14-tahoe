# FLMH-XX-PCB S0ix 实验性 ACPI 表（仅限独立 U 盘测试）

本目录保存按华为 MateBook 14 2024（`FLMH-XX-PCB`）原厂 [DSDT.aml](../../out/dump/DSDT.aml) 与实时 `IOACPIPlane` 精确核对后的 S0ix ACPI 源码。**不放入日常 `efi_reference/OC/config.plist`**，在 KMS 显示唤醒与完整 S0ix 实机闭环前，日常系统继续保持 `pmset sleep 0 disablesleep 1`。

## 实机核对结果（2026-12-09）

- **CPUID 仿冒**：现网与 `efi_reference/OC/config.plist` **已启用 Ice Lake `0x000706E5`**（`Cpuid1Data = 5QYHAAAAAAAAAAAAAAAAAA==`，实机 `machdep.cpu.model=126 stepping=5`），无需再切 Comet Lake。
- **Wi-Fi CNVi 电源**：现网使用 `AirportItlwm-Tahoe.kext`（`S0ixStandby v0.6.28 FINDINGS §16` 确认 `AirportItlwm` 睡前会停掉网卡固件，不卡 `SLP_S0`）。
- **板载硬件简化优势**：本机无独显、无板载 I219-V 有线网卡、无物理 SD 读卡器；`I2C0`（`8086:7E78`）已合入 LPSS D3 PM 补丁。
- **ACPI 真实路径**：
  - `PEPD`（`PNP0D80`）：`\_SB.PEPD`（原生存在，无需 `SSDT-PEPFWD`）
  - `HWEC`（`PNP0C09`）：`\_SB.PC00.LPCB.HWEC`，`_GPE = 0x6E`
  - `LID`（`PNP0C0D`）：`\_SB.PC00.LPCB.HWEC.LID`（无原厂 `_PRW`）
  - `PWRB`（`PNP0C0C`）：`\_SB.PC00.LPCB.HWEC.PWRB`（无原厂 `_PRW`）
- **无 `ECEnabler` 电池热补丁**：`acpi/custom/SSDT-BAT0.dsl` 已重构为原生 8-bit `NoLock` 拆字节读写，本机实测无 `AE_NO_MEMORY` 风暴。

## 单变量 U 盘生成与验证（推荐用自动化工具）

使用仓库内置的防误写工具 `macos/stage-s0ix-usb.sh`（严禁写内置 `OC_ESP` 和 `disk0s1`）分三阶段生成并通过 `ocvalidate` 校验的 U 盘 EFI：

```bash
# 阶段 1：仅验证无 ECEnabler + 8-bit NoLock SSDT-BAT0
bash macos/macos-dev.sh stage-s0ix-usb --stage 1 --out /Volumes/<USB_EFI>

# 阶段 2：加入 flmh-exact/SSDT-DEEPIDLE + S0ixStandby v0.6.29 + -s0ixpwrbtnwake
bash macos/macos-dev.sh stage-s0ix-usb --stage 2 --out /Volumes/<USB_EFI>

# 阶段 3：按需加入 flmh-exact/SSDT-LID-PRW0 + SSDT-PWRB-PRW0（仅在开盖/电源键无法唤醒时）
bash macos/macos-dev.sh stage-s0ix-usb --stage 3 --out /Volumes/<USB_EFI>
```

进入 U 盘引导系统后依次运行（工具已随脚本拷贝至 U 盘 `S0ixTools/`）：
1. `./s0ix-status.sh`（确认 `S0ixStandby v0.6.29`、`IOPMDeepIdleSupported = Yes`、`Lid device` / `Power button device`）；
2. 仅在确认状态正常且知晓当前 KMS `XeGfx 0.0.44` 尚未合入上游 i915 display suspend/resume 补丁的前提下，用 `sudo pmset -a disablesleep 0 && ./s0ix-test.sh` 做受控短睡探测；
3. 若开盖/电源键未唤醒，运行 `./wake-ssdt-gen.sh` 核验 EC GPE `0x6E` 锁存状态。
4. 拔掉 U 盘重启即 100% 退回内置稳定基线（切回后执行 `sudo pmset -a sleep 0 disablesleep 1`）。
