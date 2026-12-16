# SAR 增益和偏置校准

[八步校准示例](../examples/rail-sar-v2-stepped.json)和[单次读数对照](../examples/rail-sar-v2.json)沿用[电源与采样联合复核](RAIL_SAR.md)的 TI 模型、ngspice 和安全约束。从已选定的稳压器和采样延时开始，搜索隔离电阻、外部电容和时钟，并在独立副本上用固定的校准系数重跑全部验收点。

锁定校准副本后，可以继续[筛选启动方案和复核供电、开关损耗及热裕量](POWER_RELIABILITY.md)。

## 使用方法

按照 v1 文档指定本机的 TI 模型目录及 ngspice 可执行文件。示例选用 TLV73333P、CSD13380F3、TLV9062 和 MCP3202 采样输入等效模型。驱动电路与负载均在 27°C 仿真。SBVM471 文件头引用了 TLV713，采用硬件前需核实。

```powershell
python -m multisim_mcp.opamp_substitution examples/rail-sar-v2-stepped.json D:\results\sar-001 --timeout 300
python -m multisim_mcp.opamp_substitution D:\results\sar-001\verified-project.json D:\results\sar-002 --timeout 300
```

MCP 使用已有的 `run_spice_netlist`，可搜索“采样校准”。将完整 JSON 工程作为 `netlist`，指定 `backend="ngspice"`、`commands="verify_substitution"`、新的 `output_dir` 和 `timeout=300`。超时预算单位为秒，默认 120，上限 300。无须启动 Multisim。原工程保持不变，波形只写到本地。v1 的输入与门限保持兼容。

## 怎样设置目标

- 在 v1 方案中锁定供电和时序，`alternatives`、`delay_options_us` 均为空。V2 只搜索当前 RC 组合及 `rc_options` 中的成对 R、C，与当前时钟及 `clock_options_khz` 做组合，最多六组。每个 R、C 组合还会保留固定 100 kΩ 负载与 7 pF 引脚电容。
- `reference_v` 是两个按升序排列的校准电压，跨度至少 0.1 V。主输入 `input_v` 及另外一至三个 `check_v` 是独立验证点，须互不相同且严格落在两校准点之间。校准点不参与独立点的误差统计。所有电压单位为 V。
- `min_ksps` 是保守时序预算下限。示例按 [Microchip DS21034F 电气特性和采样时序](https://www.microchip.com/content/dam/mchp/documents/APID/ProductDocuments/DataSheets/21034F.pdf#page=2)采用每帧 18 个时钟，其中跟踪占 1.5 个时钟，额外假设每帧都要先等一次 `delay_us`。预算为 `1000 / (delay_us + 18000 / clock_khz)` kS/s。未计主控调度与通信空隙，未做持续采集吞吐量实测。
- 八项模拟门限对每个受测输入、每种预充均有效。任何一项超限就停止该组合，记录已测点。基线即使速率不足也实跑主输入，其他速率不足的组合记录在 `rate_exclusions`。这样可以避免用校准掩盖未建立、输入回冲或参考扰动。
- `max_error_lsb` 同时约束校准参考点和独立验收点。通过者优先选速率预算最高的组合，再比较独立点和参考点的最坏误差。无方案通过返回 `rejected`。超时、输入饱和、不可分辨的码序或复算不一致返回 `unverified`，均不生成通过副本。

## 校准及回放

跟踪结束时以保持电压 H 和电源 V 计算 `floor(4096 × H / V + 0.5)`，模拟理想 12 位原码。触及 0 或 4095 的结果不用于拟合。目标是理想四倍增益、标称 3.3 V 下的连续码值 `4096 × 4 × Vin / 3.3`。仅用低预充的两个参考电压的原码数据拟合一次线性增益和截距。高预充的参考读数和两种预充的验证点都不得用于拟合。

### 参考电压的量化偏差

`reference_steps` 默认 1，直接取两个整数原码。示例中只用 0.333 V 和 0.55 V 两个独立点会漏掉 0.334443 V 处的误差。八步示例增加这个验收点，并把 `reference_steps` 设为 8。

每个参考电压附近额外施加 8 个已知静态输入，偏移为输入端 1 LSB 的 ±1/16、±3/16、±5/16、±7/16。标称 1 LSB 为 3.3 V / (4 × 4096)，相邻电压相差约 25.18 µV。每个偏移都在原电路上独立跑低预充瞬态，取整数原码后再求均值。原码必须单调不减、跨度最多 1 码且夹住中心读数。用这两个均值拟合，乘数和偏置各自取整。中心参考点仍用两种预充的单次原码验收。步进仅用于标定，不要求每次采样都平均 8 次。

硬件标定需要能准确产生这些微小增量的已知电压源。对同一电压机械地重复读数不能替代已知步进。模拟中没有包含激励源本身的误差。

副本中的 `calibration.correction` 是带 20 个小数位的有符号整数系数。对有效输入范围内的原码应用下式，乘加至少使用有符号 64 位中间量。

```python
calibrated_lsb = (raw_code * gain_q20 + offset_q20) / (1 << 20)
estimated_input_v = calibrated_lsb * 3.3 / (4 * 4096)
```

`before_lsb` 和 `after_lsb` 比较同一组独立点的整数原码与校准后小数结果各自相对连续目标的最坏绝对偏差。`nominal_analog_error_lsb` 另报主输入的量化前偏差。分数码便于电压换算，不增加 ADC 的实际分辨率。固件若再取整或限幅需另行验收。

搜索使用 5 ns 最大步长。程序序列化单一入选组合并锁定系数，重读模型后按 2.5 ns 最大步长复算。额外的 16 次步进用于生成系数，复算不重复拟合。每个中心输入和独立输入都要重新通过八项模拟约束和校准门限，逐项比较模拟偏差并要求各预充原码完全一致。重开副本时保持系数不变。将 `input_v` 和 `check_v` 改为新的区间内电压可做追加抽查。原码来自仿真，设备投用前需要实板标定。

## 验收边界

通过结论只覆盖列出的验证点。等间距扫描可能反复落在相似的量化位置，建议另用非等间距电压做独立复测。原码量化、固定参考读数的舍入和非理想增益可能让某些输入超出 0.5 LSB。该流程尚未验证整段传输曲线的最大误差、SAR 逐位转换、电源在转换期间的变化、ADC 的 INL/DNL、随机噪声、温漂或实板误差。

## English summary

Run the v2 example with local TI models and ngspice. The search fixes the regulator and trigger delay, tests paired R/C choices across clock rates and fits a signed Q20 gain and offset from integer readings at two known reference levels, optionally using eight controlled sub-LSB steps around each. Independent levels and both precharges must pass the analog and absolute-error gates. A finer replay uses frozen coefficients. Results cover the listed points only. Frame rate is a timing budget. Physical calibration, full-range linearity and sustained throughput require separate measurements.
