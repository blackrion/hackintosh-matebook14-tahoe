# subsystems/audio

Audio on FLMH-XX-PCB is handled by upstream `SimpleHDA 1.0.3` (ALC256, `layout-id=95`) injected from
the OpenCore ESP; there is no local source or patch to track here. VoodooHDA_BL.kext stays disabled on
disk as the rollback slot. See `AGENTS.md` §2 and `efi/reference/OC/config.plist`.
