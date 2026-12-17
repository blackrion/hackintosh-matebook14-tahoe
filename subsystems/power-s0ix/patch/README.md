# FLMH S0ixStandby v0.10.0 Local Source Patch (`s0ix-mtl-flmh.patch`)

Source-of-truth patch on top of [`labrouss/S0ixStandby` `v0.10.0`](https://github.com/labrouss/S0ixStandby/releases/tag/v0.10.0) for HUAWEI MateBook 14 2024 (`FLMH-XX-PCB`, Core Ultra 5 125H / Meteor Lake `0xAA`).

## USB evidence and scope

On 2026-12-14, Run 7 on this MateBook (Tahoe 26.7.3, 25G342) used the **diagnostic** 0.10.0-flmh build with XeGfx s2idle RC6, SN740 D0 L1.2 and `s0ixltrignore=0x02000000`. The owner observed zero unintended wakes during this short sleep.

| Hardware counter | Run 6, D0 timing | Run 7, with LTR bit 25 |
| --- | --- | --- |
| Package PC10 | 99% | 99% |
| SLP_S0 | 0 s | 99.89% (128.43 s, 1,052,703 ticks) |
| SOC-M S0i2.1 | 0 ticks | 99.95% (4,210,724 ticks) |
| IOE-P S0i2.1 | 0 ticks | 99.95% (4,210,721 ticks) |

Run 7 reported `D0 verified`, `SleepAction same`, `WakeAction same` and `D0 restored` in IORegistry. The production patch keeps that summary and the standard residency counters. It omits the experimental dual-PMC SSRAM discovery, IOE-P MMIO and page dumps used to measure both tiles.

On 2026-12-17 the stripped production build completed six Deep Idle cycles in the [USB lab slot](../../../efi/slots/lab-s0ix.json). PC10 ranged from 89% to 99%. SLP_S0 totaled 118.90 s and reached 99.8% in the final cycle. All six cycles reported SN740 D0 restoration. These results apply to the tested USB build. The version string alone cannot identify the loaded variant.

The external drive on SS02 triggered periodic XHCI DarkWake. No DarkWake occurred during a 127 s observation after unplugging it. Measure overnight battery drain (mAh/h), unwanted wakes and lid-open recovery with that drive removed. See the [validation matrix](../../../docs/quality.md). Internal deployment is pending. Keep daily `pmset sleep 0 disablesleep 1` until those checks pass (#27).

## Reference and lab settings

- The [reference plist](../../../efi/reference/OC/config.plist) includes `-s0ixl12 -s0ixl12noclkpm -s0ixtpmidle` without an LTR mask. Only [lab-s0ix](../../../efi/slots/lab-s0ix.json) adds `s0ixltrignore=0x02000000`, replacing any inherited mask. It also adds `-s0ixlpssd3 -s0ixecfilter` and ensures the TPM flag. Neither enables `-s0ixpmcdump`.
- `platform/tools/check_invariants.py` gates `-s0ixd3` and `-s0ixl12noclkpm` on the FLMH marker. Rebuild before staging because older FLMH builds share that marker.
- The earlier commit `34fddeb` (2026-12-09) forbade `-s0ixd3` for stock `v0.6.29`, which put `GFX0@2` into `D3hot`. `v0.9.1+`'s `scanUnbound()` skips display class `0x03`, and this patch also skips audio `0x04`, so that rule no longer applies.
- Previously recorded daily `D3 devices` before the D0 patch included `00:04.0` DPTF, `00:0a.0` PMT, `00:0b.0` NPU, `00:15.1` LPSS I2C1, `00:16.0` MEI, `00:1e.0` LPSS UART0, `00:1e.2` LPSS SPI. `00:02.0` (GPU) and `00:1f.3` (HDA) stay in `D0`.
- Upstream is pinned by commit in `platform/manifest.json` (`upstreams.s0ixstandby` = `a6ce3edb41`, tag `v0.10.0`; MacKernelSDK `upstreams.mackernelsdk_s0ix`), patch chain `patches.s0ix`, builder `subsystems/power-s0ix/build_s0ixstandby_flmh.py` (#40). `0.9.1` added `-s0ixlpssd3` (LPSS D3hot during Deep Idle for VoodooI2C/INTC1083) and `-s0ixecfilter` (consume EC dark-wake events); `0.10.0` adds `-s0ixtpmidle` (puts Intel PTT firmware TPM CRB into idle to unblock CSME/PC10 without touching keys or PCRs). A loaded driver alone does not establish low-power residency.

## Why These 3 Changes Are Needed

1. **Protect `SimpleHDA` (`00:1f.3`, `8086:7e28`, class `0x040100`) under `-s0ixd3`**:
   - Stock `S0ixStandby::scanUnbound()` already skips bridges (`0x06`), display (`0x03`, protecting `XeGfx` on `00:02.0`), and memory controllers (`0x05`), but does not skip multimedia/audio (`0x04`).
   - On FLMH, `SimpleHDA` drives `HDEF@1F,3` without a direct `IOPCIDevice::getClient()`, so stock `-s0ixd3` would place `00:1f.3` into `D3hot` at `t+60s` while awake, muting audio.
   - Skipping `base == 0x04` lets `-s0ixd3` safely put truly unbound Meteor Lake chipset endpoints (`00:04.0` DPTF, `00:0a.0` PMT, `00:0b.0` NPU, `00:16.0` MEI) into `D3hot` while leaving `00:1f.3` managed by `SimpleHDA` awake and by `-s0ixhdapm` (`CGCTL`/`PGCTL`) during Deep Idle.
2. **Unlock NVMe `PCI-PM L1.2` (`-s0ixl12noclkpm`, opt-in with `-s0ixl12`)**:
   - The factory WD PC SN740 NVMe (`00:06.0 -> 01:00.0`, `15b7:5017`) advertises `PCI-PM L1.2` + `L1SS` on both ends (`L1SS cap 0x00293c3f` / `0x00092017`) with `LTR on`, but reports `LnkCap` bit 18 (`ClockPM`) = `0`.
   - Only this fixed RP10/SN740 pair qualifies. A root-domain sleep notification arms one window. The SN740 `powerStateWillChangeTo()` callback consumes it before power-down, checks Deep Idle and both ends in D0, and skips the cycle if the link changed or any substate is already enabled. RP10 is also excluded from generic D3 handling.
   - PCIe §5.5.4 sequence on the observed zeroed registers, root port first at each step: CTL2 `0x29` on both → CTL1 timing `0x40723c00/0x40720000` → CTL1 bit 0 `0x40723c01/0x40720001`. The L1.2 path never writes PMCSR or LnkCtl, even with the legacy `-s0ixclkpm` flag.
   - Each write checks identity, D0 and both register images, then reads back the result. SleepAction and WakeAction only inspect L1.2. On return to D0, `powerStateDidChangeTo()` disables the endpoint first, then the port, before restoring timing. Interrupted writes use the same guarded rollback. Foreign changes block restoration and further programming.
   - A zero capability mask from `registerInterestedDriver()` keeps the registration. If the PM root is missing, the existing battery timer retries without registering the endpoint twice.
   - If recovery completes after the normal 500 ms wake report, the workloop timer refreshes only `PCI-PM L1.2 last sleep` (including failure outcomes). D0 recovery allows up to 15 retries at 100 ms intervals. A skipped cycle cannot inherit an earlier transaction’s result. The 15 s display check keeps its original deadline.
3. **Meteor Lake SoC-M LTR map**:
   - The 26-entry `kLtrMtl` map identifies `IOE_PMC` at index 25 on the existing SoC-M PMC page. For Deep Idle only, the upstream LTR path ORs bit 25 into `LTR_IGNORE` and restores its saved value at wake. Run 7 recorded `0x00000000 → 0x02000000` during the halt.

## Reproducible Build

```bash
python3 subsystems/power-s0ix/build_s0ixstandby_flmh.py                      # signed bundle for lab-s0ix
python3 subsystems/power-s0ix/build_s0ixstandby_flmh.py --stage-dir /tmp/s0ix # override the bundle directory
```

The builder clones both upstreams at the SHAs in `platform/manifest.json`, applies `patches.s0ix` with `git apply --check`, runs the upstream `Makefile`, and requires the `s0ixl12noclkpm`, `s0ixtpmidle` and `SN740 D0 pre-notify` markers. The ZIP and `S0IXSTANDBY-REPORT.json` go to `subsystems/power-s0ix/dist/`. The report includes SHA-256 for both the unsigned and ad-hoc signed executables.

## USB Staging & Rollback

The slot reads only `subsystems/power-s0ix/dist/0.10.0-flmh-d0/S0ixStandby.kext`. An unversioned 0.10.0 bundle cannot be selected. Actual staging checks all three markers before writing the target, even if a stale bundle was placed in the versioned directory. A dry run prints paths and arguments only. Verify the XeGfx s2idle RC6 build separately. The slot does not install XeGfx.

```bash
python3 subsystems/power-s0ix/build_s0ixstandby_flmh.py
./flmh usb --slot lab-s0ix --target /Volumes/TAHOE_OC --esp /Volumes/OC_ESP --dry-run
```

Keep the internal boot unchanged. For rollback, remove the test USB and boot the internal `OC_ESP`.
