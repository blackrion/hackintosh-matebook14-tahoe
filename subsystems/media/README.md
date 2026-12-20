# VideoToolbox

[构建脚本](build_videotoolbox_flmh.py) 在 `dist/` 输出解码、编码库及依赖。

### 直接 VT 冷启（2026-12-17，25G342）

本机 HEVC 强制硬解和硬编在复制候选列表后才经 Metal 枚举触发 Xe 注册，首轮未选到硬件。提前注册或预取设备可出帧，仅装载库无效。同进程重试不能覆盖 VP9，后者还有独立启用检查。本次 AVFoundation 读、抽帧和 HEVC 写入有硬件执行证据。ffmpeg 9.1-tessus 的 H.264 请求回退，HEVC 解码硬件未证实，HEVC 编码建会话失败。

对 25G342 的两种 Session 创建和两种 List 入口做静态复核后，普通 HEVC 请求的顺序可以解释首轮失败。VT 先取候选快照，再按已有项的依赖枚举 Metal，此时才注册的 Xe 工厂不会补入这份快照。特殊编码属性可能提前触发枚举。未找到同时保持 SSV、签名校验和宿主隔离，且无需客户端配合即可覆盖编解码首调的全局方案。[MediaExtension](https://developer.apple.com/documentation/mediaextension) 需应用选择使用，未提供对应的通用 HEVC 编码器注册入口。

普通外置插件即使能被扫描，CoreMedia 的 `figRegistryAddResultItem` 仍会在加入候选前调用 `SecStaticCodeCheckValidity`，独立检查包的 Apple 证书链要求。临时签名样本未通过。NMTrust 的作用限于库验证和文件映射，不能满足这项静态验签。

普通客户端的 VP9 许可检查早于取候选。Xe 注册流程执行到 `VTRegisterSupplementalVideoDecoderIfAvailable('vp09')` 才会打开进程开关。若首次请求提前返回，原样重试不会自行启用它。列表有 VP9 或单看错误码 `-12906` 都不足以判断会话是否获准。

### 首次硬解和长 GOP 硬编验收

在 Xe macOS 上准备 clang、ffmpeg 和 ffprobe，需 libx264、libx265、libaom、libvpx 及 trace_headers。将 `KIT` 指向解压后的目录，旁边放匹配的 `libvulkan_intel.dylib` 或其软链。以下命令从仓库根目录执行。

```sh
python3 -B subsystems/media/verify_vt_cold.py cold direct metal --kit "$KIT"
python3 -B subsystems/media/verify_uu_hevc.py "$KIT"
```

[首次硬解](verify_vt_cold.py) 可单独指定任一组。每种编解码器和每组都启动独立进程，只建一次强制硬件会话，覆盖 H.264、HEVC Main、Main 10、AV1、VP9。宿主直接用 MP4 配置和压缩包建会话，不先查能力或重试。

- `cold` 原样观察，首次找不到硬解（-12906）单独记录，计入失败会话数，允许脚本继续并正常退出。
- `direct` 禁用 XeMTL 自动注册，宿主只注册包内目标解码工厂，VP9 另启用 supplemental，不主动创建 Metal 设备。
- `metal` 先取默认 Metal 设备，检验现有系统插件。后两组要求首尾硬解标志为真、60 张非空图像、60 个不同时间戳、零回调错误。

在本机执行 `python3 -B platform/tools/native_parity.py --with-vt`，可以把直接冷启与先取 Metal 设备的成功数并列核对。冷启只出现已知的 `-12906` 时报告 `WARN`，其他异常或预取后不满 5 路按 `FAIL` 处理。

该入口还会通过系统 `VTPixelTransferSession` 校验 8/10 位、视频范围与全范围转 BGRA，首次运行会把对应转换着色器留在当前用户的常规缓存中。它不修改播放器、共享缓存或系统设置。独立进程首次播放的前后对照见[首帧实测](../../platform/reports/2026-12-19-native-experience.md)。准备该缓存不解决独立进程首轮 VT 枚举失败。

[长 GOP 验收](verify_uu_hevc.py) 按 UU 编码路径中的属性常量和同批 H.264 成功日志重建 60 fps、实时、禁止重排、关键帧间隔上限 1000 万帧的请求。旧库可用 `python3 -B subsystems/media/verify_uu_hevc.py --baseline "$OLD_KIT"`，只有六组均命中特定 SPS 越界、H.264 对照和 65535/65536 边界符合预期才通过。

[FFmpeg 补丁](patches/ffmpeg-vulkan-hevc-poc.patch) 将 HEVC 帧序号低位宽度限制为 4–16 位，保留 GOP。[编码器补丁](patches/videotoolbox-encoder-caps.patch) 在打开前检查实际 Vulkan 能力、格式和指定级别。更新时须使用配套的 libavcodec。验收检查硬编、Apple 软解、PSNR、位深和参考顺序。ANV 可将 P 写成仅引用过去图像的低延迟 B 切片，禁止重排时要求输出时间戳、帧序号递增，重排深度和未来引用均为零。

本机 ANV 接收 HEVC 的 VBR / CBR 参数后仍严重超限。[媒体层码控](patches/videotoolbox-hevc-rate.patch) 按实际样本字节更新量化参数（QP），通过 [FFmpeg 的 issue_qp](patches/ffmpeg-vulkan-hevc-qp.patch) 在编码顺序下逐帧交给 VDEnc，硬件继续负责编码。只设置 Quality 时沿用固定 QP。需要同步更新编码器和 libavcodec，缺少逐帧选项时返回能力错误。

- AverageBitRate 是软目标。DataRateLimits 支持一到两组字节数和秒数。只给限额时以最紧速率的 2/3 起步。每次输出前按解码时间核对每个窗口，禁重排时以 PTS 为准。每个会话最多记 1024 个样本。超限或无法可靠计时时返回 -12908，停止交付后续参考链，客户端须重建会话或回退。高噪声输入和大尺寸 Main 10 可能触发此路径。
- ConstantBitRate 与上述两项互斥，欠量用 HEVC 填充 NAL 补足。首帧提交后不支持在线更改这三项。H.264 和 AV1 不使用这套 HEVC 控制器。
- 验收用 120 帧检查跨秒窗口，逐样本核对时间和字节、编码器统计及码率，再检查软解与码流。滚动图案的实测均值相对目标容差为 VBR 15%、CBR 5%，硬限额不留容差。另测只设限额、第二个窗口过紧和互斥属性。输入 60 fps 不代表编码吞吐能持续达到 60 fps。

### H.264 首调、硬编与播放（25G342）

在全新进程中，先查 `avc1` 或 `hvc1` 都可能首次返回 NO。实测第一次查询返回时 Xe 库已经载入，交换查询顺序后失败跟着首项走。客户端可在查询前创建 Metal 设备。预热只解决这次解码能力查询，不能启用未注册的编码器。

[XeMTL 注册逻辑](../display-kms/patches/slices/08-xemtl-safety-video-qos.patch) 默认注册 HEVC 和 H.264 硬件编码器，跳过 WindowServer。客户端应在创建首个 VT 会话前初始化 Metal。需要限制编码器时，在启动进程前设置 `INTELXEVENC_CODECS=hevc` 可只注册 HEVC。显式列表会保留，单独设置变量不会触发注册。

启用此默认值前须配套使用已修复 H.264 单层 B 帧的编码库。旧库即使成功编码，分层 B 帧也可能产生损坏的参考列表。仍用旧库时请保留 HEVC 单编码器配置。

[编码补丁](patches/videotoolbox-encoder-anv-relocatable.patch) 保留 H.264 的三张连续 B 帧，默认不让 B 帧相互引用。H.264 实时和禁止重排的会话仍不用 B 帧。仅用于实验的 `INTELXEVENC_BDEPTH=2` 在本机可重现坏流。HEVC 和 AV1 的默认层级不变。

在搭载 Xe 的 macOS 上，将 `KIT` 指向解压后含 `vtencq` 的目录，旁边放指向匹配 ANV 的 `libvulkan_intel.dylib` 链接。运行[硬编回归](verify_h264.py) 需要 `ffprobe`。脚本只在子进程内注册候选编码器，用苹果软件解码核对每一帧，再独立检查码流和 B 帧。

```sh
python3 -B subsystems/media/verify_h264.py "$KIT"
```

排查 AVPlayer 首播时，分别记录请求播放到首帧的耗时和实际播放时长。三秒计数会包含预滚等待。设置 `INTELXEDEC_TRACE` 为可写文件前缀时，`done_us` 记录复制完成，后续向 VT 交付和 BGRA 转换仍会耗时。可用相同原片请求原生 `420v` 输出作对照。

### AV1 胶片颗粒

[解码补丁](patches/videotoolbox-gen12-av1-and-64-bindings.patch) 按流的位深探测硬件颗粒能力。Meteor Lake 仅支持无颗粒配置时，direct 将颗粒参数随帧保存，libavcodec 导出参数。重显沿用参考帧参数，预测始终读取干净的参考图。继承颗粒的槽位必须在当前参考列表内，且持有有效画面和颗粒参数。非法引用、参数损坏或无法核实隐藏帧归属时返回错误。

需要合成时，CPU 生成小块噪声模板、缩放表和每个 32×32 亮度块的随机数。复制队列等待解码信号，将 Y 和 UV 平面从参考图复制到设备缓冲区，随后执行[整数计算着色器](shaders/av1_grain.comp)，直接按 IOSurface 的平面偏移和行距写 NV12 或 P010。计算不采样参考图，也不回读整帧。每个槽位等上次提交完成后才更新描述符和上传区。无颗粒和硬件已合成的帧仍直接复制到 IOSurface。

所有 GPU 复制都等待并推进参考图的时间线，包括无颗粒、未延迟的帧。GPU 和 CPU 路径都核对解码图像的实际格式、位深、尺寸，以及目标的两平面布局和可写范围。容器声明与解码结果不符时拒绝该帧。交付超时后先向客户端报错，最多保留八份未确认完成的画面和表面锁。后续交付、冲刷或销毁时检查完成状态。销毁时仍无法确认完成或设备丢失，会记录错误并保留相关资源至进程退出。

复制队列不支持计算、存储缓冲能力不足或资源分配失败时，保留下载后 CPU 合成的回退。设置 `INTELXEAV1_FG_GPU=0` 可强制走这条路径。`vtdec --lib` 的统计行分别给出 `fg_gpu`、`fg_cpu`、平均模板准备时间 `fg_pack_us` 和延迟交付计数 `deferred`。`INTELXEDEC_COPY_DEFER=1` 可为 AV1 开启延迟复制。

[离线测试](../../tests/test_av1_film_grain.py) 核对 dav1d 参考像素、所有种子的随机序列入口、上传布局和内嵌 SPIR-V。有 `spirv-as` 时逐字节比对[汇编](shaders/av1_grain.spvasm)，有 `spirv-val` 时验证内嵌模块。常规打包不编译着色器，打包后校验 dav1d 的完整 BSD-2-Clause 声明，并逐项解压检查，拒绝包含用户目录路径或调试符号包的 ZIP。修改 GLSL 后可在 `subsystems/media/shaders` 下重新生成，保留汇编文件开头的许可声明。

```sh
glslang -V --target-env vulkan1.1 -Os av1_grain.comp -o "$TMPDIR/av1_grain.spv"
spirv-dis "$TMPDIR/av1_grain.spv" -o "$TMPDIR/av1_grain.spvasm"
sed -n '/^; SPIR-V/,$!p' av1_grain.spvasm > "$TMPDIR/av1_grain.notice"
cat "$TMPDIR/av1_grain.notice" "$TMPDIR/av1_grain.spvasm" > av1_grain.spvasm
python3 -B av1_grain.py --emit
```

把输出的 C 数组替换到打过补丁的上游 `intelxeav1.c`，从固定上游重新导出补丁，并把打印的摘要更新到 `av1_grain.py`。从仓库根目录运行 `python3 -B tests/test_av1_film_grain.py`。

专项测试会编译[超时和布局检查](../../tests/av1_copy_checks.c)。macOS 构建完成后再次运行，还会编译[原生回归](../../tests/av1_copy_native.c)，在真实的 IOSurface、AVFrame 和异步队列上注入超时及设备丢失，检查提交、错误交付、资源释放和越界拒绝。移走构建目录后可通过 `AV1_VT_BUILD` 指向完整的 `build_videotoolbox` 目录。

[实机脚本](verify_av1_grain.py) 使用解压包内的 `vtdec` 在本进程注册，旁边需有指向 ANV 的 `libvulkan_intel.dylib` 链接。下例中 `KIT` 为解压目录，`VULKAN_SDK` 为 SDK 的 macOS 目录，`ANV_ICD` 为驱动 JSON，`CLIPS` 为新建的临时目录。需本机 FFmpeg 提供 libaom、libdav1d 和 trace_headers。校验时用临时转接库将解码器直接调用的 ICD 入口转给 Vulkan Loader，检查验证层和同步检查确已启用。验证覆盖带颗粒和无颗粒 AV1、H.264、HEVC、VP9，每种编码都跑 GPU 复制和强制 CPU 下载，逐帧比对像素，检查 GPU 复制时间戳只出现在 GPU 路径。生成后三类样本需 libx264、libx265 和 libvpx。性能测试不加载验证层、不算 MD5，取三次解码器报告的 fps 中位数。

```sh
python3 -B subsystems/media/verify_av1_grain.py "$KIT" "$CLIPS" --sdk "$VULKAN_SDK" --icd "$ANV_ICD"
```

## QuickTime 全屏与视频层合成调查及安全诊断

**A** 为 `#67` 之前的安装版（与 `18f2134` 重建二进制核对一致），**B** 为 `#67` 合并版 `e9fd759`。在 macOS Tahoe `25G342` 上，运行 A 时，QuickTime 全屏期间 WindowServer 主线程因 `CFRelease(NULL)` 退出。

调用链为 `SkyLight MetalCompositeDetachedIOSurface → render_scaled_iosurface_to_dest_internal → GVAInstance::transfer_image_async → AppleGVACore AVFPixelProcessCore_PrepareToTransferImages → CFRelease`。退出前约 2 秒 `kAVF_PP0_IOServiceInfo` 见 `pIOService == ioServiceMetal != 0`、`lastIOServiceMetal == 0`（具体对应对象未证实）。QuickTime 侧曾见 `420v` 线索，跨进程传入格式未证实。

实机 `NMXAccel` 的 `IOAccelDisplayPipeCapabilities` 仅公布 `DisplayPipeSupported` 与 `TransactionsSupported`。[06 切片](../display-kms/patches/slices/06-xemtl-buffer-pool.patch) 与 [08 切片](../display-kms/patches/slices/08-xemtl-safety-video-qos.patch) 中 IntelXe 两个 VT 注册均跳过 WindowServer，勿把解码注册或媒体 GT 标志当作私有像素转换能力。参考 Apple 文档 [CFRelease](https://developer.apple.com/documentation/corefoundation/cfrelease) 与 [Pixel Transfer Properties](https://developer.apple.com/documentation/videotoolbox/pixel-transfer-properties)。

### B 版实测（2026-12-14，`25G342`）

5 项独立进程各两轮反转输入均通过，检查点 5/5 见 `XeMTLDriver`、0/5 见 `AppleGVACore`（映射不证明真实执行路径）。系统默认单镜像 `--planar-only` 的 NV12 读取/CPU 更新与 P010 取样通过。测试前后 WindowServer 未更换，三类超时零增量。

两种测试均未覆盖 WindowServer 的私有异步合成路径。**未复现、未证实修复**。下一步先比对同构建原生机同场景的服务能力与图层选择证据，未受控前不在工作桌面复现。

### 原装 Intel GVA 属性与实机对照（`25G342`）

上游 `WTLIntelGfx #19` 里，[维护者](https://github.com/watchthelight-labs/WTLIntelGfx/issues/19#issuecomment-7288089441)见过 9 份同栈，[报告者](https://github.com/watchthelight-labs/WTLIntelGfx/issues/19#issuecomment-7300977036)观察到带通知时隐藏控件未立即崩溃。最后一个覆盖层消失只是线索，不确定因果。既有历史日志对照中，较早播放与故障前均见 QuickTime `420v`，只有故障时段检出 WindowServer `PixelProcess` 关键词，日志缺失不能证明未走某路径。

下表对照同一 build `25G342` 磁盘上的原装 `AppleIntelKBLGraphics.kext`、`AppleIntelICLGraphics.kext`（均为 `24.0.5`，Gen7 personality）与本机运行 B 的 `NMXAccel`，其中后两项位于 `IOAccelDisplayPipeCapabilities`。

| 属性 | KBL 模板 | ICL 模板 | 本机运行 B |
| --- | --- | --- | --- |
| `IOGVAScaler` | `Gen95` | `Gen11` | 未公布 |
| `IOGVACodec` | `Gen95` | `Gen11` | 未公布 |
| `IOVARendererID` | `0x1080020` | `0x1080080` | 未公布 |
| `IODVDBundleName` | `AppleIntelKBLGraphicsVADriver` | `AppleIntelICLGraphicsVADriver` | 未公布 |
| `DisplayPipeSupported` | `true` | `true` | `true` |
| `TransactionsSupported` | `true` | `true` | `true` |

2020 年收录的 `MacBookPro14,1` [公开历史样本](https://github.com/khronokernel/DarwinDumped/blob/259dd5d1e48a2370c37d95d1ca27219badd32b36/MacBookPro/MacBookPro14,1/IORegistry/IOregViewer/Resources/dataFiles/IOService/data188.txt)（IOService `data188.txt`）同样见 `Gen95`、`0x1080020` 与 `AppleIntelKBLGraphicsVADriver`。旧样本不能验证 `25G342`，当前仍缺同构建真机运行对照。未证实这四个键造成崩溃，也不将旧平台值移植到 Meteor Lake。

本机默认 Metal 设备的 `registryID` 精确命中唯一 `IOAccelerator` 条目 `NMXAccel`，主屏当前 GPU 也匹配（`main_display_match=true`，结果为 `false` 或 `null` 时不能认为测到主屏）。排查服务匹配时需区分 [Metal registryID 文档](https://developer.apple.com/documentation/metal/mtldevice/registryid) 对应的 `registryID`（可配合 [IORegistryEntryIDMatching 文档](https://developer.apple.com/documentation/iokit/1514880-ioregistryentryidmatching) 查找条目）和 Mach port。

### 25G342 原生二进制反汇编根因（2026-12-17）

对照本机 `25G342` `dyld_shared_cache_x86_64h` 反汇编已定位完整崩坏链：

1. **崩溃点（`AppleGVACore`）**：`AVFPixelProcessCore_PrepareToTransferImages → kAVF_PP0_IOServiceInfo → loadGPUAccelerator` 调用 `IORegistryEntryCreateCFProperty(svc, CFSTR("IODVDBundleName"))`。`NMXAccel` 无该键而返回 `NULL`，随后无条件跳转执行 `CFRelease(NULL)`（触发 `*** CFRelease() called with NULL ***` + `ud2`）。`AppleGVACore` 还会从原装 VA bundle 动态解析 `AVD_CreateAVDAccelerator` / `AVD_DestroyAVDAccelerator`，因此**绝不可**把旧代 Gen95/Gen11 的 `IODVDBundleName` 等键伪造到 Meteor Lake。
2. **分流门控（`SkyLight`）**：`CompositorMetal::new_compositor` 仅通过 `[device.name rangeOfString:@"Intel"].location != NSNotFound` 判定是否启用独立 Intel GVA 视频合成分支，未发现对 `IOGVAScaler`、`DisplayPipeSupported` 或 `TransactionsSupported` 的额外门控。
3. **当前状态**（2026-12-17 15:35，25G342，XeMTLDriver 0.1，14:31:12 文件）。WindowServer 映射与磁盘节点一致，二进制含 `Xe Graphics (XeMTL)`。QuickTime 10.5 的 H.264 与 HEVC 1080p60 各一次全屏进出、静置和续播通过，旧崩溃未复现。控件隐藏由像素间接判断。指定进程日志未命中 `AppleGVACore`、`PixelProcess`、`CFRelease`。未直接观测设备名、私有分流或硬解状态，不能据此认定旧路径已消除。

## USB-C 外接显示（DP，`#29`）VBT 与阻断位置

本机 `XeGfxDisplayNub` 公布的 7680 B VBT 含 3 条子设备记录：`0x08`（`0x1806`，DVO 10，内屏 eDP A）、`0x20`（`0x68C6`，DVO 15，DP-G / TC2）、`0x10`（`0x60D2`，DVO 18，HDMI-H / TC3）。

- **第一处代码阻断**：内核树 `gpu/xkpi/src/i915/intel_bios.c` 在 `xg_display_kms_level() >= 1` 时会从 `display->vbt.display_devices` 主动删除所有非 `DEVICE_TYPE_INTERNAL_CONNECTOR` 条目，导致上游 `intel_ddi` / `intel_tc` 外接端口初始化路径从未运行。
- **第二阶段约束**：`xg_display_hook.c` 当前仅选取 eDP 连接器，且 `XeGfxDisplay.h` 固定单连接上限。后续实验应先在 U 盘单变量放行 TC2 记录 PHY/HPD/AUX/EDID，再推进多连接 framebuffer。
