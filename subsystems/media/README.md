# VideoToolbox

[构建脚本](build_videotoolbox_flmh.py) 在 `dist/` 输出解码、编码库及依赖。

### 直接 VT 冷启（2026-12-17，25G342）

本机 HEVC 强制硬解和硬编在复制候选列表后才经 Metal 枚举触发 Xe 注册，首轮未选到硬件。提前注册或预取设备可出帧，仅装载库无效。同进程重试不能覆盖 VP9，后者还有独立启用检查。本次 AVFoundation 读、抽帧和 HEVC 写入有硬件执行证据。ffmpeg 9.1-tessus 的 H.264 请求回退，HEVC 解码硬件未证实，HEVC 编码建会话失败。

对 25G342 的两种 Session 创建和两种 List 入口做静态复核后，普通 HEVC 请求的顺序可以解释首轮失败。VT 先取候选快照，再按已有项的依赖枚举 Metal，此时才注册的 Xe 工厂不会补入这份快照。特殊编码属性可能提前触发枚举。未找到同时保持 SSV、签名校验和宿主隔离，且无需客户端配合即可覆盖编解码首调的全局方案。[MediaExtension](https://developer.apple.com/documentation/mediaextension) 需应用选择使用，未提供对应的通用 HEVC 编码器注册入口。

普通外置插件即使能被扫描，CoreMedia 的 `figRegistryAddResultItem` 仍会在加入候选前调用 `SecStaticCodeCheckValidity`，独立检查包的 Apple 证书链要求。临时签名样本未通过。NMTrust 的作用限于库验证和文件映射，不能满足这项静态验签。

普通客户端的 VP9 许可检查早于取候选。Xe 注册流程执行到 `VTRegisterSupplementalVideoDecoderIfAvailable('vp09')` 才会打开进程开关。若首次请求提前返回，原样重试不会自行启用它。列表有 VP9 或单看错误码 `-12906` 都不足以判断会话是否获准。

### AV1 胶片颗粒

[解码补丁](patches/videotoolbox-gen12-av1-and-64-bindings.patch) 按流的 8/10 位探测硬件颗粒能力。Meteor Lake 仅支持无颗粒配置时仍由 GPU 解码，direct 将参数随帧保存，libavcodec 导出参数。仅需软件合成的帧在输出前下载，按 NV12 或 P010 写到独立显示缓冲。重显沿用参考帧参数，预测始终读取干净的参考图。继承颗粒时，槽位必须在当前参考列表内，且持有有效画面和颗粒参数。非法引用、参数损坏或无法核实隐藏帧归属时返回错误。无颗粒和硬件已合成的帧沿用原复制路径。

[离线测试](../../tests/test_av1_film_grain.py) 用 dav1d 参考像素核对合成结果。完整重编后仍需在实机分别验证 direct 和 libavcodec 的隐藏帧、重显、切换与延迟交付。构建脚本把 dav1d 的完整 BSD-2-Clause 声明写入 `THIRD-PARTY-NOTICES.txt`，从 ZIP 回读核对通过后才替换成品包。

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
