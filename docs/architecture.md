# FLMH-XX-PCB 四层对齐白果架构

本文件定义华为 MateBook 14 2024（`FLMH-XX-PCB`，Core Ultra 5 125H / Arc Xe-LPG `8086:7D55` / `2880×1920@120Hz` OLED `EDO142` / AX201 `8086:7E40`）在 macOS 26.7.3 Tahoe（`25G342`）上的目标系统架构。所有上游基线 SHA、补丁应用顺序与活跃/回滚组件清单均以机器校验的 [docs/manifest.json](./manifest.json) 为唯一真源。

## 架构总览

```text
+-------------------------------------------------------------------------+
| L4 源码真源与自动化门禁                                                 |
|    docs/manifest.json · macos/check_invariants.py · make test · CI      |
+-------------------------------------------------------------------------+
| L3 原生协议对齐层（决定日用白果体感）                                   |
|    显示: i915 KMS 原子交接 / Tile4 / DPCD 背光 / 4 路 VideoToolbox 硬解 |
|    无线: IO80211 原生栈（现网 AirportItlwm → 隔离验证 ForbiddenItlwm）  |
|    电源: S0ix 深度待机（目标: 去 ECEnabler 8-bit NoLock + S0ixStandby） |
+-------------------------------------------------------------------------+
| L2 极薄内核态 + 重逻辑上移用户态（对齐 Apple DriverKit / HAL 哲学）     |
|    内核: XeGfx 0.0.44 (ESP) + XeGfxDisplay/AGDC/Accel (AuxKC)           |
|    用户态: XeMTLDriver + Mesa ANV + libdrm + IntelXe VideoToolbox       |
|    音频双栈目标: SimpleHDA (扬声器) + ACE 1.5 DMIC 伴生栈 (内置麦)      |
+-------------------------------------------------------------------------+
| L1 封存系统卷与原生安全底座（不可妥协的白果底线）                       |
|    /System 100% SSV 封存 · NMTrust 原生 AMFI · SimpleHDA · AuxKC 隔离   |
+-------------------------------------------------------------------------+
```

## 四层设计原则与现状

### L1：封存系统卷与原生安全底座（✅ 已落地）
- **红线**：绝不解封 `/System`（保持 Apple SSV 完整性），绝不禁用原生 AMFI；所有第三方图形/音频/编解码扩展仅落在 `OC_ESP`、AuxKC（`/Library/Extensions`）、`/Library/GPUBundles` 与 `/Library/Audio/Plug-Ins/HAL`。
- **现网实现**：`NMTrust.kext`（白名单 CDHash 同步自 `macos/nmtrust-sync.sh`）替代 `AMFIPass.kext`；`SimpleHDA.kext 1.0.3` 替代 `VoodooHDA_BL.kext`；两者均在磁盘保留禁用态回滚入口与恢复看门狗。

### L2：极薄内核态 + 重逻辑上移用户态（✅ 图形主干已落地 / 🔄 媒体与麦克风演进中）
- **核心思路**：内核层只保留硬件寄存器/DMA/中断/电源门控与薄 `IOUserClient`；着色器编译、显存分级池、视频编解码、音频 DSP 管道与指纹协议统一留在用户态，崩了只重启单进程、不拖垮整机且支持按需断电。
- **图形与显存治理**：
  - 活跃 i915 KMS（`XeGfx 0.0.44` + `XeGfxDisplay` + `XeGfxAGDC` + `XeGfxAccel`）+ `XeMTLDriver` + `Mesa ANV` + `libdrm`；
  - 默认连续 shmem 上限收敛至 `16` 页（`64 KiB`）并保留 `{512, 128, 16, 4}` 阶梯与 `50 ms` 慢扫描自适应退避，消除长时碎片化触发 XNU `vm_page_find_contiguous` 卡顿；
  - `XeMTLDriver` 实行 `WindowServer` 与普通客户端分级显存池、Tile4 `(id, w, h, row)` 四元组回收门禁、以及共享只读 Mesa FOZ / metallib 缓存；
  - 启动链采用零拷贝 EFI 帧缓冲保留、无闪屏 `fastset` 与原子 `PLANE_SURF` 交接。
- **媒体与音频演进目标**：
  - **VideoToolbox 4 路硬解（✅ 实机验证）**：`xegfx-media-gt=3` 常驻开启 Media GT1（6 引擎 + HuC 认证），实测 `H.264 / HEVC 8&10-bit / AV1 / VP9` 全部 `UsingHW=YES` 且零拷贝 `IOSurface` 输出；
  - **内置 PDM 麦克风（目标）**：保留 `SimpleHDA` 负责 ALC256 扬声器，采用「独立 `IOMatchCategory` 伴生 kext + `root` 守护进程跑 `sof-mtl` IPC4 + CoreAudio `AudioServerPlugIn` + 全双工扬声器桥接」模式（参考上游 `ArlDmic`），录完即断电 DSP，零阻塞 S0ix；
  - **硬件编码（远期）**：参考 `/Library/GPUBundles` 用户态代理 + 免 HuC `VDEnc/HCP` 思路，保持 `/System` 零改动并与 `NMTrust` 兼容。

### L3：原生协议对齐层（🔄 分阶段单变量演进）
- **显示与输入（✅ 稳定）**：`EDO142` OLED 原生 DPCD 背光、3:2 HiDPI、`INTC1083` 原生 GPIO 触控板（`VoodooI2C 2.9.2` + `VoodooI2CHID`）。
- **无线与生态接力（阶段二 · 受上游固件边界约束）**：现网基线为自研 `AirportItlwm-Tahoe.kext`（AX201 `8086:7E40` MA-B0 API83，`160 MHz`）+ `IntelBTPatcher 2.5.4` + `BlueToolFixup 2.7.2`。已核查上游 `ForbiddenItlwm 0.7.0-beta.3` 源码（`check_compat.sh` 明确将 `7E40 / iwlwifi-ma-*` 标为 `unsupported`、未内置 `ma` 固件），无法直接替换预编译包；后续若攻 AirDrop 需将 `tahoe-ax201.patch` 的 MA-B0 API83/MLD 链路适配移植到 AWDL 分支。
- **S0ix 深度待机（阶段三 · EC 与唤醒表已就位）**：现网基线维持 `pmset sleep 0 disablesleep 1`。演进路径：
  1. ✅ 已将 `SSDT-BAT0` 重构为原生 8-bit `NoLock` 拆字节读写（基于原厂 `DSDT.aml` 精确偏移 `0x80..0xAB`），`efi_reference` 禁用 `ECEnabler.kext`（保留回滚）；本机实测无 `HWEC` `AE_NO_MEMORY` 风暴，无需侵入式重命名 `_QA*`/`BPNT`；
  2. ✅ 已按 FLMH 真实路径（`\_SB.PC00.LPCB.HWEC.{LID,PWRB}`、`GPE 0x6E`）在 `acpi/custom/s0ix/` 生成独立 U 盘测试表（`SSDT-DEEPIDLE` / `SSDT-LID-PRW0` / `SSDT-PWRB-PRW0`）；
  3. 🔄 待单变量 U 盘验证：引入 KMS DarkWake 门禁（防重复 `WillSleep` 与 PCI D3 态 MMIO/ioctl 误触）并配合 Ice Lake CPUID + `S0ixStandby >= 0.6.29` 做纯电池短睡/过夜实测。

### L4：源码真源与自动化门禁（✅ 强制执行）
- **单一真源**：[docs/manifest.json](./manifest.json) 锁定全部上游仓库 SHA、补丁顺序、活跃/回滚 kext 与 ACPI 列表；
- **双向门禁**：`macos/check_invariants.py repo .` 在本地与 CI 中自动核验 `manifest.json`、`efi_reference/OC/config.plist`、`docs/kms/` 补丁无孤儿/无重复、以及 `ci_wifi_repo/build_*.py` 锁定 SHA 一致性；
- **变更红线**：高风险引导/内核/显示切换坚持单变量 + 可回滚，不触碰 Windows 原厂 ESP，不自动重启。
