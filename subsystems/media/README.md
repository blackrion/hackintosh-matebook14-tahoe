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
