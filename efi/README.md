# efi/ — sanitised OpenCore templates and boot slots

- `reference/OC/` is the public template. SMBIOS fields are zeroed; never commit a real serial, MLB,
  SystemUUID or ROM here. The template omits OpenCore binaries, UEFI drivers and most kexts.
  A successful slot copy alone does not establish that a blank USB device can boot.
- `slots/daily-lts.json` is the internal steady-state plan used by `./flmh deploy`.
- `slots/lab-*.json` are external USB experiments: `./flmh usb --slot lab-graphics --target /Volumes/LAB`.
  They inherit the real SMBIOS **read-only** from a mounted `OC_ESP` into the target only — the
  repository is never written with machine identifiers.
- [lab-s0ix](slots/lab-s0ix.json) requires a [separate XeGfx s2idle RC6 build](../subsystems/power-s0ix/patch/README.md). A dry run prints the plan without verifying the binary. The [slot tests](../tests/test_flmh.py) check LTR mask isolation, stale binaries and the final public configuration.
- The [Type 9 experiment](slots/lab-x2apic-nmi.json) is paused on this kernel. See the [CPU 0 investigation](../platform/reports/2026-12-10-cpu0-rendezvous-panics.md).
- `reference/OC-GOLDEN/` is a rescue template. Verify the external copy by booting it manually.
