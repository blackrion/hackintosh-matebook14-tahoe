# 2026-12-10 CPU 0 不响应 rendezvous / NMI 的 panic：根因排查

## 2026-12-20 实机闭环与诊断工具解禁

[切片 49](../../subsystems/display-kms/patches/slices/49-kernel-rcu-grace-period.patch) 将 `XeGfx` LinuxKPI RCU 同步等待移出关中断的全局 `thread_lock` 后，已于 2026-12-20 经外置 U 盘冷启验证并落盘至内盘 `OC_ESP`（加载 UUID `31F6A124-5F4D-3B2E-B4DF-783D7B430727`）：

- 冷启高负载下 `debug.xegfx_irq_max_us` 由原版 `9708 µs`（日常 `582–651 µs`）压至 **`3–8 µs`**，422,731 次 GPU 中断 `long=0`。
- 经机主授权完成三阶渐进受控实测（精确覆盖 12-10 触发条件并叠加更高 GPU/RCU 回收压力）：
  1. `sudo spindump -notarget 1`：101 次全核 `Stackshots`（16 CPUs），`rc=0`，`irq_max=8 µs`。
  2. 后台并发 31 轮 `metal_native_contract --skip-vision --descriptor-pressure`（高频触发 GPU/DRM `call_rcu` 与 `intel_breadcrumbs` 读区）+ `sudo spindump -notarget 10`：1,000 次 10 ms 密集全核 `Stackshots`（16 CPUs），`rc=0`，`irq_max=8 µs`，`long=0`。
  3. `sudo fs_usage -w` 5 秒采集：完整捕获 4,055 条内核/系统调用事件，`irq_max=8 µs`，`long=0`。
- 全程 0 panic、0 掉核。按本报告第 57 行既定条件，正式解除 `AGENTS.md` 与 `platform/tools/check_invariants.py` 中对 `spindump`、`stackshot`、`fs_usage` 的禁用门禁；后续跨多轮冷启与 S0ix 睡醒继续复测巩固至 `M7`（历史排查过程按时间保留在下文供档案备查）。

## 2026-12-19 补充

[切片 49 的离线验证](2026-12-19-native-experience.md)覆盖了一种可能的互等。XeGfx 的 RCU 同步者原来持有屏蔽普通中断的线程锁，等待远端读者退出。若远端读者已响应全核暂停而停驻，同步者便无法响应同一轮普通核间中断。XNU 25G342 的重发分支仍可能是普通 IPI，故障文本中的 NMI 不能单独确定实际投递类型。候选改用 CK 原有的宽限期等待，保留所有旧读者的保护与调用者原有中断状态。历史故障缺少事发时各核执行位置，仍未定因。下面的旧判断按时间保留，不解除诊断禁令。

## ⚠️ 2026-12-10 11:43 更正：NVRAM 只是诱因之一，CPU 0 还有别的失联原因

在已经确认运行时零 NVRAM 写入的状态下，机主同意后受控跑了一次 `sudo spindump -notarget 10`，结果**同样 panic**（`Kernel-2026-12-10-114326.panic`）：`mp_kdp_enter() NMI pending on cpus: 0 1`，`expected 16 acks but received 15`，panic 后 CPU 0 一直不回来，机器卡死，只能强制关机。所以：

- 高频写 NVRAM（SMM）确实会让整机停顿，也确实放大了 12-03 到 12-06 的 panic 频率，但**不是唯一原因**：没有 NVRAM 写入时，CPU 0 照样会在 stackshot 的 NMI 汇合里失联。
- spindump、fs_usage、IntelSpeedShiftEPP **继续禁用**。macOS 自己也会调 spindump（比如关机卡住时生成的 `shutdown_stall` 报告，今天出现过 3 次，都没出事），所以日常也有小概率撞上。
- 下一步要回答的是"CPU 0 当时在干什么"。CPU 0 是 BSP（APIC 32），GPU 的 MSI 中断也在它上面处理。候选原因：只发给 BSP 的 SMI（要看 `MSR_SMI_COUNT` 0x34 是否只在 CPU 0 上涨），一次永远不返回的 MMIO 读，或者 IPI/NMI 的 APIC 目标路由有问题。打算用 FLMHHybridPM 的 XCPM 钩子（每个核每秒都会跑上千次）记录每个核的 SMI 计数和"两次钩子之间最长消失了多久"，不靠 rendezvous 也能看出 CPU 0 有没有周期性失联。

## 2026-12-17 25G342 KDK 核验与驱动侧修复补充

1. **暂停 `lab-x2apic-nmi`（MADT Type 9）实验**：反汇编 `25G342` KDK 证实，内核 `_acpi_count_enabled_logical_processors` 与 `AppleACPIPlatform.kext` `AppleACPICPU::startSerialized` **均只识别 Type 0 处理器记录并跳过所有非 Type 0 记录**；跨核调试 NMI 由 `_lapic_send_nmi` 通过 x2APIC ICR MSR `0x830` 投递，不依赖 MADT Type 4/10 LINT1。因此应继续保留现行 Type 0 + Type 4 的 `APIC-FLMH-BSP0.aml`，不要在无内核枚举补丁的情况下推广 Type 9 表。
2. **日志口径解释与 SMI 核查**：`25G342` `mp_kdp_enter` 先逐核打印 `+0x151c` pending 位再重读全局 `_mp_kdp_ncpus`，可解释 `NMI pending on cpus: 0 1` 与 `expected 16 acks but received 15` 同时出现；实机 `debug.flmhpm.percpu` 显示 16 核 `MSR_SMI_COUNT` 一致，排除单核（仅 BSP）SMI 风暴。
3. **驱动侧硬中断缺陷已修（Slice 28）**：审计发现 `xg_pci_filter → xg_irqoff_mark → curthread` 在硬中断过滤器上下文可能触发 `IOMallocZero` / `lck_spin_alloc_init`，且 `xg_curthread` / `xg_dpcpu_block` 竞争分支在关中断持自旋锁期间调用 `IOFree`。该缺陷已由 [28 切片](../../subsystems/display-kms/patches/slices/28-kernel-irq-boost-restore.patch) 修复。由于普通关中断本身不屏蔽硬件 NMI，在重建内核并完成受控实机复测前，仍维持 `spindump` / `fs_usage` 禁令。

## 结论

本机 15 次内核 panic 里，12 次是同一种：系统要所有 CPU 汇合（rendezvous），或者调试器发 NMI 要所有 CPU 应答时，**只有 CPU 0 不应答**，连 NMI 都叫不醒（`15 of 16 responses`、`expected 16 acks but received 15`、`NMI pending on cpus: 0 …`）。CPU 0 是 BSP（APIC 32，P 核）。

最符合证据的解释：**写 NVRAM 时，华为固件在 SMM 里擦写 SPI flash，期间 CPU 0 不响应包括 NMI 在内的任何中断。**而 XeGfx 的 `xegfx.nvram_trace=1` 会每 250 ms 写一次 NVRAM（`xg_kext.cpp`：stage 进行中写 `xegfx-step` 并立刻同步）。

IntelSpeedShiftEPP（rendezvous 写 EPP）、spindump / fs_usage（stackshot 走 `mp_kdp_enter` 的 NMI）、TLB shootdown 都要所有 CPU 应答，所以都是**触发者**，不是根因：只要恰好碰上 CPU 0 卡在 SMM 里，就会超时 panic。

## 证据

| 日期 | 类型 | 不应答的 CPU | 当时在做什么 |
| --- | --- | --- | --- |
| 12-03 13:54 | mp_kdp_enter NMI 超时 | 0 | spindump |
| 12-04 09:58 | 同上 | 0, 3 | sandboxd |
| 12-04 14:11 → 12-06 11:58（7 次） | `mp_rv_action() entry: 15 of 16` | 1 颗（NMI 也补救不了） | head、WindowServer、mediaanalysisd、kernel_task（XeGfx `signal_irq_work`）等，五花八门 |
| 12-06 17:52 | 页错误（IOReport/IOHID） | — | pmset |
| 12-08 16:57 | mp_kdp_enter NMI 超时 | 0, 1 | fs_usage |
| 12-08 19:15 / 19:31 | XeGfx 页错误 | — | 另一个 bug |
| 12-09 16:44 / 18:45 | `thread_invoke: preemption_level 1`（持自旋锁时阻塞） | 0, 2 / 0, 9 | 已由 `0288b6a`（malloc critnest nowait）修掉 |

- 时间线：12-03 到 12-06 期间 `nvram_trace` 是开着的，发生了 9 次 rendezvous/NMI 类 panic；12-07 `89c2eea` 把它关掉（同时加了 `irqoff_check=0`），之后这类 panic 只剩 1 次（12-08 fs_usage）。12-09 18:45 之后一次 panic 都没有。
- 实测（同一台机、25G342）：16 个线程各自循环 sleep 1 ms，记录唤醒最多迟到多久。

  | 条件 | 最坏迟到 |
  | --- | --- |
  | 空闲 | 0.33 ms |
  | 图形满载 60 s | 1.4 ms |
  | 期间写 3 次 NVRAM（每次 30–58 ms） | **11.3 ms**，比 120 Hz 的一帧还长 |

  一次普通的 NVRAM 写就能让整机停顿 11 ms；碰上 flash 回收（GC）时 SMM 停得更久，就会超过 rendezvous 的超时。
- 现状：正常使用 3 分钟内 NVRAM 零写入（每 10 s 快照对比）。调音量不会立刻写 NVRAM（macOS 关机时才写 `SystemAudioVolume`，和白果一样）。XeGfxDisplay 只在开机写 `xegfx-disp-starts`、关机写 `xegfx-b1-user-pct`。

## 对齐白果的处理

1. **运行时不写 NVRAM**：`xegfx.nvram_trace=0` 本来就是 `check_invariants.py` 要求的 boot-arg，这里补上原因。以后诊断用的 trace 一律写磁盘或内核日志，不要写 NVRAM。开机保护的 NVRAM 写入只发生在开机和失败回退时，可以接受。
2. **rendezvous 本身不是禁区**：FLMHHybridPM 不用 rendezvous 是为了少一个依赖，不是因为 rendezvous 本身有毒。真正要避免的是高频写 NVRAM。
3. **spindump / fs_usage / IntelSpeedShiftEPP 的禁令**：~~根因已经消除~~（见上面的更正：实测仍会 panic，禁令保留）。白果的卡死报告（hang report）、活动监视器的"取样/spindump"都依赖它，下一步应在机主同意的时间点做一次受控实测，通过后解除 `check_invariants.py` 里的 spindump 禁令。IntelSpeedShiftEPP 不必再用，EPP 已由 FLMHHybridPM 设置。

## 复现方法

```bash
cc -O2 -o /tmp/lat subsystems/graphics-metal/latency/lat.c   # 16 线程 sleep 1 ms 的唤醒迟到探针
/tmp/lat 16 6 & for i in 1 2 3; do sudo nvram flmh-smi-probe=%01; sudo nvram -d flmh-smi-probe; done; wait
```

`subsystems/graphics-metal/latency/lat.c`：每个线程在 N 秒内循环 `usleep(1000)`，记录 `实际耗时 − 1 ms` 的最大值，最后输出所有线程里最大的那个。
