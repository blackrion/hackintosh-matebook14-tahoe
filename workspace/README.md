# 工作区编排（workspace）

仓库只是本机工作区的一部分。工作区根目录（仓库的上一级）还放着不进 Git 的东西：`firmware/`（golden EFI 与备份，含真实 SMBIOS）、`build/`（上游源码树与构建产物，可按 `platform/manifest.json` 重建）、`upstream/`、`vendor/`、`tools/bin/ocvalidate`。

这里是驱动整个工作区的 `Makefile` 与门禁脚本。工作区根目录里同名的入口都是指向这里的链接：

```bash
cd ~/Hackintosh                      # 工作区根 = 仓库的父目录
ln -s hackintosh-matebook14-tahoe/workspace/Makefile Makefile
ln -s hackintosh-matebook14-tahoe/platform/tools  scripts
make help                            # check / test / doctor / smooth / seal-golden ...
```

- 脚本先解开链接找到仓库，工作区根默认取仓库的父目录，也可以用 `HACKINTOSH_ROOT=<dir>` 显式指定。
- `make test` 是 CI `lint-and-test.yml` 的本地超集：CI 没有 `firmware/`、`vendor/`，所以不跑 workspace 门禁（`scripts/check-workspace.sh`）。
- `make seal-golden` 只往本机 `firmware/golden/` 写东西，**永远不要把 golden 目录提交或上传**。
