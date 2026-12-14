# macOS 原生体验与项目实现审查

本报告按 `aa95b51`（macOS Tahoe `26.7.3` / `25G342`）的源码、仓内记录与两份 ACPI 表审查，未改动运行配置，也未做新的实机验收。文中区分源码核实、仓内历史记录与新验收建议，不把源码逻辑或既有说明当成实机结论。

## 先做什么（按依赖顺序）

先保证出问题能恢复，再保证测得准，最后才替换底层实现。

1. **补牢安全写入与 U 盘自检**
   现状下 [flmh deploy](../../flmh#L129-L143) 只查快照命令退出码，[xemtl-swap.sh](../../subsystems/graphics-metal/xemtl-swap.sh#L46-L66) 自身未建快照。需先补齐两者的写前 APFS 快照核验，写入 `OC_ESP` 前另做独立 EFI 备份，未核验禁止写入。同步修复 [flmh usb](../../flmh#L271-L308) 基底复制与 `ocvalidate`，收窄过宽的 `lab-*` 槽清单。验收看写前输出核验后的新快照名、空白 U 盘经 `./flmh usb` 能冷启进桌面。`git revert` 仅撤回脚本改动，不恢复已写入系统的内容。已写入系统盘或 `OC_ESP` 的变更须靠核验过的 APFS 快照与独立 EFI 备份回退，U 盘实验拔盘即回内置 `OC_ESP`。
2. **修准观测工具并补构建登记**
   重写 [desktop-ready-probe.sh](../../platform/tools/desktop-ready-probe.sh#L92-L105) 与 [smooth.sh](../../platform/tools/smooth.sh#L34-L50)，把 [FLMHHybridPM](../../subsystems/cpu-pm/hybridpm/FLMHHybridPM.cpp#L485-L535) 和 [build.sh](../../subsystems/cpu-pm/hybridpm/build.sh) 补登进 [manifest.json](../../platform/manifest.json#L289-L326) 的 `active_builders`，对齐 MADT Type 0 与 Type 9 两套校验。验收看离线单测覆盖边界且清单可复现编译。回退按单次 PR 撤回，不碰系统分区。
3. **单变量推进原生语义改造**
   每次重启只改一层，依次处理 Bootguard 跨进程信号、Metal QoS 和 U 盘隔离下的 MADT 或调度对比。验收看冷启无误杀且高负载交互不退化。回退方面，用户态靠 `xemtl-swap.sh rollback` 配写前核验的 APFS 快照，内核与 ACPI 拔 U 盘或按 `Option` 进 `OC-GOLDEN`。

## 保留

- **核心驱动与救援槽**
  保留 [config.plist](../../efi/reference/OC/config.plist#L1-L142)、`XeGfx 0.0.44` 主切片、K4、PSR1、DC5、Mesa ANV 与只读 FOZ、`SimpleHDA 1.0.3`、`VoodooI2C 2.9.2`、`AirportItlwm-Tahoe`、`BlueToolFixup`、`BTLEAdvFixup`、[NMTrust](../../subsystems/security/nmtrust-sync.sh#L210-L299) 及 `OC-GOLDEN`（[oc_golden.py](../../platform/tools/oc_golden.py#L69-L127)）、`AMFIPass`、`VoodooHDA_BL`、`IntelBTPatcher` 回退槽。源码确有 K4（[03-boot-display-handoff.patch](../../subsystems/display-kms/patches/slices/03-boot-display-handoff.patch#L944-L975)）与 PSR1/DC5 实现，但 [README](../../README.md#L18-L21) 叙述不能当作无闪黑实测，需单独看冷启与亮屏表现。
- **CPU 适配与混合调度**
  保留 `FLMHHybridPM 0.4.0`、`CPUFriend`、`flmh-perf.sh` 与 `IntelHybridCores 0.5.0`（[stage_hybridcores.py](../../subsystems/cpu-pm/stage_hybridcores.py#L43-L111)）。源码（[FLMHHybridPM.cpp](../../subsystems/cpu-pm/hybridpm/FLMHHybridPM.cpp#L485-L535)）和构建脚本（[build.sh](../../subsystems/cpu-pm/hybridpm/build.sh)）都在，[manifest.json](../../platform/manifest.json#L289-L326) 缺的是 `active_builders` 注册，不同于缺少源码。更换调度实现时，单独比较冷启动可靠性、前台响应和后台吞吐。开机故障与运行时失联分开排查。
- **回退、白名单、ICC 与局部刷新**
  保留 Bootguard 90 秒自动回退。保留 [nvmtl-allow.txt](../../subsystems/security/nvmtl-allow.txt#L1-L55) 现有策略，按进程实测逐步缩减特例，不笼统削减白名单。保留 `edo142_icc.py`，明确它只是预设 sRGB 而非仪器校色。保留 `selfsnap` 局部刷新纠错与可控对照。
- **增量槽、外部契约与离线校验**
  [daily-lts.json](../../efi/slots/daily-lts.json#L5-L8) 是仅覆盖 ACPI 和 Kexts 的增量叠加，保留目标盘的 `config.plist`。保留 [huawei_wmi.py](../../subsystems/platform-ec/huawei_wmi.py#L64-L80) 的离线独立校验价值（实控在 [FLMHHybridPM.cpp](../../subsystems/cpu-pm/hybridpm/FLMHHybridPM.cpp#L485-L535)），保留 [dual_boot_sync.py](../../subsystems/platform-ec/dual_boot_sync.py#L48-L83) 的双系统只读对账与 `disk0s1` 零触碰护栏。
- **实验槽定位与 CI 门禁**
  [lab-awdl.json](../../efi/slots/lab-awdl.json#L7-L26) 含驱动注册与禁用冲突驱动，并非空壳，等 API83 适配成熟再测。[lab-media-vt.json](../../efi/slots/lab-media-vt.json#L8-L26) 只作 U 盘暂存，需对齐 [build_videotoolbox_flmh.py](../../subsystems/media/build_videotoolbox_flmh.py#L197-L238) 产出。无构建器的 [lab-audio-sof.json](../../efi/slots/lab-audio-sof.json#L7-L22) 和 [lab-ridgekey.json](../../efi/slots/lab-ridgekey.json#L7-L14) 继续冻结。保留 [check_invariants.py](../../platform/tools/check_invariants.py#L249-L286)、[check_tahoe_abi.py](../../platform/tools/check_tahoe_abi.py#L87-L114)、[ci_builds.py](../../platform/tools/ci_builds.py#L13-L48)、[lint-and-test.yml](../../.github/workflows/lint-and-test.yml#L25-L66) 和 [upstream-watch.yml](../../.github/workflows/upstream-watch.yml#L15-L36)，同时明确 CI 不能代替实机验证。

## 替换

- **MADT 校验对齐与审慎评估**
  两份二进制已逐项核对，日常表是 Type 0，首项为 `APIC 32 / UID 0`，实验表是 Type 9，首项为 `APIC 0 / UID 1`，`APIC 32` 仍为 `UID 0`。现阶段 [check_invariants.py](../../platform/tools/check_invariants.py#L249-L286) 只计 Type 0，[x2apic_madt.py](../../subsystems/acpi/x2apic_madt.py#L89-L135) 单独验 Type 9。先对齐两套验证并保留 BSP 与屏蔽 LP-E 64/66 守卫。历史记录 [CPU 0 报告](./2026-12-10-cpu0-rendezvous-panics.md#L3-L17) 表明零写 NVRAM 下仍会 panic，不能把 `CPUFriend` 或 APIC 表差异断言成病因，也无证据断定换表即可解决 NMI。禁止用 `spindump` 等危险方式复现。实验须 U 盘单变量验证，异常拔盘回退。
- **Bootguard 跨进程信号改走内核或 IORegistry**
  [03-boot-display-handoff.patch](../../subsystems/display-kms/patches/slices/03-boot-display-handoff.patch#L2052-L2099) 中的强杀仅限异常救援路径，识别到活跃用户会跳过，但状态为 `unknown` 时应保守处理避免误杀。用 `IORegistry` 或内核属性替换 `/private/tmp/xemtl-ws-nowait` 文件信号，多轮冷启无误杀后再删旧信号，异常靠 90 秒回退恢复。
- **S0ix U 盘脚本并入统一制盘**
  `flmh usb` 具备完整基底克隆与 `ocvalidate`，且通过原有 3 阶段、旧版拒绝与目标保护等价测试后，再用统一命令替换 [stage-s0ix-usb.sh](../../subsystems/power-s0ix/stage-s0ix-usb.sh#L129-L147)。验过 U 盘冷启再迁，异常 `git revert` 仅撤回脚本，已写入 U 盘内容需重刷或拔盘回退。

## 重写

- **写前快照核验与 ESP 独立备份**
  两者职责不同须分开落地。现状是 [flmh deploy](../../flmh#L129-L143) 只查快照命令退出码，[xemtl-swap.sh](../../subsystems/graphics-metal/xemtl-swap.sh#L46-L66)（实际目标是 `XeMTLDriver.bundle` 内的二进制）自身没有建快照。修改 `/Library/Extensions`、`/Library/GPUBundles` 或 AuxKC 前，两者都必须建 APFS 快照并用 `tmutil listlocalsnapshots /` 核验新快照存在。修改 FAT32 的 `OC_ESP` 前另做独立 EFI 备份，确保随时能进 `OC-GOLDEN`。未完成核验禁止写入。
- **USB 完整性检查与 `lab-*` 清单**
  [flmh usb](../../flmh#L271-L308) 会拷模板并叠加实验文件，但缺少完整引导基底，[efi/README.md](../../efi/README.md#L3-L5) 也注明空白 U 盘无法直启。重写为先克隆完整可用基底、叠加目标槽再跑 `ocvalidate`。把 [lab-wireless.json](../../efi/slots/lab-wireless.json#L6-L8)、[lab-graphics.json](../../efi/slots/lab-graphics.json#L8) 和 [lab-s0ix.json](../../efi/slots/lab-s0ix.json#L9) 改为精确文件清单，避免混入 `.zip`、JSON 或 `.dsl` 源码。
- **图形 QoS 策略**
  [NVMTLQoS.m](../../subsystems/display-kms/patches/slices/08-xemtl-safety-video-qos.patch#L312-L389) 与 [xemtl_qos_model.h](../../subsystems/graphics-metal/xemtl_qos_model.h#L12-L23) 当前靠 13 个固定进程名分类（含交互进程 `Spotlight`），且分类逻辑忽略 `frontmost` 参数（`nvmtl_qos_is_frontmost()` 恒返 0），后台限速同步睡眠存在阻塞提交风险（仅标出源码风险，不宣称已造成实机卡顿）。建议改用系统任务优先级作信号。验收需在后台照片分析负载下，同时核对前台滚动 `p95` 与后台处理进度，异常用 `xemtl-swap.sh rollback` 配 APFS 快照回退。
- **测量脚本与硬解状态校验**
  重写 [desktop-ready-probe.sh](../../platform/tools/desktop-ready-probe.sh#L92-L105)。窗口存在不证明内容就绪，需观察页面专属控件或实际画面。空操作、错页、无权限分别报告未证实或超时，不能把不可观测误判为系统失败。重写 [smooth.sh](../../platform/tools/smooth.sh#L34-L50)（含 [速率计算](../../platform/tools/smooth.sh#L88-L92)）。连续动画与静止场景分开测。`-1` 行在分子与分母中同步排除，保留真实长帧。`p95` 为建议新增指标，且不与实屏掉帧画等号。另注 [macos-dev.sh](../tools/macos-dev.sh#L80-L88) 中 `media-gt-on` 为 `1` 不构成硬解生效证据，仍须按四类媒体流实测。

## 删除

- **Bootguard 旧文件信号**
  内核或 `IORegistry` 信号经多轮冷启验稳后，删除 `/private/tmp/xemtl-ws-nowait` 及对应检查。
- **`selfsnap` 按秒轮询开关**
  只在替代对照方案可用后，删除 [09-xemtl-render-correctness.patch](../../subsystems/display-kms/patches/slices/09-xemtl-render-correctness.patch#L204-L216) 中每秒 `access` 轮询 `.xemtl-no-selfsnap` 的代码。保留局部刷新纠错与可控对照，异常靠 `xemtl-swap.sh rollback` 回退。
- **测量脚本假成功逻辑**
  删除 [desktop-ready-probe.sh](../../platform/tools/desktop-ready-probe.sh#L167-L194) 中以 `sleep 0.8` 充当就绪的定时假成功，以及 `--no-quit` 结尾仍退出的矛盾代码。

## 机主体验验收清单（待实机补齐）

按原生场景和反例逐项实测，未通过前不切日常配置，随时按对应回退还原。

- **显示、动效与硬解**
  在 `1536×1024@120Hz` 下核验冷启、亮屏、切分辨率无持续闪黑或花屏，常用透明效果、拖窗与切桌面流畅稳定。VideoToolbox 的硬件编解码路径（H.264、HEVC、AV1、VP9 硬解和 HEVC 硬编）须用实际硬件会话和结果画面核对，不只看能否播放。
- **触控板与功能键**
  多指手势顺滑，唤醒后首触即响（反例为前几次触摸无反应或跳指针，源码见 [build_voodooi2c_flmh.py](../../subsystems/input/touchpad/build_voodooi2c_flmh.py#L123-L209) 与 [VoodooI2CHID-glitch-guard.patch](../../subsystems/input/touchpad/VoodooI2CHID-glitch-guard.patch#L17-L80)），顶部亮度、音量、静音功能键正常。
- **音频、通话与外设边界**
  扬声器、有线耳机与蓝牙耳机切换正常，USB 摄像头通话稳定。内置麦在 Windows 11 同样无声（历史记录 [audio README](../../subsystems/audio/README.md#L15-L19)），暂缓排查。USB-C DP 外接屏按热插拔、EDID 读取、独立画面输出逐级验收。指纹 `SIL6250` 未支持。
- **AirDrop 与无线**
  AirDrop 走 API83 独立适配，实测休眠或断线重连后的双向传输，且确认日常 Wi-Fi 吞吐与稳定性不退化。
- **睡眠（S0ix）与功耗**
  历史记录（[README](../../README.md#L27)）仅测通合盖快醒。需单独评估低功耗状态（`PC10 / SLP_S0 > 0%`）、整夜掉电和开盖即可操作三项，任一未过继续保持 `disablesleep=1`。合盖与低负载下单独测功耗、风扇行为和续航，避免只盯峰值。
