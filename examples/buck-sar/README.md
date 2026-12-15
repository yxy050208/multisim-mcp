# B0 · 固定 5 V 电源与 SAR 采样板

主机电源固定为 5 V ±5%。保留 A1 的 0.2 Ω 源阻抗、100 µs 爬升、300 mA 输入峰值预算、500 µs 就绪门限、3.3 V 参考、采样时序和 Q20 系数。外部主机的 3.3 V 数字逻辑及 J1/J2 针脚定义沿用 [A1](../thermal-sar/README.md)，**J1.1 在 B0 改为 5 V 输入**。两块板不可混用电源。

需要原厂降压闭环、冷启动、地回路及采样复算时，见[可选 v5 流程](CLOSED_LOOP.md)。以下 v4 流程仍可单独使用 ngspice。

## 本地运行

按[电源模型说明](../../docs/POWER_RELIABILITY.md)准备 ngspice 47、SBVM471、SLPM241A、SBOMAG1E，另为 TLV75533PDBVR 提供 `sbvm831.zip`。模型保留在本机。用已配置的 Python 环境从源码根目录运行。每次指定全新且有写入权限的目录。若设置了 `MULTISIM_MCP_ARTIFACT_EXPORT_DIR`，所有仿真输出应在其下。

只做电气筛选时，使用 MCP 按需发现“电源架构”，调用一次 `run_spice_netlist`，传入 [rail-sar-v4 示例](../rail-sar-buck.json) 的 JSON 对象。指定 `backend="ngspice"`、`commands="verify_substitution"`、`timeout=600` 和 `output_dir`。无需安装 KiCad。摘要保留门限与判定，原始波形在 `traces.jsonl.gz`。命令行等效入口如下。

```powershell
python -m multisim_mcp.opamp_substitution examples/rail-sar-buck.json D:/results/buck-a --timeout 600
```

执行整板流程时选择已安装的一个 KiCad 主版本，传入上一步得到的候选，或省略候选让脚本先完成筛选。双版本复核才需要同时安装两个版本。

```powershell
python tools/verify_buck_sar.py D:/results/buck-a/candidate-project.json D:/results/buck-board --major 9
python tools/verify_buck_sar.py D:/results/buck-auto --major 10
python tools/verify_buck_sar.py D:/results/buck-a/candidate-project.json D:/results/buck-cross --major 9 10
```

脚本限定本目录参考板的冻结参数和 TLV73333PDBVR 封装。先复制 B0，再校验并修改第二份工程的 L1、C7、R9、R10 和供电走线宽度。保存前后两份可编辑工程、BOM、独立的 KiCad 原生网表、ERC、DRC、IPC-2581、仿真输入与证据。比较两版的封装、引脚、内层铜和供电几何。任一版原生检查失败或几何不一致即终止。指定多个主版本时共用一致的几何参数复算一次。读 `comparison.json` 中的 `matched_point` 比较同一电气工况，失败方案可能在首个超限点停止。

## 如何读结果

1. 先检查原始 5 V 直入 LDO 的热预算。预筛 53.6、57.6、60.4 kΩ 上臂电阻与 10 kΩ 下臂构成的电压档位，再组合两款 LDO、两档阻尼和两组 LC，共 24 组。未通过压差、热或电流筛选的组合不运行 SPICE。按初筛后的 3.3 V 纹波升序、热余量降序尝试候选。无可行方案时返回 `rejected`，证据不足时返回 `unverified`。
2. [TPS62290](https://www.ti.com/lit/ds/symlink/tps62290.pdf) 的 MODE、EN 接 VIN，裸露焊盘 7 接地。以电压前馈的理想同步开关、2 ns 边沿、等效 240 mΩ 导通电阻、60 mΩ 电感直流电阻和 10 mΩ 输出电容 ESR 模拟开关功率级。正负电流均可通过，输入电源实际承担开关电流。占空比固定为目标值除以外部输入。板上 C8 采用 TI 第 9.2.2.1 节建议范围内的 22 pF，跨接 R10。功率级等效电路只包含分压器的直流负载，未模拟 C8 的反馈作用。下臂 10 kΩ 是本例选择，分压电流大于数据表低静态电流方案，实际补偿零点和环路响应须另验。未包含厂商控制环、死区、限流或开关节点电容。两款 LDO、运放及开关负载 MOSFET 使用本地校验的 TI 模型。ADC 为 MCP3202 输入等效电路和理想 12 位量化器。
3. 标准组为 2.2 µH 和 10 µF，另一组为 1.5 µH 和 4.7 µF。R9 为 10 或 220 mΩ。输入 4.75、5.25 V 各测两个参考点、三个检查点、两种预充及对照。先用 5 ns，再用 2.5 ns 最大步长。对比原码及波形，取末尾九个开关周期的峰峰值，包含残余暂态。该窗口不代表无限时间稳态。对每端最近跳码点再测低限负载、输出电容上下限、相反相位。低端叠加 2 MHz 和 −2% 中间轨目标，高端叠加 2.5 MHz 和 +2%。仅为离散组合，未覆盖全部输入、相位或温度。两个电压偏差为设计假设。
4. LDO 热预算采用 [TLV733P](https://www.ti.com/lit/ds/symlink/tlv733p.pdf) 和 [TLV755P](https://www.ti.com/lit/ds/symlink/tlv755p.pdf) 的 DBV 参数并叠加预留量。持续导通按 65 °C 环境、热阻乘 1.2、5 mA 额外负载及 1% 电阻容差估算。前级以 80% 效率下限假设把全部损失计入芯片，采用 67.8 °C/W。效率未经实测，未包含芯片间热耦合。时间域仿真为 27 °C。SBVM471 的文件头存在 TLV713 字样，选料前需厂商确认。
5. 从 IPC-2581 提取 R9.1 经 C1.1 到 U3.1 的 F.Cu 直线段，排除 EN 支路。要求明确网名、毫米单位、连接完整且路径唯一。按 35 µm 铜厚和 65 °C 估算铜阻，用分段直导体近似计算部分自感。把两者串入 LDO 前端复算。未提取回流面、互感、寄生电容、焊盘和过孔寄生。加宽和器件更改一起复核，改善量不能全归因于加宽。
6. [TPS62901](https://www.ti.com/lit/ds/symlink/tps62901.pdf) 可调模式的典型启动延迟为 600 µs，单这一项已超过本例门限。TPS62290 从有效 EN 至 95% 输出典型 500 µs，5% 到 95% 爬升典型 250 µs。以线性斜坡驱动原厂 LDO 模型，分别报告等待输入爬升完成和按典型 UVLO 交越起算的时间。输入峰值估算取输入充电、后级充电与带载两阶段的较大值，不能覆盖开关尖峰。

**验收边界**　电气复算通过时只交付 `candidate-project.json`。因缺少控制器和冷启动完整证据，`verdict=partial`、`success=false`，电气筛选 CLI 返回非零。整板脚本退出 0 仅表示图板检查与稳态复算完成。没有采购或投板批准。打样前需核对电感饱和电流和封装、电容偏压下有效值、启动时间、热耦合、环路稳定性和实测原码。
