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

## Hardware constraints

The public template and lab slot differ. [Slot tests](../../../tests/test_flmh.py) verify mask isolation and staged configuration. [Recovery tests](../../../tests/test_s0ix_l12_recovery.py) exercise the actual D0 retry logic.

- The earlier commit `34fddeb` (2026-12-09) forbade `-s0ixd3` for stock `v0.6.29`, which put `GFX0@2` into `D3hot`. `v0.9.1+`'s `scanUnbound()` skips display class `0x03`, and this patch also skips audio `0x04`, so that rule no longer applies.
- Previously recorded daily `D3 devices` before the D0 patch included `00:04.0` DPTF, `00:0a.0` PMT, `00:0b.0` NPU, `00:15.1` LPSS I2C1, `00:16.0` MEI, `00:1e.0` LPSS UART0, `00:1e.2` LPSS SPI. `00:02.0` (GPU) and `00:1f.3` (HDA) stay in `D0`.

SimpleHDA drives HDEF without a direct PCI client, so generic unbound-device detection could incorrectly suspend audio. The L1.2 workaround depends on the factory RP10/SN740 pair. A skipped sleep must not inherit an earlier cycle’s D0 result. See the [board patch](s0ix-mtl-flmh.patch) for register ordering.

## USB Staging & Rollback

The slot reads only `subsystems/power-s0ix/dist/0.10.0-flmh-d0/S0ixStandby.kext`. An unversioned 0.10.0 bundle cannot be selected. Actual staging checks all three markers before writing the target, even if a stale bundle was placed in the versioned directory. A dry run prints paths and arguments only. Verify the XeGfx s2idle RC6 build separately. The slot does not install XeGfx.

```bash
python3 subsystems/power-s0ix/build_s0ixstandby_flmh.py
./flmh usb --slot lab-s0ix --target /Volumes/TAHOE_OC --esp /Volumes/OC_ESP --dry-run
```

Keep the internal boot unchanged. For rollback, remove the test USB and boot the internal `OC_ESP`.
