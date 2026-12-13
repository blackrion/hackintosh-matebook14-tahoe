# `lab-awdl` — MLD-AWDL USB experiment (#28)

Stage the experimental `Eric-AirportItlwm` / `ForbiddenItlwm` MLD-AWDL build under
`subsystems/wireless/dist/AirportItlwm-AWDL.kext`, then use the single-layer kernel slot:

```sh
./flmh usb --slot lab-awdl --target /Volumes/LAB --esp /Volumes/OC_ESP --dry-run
```

Keep it isolated from `daily-lts` and from S0ix Wi-Fi power measurements. The slot only copies the staged
kext into the explicit USB target; it does not change boot-args or write the internal
`OC_ESP` (BLE advertising / IRK is already handled in `daily-lts` by `BTLEAdvFixup 0.9.13`). The hard MLD requirements are in
[`forbiddenitlwm-mtl-mld-blueprint.md`](forbiddenitlwm-mtl-mld-blueprint.md).
