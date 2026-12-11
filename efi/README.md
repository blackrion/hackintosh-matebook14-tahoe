# efi/ — sanitised OpenCore templates and boot slots

- `reference/OC/` is the public template. SMBIOS fields are zeroed; never commit a real serial, MLB,
  SystemUUID or ROM here.
- `slots/daily-lts.json` is the internal steady-state plan used by `./flmh deploy`.
- `slots/lab-*.json` are external USB experiments: `./flmh usb --slot lab-graphics --target /Volumes/LAB`.
  They inherit the real SMBIOS **read-only** from a mounted `OC_ESP` into the target only — the
  repository is never written with machine identifiers.
- `slots/lab-s0ix.json` is the S0ixStandby 0.9.1 USB lab slot (single kernel layer) and adds
  `-s0ixlpssd3` / `-s0ixecfilter` only to the staged target. Build/stage the kext first:
  `python3 subsystems/wireless/ci_wifi_repo/build_s0ixstandby_flmh.py --stage-dir subsystems/power-s0ix/dist`.
- `slots/lab-mixed-refused.json` exists so the tests can prove a kernel+userland mixed plan is rejected.
- `reference/OC-GOLDEN/` is the rescue-slot template. `./flmh golden seal|verify|stage|picker` works on an
  external target only; the real `OpenCore.efi` is never committed and the reference `ShowPicker` stays unchanged.
