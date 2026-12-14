# subsystems/media — Sidecar / VT media lab contracts

`lab-media-vt` is a **userland-only** USB experiment slot. It never touches `daily-lts`, the internal
`OC_ESP`, `/Library/Extensions` or `/Library/GPUBundles`.

## Inputs

Stage the test payloads under `subsystems/media/dist/` (ignored by git; the slot only references them):

- `SidecarFix-Xe` — wired 60 fps Sidecar bridge (#29), userland bundle/dylib set.
- `XeDecVT` / `XeEncVT` — `KSLengYu/WTLIntelGfx` 2026-12-10 `GT_MEDIA` hardware decode/encode integration.
  Keep the contract on `XeGfxResident` Media GT1 readiness and `xegfx-media-gt=3`; do not enable them in the
  daily slot until the USB boot proves 4-stream decode + HEVC encode and no GPU reset.

## USB-C DP probe (#29)

The slot reserves `EFI/OC/LAB/media/usbc-dp-probe` as the staging point for a future USB-C DP tunnel probe.
Today it is a placeholder only; no ACPI/kext change is made by this slot.

## Validation

```sh
./flmh usb --slot lab-media-vt --target /Volumes/LAB --esp /Volumes/OC_ESP --dry-run
```

The dry-run lists the three staged trees; a real run only writes under the explicit USB target.

## QuickTime 全屏与视频层合成调查及安全诊断

**A** 为 `#67` 之前的安装版（与 `18f2134` 重建二进制核对一致），**B** 为 `#67` 合并版 `e9fd759`。在 macOS Tahoe `25G342` 上，运行 A 时，QuickTime 全屏期间 WindowServer 主线程因 `CFRelease(NULL)` 退出。

调用链为 `SkyLight MetalCompositeDetachedIOSurface → render_scaled_iosurface_to_dest_internal → GVAInstance::transfer_image_async → AppleGVACore AVFPixelProcessCore_PrepareToTransferImages → CFRelease`。退出前约 2 秒 `kAVF_PP0_IOServiceInfo` 见 `pIOService == ioServiceMetal != 0`、`lastIOServiceMetal == 0`（具体对应对象未证实）。QuickTime 侧曾见 `420v` 线索，跨进程传入格式未证实。

实机 `NMXAccel` 的 `IOAccelDisplayPipeCapabilities` 仅公布 `DisplayPipeSupported` 与 `TransactionsSupported`。[06 切片](../display-kms/patches/slices/06-xemtl-buffer-pool.patch) 与 [08 切片](../display-kms/patches/slices/08-xemtl-safety-video-qos.patch) 中 IntelXe 两个 VT 注册均跳过 WindowServer，勿把解码注册或媒体 GT 标志当作私有像素转换能力。参考 Apple 文档 [CFRelease](https://developer.apple.com/documentation/corefoundation/cfrelease) 与 [Pixel Transfer Properties](https://developer.apple.com/documentation/videotoolbox/pixel-transfer-properties)。

独立测试使用 [pixel_transfer.py](../../platform/tools/pixel_transfer.py) 与 [pixel_transfer_probe.c](pixel_transfer_probe.c)，默认只列计划。加 `--run` 后依次在独立进程执行 `bgra-copy`、`bgra-scale`、`nv12-scale`、`p010-scale`、`nv12-upscale`（`1920x1080` → `3072x1728` 仅为模拟尺寸）。每项须返回 0、单行 JSON 通过（`ok=true`、`status=0` 、`stage=done` 和两轮反转像素校验）且前后 WindowServer PID 及三个 GPU 超时计数保持不变，否则中止。

```sh
python3 -B platform/tools/pixel_transfer.py
python3 -B platform/tools/pixel_transfer.py --run --case nv12-scale
python3 -B platform/tools/pixel_transfer.py --run
```

[planar_gl_test.m](../graphics-metal/planar_gl_test.m) 的 `--planar-only` 只使用系统默认 XeMTL。它检查 NV12 读取、CPU 写入后的刷新和 P010 取样，跳过 OpenGL 测试。混载插件副本会产生同名类警告，相关样本已排除。这个独立命令不包含 Python 工具的会话与超时检查。

```sh
probe_dir=$(mktemp -d) &&
xcrun clang -fobjc-arc -O2 -framework Foundation -framework Metal -framework IOSurface -framework IOKit subsystems/graphics-metal/planar_gl_test.m -o "$probe_dir/planar_gl_test" &&
"$probe_dir/planar_gl_test" --planar-only
```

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

下面两个仓库根命令分别只列计划和实测本机服务属性，同 build Intel 原生 Mac 也可复测以获得对照，注意勿上传全量 IOReg。

```sh
python3 -B platform/tools/gva_services.py
python3 -B platform/tools/gva_services.py --run
```
