# FLMH S0ixStandby v0.10.0 Local Source Patch (`s0ix-mtl-flmh.patch`)

Source-of-truth patch on top of [`labrouss/S0ixStandby` `v0.10.0`](https://github.com/labrouss/S0ixStandby/releases/tag/v0.10.0) for HUAWEI MateBook 14 2024 (`FLMH-XX-PCB`, Core Ultra 5 125H / Meteor Lake `0xAA`).

## Status (2026-12-13)

- **0.10.0 is lab-only for now**: the built kext and `-s0ixlpssd3` / `-s0ixecfilter` / `-s0ixtpmidle` live in the `lab-s0ix` USB slot; the internal `OC_ESP` is not rewritten by this repo. The previously promoted `0.8.3` flags remain the daily reference until the 0.10.0 USB run proves PC10/SLP_S0 and touchpad wake. `platform/tools/check_invariants.py` refuses `-s0ixd3`/`-s0ixl12noclkpm` unless an enabled S0ixStandby binary carries the `s0ixl12noclkpm` marker.
- Daily policy stays `pmset sleep 0 disablesleep 1` until long sleeps are stable and package `PC10 / SLP_S0` leaves `0%` (issue #27).
- The earlier commit `34fddeb` (2026-12-09) forbade `-s0ixd3` for stock `v0.6.29`, which put `GFX0@2` into `D3hot`. `v0.9.1+`'s `scanUnbound()` skips display class `0x03`, and this patch also skips audio `0x04`, so that rule no longer applies.
- Live `D3 devices` on the daily boot: `00:04.0` DPTF, `00:0a.0` PMT, `00:0b.0` NPU, `00:15.1` LPSS I2C1, `00:16.0` MEI, `00:1e.0` LPSS UART0, `00:1e.2` LPSS SPI. `00:02.0` (GPU) and `00:1f.3` (HDA) stay in `D0`.
- Upstream is pinned by commit in `platform/manifest.json` (`upstreams.s0ixstandby` = `a6ce3edb41`, tag `v0.10.0`; MacKernelSDK `upstreams.mackernelsdk_s0ix`), patch chain `patches.s0ix`, builder `subsystems/power-s0ix/build_s0ixstandby_flmh.py` (#40). `0.9.1` added `-s0ixlpssd3` (LPSS D3hot during Deep Idle for VoodooI2C/INTC1083) and `-s0ixecfilter` (consume EC dark-wake events); `0.10.0` adds `-s0ixtpmidle` (puts Intel PTT firmware TPM CRB into idle to unblock CSME/PC10 without touching keys or PCRs). All three stay opt-in in the `lab-s0ix` USB slot until the physical run proves PC10/SLP_S0.

## Why These 3 Changes Are Needed

1. **Protect `SimpleHDA` (`00:1f.3`, `8086:7e28`, class `0x040100`) under `-s0ixd3`**:
   - Stock `S0ixStandby::scanUnbound()` already skips bridges (`0x06`), display (`0x03`, protecting `XeGfx` on `00:02.0`), and memory controllers (`0x05`), but does not skip multimedia/audio (`0x04`).
   - On FLMH, `SimpleHDA` drives `HDEF@1F,3` without a direct `IOPCIDevice::getClient()`, so stock `-s0ixd3` would place `00:1f.3` into `D3hot` at `t+60s` while awake, muting audio.
   - Skipping `base == 0x04` lets `-s0ixd3` safely put truly unbound Meteor Lake chipset endpoints (`00:04.0` DPTF, `00:0a.0` PMT, `00:0b.0` NPU, `00:16.0` MEI) into `D3hot` while leaving `00:1f.3` managed by `SimpleHDA` awake and by `-s0ixhdapm` (`CGCTL`/`PGCTL`) during Deep Idle.
2. **Unlock NVMe `PCI-PM L1.2` (`-s0ixl12noclkpm`, opt-in with `-s0ixl12`)**:
   - The factory WD PC SN740 NVMe (`00:06.0 -> 01:00.0`, `15b7:5017`) advertises `PCI-PM L1.2` + `L1SS` on both ends (`L1SS cap 0x00293c3f` / `0x00092017`) with `LTR on`, but reports `LnkCap` bit 18 (`ClockPM`) = `0`.
   - Stock `-s0ixl12 -s0ixclkpm` rejects endpoints with `LnkCap.ClockPM == 0`.
   - `-s0ixl12noclkpm` admits single-function endpoints that advertise both `PCI-PM L1.2` + `L1SS` and have `LTR` enabled, programming `L1SS Control 1/2` in Linux `aspm.c` order during Deep Idle without writing `LnkCtl` bit 8 (`Enable Clock PM`).
3. **Meteor Lake SoC-M (`0xAA`) PMC LTR Diagnostics (`kLtrMtl`)**:
   - Adds the 26-entry `mtl_socm_ltr_show_map` from Linux `drivers/platform/x86/intel/pmc/mtl.c` (`SOUTHPORT_G` `0x1B74`, `ESE` `0x1BAC`, `IOE_PMC` `0x1C0C`) to `ltrMap(0xAA)` so `-s0ixpcidump` reports `PMC LTR at halt` on Meteor Lake.

## Reproducible Build

```bash
python3 subsystems/power-s0ix/build_s0ixstandby_flmh.py                      # -> subsystems/power-s0ix/dist/S0ixStandby-0.10.0-flmh.zip + S0IXSTANDBY-REPORT.json
python3 subsystems/power-s0ix/build_s0ixstandby_flmh.py --stage-dir /tmp/s0ix # also copy the signed kext there
```

The builder clones both upstreams at the SHAs in `platform/manifest.json`, applies `patches.s0ix` with `git apply --check`, runs the upstream `Makefile`, and refuses a binary without the `s0ixl12noclkpm` marker (stock has the same `CFBundleVersion`).

## USB Staging & Rollback

For further experiments (new flags, a newer upstream), stage onto an external USB test EFI first. The `lab-s0ix` slot expects the built kext at `subsystems/power-s0ix/dist/S0ixStandby.kext`:

```bash
python3 subsystems/power-s0ix/build_s0ixstandby_flmh.py --stage-dir subsystems/power-s0ix/dist
./flmh usb --slot lab-s0ix --target /Volumes/TAHOE_OC --esp /Volumes/OC_ESP --dry-run
./flmh usb --slot lab-s0ix --target /Volumes/TAHOE_OC --esp /Volumes/OC_ESP
```

The scripted stage path is still available for ACPI/kext experiments:

```bash
bash subsystems/power-s0ix/stage-s0ix-usb.sh --stage 3 --xegfx-s0ix-pm --s0ix-deep-pm --s0ix-flmh-pc10   --s0ix-lpssd3 --s0ix-ecfilter --out /Volumes/TAHOE_OC
```

To roll back, unplug the USB stick and reboot from internal `OC_ESP`, or re-run `stage-s0ix-usb.sh` without `--s0ix-flmh-pc10`.
