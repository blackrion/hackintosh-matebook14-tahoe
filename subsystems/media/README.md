# subsystems/media — Sidecar / VT media lab contracts

`lab-media-vt` is a **userland-only** USB experiment slot. It never touches `daily-lts`, the internal
`OC_ESP`, `/Library/Extensions` or `/Library/GPUBundles`.

## Inputs

Stage the test payloads under `subsystems/media/dist/` (ignored by git; the slot only references them):

- `SidecarFix-Xe` — wired 60 fps Sidecar bridge (#29), userland bundle/dylib set.
- `XeDecVT` / `XeEncVT` — `KSLengYu/WTLIntelGfx` 2026-12-10 `GT_MEDIA` hardware decode/encode integration.
  Keep the contract on `XeGfxResident` Media GT1 readiness and `xegfx-media-gt=3`; do not enable them in the
  daily slot until the USB boot proves 4-stream decode + HEVC encode and no GPU reset.

## USB-C DP probe (#29)

The slot reserves `EFI/OC/LAB/media/usbc-dp-probe` as the staging point for a future USB-C DP tunnel probe.
Today it is a placeholder only; no ACPI/kext change is made by this slot.

## Validation

```sh
./flmh usb --slot lab-media-vt --target /Volumes/LAB --esp /Volumes/OC_ESP --dry-run
```

The dry-run lists the three staged trees; a real run only writes under the explicit USB target.
