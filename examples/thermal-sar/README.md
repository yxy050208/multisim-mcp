# 四层采样参考板 · A1

本目录保留可编辑的 [KiCad 工程](project/rail.kicad_pro)、[原理图](project/rail.kicad_sch) 和 [PCB](project/rail.kicad_pcb)，以及本地符号与封装库。板框 60 × 42 mm，内层 1 为地，内层 2 为 3.3 V，外层走信号。供电范围由外部电源保证。禁止按 5 V 接口使用本示例的热预算。

## 从仿真副本复核

在仓库根目录使用已配置的 Python 环境，依照[电源可靠性复核](../../docs/POWER_RELIABILITY.md)设置本地 TI 模型和 ngspice。KiCad 检查可以独立运行，任选已安装的一个主版本。所有输出都需要新目录。

```powershell
python -m multisim_mcp.opamp_substitution examples/rail-sar-thermal.json D:/results/thermal-a1 --timeout 600
python tools/verify_thermal_sar.py D:/results/thermal-a1/verified-project.json D:/results/board9 --major 9
python tools/verify_thermal_sar.py D:/results/thermal-a1/verified-project.json D:/results/board10 --major 10
```

脚本比对冻结的示例参数，隔离复制本工程，并用原生 KiCad 导出网表，校验器件、值、引脚名称和逐脚网络。再跑全严重度 ERC、DRC、图板一致性检查，读取 IPC-2581 的四层铜、内层填充、器件焊盘网络和四个半导体的焊盘位置与尺寸。输出包含 `bom.csv`、`board.json` 和原始报告。输入文件的 SHA-256 用于追踪参数，单独验板不能证明模拟已执行。保留同一运行的 `evidence.json` 和波形。

## 接口

|端子|定义|
|---|---|
|J1.1、2|外部 4.0–4.2 V、地。示例等效源阻抗 0.2 Ω，爬升 100 µs|
|J1.3、4|3.3 V 开关命令 CMD、地。上电保持低电平，按采样时序控制|
|J1.5–8|低有效片选、CLK、DOUT、DIN。外部主机提供 3.3 V 逻辑和 800 kHz 时钟|
|J2.1、2|单端输入、地。示例 0.12–0.64 V，标称增益 4，使用 CH0，CH1 接地|

- U1A 为非反相放大器，R1/R2 为 30 kΩ / 10 kΩ。R3 为 100 Ω，C5 为 1.2 nF，R4 为 100 kΩ。U1B 接成跟随器，输出仅回接自身。参见 [TLV9062](https://www.ti.com/lit/ds/symlink/tlv9062.pdf) 和 [MCP3202](https://www.microchip.com/content/dam/mchp/documents/APID/ProductDocuments/DataSheets/21034F.pdf)。
- U3 的 EN 接输入，4 脚悬空。C1 为 1 µF，C2/C3/C4 标称共 1.02 µF，模型以集中有效值 1 µF 和 0.8/1.2 µF 端点筛查。装板需复核偏压、温度、老化后的有效值与 ESR。额外通道、走线寄生和门极命令下拉 R8 未纳入瞬态模型。
- [CSD13380F3](https://www.ti.com/lit/ds/symlink/csd13380f3.pdf#page=9) 的器件焊盘 1/2/3 为 G/S/D，SPICE 顺序为 D/G/S。F3 使用阻焊定义焊盘，局部铜间距 0.10 mm，最小走线宽度 0.14 mm。R7 为 2512 的 33 Ω 开关负载，按持续耗散、脉冲能力和实际降额曲线选料。
- BOM 是电气设计清单，未完成采购、阻焊和钢网工艺签核。TI SBVM471 头部型号疑点、热阻、板温及量化边界需在打样前后分别确认。无实测数据。
