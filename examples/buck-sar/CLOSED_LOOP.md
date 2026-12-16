# 固定 5 V 的闭环冷启动与局部电源完整性复验

目标是让 3.3 V 轨从主机开始爬升起 500 µs 内进入 ±10 mV 并维持到加载前。主机电压为 5 V ±5%，源阻抗 0.2 Ω，爬升 100 µs，峰值预算 300 mA。该时间没有包含 MCU 上电、固件配置或 ADC 首次有效转换。

需要带 LT3065、预充晶体管和实际降压器焊盘的四层板时，见 [C1 预充限流与电阻偏差复核](../inrush-sar/README.md)。

## 操作

沿用 [B0 本地环境](README.md)，这条可选流程另需 Windows LTspice 26.1.1 与其安装目录的原始 lib.zip，设置 MULTISIM_MCP_LTSPICE 指向 LTspice.exe。ngspice 47 负责驱动器、开关负载及采样回放。TI 本地校验模型为 TLV73333P、CSD13380F3 和 TLV9062。使用 64 位 Python，输出目录必须为新目录。工具不联网获取模型，不使用桌面。

直接复验可用[示例输入](../rail-sar-closed.json)。MCP 按需检索“闭环冷启动”，调用一次 run_spice_netlist，传入 netlist 为示例 JSON 对象，backend 为 ngspice，commands 为 verify_substitution，timeout 为 600，engine_version 为 47，并指定 output_dir。终端执行相同流程如下。

```powershell
python -m multisim_mcp.opamp_substitution examples/rail-sar-closed.json D:/results/cold --timeout 600
```

需要从原生图板重建几何时，在源码根目录执行以下两步。只装一个 KiCad 版本时，将最后的 9 10 改成该版本号。

```powershell
python tools/rail_return.py D:/results/layout --major 9 10
python -m multisim_mcp.opamp_substitution D:/results/layout/closed-input.json D:/results/cold-layout --timeout 600
```

**图板范围**　layout 下两份 KiCad 工程都是 B0 的几何参照，U4 仍为 TPS62290。原生检查只证明参照板的图板一致性。LTC3601 的封装、开关环路、限流器和候选元件值未写入这些图板。禁止按参照板采购或生产新方案。

## 仿真与判定

- [ADI LTC3601 数据表](https://www.analog.com/media/en/technical-documentation/data-sheets/3601fc.pdf) 的引脚说明与软启动章节是前级依据。原厂模型按 17 个端子实例化。MODE 接地，RT 和 ITH 接 INTVCC，VON 采样输出，反馈 57.6 kΩ / 10 kΩ，前馈 22 pF。10 µF 输入，2.2 µH 和 10 µF 输出，220 mΩ 阻尼，LDO 输入 2.2 µF、输出 3.3 µF。模型 SHA-256 存在 evidence.json。
- 限流为板端 120 mΩ 导通电阻加双向硬限幅的行为模型。270 和 290 mA 与两端电压交叉组合。两组最大步长分别为 35 和 17.5 ns。模型中未考虑限流器带宽、容差、热保护和关断。输入电流峰值受该模型直接约束。未安装限流器时不得沿用结论。
- LTspice 自零电压仿真至 650 µs，1 µs 时开始主机爬升。加载前的最后一次越界决定就绪时间。622 µs 起加载 100 mA、持续 8 µs，边沿 20 ns。纹波取末尾 5 µs 峰峰值。27 °C 波形与 65 °C 环境的稳态热预算分开。热阻乘 1.2，前级按 QFN 45 °C/W、效率下限假设 80% 估算。未计热耦合与限流器热耗散。TI SBVM471 文件头含 TLV713 字样，需要厂商确认。
- 从 LTspice 取最后 30 µs 供电波形，在原始节点上将分段线性压缩误差限制到 1 和 0.5 µV。ngspice 以 5 和 2.5 ns 最大步长复验。每次均有无采样对照和高低两种预充。电源模型使用等效负载，后端负载变化不回灌前级。MCP3202 为输入和理想 12 位量化等效。100 Ω 对照只测 0.334443 V 跳码点。105 Ω 副本测五点，保持反馈增益、1.2 nF、时序和 Q20。检查两档原码一致性和各自残差。此处没有验证整段传输曲线、INL、DNL 或真实噪声。
- loop.json 基于 IPC-2581 毫米层叠和两颗地过孔，沿 C7.1 → R9 → U3.1 供电，经 U3.2 → In1.Cu → C7.2 回流。检查直线 1 mm 宽回流带的连续性，假设孔壁铜 20 µm。用分段直导体部分自感和带方向的 Neumann 互感估算局部串联 R、L。以理想前级和 2.2 µF 旁路估算 1 kHz 至 10 MHz 端口阻抗和传递比。未包含封装内部路径、分布回流、趋肤效应、平面谐振、实际电容 ESL 或磁场求解。

**结果边界**　模型门限满足时只生成 candidate-project.json，返回 modeled_limits_met=true、verdict=partial、success=false。CLI 保留非零退出码。缺库、错误波形、超时或求解器回放不一致时不给候选。完整数值在 evidence.json，原始闭环波形在 startup-*.json.gz，时间单位 µs。只有实物限流、控制器新布局和台架结果齐备后才能评估硬件放行。
