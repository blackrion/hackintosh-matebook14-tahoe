# 2026-12-08 KMS 迁移记录

硬件兼容性资料保留在仓库中，文中的版本、路径和安装步骤仅反映当时的实验环境。当前构建请使用[显卡构建器](../../../subsystems/display-kms/builders/README.md)。

- [Meteor Lake 与 OLED 面板审计](mtl-oled-audit.md)记录显示引擎、面板时序和背光。
- [内核接口和 USB 映射审计](abi-and-usb-audit.md)记录 Tahoe 25G342 的兼容性检查。

一次性实验记录可从 Git 历史查阅，包括[补丁重放](https://github.com/blackrion/hackintosh-matebook14-tahoe/blob/60fa06a07109629f1453e710d6fae0ac12fa5a1e/platform/reports/2026-12-08-kms-staging/tree-and-patch-report.md)、[构建产物与哈希](https://github.com/blackrion/hackintosh-matebook14-tahoe/blob/60fa06a07109629f1453e710d6fae0ac12fa5a1e/platform/reports/2026-12-08-kms-staging/phase2-build-report.md)和[首次 U 盘启动前检查](https://github.com/blackrion/hackintosh-matebook14-tahoe/blob/60fa06a07109629f1453e710d6fae0ac12fa5a1e/platform/reports/2026-12-08-kms-staging/phase3-k1-preflight.md)。离线查看可在仓库根目录运行以下命令。

```sh
git show 60fa06a:platform/reports/2026-12-08-kms-staging/phase3-k1-preflight.md
```
