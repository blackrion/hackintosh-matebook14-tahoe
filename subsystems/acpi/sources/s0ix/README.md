# FLMH-XX-PCB S0ix 实验性 ACPI 表（仅限独立 U 盘测试）

本目录保存按华为 MateBook 14 2024（`FLMH-XX-PCB`）原厂 [DSDT.aml](../../artifacts/dump/DSDT.aml) 与实时 `IOACPIPlane` 精确核对后的 S0ix ACPI 源码。日常系统在 `PC10 / SLP_S0 > 0%` 达成前继续保持 `pmset sleep 0 disablesleep 1`。

## 实机核对结果（2026-12-09）

- **CPUID 仿冒**：现网与 `efi/reference/OC/config.plist` **已启用 Ice Lake `0x000706E5`**（`Cpuid1Data = 5QYHAAAAAAAAAAAAAAAAAA==`，实机 `machdep.cpu.model=126 stepping=5`），无需再切 Comet Lake。
- **Wi-Fi CNVi 电源**：现网使用 `AirportItlwm-Tahoe.kext`（`S0ixStandby v0.6.28 FINDINGS §16` 确认 `AirportItlwm` 睡前会停掉网卡固件，不卡 `SLP_S0`）。
- **板载硬件简化优势**：本机无独显、无板载 I219-V 有线网卡、无物理 SD 读卡器；`I2C0`（`8086:7E78`）已合入 LPSS D3 PM 补丁。
- **ACPI 真实路径**：
  - `PEPD`（`PNP0D80`）：`\_SB.PEPD`（原生存在，无需 `SSDT-PEPFWD`）
  - `HWEC`（`PNP0C09`）：`\_SB.PC00.LPCB.HWEC`，`_GPE = 0x6E`
  - `LID`（`PNP0C0D`）：`\_SB.PC00.LPCB.HWEC.LID`（无原厂 `_PRW`）
  - `PWRB`（`PNP0C0C`）：`\_SB.PC00.LPCB.HWEC.PWRB`（无原厂 `_PRW`）
- **无 `ECEnabler` 电池热补丁**：`subsystems/acpi/sources/SSDT-BAT0.dsl` 已重构为原生 8-bit `NoLock` 拆字节读写，本机实测无 `AE_NO_MEMORY` 风暴。

## 单变量 U 盘生成与验证（推荐用自动化工具）

使用仓库内置的防误写工具 `subsystems/power-s0ix/stage-s0ix-usb.sh`（严禁写内置 `OC_ESP` 和 `disk0s1`）分三阶段生成并通过 `ocvalidate` 校验的 U 盘 EFI：

```bash
# 阶段 1：仅验证无 ECEnabler + 8-bit NoLock SSDT-BAT0
bash platform/tools/macos-dev.sh stage-s0ix-usb --stage 1 --out /Volumes/<USB_EFI>

# 阶段 2：加入 flmh-exact/SSDT-DEEPIDLE + S0ixStandby v0.10.0 + -s0ixpwrbtnwake
bash platform/tools/macos-dev.sh stage-s0ix-usb --stage 2 --out /Volumes/<USB_EFI>

# 阶段 3：完整 S0ix 合盖休眠 + 纯开盖唤醒（加入 SSDT-LIDWAKE + SSDT-LID-PRW0 + SSDT-PWRB-PRW0，启用 xegfx.s0ix_pm=1 并自动禁用 UEFIGraphicsFB.kext；可叠加 --s0ix-flmh-pc10 --s0ix-lpssd3 --s0ix-ecfilter --s0ix-tpmidle）
bash platform/tools/macos-dev.sh stage-s0ix-usb --stage 3 --xegfx-s0ix-pm --s0ix-deep-pm --s0ix-flmh-pc10 --s0ix-lpssd3 --s0ix-ecfilter --s0ix-tpmidle --out /Volumes/<USB_EFI>
```

## 实机里程碑（2026-12-09 U 盘 Stage 3 验证通过）

- **纯开盖原生唤醒打通**：原厂 `\_SB.PC00.LPCB.HWEC.LID` 缺少 `_PRW`，仅靠 `PRW0` 或 `-s0ixecwake` 均会被 `AppleACPIPlatform` 清掉；补入 `SSDT-LIDWAKE.dsl`（仅 `_OSI ("Darwin")` 返回 `{ 0x6E, 0x03 }`）后，`Wake GPEs armed during halt` 原生放行 `GPE 0x6e (EC)`，开盖直接触发 `Wake from Deep Idle [CDNVA] : due to LID/UserActivity Assertion`，**唤醒耗时 `1.251s`**、`0 dark wakes`。
- **睡前 30s + 90s 超时双归零**：禁用遗留 `UEFIGraphicsFB.kext`（消除孤儿 `IONDRVFramebuffer` 永久占用 `fWsWait=1`）后，`CoreRCPlugin` 应答从 `30,000 ms` 降至 `23–27 ms`，`IOGraphicsFamily` 从 `90,000 ms` 降至 `63 ms`，原生 `Clamshell Sleep` 14 ms 触发，`XeGfxResident` D0→D3hot→D0 全程 `susp 1 res 1 / wedged 0x0`；`WindowServer` 连续 4 次冷启动 0 崩溃。
- **用户态注意项**：实测第三方菜单栏工具 `iBar.app`（`cn.better365.iBar`）会在收到 `kIOMessageSystemWillSleep` 后 5 ms 主动退出重启且不调用 `IOAllowPowerChange`，导致 `IOPMrootDomain` 静默等满 30s；退出 `iBar` 后睡前应答总耗时为 **`137 ms`**。
- **下一阶段（L3 深度省电）**：当前 CPU 核心 `CC7=99%`，GPU/Wi-Fi/HDA 均已入 `D3`，下一步针对 PMC 报出的阻塞项（`DSP0/DSP1/HDA4-6/CNVI/NPK_VNN` 及 NVMe `CLKREQ#/L1.2`）推进 `PC10 > 0% / SLP_S0 > 0%`。

进入 U 盘引导系统后依次运行（工具已随脚本拷贝至 U 盘 `S0ixTools/`）：
1. `./s0ix-status.sh` 与 `./s0ix-suggest.sh`（确认 `S0ixStandby v0.10.0`、`IOPMDeepIdleSupported = Yes`、`TPM CRB` locality 释放、`Lid device: _PRW GPE 0x6e` 及 `PC10 / SLP_S0` 阻塞诊断建议）；
2. 解锁测试时需先停 `com.flmh.disablesleep` 再设 `sudo pmset -a disablesleep 0`，测完立刻恢复 `sudo pmset -a disablesleep 1` 并拉回守护进程；
3. 若开盖未唤醒，运行 `./wake-ssdt-gen.sh` 核验 EC GPE `0x6E` 锁存与 `Wake GPEs armed during halt`；
4. 拔掉 U 盘重启即 100% 退回内置稳定基线（切回后确认 `SleepDisabled = 1`）。
