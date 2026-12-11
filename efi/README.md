# efi/ — sanitised OpenCore templates and boot slots

- `reference/OC/` is the public template. SMBIOS fields are zeroed; never commit a real serial, MLB,
  SystemUUID or ROM here.
- `slots/daily-lts.json` is the internal steady-state plan used by `./flmh deploy`.
- `slots/lab-*.json` are external USB experiments: `./flmh usb --slot lab-graphics --target /Volumes/LAB`.
  They inherit the real SMBIOS **read-only** from a mounted `OC_ESP` into the target only — the
  repository is never written with machine identifiers.
- `slots/lab-mixed-refused.json` exists so the tests can prove a kernel+userland mixed plan is rejected.
