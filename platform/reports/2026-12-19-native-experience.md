# 编译响应、图形内存和视频首帧

2026-12-19，Tahoe 26.7.3（25G342），Intel 8086:7d55。基线为 `d83b301`。本机分别测了独立加载的用户态候选、当前系统的播放器和桌面。内核候选只做离线验证。没有同版本原生 Mac 对照，不能据此给整机打分。

## 哪些等待变短了

使用同一套固定上游，A 为基线插件与本机原 ANV，B 为切片 50–52 和从干净源码两遍链接的 ANV。两组的 libdrm、翻译器相同。新进程交替执行 AB 和 BA，每组 8 轮，表中为中位数。Metal 探针核对加载的插件路径，Vulkan 运行日志核对实际 ICD 路径。没有清空个人缓存。

| 实机隔离场景 | A | B | 如何理解 |
|---|---:|---:|---|
| 异步创建源码库，调用返回 | 81.83 ms | 0.51 ms | 调用者可以继续处理下一件事 |
| 同次请求到库可用 | 81.86 ms | 82.75 ms | 编译仍有成本，受编译服务缓存影响 |
| 异步函数常量特化，调用返回 | 4.60 ms | 0.032 ms | 提交后立即改写原对象，读回仍应使用原值 |
| 首次创建计算管线 | 88.00 ms | 73.68 ms | 单个轻量计算核，前置库已建好 |
| 同一进程第一次计算完成后的物理占用 | 52.74 MiB | 21.18 MiB | 自进程 `TASK_VM_INFO.phys_footprint`，不能外推整机节省量 |
| 8 个命令缓冲先编码后一起提交 | 117.04 ms | 4.54 ms | 包含准备、回调与读回，未将其当作单帧耗时 |
| 上述短批之后再写 1,024 张纹理并读回两轮 | 82.79 ms | 97.19 ms | 此项慢 14.40 ms，A 在短批中已提前扩池 |

另外让长批独立启动，每组 8 个新进程、各执行 6 次。首轮 A/B 为 361.26/218.54 ms，随后 40 轮各自的中位数为 54.11/53.25 ms。长批稳定吞吐未见改善。缩小首池的实验版把扩池等待推到大任务，已撤掉。

### 编译与回调

[切片 50](../../subsystems/display-kms/patches/slices/50-xemtl-async-library-and-functions.patch) 把源码库、按名称和按描述符创建函数的异步请求交给现有有界编译队列。入口复制输入，回调在队列外执行，防止单个槽被等待嵌套请求的回调占住。[异步编译测试](../../tests/metal_async_compile.m) 每轮 4 次回调，A 有 3 次在主线程内联执行，B 为 0。两组 GPU 读回均为 77、91，缺失函数均返回错误。回调线程是这个实现的验证条件。

### 描述符与内存

[ANV 修正](../../subsystems/graphics-metal/patches/mesa-anv-descriptor-layout-and-demand-zero.patch) 按 [Vulkan 规范](https://docs.vulkan.org/refpages/latest/refpages/source/VkMutableDescriptorTypeCreateInfoEXT.html) 用原始数组位置取可变类型列表。绑定编号 480 可以排在数组第 0 位。此前排序后按编号取类型，测得每组在采样器堆中需要 5,120 字节，建池预算只有 1,024 字节。[独立 Vulkan 复现](../../tests/anv_descriptor_capacity.c) 里，连续编号两版均分到 256/256，稀疏编号从 51/256 提升到 256/256，重置池后结果相同。Darwin 上默认分配器使用 `calloc` 保证零值并允许按需分配物理页，显式分配器仍走原回调。

[切片 51](../../subsystems/display-kms/patches/slices/51-xemtl-adaptive-descriptor-batches.patch) 让普通应用按每个命令缓冲的实际用量从 8 组逐步增至 64 组，归还前减少闲置预留。大批申请失败后，较小的批次可以利用余量。WindowServer 默认仍为 64，池大小、总容量和完成见证保持不变。只更新插件而保留旧 ANV 时，长批仍可能碰到原有提前扩池问题。建议配对验证、部署和回退。

### 静置后的首个请求

[切片 52](../../subsystems/display-kms/patches/slices/52-xemtl-compact-first-allocations.patch) 缩小普通应用共享缓冲池的首块和新命令缓冲的首张地址表页。后续仍按原块大小增长。满页判断以实际页容量为准，允许 16 槽与 256 槽混合回收。空闲回收、内存压力响应和 WindowServer 默认档位均保留。

把回收间隔仅在两个隔离进程内设为 550 ms，每轮空闲 1 秒。切片 51 与 52 各 6 组、各 39 次已确认回收后的操作。首个双队列事件与 4,096 个数值读回的耗时中位数为 9.52 / 4.65 ms，P95 为 12.86 / 8.06 ms。同轮整批工作中位数为 22.65 / 16.91 ms。此处有计算、同步与读回，不能当作桌面首帧延迟。

### 图形兼容性

- 独立插件与新 ANV 在正常模式和 Vulkan 核心、同步校验下通过 7/7 项，另测异步编译、自采样、分离深度和模板、29 项 blit 读回及光线查询。开启完整内存档位及关闭池复用的隔离对照也通过。没有在系统应用中全局设置测试开关。
- 用当前系统插件分别加载原 ANV 与候选 ANV，通过 Core Image 对 1080p 本地图案做 15 种操作，各重复 3 轮，与同机软件渲染逐通道比较，最大差 1/255。直接载入独立插件时出现 ObjC 重复类告警，该组未用于这个结论。

## 首次打开视频

系统 AVPlayer 播放本地生成的 1080p60 HEVC Main 10，无声，使用 BGRA 视频输出。按媒体时间戳去重，每轮 120/120，抽样黑帧为 0。每组 3 个独立用户缓存目录，从 `play` 请求到首张输出图像计时，单独记录素材就绪时间。未测物理显示延迟、全屏切换或音画同步。

| 首次播放前的用户缓存 | 首帧时间 | 中位数 |
|---|---|---:|
| 新建目录 | 9,373 / 9,446 / 8,630 ms | 9,373 ms |
| 独立进程先做系统像素转换 | 355 / 367 / 342 ms | 355 ms |

首包已解出时还要编译 `VTMTSComputeFunction`、反射和采样器变体。验证时先做 `x420`、`420v` 转换，随后播放器三类缓存均命中。正式[像素转换用例](../../tests/vt_pixel_transfer.m) 另外覆盖 `xf20`、`420f`，检查四种输出每个像素的灰度与透明度。准备本身有成本，空目录下两个 10 位转换分别用了约 8.9 和 9.2 秒。它只在当前用户能复用相同驱动缓存的场景生效，应用私有沙盒和更换翻译器后要另验。

直接首次强制 VT 硬解仍为 0/5（`-12906`）。先取 Metal 设备与受控宿主注册分别为 5/5，每路 60 张不同时间戳。两类冷启问题分开验收。[媒体说明](../../subsystems/media/README.md) 记录了具体命令及限制。

**反复定位通过。** 用系统 AVPlayer 在 30 秒的本地 H.264、HEVC 和 HEVC Main 10 样本上各执行 20 次零容差定位，覆盖倒退、片段交界和接近片尾。直接取原生双平面图像，60/60 次时间戳匹配，按行去除填充后的像素均与独立 FFmpeg 软解对应帧一致。定位完成并取得图像的耗时中位数依次为 39.67、12.03、12.64 ms。这是同机系统路径，未替换全局驱动。

**长片仍有缺口。** 当前系统用 3 段各 30 秒的循环样本测试，H.264、HEVC、HEVC Main 10 的解码完成记录各有 1,800 条。主线程轮询视频输出分别收到 1,785、1,785、1,782 个时间戳，未计到黑帧。换独立队列按 120 Hz 拉取仍少 8–9 帧，最大定时器间隔约 68–82 ms，单次取图峰值不足 0.3 ms。屏幕当时休眠，未获得物理显示回调。这是拉取未全收，尚不能归因到解码器丢帧。另一次并发 30 秒内置音频静音测试没有过载或迟到，不代表蓝牙通话或连续听感已验证。

配套媒体库与系统版本逐字节一致，放在暂存 ANV 旁单独验证。H.264 硬编和 B 帧软解读回通过，HEVC 长 GOP、码率、重排和 10 位共 17 组、每组 120 帧通过。AV1 专项含 8/10 位、胶片颗粒与无颗粒，另用 Vulkan 校验层检查共享复制路径。没有借此推断第三方应用的编解码路径。

## 还需要实机验收的部分

- 当前桌面 120 Hz，6 秒受控动画的翻帧计数为 119.8/s，最小化与恢复 6 次平均 104.8/s，运动段最长间隔 41.8 ms。部分间隔在入队前已经拉长。驱动环形缓冲只保留稳态最后 200 行。这批测量不能证明候选已改善 WindowServer。
- [切片 49](../../subsystems/display-kms/patches/slices/49-kernel-rcu-grace-period.patch) 保留旧读者的宽限期，去掉关中断持有线程锁的等待。内核 424/424 个编译单元通过，链接、KPI、固件和签名检查通过。用户态回放 128 轮 RCU/SRCU 双写者、384 次回调通过。尚不能确认历史 [CPU 0 故障](2026-12-10-cpu0-rendezvous-panics.md) 的原因。保留诊断禁令与日常禁睡，内核仅供后续独立 U 盘单变量验证。
- 临时目录完成真实插件和 ANV 换装及逐字节回退。三次信任清单预演均扫描 37 个 Mach-O、25 个唯一哈希，回退清单与原始清单逐字节相同。隔离测试未执行真实快照与信任刷新。故障注入覆盖校验不一致、依赖变化、同步失败与补偿失败。实装前按[恢复手册](../../docs/runbooks/recovery.md)办理。新 ANV 的 pipelineCacheUUID 有变化，旧缓存命中情况不可沿用。

## 保护与恢复

- 独立进程在 512 轮跨队列、堆纹理复用和数值读回期间调用驱动自己的回收测试入口。共处理 168 次警告和 168 次严重压力请求，未触发全系统内存压力，未观察到错误结果。这是回收路径验证，不能当作物理内存耗尽测试。
- 配对操作会核对候选和已安装 libdrm 的身份，备份及回退包含 ANV。读取旧 AuxKC 清单失败时中止，若写入新集合后 Preboot 同步失败，错误会传给换装脚本，以便恢复原文件并重新同步。没有改变内核信任条件。
- [电池温度补充表](../../subsystems/acpi/sources/SSDT-BTMP.dsl)在解释器中用项目 DSDT 与 SSDT-BAT0 回放 8 组输入（后于 2026-12-20 经外置 U 盘冷启实测转正，见下方补录）。

## 2026-12-20 过夜压测、实装冷启与 U 盘验证补录

- **过夜双路压测（0 错误）**：切片 51（约 8.2 小时，1,960 轮 / 10,166 次检查）与切片 52（约 8.1 小时，1,932 轮 / 10,022 次检查）均以 0 错误完成；每轮静置 15 秒触发空闲回收后的首个任务耗时由中位 `10.96 ms`（P95 `15.82 ms` / Max `52.77 ms`）降至 `6.15 ms`（P95 `11.42 ms` / Max `23.80 ms`），GPU 已分配计数全程恒定 `0.258 MiB`。
- **用户态实装与重启冷验**：在验证写前 APFS 快照与备份后完成 `XeMTLDriver`（切片 50–52）与干净两遍链接 ANV 配对部署及 `NMTrustList`/`AuxKC` 同步。冷重启后线上直测 ANV 稀疏/密集绑定均为 `256/256`，`metal_async_compile` 调用返回 `0.388 ms`（主线程回调 `0/4`，读回 `77/91`），`native_parity.py --with-vt` 实测 `metal_mps_vision` `7/7`、`vt_pixel_transfer` `4/4`、`coreaudio_rt` 0 xruns、`display_smoothness` 120 Hz 全过，开机后 0 崩溃（仅已知 `SleepDisabled=0` 与 raw VT 冷启 `-12906`）。
- **外置 U 盘实机验收与内盘落盘**：
  1. `SSDT-BTMP.aml`（单独首轮 U 盘冷启）：`AppleSmartBattery.Temperature` 由原写死默认值 `2931`（20.0 °C）转为真机 EC `B0TM` 读数 `3058`（32.65 °C），拔电放电（`-3060 mA` @ `11.925 V`）实时升至 `3065`（33.35 °C），复插电 `3067`，0 条 ACPI/EC 错误。已转正至 `subsystems/acpi/sources/SSDT-BTMP.dsl` 与 `efi/reference/OC/ACPI/SSDT-BTMP.aml`。
  2. 切片 49 `XeGfx.kext`（U 盘冷启，UUID `31F6A124-5F4D-3B2E-B4DF-783D7B430727`）：在开机高负载并跑完 `native_parity --with-vt` 后，`debug.xegfx_irq_max_us` 由原版同条件 `9708 µs`（日常 `582–651 µs`）降至 **`3 µs`**，0 内核错误、0 崩溃。已在写前 APFS 快照增量核验与外置 U 盘全量 `OC_ESP/EFI`（250 文件逐字节比对）备份后落盘至内盘 `OC_ESP`。
  3. **CPU 0 三阶受控实测与解禁**：在机主授权下对切片 49 执行三阶高压验证——`sudo spindump -notarget 1`（101 次全核 Stackshot，`rc=0`）、后台 31 轮 `metal_native_contract --descriptor-pressure`（高频 GPU/DRM/RCU 创建与回收）并发 `sudo spindump -notarget 10`（1,000 次 10 ms 全核 Stackshot，`rc=0`）、以及 `sudo fs_usage -w` 5 秒采集（4,055 行事件）——全程 0 panic、0 掉核，`debug.xegfx_irq_max_us` 稳定保持 `8 µs`、`long=0`，正式解除 `spindump`/`stackshot`/`fs_usage` 禁令。

## 复核入口

下列命令从仓库根执行。使用受信的本地构建，插件可执行文件需位于带运行库的独立 bundle 内。固定上游和 FreeBSD 依赖按[补丁说明](../../subsystems/display-kms/patches/README.md)准备，`OUT` 为尚不存在的构建目录。

```sh
python3 -B platform/tools/upstream_canary.py --strict
python3 -B tests/test_xegfx_rcu.py
python3 -B tests/test_xegfx_irq_latency.py
python3 -B tests/test_metal_probe_build.py --out "$OUT"
xcrun clang -O2 -Wall -Wextra -Werror -I"$VULKAN_HEADERS/include" tests/anv_descriptor_capacity.c -o "$OUT/capacity"
"$OUT/capacity" "$ANV"
XEMTL_ICD_LIB="$ANV" XEMTL_PIPELINE_THREADS=1 "$OUT/metal_async_compile" "$DRIVER"
XEMTL_ICD_LIB="$ANV" "$OUT/metal_native_contract" "$DRIVER" --skip-vision --descriptor-pressure
python3 -B platform/tools/native_parity.py --with-vt
```

最后一条运行当前系统路径。独立加载插件的结果与系统进程使用的版本分别记录。
