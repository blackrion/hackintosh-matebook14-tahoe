# subsystems/security — NMTrust and RidgeKey lab

- `nmtrust-*` scripts keep the userland GPU bundles trusted (see `AGENTS.md`).
- `lab-ridgekey` is a kernel-layer, USB-only biometric lock/unlock experiment. Stage the RidgeKey bundle under
  `subsystems/security/dist/RidgeKey.kext` and run
  `./flmh usb --slot lab-ridgekey --target /Volumes/LAB --esp /Volumes/OC_ESP --dry-run`.
  It never touches the internal `OC_ESP`, Secure Enclave state or `/Library`.
