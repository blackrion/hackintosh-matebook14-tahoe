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
  The slot does not supply the XeGfx s2idle RC6 fix. See the [Run 7 evidence and limits](../subsystems/power-s0ix/patch/README.md).
- `slots/lab-hybridcores.json` is the IntelHybridCores 0.5.1 USB lab slot (single kernel layer; instruction-signature
  offset resolver + `debug.hc_selftest` + runtime-toggleable `debug.hc_boost`). Stage the verified bundle first:
  `python3 subsystems/cpu-pm/stage_hybridcores.py`.
- `slots/lab-mixed-refused.json` exists so the tests can prove a kernel+userland mixed plan is rejected.
- `slots/lab-x2apic-nmi.json` replaces only the staged APIC table with native Type 9 x2APIC records minus
  LP-E 64/66.
- Security is split into three single-variable slots: `lab-sec-csr` (`csr-active-config=43020000`),
  `lab-sec-exitbs` (`ForceExitBootServices=False`) and `lab-sec-advise` (`AdviseFeatures=True`).
  `lab-security-tighten` is the combined smoke-test slot; use the single-variable slots for USB bisection.
- `slots/lab-media-vt`, `lab-audio-sof`, `lab-awdl` and `lab-ridgekey` are isolated ecosystem/media experiments
  (#29/#30/#28/RidgeKey); see the matching `subsystems/*/README.md` for the staging convention.
- `reference/OC-GOLDEN/` is the rescue-slot template. `./flmh golden seal|verify|stage|picker` works on an
  external target only; the real `OpenCore.efi` is never committed and the reference `ShowPicker` stays unchanged.
