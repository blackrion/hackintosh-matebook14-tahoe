# FLMH-XX-PCB 现代黑果四层架构（Manifest-Driven v2）

本文件定义华为 MateBook 14 2024（`FLMH-XX-PCB`，Core Ultra 5 125H / Arc Xe-LPG `8086:7D55` / `2880×1920@120Hz` OLED `EDO142` / AX201 `8086:7E40`）在 macOS 26.7.3 Tahoe（`25G342`）上的现代黑果工程架构。

核心演进原则：**把 `docs/manifest.json` 从被动文档升级为可执行单一真源（Executable Single Source of Truth）**——所有活跃构建脚本、公共运行时库、门禁校验与运维探针都围绕同一份清单与四层分层运行，消除跨脚本复制粘贴、SHA 漂移以及活跃 KMS 与历史 Track-1 逻辑混杂。

## 架构总览

```text
+-----------------------------------------------------------------------------+
| L4 清单驱动真源与全链路门禁（Executable SSOT）                               |
|    docs/manifest.json (schema v2) ──▶ ci_wifi_repo/_ci_lib.py (构建消费)    |
|                                   ├──▶ macos/check_invariants.py (双向校验) |
|                                   └──▶ macos/_lib.sh + macos-dev.sh doctor  |
+-----------------------------------------------------------------------------+
| L3 原生协议对齐层（决定日用白果体感）                                        |
|    显示: i915 KMS 无闪屏 fastset / 原子 PLANE_SURF / DPCD 背光 / 3:2 HiDPI  |
|    输入: INTC1083 原生 GPIO 中断触控板（VoodooI2C 2.9.2 + VoodooI2CHID）     |
|    无线: IO80211 原生栈（AX201 MA-B0 API83；AWDL 需移植 MA-B0/MLD 链路）     |
|    电源: 去 ECEnabler 8-bit NoLock SSDT-BAT0 + FLMH 精确 S0ix 唤醒表         |
+-----------------------------------------------------------------------------+
| L2 极薄内核态 + 重逻辑上移用户态（对齐 Apple DriverKit / HAL / XPC 哲学）    |
|    内核: XeGfx 0.0.44 (ESP) + XeGfxDisplay/AGDC/Accel (AuxKC)               |
|    用户态: XeMTLDriver + Mesa ANV + libdrm + IntelXe VideoToolbox 4 路硬解   |
|    媒体: VT 4 路硬解 + HEVC 硬编 · 扩展槽: ACE 1.5 DMIC 伴生栈 (MtlDmic)    |
+-----------------------------------------------------------------------------+
| L1 封存系统卷与原生安全底座（不可妥协的白果底线）                             |
|    /System 100% SSV 封存 · NMTrust 原生 AMFI · SimpleHDA · AuxKC 事务隔离   |
+-----------------------------------------------------------------------------+
```

## 四层设计原则与实现边界

### L1：封存系统卷与原生安全底座（✅ 已落地）
- **红线**：绝不解封 `/System`（保持 Apple SSV 完整性），绝不禁用原生 AMFI；所有第三方驱动与插件仅落在 `OC_ESP`、AuxKC（`/Library/Extensions`）、`/Library/GPUBundles` 与 `/Library/Audio/Plug-Ins/HAL`。
- **现网实现**：`NMTrust.kext`（由 `macos/nmtrust-sync.sh` 生成 `NMTrustList.kext` CDHash 白名单并事务化重建 AuxKC）替代 `AMFIPass.kext`；`SimpleHDA.kext 1.0.3` 替代 `VoodooHDA_BL.kext`；两者在磁盘保留禁用态回滚入口与开机自恢复看门狗 `com.flmh.nmtrust-recover`。

### L2：极薄内核态 + 重逻辑上移用户态（✅ 图形、硬解与 HEVC 硬编已落地 / 🔄 麦克风扩展槽就绪）
- **驱动分层哲学**：内核层仅保留 MMIO/DMA、中断、电源状态回调与极薄 `IOUserClient`；着色器编译、显存分级池、视频编解码、音频 DSP（SOF IPC4）与外设协议统一留在用户态进程/插件，故障仅重启单进程、不引发整机 Kernel Panic 且支持按需断电。
- **图形与显存治理**：
  - 活跃 i915 KMS（`XeGfx 0.0.44` + `XeGfxDisplay` + `XeGfxAGDC` + `XeGfxAccel`）+ `XeMTLDriver` + `Mesa ANV` + `libdrm`；
  - 默认连续 shmem 上限收敛至 `16` 页（`64 KiB`）并保留 `{512, 128, 16, 4}` 阶梯与 `50 ms` 慢扫描自适应退避，规避 XNU `vm_page_find_contiguous` 长时碎片卡顿；
  - `XeMTLDriver` 实行 `WindowServer` 与普通客户端分级显存池、Tile4 `(id, w, h, row)` 四元组回收门禁及共享只读 Mesa FOZ / metallib 缓存；
  - 启动链采用零拷贝 EFI 帧缓冲保留、无闪屏 `fastset` 与原子 `PLANE_SURF` 交接。
- **媒体与扩展槽**：
  - **VideoToolbox 4 路硬解（✅ 实机验证）**：`xegfx-media-gt=3` 常驻开启 Media GT1（6 引擎 + HuC 认证），`H.264 / HEVC 8&10-bit / AV1 / VP9` 全部 `UsingHW=YES` 且零拷贝 `IOSurface` 输出；
  - **内置 PDM 麦克风扩展槽（目标）**：保留 `SimpleHDA` 负责 ALC256 扬声器，按「独立 `IOMatchCategory` 伴生 kext + `root` 守护进程跑 `sof-mtl` IPC4 + CoreAudio `AudioServerPlugIn` + 全双工扬声器桥接」接入（参考上游 `ArlDmic`），录完彻底断电 DSP、零阻塞 S0ix；
  - **HEVC 硬件编码（✅ 实机验证）**：`/Library/GPUBundles/xemtl/libintelxevenc.dylib` 由 XeMTL 插件在初始化和 `VTEncoderXPCService` 里注册（[docs/kms/xemtl-video-encode-register.patch](./kms/xemtl-video-encode-register.patch)），默认走 HEVC，实测 0 错误、122.5 fps（`da4a352`）；`/System` 不动，受 `NMTrust` 管控，`XEMTL_NO_VIDEOENC` 可关闭。H.264 / AV1 硬编默认不开，需要时用 `INTELXEVENC_CODECS` 手动打开；
  - **流畅度观测**：`macos/smooth.sh` 读 accel 逐帧时间线，分别报帧间隔、合成耗时（pop→mark）和等 vblank；自采样快照补丁（[docs/kms/xemtl-self-sample-snapshot.patch](./kms/xemtl-self-sample-snapshot.patch)）在本机让合成慢 4–7 倍，部署时用 `/Library/GPUBundles/.xemtl-no-selfsnap` 关闭（#38）。

### L3：原生协议对齐层（🔄 分阶段单变量演进）
- **显示与输入（✅ 稳定）**：`EDO142` OLED 原生 DPCD 背光、3:2 HiDPI、`INTC1083` 原生 GPIO 触控板（`VoodooI2C 2.9.2` + `VoodooI2CHID`）。
- **无线与生态接力（CNVi S0ix 电源路径已源码确认 / AWDL 受上游固件边界约束）**：现网基线为自研 `AirportItlwm-Tahoe.kext`（AX201 `8086:7E40` MA-B0 API83，`160 MHz`）+ `IntelBTPatcher 2.5.4` + `BlueToolFixup 2.7.2`。已审计上游锁定源码（`VedCloud @ 62de794b` `AirportItlwm::setPowerStateOff() -> disableAdapter() -> iwx_stop`），确认睡前完整停止 CNVi 固件、不阻塞 `SLP_S0`；上游 `ForbiddenItlwm 0.7.0-beta.3` 已将 `8086:7E40 / iwlwifi-ma-*` 标为 `unsupported`，后续若攻 AirDrop 需将 `tahoe-ax201.patch` 的 MA-B0 API83/MLD 链路适配移植至 AWDL 分支。
- **S0ix 深度待机（✅ 原生合盖休眠 + 1.25s 纯开盖秒醒已闭环，全栈已于 `2746435` 升入正式 `OC_ESP`；🔄 下一阶段冲 `PC10 / SLP_S0 > 0%`）**：日常仍维持 `pmset sleep 0 disablesleep 1`（#27），验证过程如下：
  1. ✅ 实机与 `efi_reference` 已启用 Ice Lake CPUID `0x000706E5`（`model=126 stepping=5`），`AirportItlwm-Tahoe` 睡前正常停网卡，本机无独显 / 无 I219-V / 无物理 SD 读卡器，`I2C0` 已合入 LPSS D3 PM 补丁；
  2. ✅ `SSDT-BAT0` 已重构为原生 8-bit `NoLock` 拆字节读写（原厂 `DSDT.aml` 偏移 `0x80..0xAB`），`efi_reference` 禁用 `ECEnabler.kext`（保留回滚位）；
  3. ✅ 已按 FLMH 真实路径（`\_SB.PC00.LPCB.HWEC.{LID,PWRB}`、`GPE 0x6E`）生成 `acpi/custom/s0ix/` 实验表（含 Darwin 独占 `_PRW` 的 `SSDT-LIDWAKE.dsl`），升级 `S0ixStandby v0.8.2`（注入 Meteor Lake `cpu-aa` PMC 门控表 + `s0ix-suggest.sh` 规则引擎 + 菜单栏 App），并通过 `macos/stage-s0ix-usb.sh` Stage 3 + `--xegfx-s0ix-pm` 自动禁用孤儿 `UEFIGraphicsFB.kext`；
  4. ✅ 已落地全栈 S0ix 补丁：`XeGfx` 内核态 i915 D0↔D3hot suspend/resume（[docs/kms/xegfx-s0ix-pm-suspend-resume.patch](./kms/xegfx-s0ix-pm-suspend-resume.patch)）、`XeGfxDisplay` 电源驱动 + 0% OLED 息屏与 `NMXAccel` 竞态修复（[docs/kms/xegfxdisplay-s0ix-pm-and-oled-blank.patch](./kms/xegfxdisplay-s0ix-pm-and-oled-blank.patch)、[docs/kms/xegfxdisplay-wait-accel-before-fb-start.patch](./kms/xegfxdisplay-wait-accel-before-fb-start.patch)）及 `XeGfxAccel` 重复 `WillSleep` 防黑屏补丁（[docs/kms/xegfx-s0ix-dup-willsleep-guard.patch](./kms/xegfx-s0ix-dup-willsleep-guard.patch)）；实测原生 `Clamshell Sleep` + `GPE 0x6e` 纯开盖唤醒 `1.251s`、`susp 1 res 1 / wedged 0x0`、`WindowServer` 连续 4 次冷启动 0 崩溃；
  5. 🔄 下一阶段：待机核心 `CC7=99%`、核显/Wi-Fi/HDA 均已入 `D3`，但整机 `PC10 / SLP_S0` 仍为 `0%`（PMC 阻塞项：`DSP0/DSP1/HDA4-6/CNVI/NPK_VNN` 及 NVMe `CLKREQ#/L1.2`），待长睡稳定性与低功耗阻塞项逐一清理后，再评估放开日常睡眠（去掉 `disablesleep`）。

### L4：清单驱动真源、公共运行时与活跃/历史隔离（✅ 强制执行）
1. **可执行清单驱动构建**：
   - [docs/manifest.json](./manifest.json)（`schema_version: 2`）集中锁定全部 15 项上游仓库 URL/SHA、37 份活跃补丁顺序、OpenCore 活跃/回滚表项，以及 `active` / `legacy_rollback` 组件生命周期分类；
   - [ci_wifi_repo/_ci_lib.py](../ci_wifi_repo/_ci_lib.py) 提供 `load_manifest()`、`manifest_upstream()`、`manifest_rev()`、`manifest_patches()` 与 `apply_patch_series()`；所有活跃构建脚本直接消费清单，**不再在脚本里硬编码重复的 SHA 或补丁列表**；
   - GitHub Actions 各组件 `build-*.yml` 均监听 `docs/manifest.json`，上游升版只需单点修改清单。
2. **共享 Shell 运行时库**：
   - [macos/_lib.sh](../macos/_lib.sh) 统一收敛 `OC_ESP` 三重安全守门（卷名 `OC_ESP` / FAT32 / `>= 450 MB`）、`has_boot_arg`、`kms_stack_active`、`flmh_guard_legacy_prekms`、`sha256_of`、`atomic_write_file`、`atomic_install_file` 与 `read_sysctl_int`，消除 `macos-dev.sh`、`nmtrust-*.sh`、`setup-all.sh`、`activate-gpu-desktop.sh`、`rollback-auxkc.sh` 之间的重复实现（同时保留独立部署脚本的兜底能力）。
3. **活跃 KMS 与历史 Track-1 清晰隔离**：
   - `components.active_builders` / `components.active_ops` 明确列出当前活跃 KMS + 原生 AMFI 栈；
   - `components.legacy_rollback_builders` / `components.legacy_rollback_ops` 明确隔离历史 pre-KMS Track-1（`XeGfx 0.0.48` / `XeGfxAccel 0.9.7` / `NVMTLDriver`），并由 `flmh_guard_legacy_prekms` 防止误覆盖活跃 KMS。
4. **本地与 CI 门禁对齐**：
   - `macos/check_invariants.py repo .` 自动验证 `manifest.json`（含 `docs/kms/`、`ci_wifi_repo/patches/`、`macos/modules/touchpad/` 三处零孤儿补丁、全部上游 SHA 一致性、组件文件存在性及 OpenCore `config.plist` 一致性）；
   - `make test` 是 `.github/workflows/lint-and-test.yml` 的本地超集（本地多跑 workspace 门禁，nvmtl 跑全量而 CI 跑 `--ci` 子集）；
   - `bash macos/macos-dev.sh doctor` 提供单命令四层离线+实机体检（自动发现实时内核参数与清单漂移）；
   - 工作区编排（`Makefile`、`run-tests.py`、`check-workspace.sh`、`seal-golden.sh`）收进仓库 [workspace/](../workspace/README.md)，工作区根目录以链接引用。
5. **上游与依赖跟踪（GitHub）**：
   - [tools/upstream_watch.py](../tools/upstream_watch.py) + `.github/workflows/upstream-watch.yml` 每周一对比清单里全部锁定 SHA（以及 S0ixStandby、ForbiddenItlwm 等只关注不锁定的项目）与上游最新提交，结果写进一个跟踪 Issue（#36）；只报告，不改清单；
   - `.github/dependabot.yml` 每周给 GitHub Actions 的版本升级开 PR；
   - 许可证按目录区分：原创部分为 BSD-2-Clause，补丁沿用上游许可证，见 [LICENSES.md](../LICENSES.md)。
