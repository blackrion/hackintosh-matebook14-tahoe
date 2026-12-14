# FLMHHybridPM：让 Meteor Lake 大核跑到真实睿频

**问题（2026-12-10 实测）**：macOS 的 XCPM 早于 Intel 大小核，写 `IA32_HWP_REQUEST` 时按 100 MHz 一档算；Meteor Lake 大核的 HWP 一档只有 80 MHz（Linux `intel_pstate` 的 hybrid scaling factor）。所以 125H 大核标称 4.5 GHz，实测单线程只有 **3.37 GHz**，全核约 3.6 GHz。

**做法**：Lilu 插件 route XCPM 写本核 HWP 请求的静态函数（`_xcpm_enable_pstate_ctrs + 0x1190`，26.7.1 `25G241` 与本机 26.7.3 `25G342` 逐字节相同；其它版本会在 0x4000 范围内找唯一匹配，找不到就不动，`route=3`）。苹果写完之后，如果本核 `HWP_CAPABILITIES` 的 highest 大于请求的 max，就把 max 换成 highest、desired 按同一比例放大（`hwp_math.h`）。小核的单位就是 100 MHz，highest 不超过 max，所以不受影响。

和参考实现（JulioNectar 的 XE-PM，Raptor Lake）的区别：这里是独立重写，**全程不用 `mp_rendezvous`**（本机以前就是被 rendezvous 类写法在 GuC 中断下搞出 panic，见 AGENTS.md 里的 `IntelSpeedShiftEPP`），所有 MSR 都在 XCPM 本来就在跑的那颗核上写；也不改功耗墙、不碰 PCI 设备。

## 实测（2026-12-10，25G342，U 盘 EFI，同一次开机里用 sysctl 现场开关对比）

XCPM 在这台机器上用的是 **HWP 包级请求**：每个核的请求都带 bit 42，包级请求 max 45 / desired 25 / EPP 128，核心请求只用 bit 60/61 覆盖 EPP 和 desired。大核 HWP highest = **57**（80 MHz 一档，4.56 GHz），小核 = 36。插件在大核上加 bit 62（核心自己的 max = 57）和按比例放大的 desired（bit 61），包级请求和小核保持苹果原样。

| 设置 | 单线程跑在大核 cpu0 上的频率 |
| --- | --- |
| `debug.flmhpm.on=0`（等于原样） | 3.33–3.48 GHz |
| `on=1`（默认 EPP 128） | 4.09–4.26 GHz |
| `on=1` + `epp=64` | 4.04–4.10 GHz |
| `on=1` + `epp=0` | **4.44–4.47 GHz**（满睿频） |

- 大小核 QoS 调度（前台优先大核、后台压到小核、`hw.nperflevels=2` 与活动监视器大小核标签）由上游 `rodgod-rr/IntelHybridCores`（`0.5.1`，参考配置 `hcpower=4,4 hcboost=8 -hctput`，支持指令特征偏移解析与 `debug.hc_selftest`/`debug.hc_boost`，已锁定在 `platform/manifest.json`）负责。上游 0.5.1 将 `schedInstall` 的三个调度钩子从 `routeFunction()` 改为 `routeMultiple()`，修复了可能导致早期启动 panic 的竞态。
  - 2026-12-13 在 0.5.0 上实测，混合负载下 Mode 4 + `hcboost=8` 较旧 Mode 2 降 16°C 且前台响应高 9.6%，与 `FLMHHybridPM` 零冲突共存。
- 帧率基本是 GPU 决定的：神奇效果 88.8 → 92.9 fps，稳态 102 → 104 fps，变化不大。
- 第一次试机时 kext 根本没被加载，原因是缺 `_kmod_info`，现在 `build.sh` 会直接拦下这种构建。第二次加载上了，但改写数一直是 0，原因是没处理包级控制；靠 `calls` / `skip_*` / `last_*` 这些诊断计数才定位出来。

## 开关

| 方式 | 作用 |
| --- | --- |
| boot-arg `-flmhpm` | 必须加才生效（不加时 kext 加载了也什么都不做） |
| `flmhpmepp=N`（0–255） | 覆盖 XCPM 的能耗偏好 EPP（XCPM 默认 128；2026-12-13 实测 `48` 为 1T/4T/16T 甜蜜点，全核比 `0` 高 ~10% 且单核省 6 W） |
| `flmhpmcst=1` | XCPM 空闲表里改开 C8/C10、关 C3（只在表项正好是 0x60/0x40/0x10 时才改），配合 `EPP=48` 与 `-hctput` 降低空载功耗 |
| `flmhpmpl1=W`（15–65） | （`0.2.0+` 新增，默认关闭）写包级 `MSR 0x610` PL1（仅未锁位 `lock=0` 时生效，保留 PL2 与时间窗；配合 `IntelHybridCores` `hcpl1` 同步抬升 MMIO+MSR 双功耗墙） |
| `-flmhpmoff` | 彻底关掉插件 |
| `sudo sysctl -w debug.flmhpm.on=0/1` | 不重启做 A/B；`debug.flmhpm.epp`、`debug.flmhpm.cst`、`debug.flmhpm.msr_pl1`（`0` 还原 BIOS 值，或 `15..65`）、`debug.flmhpm.fan_rpm`（`0` 还原 EC 自动，或 `2000..5500` 双风扇转速）、`debug.flmhpm.bat_limit`（华为原生电池充电上限 `50..100`）同理 |
| `sysctl debug.flmhpm` | 状态：`route`、`rescaled`、`highest`、`idle_table`；`0.4.0` 新增 `pkg_temp`、`tjmax`、`msr_pl_info`、`fans`（左/右双风扇实时 RPM）、`bat_limit`、`wmi_probe` |
| `bash subsystems/cpu-pm/flmh-perf.sh` | 一键性能/散热档位工具：`status` / `balanced`（45W+自动风扇） / `turbo`（50W 双墙） / `max`（55W 双墙+5100+ RPM 双风扇） / `fan` / `bat` |

开机 20 s 后才开始改写，让引导期间保持苹果原样。

## 构建与测试

```bash
bash build.sh <Lilu-1.7.3-DEBUG/Lilu.kext> <MacKernelSDK> <out>   # 与 NMTrust 同一套工具链，不需要 Xcode
python3 tests/test_hybridpm.py   # 换算单测 + 本机内核里 XCPM 函数逐字节存在的检查
```

## 部署（必须先在 U 盘 EFI 上试）

1. kext 放进 `EFI/OC/Kexts/`，`config.plist` 的 `Kernel → Add` 放在 `Lilu.kext` 之后，boot-args 加 `-flmhpm`。
2. 开机后看 `sysctl debug.flmhpm.route`（应为 1）、`highest`（应约 56），再用 `sudo powermetrics --samplers cpu_power` 看单线程频率是否到 4.4 GHz 以上。
3. 回退：去掉 `-flmhpm`，或者在 OpenCore 菜单里换回内置盘 EFI。

许可证：BSD-2-Clause（本仓库原创）。思路与 XCPM 位置来自 JulioNectar 的公开说明（Hackintosh-XPS13Plus-IrisXe-Tahoe，XE-PM），没有复制其代码。
