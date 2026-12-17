# efi/ — sanitised OpenCore templates and boot slots

- `reference/OC/` is the public template. SMBIOS fields are zeroed; never commit a real serial, MLB,
  SystemUUID or ROM here. The template omits OpenCore binaries, UEFI drivers and most kexts.
  A successful slot copy alone does not establish that a blank USB device can boot.
- `slots/daily-lts.json` is the internal steady-state plan used by `./flmh deploy`.
- `slots/lab-*.json` are external USB experiments: `./flmh usb --slot lab-graphics --target /Volumes/LAB`.
  They inherit the real SMBIOS **read-only** from a mounted `OC_ESP` into the target only — the
  repository is never written with machine identifiers.
- Only `slots/lab-s0ix.json` sets `s0ixltrignore=0x02000000`. The public reference has no LTR mask.
  The slot adds `-s0ixlpssd3` and `-s0ixecfilter`, keeps `-s0ixtpmidle` and removes `-s0ixpmcdump`.
  Run `python3 subsystems/power-s0ix/build_s0ixstandby_flmh.py` to build the signed bundle at
  `subsystems/power-s0ix/dist/0.10.0-flmh-d0/S0ixStandby.kext`. Before copying, `flmh usb` checks
  the binary for `SN740 D0 pre-notify` and both FLMH and TPM markers. A dry run only prints the plan.
  The slot does not supply the XeGfx s2idle RC6 fix. See the [diagnostic Run 7 and production USB results](../subsystems/power-s0ix/patch/README.md).
- `slots/lab-hybridcores.json` is the IntelHybridCores 0.5.1 USB lab slot (single kernel layer; instruction-signature
  offset resolver + `debug.hc_selftest` + runtime-toggleable `debug.hc_boost`). Supply the verified bundle before staging.
- `slots/lab-mixed-refused.json` exists so the tests can prove a kernel+userland mixed plan is rejected.
- `slots/lab-x2apic-nmi.json` replaces only the staged APIC table with native Type 9 x2APIC records minus
  LP-E 64/66. Restore the local AML input as described in the slot notes before staging.
- `slots/lab-security-tighten.json` combines security settings for USB smoke testing.
- `reference/OC-GOLDEN/` is a rescue template. Verify the external copy by booting it manually.
