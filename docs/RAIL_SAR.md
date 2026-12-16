# 电源负载阶跃和 SAR 采样联合复核

[输入示例](../examples/rail-sar-v1.json)用于开发版。一次调用搜索有限的稳压器和采样延时组合。每次只修改独立 JSON 副本中的型号和时序。不会改写原理图、PCB、固件或采购清单。

选择稳压器和延时后，可用 [v2 校准和 RC 搜索](SAR_CALIBRATION.md)检查独立电压点的绝对误差。

## 本地运行

安装 ngspice，准备有权在本地使用的 TI 模型。已在 ngspice 47 复核。模型由用户自行从厂商取得，服务不会下载、运行用户脚本或回传模型。ZIP 内的 LIB 原始字节必须匹配固定 SHA-256。换版本需先重新核对引脚、方言及波形。

|器件与来源|本地文件|模型端口顺序|
|---|---|---|
|[TLV755P](https://www.ti.com/product/TLV755P)|sbvm831.zip|EN GND VIN VOUT NC|
|[TLV733P](https://www.ti.com/product/TLV733P)|sbvm471.zip|EN IN OUT GND|
|[CSD13380F3](https://www.ti.com/product/CSD13380F3)|slpm241a.zip|D G S|
|[TLV9062](https://www.ti.com/product/TLV9062)|sbomag1e.zip|IN+ IN− VCC VEE OUT，单个放大单元|

两款稳压器的 DBV 五脚封装均为 1 IN、2 GND、3 EN、4 NC、5 OUT，见 [TLV755P 图 4-2](https://www.ti.com/lit/ds/symlink/tlv755p.pdf#page=3)及 [TLV733P 第 5 节](https://www.ti.com/lit/ds/symlink/tlv733p.pdf#page=4)。网表使用各自宏模型的端口顺序，NC 悬空。实际板还需复核封装、散热、使能和电容降额。

**模型局限**　SBVM471 的 Part 和子电路名均对应 TLV73333P，但文件头 Datasheet 字段指向 TLV713/TLV713P。用于实板前需向 TI 核实。SBVM831 未覆盖静态电流、噪声和温度效应。CSD 模型仅将 8 处参数声明转换成带等号的语法。联合实验固定 TEMP 和 TNOM 为 27°C，在其他温度下观察到宏模型工作点变化，不能据此外推温漂。

在仓库根目录、已安装开发版的环境执行，输出目录必须是新路径。

```powershell
$env:MULTISIM_MCP_TI_MODELS = "D:\models\opamp"
$env:MULTISIM_MCP_POWER_MODELS = "D:\models\power"
python -m multisim_mcp.opamp_substitution examples/rail-sar-v1.json D:\results\rail-001
```

只设前一个变量可共用同一目录。CLI 的 `--models` 显式指定统一目录。MCP 复用 `run_spice_netlist`，将示例 JSON 对象传给 `netlist`，指定 `commands="verify_substitution"`、`backend="ngspice"`、`timeout=240` 和 `output_dir`。按需发现可搜索“电源采样”。由服务端配置模型与导出根目录。MCP 返回摘要，原始波形和分项判定留在本地。

## 测量方法

- 理想 5 V 源，3.3 V 稳压器，330 Ω 常载。2 µs 发出 3.3 V 栅极命令，经 47 Ω 和 CSD13380F3 接入电阻负载，20 ns 边沿、8 µs 高平台。1 µs 取稳态基线。记录稳态误差、下陷、过冲。10.04 µs 起计算恢复到基线 ±1 mV 且保持至 30 µs 的时间，末尾至少留 1 µs 观察，未恢复记为 null 并判超限。
- 2 和 10.02 µs 起各 250 ns 窗口，在自适应时间轴上梯形积分 VDS × ID。两窗有符号端口能量之和含位移电流及短时导通能量。另记 9 µs 时的导通功率和两窗栅端能量。不能直接等同于结温或整周期总损耗。
- 同一电源驱动 TLV9062 同相四倍放大器及 ADC 参考。输出经隔离电阻，接 100 kΩ 负载和外部电容。按 [MCP3202 DS21034F 图 4-1 及第 4 节](https://www.microchip.com/content/dam/mchp/documents/APID/ProductDocuments/DataSheets/21034F.pdf#page=14)使用 7 pF 输入、1 kΩ 开关和 20 pF 保持电容。开关从 2 µs 加延时开始导通 1.5 个时钟周期。分别从零和电源电压预充，取最坏值。
- 用相同负载、采样开关断开的对照波形对齐时间轴。输入回冲取跟踪期间引脚相对对照的最大偏移。建立时间从跟踪开始计到保持电压与对照引脚之差持续满足建立门限。采样末端记保持电压 H、对照引脚 U、电源 V，阶跃前记引脚 B、电源 R。建立误差为 `4096 × |H−U| / V`，参考单项为 `4096 × |B/V−B/R|`，综合变化为 `4096 × |H/V−B/R|`，单位均为 LSB。
- 综合变化只衡量相对阶跃前的偏移。单列的 `ideal_gain_error_lsb` 比较 `H/V` 与理想 `4 × Vin / 3.3`，含直流负载与偏置，未作为相对变化指标。没有覆盖后续逐次逼近期间的参考变化、数字时序、开关注入、非线性、量化、板级寄生、温度角或实测精度。

## 搜索和证据

固定拓扑，仅枚举给定的最多两款稳压器、三个延时。输入范围见 [BOUNDS 和 LIMITS](../mcp_server/multisim_mcp/rail_sar.py)。`limits` 的八项要求须在两个预充状态都满足。通过者按延时由短到长、同延时优先原型号排序。结果不代表全局最优。

先按最大步长 5 ns 求解，再反序列化单一候选，重读模型并用 2.5 ns 最大步长独立重跑对照和两个预充状态。全部门限仍需通过，逐工况分项差异要求不超过 5% 或绝对容差（0.05 LSB、0.01 nJ、0.02 mV 或 0.02 µs）。复核通过才写出 `verified-project.json`。无合格方案为 `rejected`，缺模型、超时、求解失败、证据不一致为 `unverified`。这两种状态均不出具副本。

`evidence.json` 保存输入、求解器版本、模型摘要、每组最坏值、两种预充明细和复核结果。`traces.jsonl.gz` 每行一组波形，列顺序见证据文件，单位为 µs、V、A。preload 为 null 表示对照，fine 为 true 表示复核。仿真通过不构成采购批准。

## English summary

Use the example with the command above or pass its JSON object to the existing ngspice substitution tool. This fixed 27°C experiment compares a switched load and a sample-and-hold input on a common rail. It checks both precharges, a no-track control and a finer replay before exporting a separate JSON candidate. The code delta is relative to the pre-step operating point. Absolute accuracy, SAR conversion, layout and hardware qualification remain open. Confirm the conflicting TLV713 reference in the SBVM471 header before use.
