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

## 2026-12-13 ACE 1.5 PDM DMIC USB 实验结论（暂跳过）

- **已验证打通的链路**：在外部 U 盘实验环境中，`ArlDmic` 伴生 kext（匹配 `8086:7E28`）+ `sof-mtl.ri`（`sof-bin v2026.09.2`，FW `2.15.0.1`，38.4 MHz XTAL）可在 ~109 ms 内正常引导（`ROM_STS=50000005`）并干净下电（`HFDSSCS=00000000`），与 `SimpleHDA` 全双工扬声器桥（`SD10 -> PPLC[10]`）共存且不影响 S0ix。
- **原厂 NHLT 核实**：从本机提取的 2400 B 华为 `NHLT` 确认 `EP[0]` 为 2 声道 48 kHz 16-bit `PDM0`（屏幕顶部双麦，`clkdiv=16` = 2.40 MHz）。
- **未合入原因**：无论是原厂 NHLT 2.40 MHz 16-bit blob 还是标准 3.84 MHz 32-bit blob，实测采集均为 `-16.9 dBFS` 悬空 `PDM_DATA0` 1/f 噪声（左右声道 95% 逐位一致，1 kHz 扬声器测试音 SNR `+0.0 dB`）；且机主确认本机在 Windows 11 下内置麦克风同样无法收音（疑似 BIOS/EC 静音锁或顶部麦克风硬件/排线问题）。按 #30 验收标准暂不合入正式 EFI 或安装到 `/Library`，待本机硬件/Windows 侧恢复收音后再继续。
