# 原生 macOS 云端对照

2026-12-20，Grok Build macOS Cloud Agent，Apple Virtual Machine 1（`VirtualMac2,1`），Apple M4 Pro Virtual，macOS 26.6.2（`25G83`），`arm64`。本报告只记录原生 macOS 的用户态语义和应用进程分工，不能替代 MateBook 14 2024（Core Ultra 5 125H、Arc Xe-LPG、Tahoe 26.7.3 `25G342`）实机验证。

云端任务为只读对照。临时探针和夹具位于云端临时目录，仓库结束时 `git status --short` 为空，`git diff --exit-code` 为 `0`。没有部署、提交、推送或重启。睡眠、DP、音频、麦克风和摄像头未测。

## 能力边界

云端 VM 的 GPU 是 `AppleParavirtGPUMetalIOGPUFamily`，显示是虚拟的 `1280×800`，`SPDisplaysDataType` 为空。MateBook 使用 `XeMTLDriver + Mesa ANV`，内屏是 `2880×1920@120 Hz` OLED。因此云端结果不能用于比较 Xe 升频、ANV 校验、真实帧节奏、显示颜色或硬件光标。

原生 VM 上的 `arm64` Metal 探针通过了 `7/7`。空命令缓冲、嵌套提交、跨队列事件、异步批处理、heap 别名复用、MPS 和 Vision 均通过。`x86_64` 探针因 VM 没有 Rosetta 退出 `127`，这只是架构差异。

系统没有 Vulkan ICD，Chrome 自带 Vulkan 库但实际 GPU 进程映射的是 Apple 半虚拟 Metal 驱动。这个结果不能与 MateBook 的 Mesa ANV 路径比较。

## 媒体冷启动

原生 VM 的系统硬解能力和冷建会话结果如下。

| 编解码器 | 原生 VM | MateBook 当前记录 |
| --- | --- | --- |
| H.264 | `hw=1`，`60/60` | 直接冷启 `-12906`，先取 Metal 后 `60/60` |
| HEVC | `hw=1`，`60/60` | 直接冷启 `-12906`，先取 Metal 后 `60/60` |
| HEVC Main10 | `hw=1`，`60/60` | 直接冷启 `-12906`，先取 Metal 后 `60/60` |
| AV1 | `hw=1`，`60/60` | 直接冷启 `-12906`，先取 Metal 后 `60/60` |
| VP9 | 系统报告不支持，`-12906` | 已有 Xe 路径记录，仍需真实播放器复验 |

这说明 MateBook 的 raw VT 冷启差距集中在候选枚举和 Xe 注册时序。它不能单独证明真实 Safari、Chrome 或 QuickTime 一定失败。Slice 08 已在 `VTDecoderXPCService` 加载时注册 Xe 解码器，真实应用路径以本机进程映射与播放器实测为准。

## 应用路径

- Safari 通过 `Safari`、`com.apple.WebKit.WebContent`、`com.apple.WebKit.GPU` 和 `com.apple.WebKit.Networking` 分工，GPU 进程映射 Apple 半虚拟 Metal 驱动。
- Chrome 的 GPU 进程、renderer、Network 和 Storage utility 进程均正常，配置目录出现 `GPUCache` 和 `DawnWebGPUCache`。
- QuickTime 打开无声 HEVC 时映射 `VCPHEVC.bundle`，本次没有出现 `VTDecoderXPCService`。这是原生 VM 的服务选择，不能直接推断 MateBook 的路径。

## 用户态基线

以下计时包括自动化等待和截图，不能当作物理首帧或 120 Hz 帧延迟。

| 操作 | 原生 VM 结果 |
| --- | --- |
| 静置 8 秒后 Metal 空命令缓冲 | 首次 `0.330 ms`，重复约 `0.10–0.13 ms` |
| Safari 最小化 / 恢复 | 最小化约 `723–793 ms`，恢复约 `699–709 ms` |
| Safari 静置后首次 Page Down | `409.8 ms`，重复约 `336–350 ms` |
| Chrome 静置后首次 Page Down | `416.3 ms` |
| AVPlayer HEVC 首帧 | 约 `107–112 ms` |
| QuickTime 冷启动窗口 | 约 `525 ms` |

MateBook 新缓存目录的 AVPlayer 首帧历史中位数约 `9373 ms`。这个差距优先指向 Xe 用户态缓存和首次编译路径，不能用云端 VM 的数值直接换算成 Xe 性能目标。

## 今晚决定

优先复验真实应用中的冷启动路径，重点看 `VTDecoderXPCService` 注册是否已经让 Safari、Chromium/Electron 和 QuickTime 避开 raw VT 的 `-12906`。不为裸进程强制冷启失败增加全局绕路，也不把 VP9、外屏和显示帧率差异混入这项修复。

## MateBook 实机后续复验

同一晚在 MateBook 实机上复核了真实进程的映射关系。`VTDecoderXPCService` 已加载 `/Library/GPUBundles/xemtl/libintelxeav1dec.dylib`、配套 `libavcodec.63.dylib`、`libavutil.61.dylib` 和 `XeMTLDriver.bundle`。Safari 的 `com.apple.WebKit.GPU` 已加载 `XeMTLDriver` 与 `libvulkan_intel.dylib`。1Password 的 Electron GPU 进程已加载 `XeMTLDriver`、`libdrm.2.dylib` 和 `libvulkan_intel.dylib`。这证明真实应用的 XPC/Metal/ANV 注册路径已经进入运行态。

同一份只读硬件状态显示 KMS 已到 stage 7，Media GT1 为开启状态，GPU 当前请求频率为 `800 MHz`、活动频率为 `150 MHz`，Tile4 累计帧数为 `170,894`，GPU 超时为 `0`。这说明媒体 GT、GPU 合成和硬件压缩路径已经开放。`debug.xegfxaccel_iop_xe_late` 的累计比值为 `108147/170913`，但该字段是驱动 mark-wait 统计，不是物理掉帧计数。当前显示处于休眠，不能用它做帧率优化依据。

随后只读 `XeGfxGt` 状态显示 `media-gt-on=1`、`media-gate=3`、`engines=6`、`guc-submission=1`、`media-guc-submission=1`、HuC 已认证、`wedged=0`，以及 7 个 Xe 核和 16384 MB 动态显存。底层硬件开放的主要链路已经在线，后续性能判断应回到应用首开、编译缓存和显示唤醒后的物理帧，而不是继续盲开硬件开关。

随后读取 `XeGfxStore` / `XeGfxExec`，六个引擎均有完成计数，`rcs0`、`bcs0`、`vcs0`、`vcs1`、`vecs0`、`ccs0` 的错误计数均为 `0`。这为底层引擎已打开提供了运行时证据，但仍不等于每个应用的每一帧都使用了目标引擎。

使用本机 AVPlayer 探针对临时 H.264 和 HEVC Main10 素材多轮运行，均完成 `120/120` 帧、0 黑帧。已观测到 H.264 首帧 `253–282 ms`，HEVC Main10 首帧 `28–52 ms`，最大间隔约 `94–99 ms` 和 `115–141 ms`。这是当前已热缓存和已有运行环境下的真实播放器结果，不能替代新用户缓存冷启，也不能当作物理显示延迟。

因此当前结论分成两层。raw VT 裸进程仍为 `0/5`，它保留为系统候选快照和注册时序的契约警告。真实 AVPlayer、WebKit GPU 和 Electron GPU 路径已经能工作，今晚更值得优化的是实际首开长尾、首个滚动和冷编译缓存命中，不是再为裸进程增加一个全局绕路。
