# 电池温度只读实验

[SSDT-BTMP.dsl](SSDT-BTMP.dsl) 只供 FLMH-XX-PCB 后续独立 U 盘验证。未加入 OpenCore 加载清单，不替换现有 [SSDT-BAT0](../SSDT-BAT0.dsl)。

本机加载的 SMCBatteryManager 1.3.8 在缺少补充信息时使用[初始温度 2931](https://github.com/acidanthera/VirtualSMC/blob/1.3.8/Sensors/SMCBatteryManager/BatteryManagerState.hpp#L58)。本机在充满电时读到相同数值，不能据此确认实际温度。项目 [DSDT](../../../../efi/reference/OC/ACPI/DSDT-FLMH-SCOPE.aml) 的 ECW1 在 0x9C 声明 16 位 B0TM，现有 ECRB 从 0x80 开始。候选复用 ECRB 的 0x1C、0x1D 两字节，按高、低、高顺序读，拒绝高字节变化的样本。

[上游补充信息接口](https://github.com/acidanthera/VirtualSMC/blob/1.3.8/Docs/Battery%20Information%20Supplement.md)使用十分之一开尔文。依照[该版本的标志位定义](https://github.com/acidanthera/VirtualSMC/blob/1.3.8/Sensors/SMCBatteryManager/ACPIBattery.hpp)与[读取逻辑](https://github.com/acidanthera/VirtualSMC/blob/1.3.8/Sensors/SMCBatteryManager/ACPIBattery.cpp#L206-L224)，CBIS 只打开温度和 SMBus-only 两位。CBSS 在电池缺席、EC 未连接或数值不符合预期时返回零，让驱动关闭这项补充数据。初筛区间 2331–3731 仅用于拒绝明显不符的编码。它不定义温控阈值。原有 _BIX、_BST、充电和电源策略均不改。

在仓库根目录运行 `python3 -B tests/test_battery_supplement.py`。安装 iasl 和 acpiexec 后，可用实际项目 AML 做离线解释器回放。输入写入模拟器里的原厂 EPWS 和 B0TM 字段，验证新表读到的字节、Darwin 条件和无效值回退。独立装载的 DSDT 缺少其他固件表，可能另报 CPID 等无关名称缺失。测试逐个检查实际方法返回值。

**仍需验证**　字段名和模拟器输出不能证明 EC 实际单位、更新频率或精度。后续获准时，在独立 U 盘上仅追加本表，排在 SSDT-BAT0 之后。用独立温度参考核对充放电时的读数变化和电池状态，确认无 EC 超时、卡顿或唤醒异常。满充时上游可能停止轮询，首轮无效也可能使这次开机不再采信该项。结果不符时撤去实验表，保留原有电池路径。
