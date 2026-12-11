# subsystems/audio

Audio on FLMH-XX-PCB is handled by upstream `SimpleHDA 1.0.3` (ALC256, `layout-id=95`) injected from
the OpenCore ESP; there is no local source or patch to track here. VoodooHDA_BL.kext stays disabled on
disk as the rollback slot. See `AGENTS.md` §2 and `efi/reference/OC/config.plist`.

## SOF IPC4 `imic` lab slot (#30)

`efi/slots/lab-audio-sof.json` is a kernel-layer, USB-only experiment: stage the SOF IPC4 topology/kext under
`subsystems/audio/dist/SOF-IMIC.kext`, then run
`./flmh usb --slot lab-audio-sof --target /Volumes/LAB --esp /Volumes/OC_ESP --dry-run`.
It exposes the `imic` endpoint for Siri while `SimpleHDA 1.0.3` remains the daily audio path; the slot never
edits the internal `OC_ESP` or `/Library`.
