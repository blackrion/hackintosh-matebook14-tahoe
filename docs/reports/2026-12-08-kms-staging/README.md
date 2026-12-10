# 2026-12-08 KMS 迁移暂存审计（归档）

从 Track-1 迁到活跃 i915 KMS 栈时的审计与构建报告，原件在工作区 `kms-staging-reports/`。本机绝对路径已替换成 `<workspace>/`、`<repo>/`。原始 ioreg / sysctl 抓取（`m4a2-verify-linear/`）含机器标识，没有收进来。

| 文件 | 内容 |
| --- | --- |
| `mtl-oled-audit.md` | Meteor Lake `7D55` + `EDO142` OLED 兼容性审计（显示引擎、面板时序、背光） |
| `tree-and-patch-report.md` | 上游树与补丁链对照 |
| `abi-and-usb-audit.md` | kext ABI 与 USB 映射审计 |
| `phase2-build-report.md` | 第二阶段构建产物（UUID、SHA、未定义符号检查） |
| `phase3-k1-preflight.md` | K1 外置 U 盘试启动前检查 |
