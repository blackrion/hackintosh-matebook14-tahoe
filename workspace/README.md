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
- `make test` 和 CI 的 `python3 platform/tools/run-tests.py --ci` 共用测试入口。直接放在 `tests/` 的 `test_*.py`、`test_*.sh` 会自动运行，辅助模块用下划线开头。每个测试独立启动，最多同时跑 8 组。
- CI 从清单锁定的 ArrowWhatever 补丁 0016、0027 还原开机保护脚本，核对 SHA-256 后执行 7 个模拟场景。更新上游时需复核 `tests/test_m4a2_bootguard.sh` 里的基线哈希。本地默认使用已安装脚本的副本，缺失时仅检查补丁结构。可以用 `M4A2_BASE` 指定未应用本机补丁的基线脚本。
- 原生测试使用当前用户的私有临时缓存。自定义 `FLMH_TEST_CACHE` 时，目录应归当前用户所有，权限设为 `0700`。
- 本地额外跑 `check-workspace.sh`，加 `FULL=1` 校验 vendor 哈希。CI 在测试前执行 `./flmh check --skip-plugin`。本机可用 `./flmh check` 同时检查已安装插件。
- `make seal-golden` 只往本机 `firmware/golden/` 写东西，**永远不要把 golden 目录提交或上传**。
