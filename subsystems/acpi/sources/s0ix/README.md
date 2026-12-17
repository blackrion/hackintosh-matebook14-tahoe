# FLMH-XX-PCB S0ix 实验性 ACPI 表（仅限独立 U 盘测试）

本目录保存按华为 MateBook 14 2024（`FLMH-XX-PCB`）原厂 DSDT 与实时 `IOACPIPlane` 精确核对后的 S0ix ACPI 源码。日常系统在整夜掉电与长睡唤醒验证通过前继续保持 `pmset sleep 0 disablesleep 1`。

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

U 盘验证参见 [lab-s0ix 构建与回退](../../../power-s0ix/patch/README.md)。

## 实机里程碑（2026-12-09 U 盘 Stage 3 验证通过）

- **纯开盖原生唤醒打通**：原厂 `\_SB.PC00.LPCB.HWEC.LID` 缺少 `_PRW`，仅靠 `PRW0` 或 `-s0ixecwake` 均会被 `AppleACPIPlatform` 清掉；补入 `SSDT-LIDWAKE.dsl`（仅 `_OSI ("Darwin")` 返回 `{ 0x6E, 0x03 }`）后，`Wake GPEs armed during halt` 原生放行 `GPE 0x6e (EC)`，开盖直接触发 `Wake from Deep Idle [CDNVA] : due to LID/UserActivity Assertion`，**唤醒耗时 `1.251s`**、`0 dark wakes`。
- **睡前 30s + 90s 超时双归零**：禁用遗留 `UEFIGraphicsFB.kext`（消除孤儿 `IONDRVFramebuffer` 永久占用 `fWsWait=1`）后，`CoreRCPlugin` 应答从 `30,000 ms` 降至 `23–27 ms`，`IOGraphicsFamily` 从 `90,000 ms` 降至 `63 ms`，原生 `Clamshell Sleep` 14 ms 触发，`XeGfxResident` D0→D3hot→D0 全程 `susp 1 res 1 / wedged 0x0`；`WindowServer` 连续 4 次冷启动 0 崩溃。
- **用户态注意项**：实测第三方菜单栏工具 `iBar.app`（`cn.better365.iBar`）会在收到 `kIOMessageSystemWillSleep` 后 5 ms 主动退出重启且不调用 `IOAllowPowerChange`，导致 `IOPMrootDomain` 静默等满 30s；退出 `iBar` 后睡前应答总耗时为 **`137 ms`**。
- **当时的深度省电基线**：当时 CPU 核心 `CC7=99%`，GPU/Wi-Fi/HDA 均已入 `D3`，当时计划针对 PMC 报出的阻塞项（`DSP0/DSP1/HDA4-6/CNVI/NPK_VNN` 及 NVMe `CLKREQ#/L1.2`）推进 `PC10 > 0% / SLP_S0 > 0%`。

## 后续验证（2026-12-17）

[生产版 U 盘测试](../../../power-s0ix/patch/README.md)连续六轮进入深度空闲并唤醒，已记录 PC10 和 SLP_S0 驻留。该结果来自整套驱动与 ACPI 配置，不能单独归因于某张 SSDT。后续重点是整夜电池掉电、异常唤醒与开盖恢复。
