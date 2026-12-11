# 升级 XeGfx 0.0.44 → 0.0.48 评估（2026-12-10）

结论：**不需要整体换基线**。上游 `v0.0.45..main` 中有 24 个内核侧提交，它们对 FLMH 的价值要么已经由现有补丁覆盖，要么用不上。真正缺的只有一行修复，已经移植为补丁。整体改基线会和 ArrowWhatever 的 29 个核心补丁及 FLMH 的 11 个本地补丁大面积冲突，收益却接近零。

对比范围：上游 `watchthelight-labs/WTLIntelGfx` 的 `v0.0.45~1..origin/main`，只看 `shim/ xkpi/ kext/ kexts/` 这几个目录，对照本机 `platform/manifest.json` 里的补丁链与实机状态。

| 上游变更 | 内容 | FLMH 现状 | 处理 |
| --- | --- | --- | --- |
| 0.0.46 `6e3dec4` | userptr 页在释放过程中被再次 wire（I-121，重启时 panic） | ArrowWhatever `0001` 独立修了同一个 bug，已在核心链中 | 已覆盖 |
| 0.0.47 `d4dec5e` `0bd841b` | 探测 class 0380 的 iGPU；Meteor Lake 之前的平台 stage 4 的 NULL 格式串 | 本机 iGPU 是 class 0300，MTL 不走 PCH 查找 | 不适用 |
| 0.0.48 `3df7fcb` `dc12540` | stage 4 把开机帧缓冲移出 GuC 的 GGTT 区域 | `flmh-mtl-core.patch` 已带 `xg_fbreloc.h`，实机 `xegfx-fbmove` 读到 `status 1, surf 0xfea00000 -> 0x40000000` | 已覆盖 |
| XeGfxAccel 0.3–0.9 | 复制路径的面板裁切、clflush、DPCD 只读窗口（I-119） | 本机走 ArrowWhatever 的零拷贝 flip（`iop_xe_flips` 全量，复制 0），不走复制路径 | 不适用 |
| XeGfxIntelFB 0.9 / 0.10 | 面板 A 的硬件光标、任意 GGTT 基址 | 日常 KMS 由 `XeGfxDisplay`（ArrowWhatever `0025`）负责硬件光标，IntelFB 只是回退路径 | 不需要 |
| `816a235` | IntelFB 开机守护每次开机只清零一次，同一次开机第二次 start 的计数会残留（I-141） | 本地 `intelfb.cpp` 有同样的 bug | **已移植**：`subsystems/display-kms/patches/xegfxintelfb-guard-clear-per-start.patch` |
| 插件 `3d35d48` `6290196` `02ca433` | 本 pass 内采样自身渲染目标时读快照，barrier 时刷新快照 | 本地插件没有 | **已移植**：`subsystems/display-kms/patches/xemtl-self-sample-snapshot.patch` |
| 插件 `0c1eb02` | 应用在 commit 时同步等待渲染和 IOSurface 写入完成（I-119 横条纹） | 本地由内核 `xg_surf_sync` 做跨进程隐式栅栏（`fromnowon-core-flmh.patch`），机制不同 | 不移植：会把应用 CPU 和 GPU 串行化，降低流畅度 |

## 值得关注的上游动态

- 有一位同机型测试者（MateBook 14 2024，155H `7D55`，见 [WTLIntelGfx#29](https://github.com/watchthelight-labs/WTLIntelGfx/issues/29)，2026-11-30 仍未关闭）：报告 Safari 视频画面撕裂、WindowServer 最长卡顿 690 ms，并问到导入 surface 的 CPU→GPU 一致性。本机已有 `xg_surf_sync`，可以拿本机数据和他交叉验证。
- Xe2/Xe3（Lunar Lake / Panther Lake）需要的是 xe 驱动，不是 i915，和本机无关。

## 生效方式

- **插件补丁**：已编好，暂存在 `build/xegfx/stage-xemtl-selfsnap/`。按下面步骤装，**装完要立刻重启**：新二进制的 CDHash 要等 NMTrust 列表重建并重启后才被信任。
  ```
  sudo bash subsystems/graphics-metal/xemtl-swap.sh install ../build/xegfx/stage-xemtl-selfsnap/XeMTLDriver.bundle/Contents/MacOS/XeMTLDriver
  ```
  ⚠️ 装上后实测：快照开启时 WindowServer 合成慢 4–7 倍（p50 4.6 ms → 17–34 ms），所以本机用 `sudo touch /Library/GPUBundles/.xemtl-no-selfsnap` 常关。回滚：`sudo bash subsystems/graphics-metal/xemtl-swap.sh rollback`，然后重启。不想重启、只想 A/B 对比时：`sudo touch /Library/GPUBundles/.xemtl-no-selfsnap`，每秒生效一次。
- **IntelFB 补丁**：只影响回退路径，下次重编 AuxKC kext 时会随补丁链一起生效，不需要单独部署。
