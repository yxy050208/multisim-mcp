# 采样板电源可靠性复核

[rail-sar-v3 示例](../examples/rail-sar-v3.json)以[八步校准后的 v2 副本](SAR_CALIBRATION.md)为输入，固定电源型号、采样时序、RC 和 Q20 系数，联合筛选输出电容和电源上升时间。适用于 TLV73333PDBVR、CSD13380F3、TLV9062 单放大单元和 MCP3202 输入等效模型。使用 ngspice 47 在本机验证。

## 本地运行

按 [v1 的模型清单和目录约定](RAIL_SAR.md)准备 sbvm471.zip、slpm241a.zip 和 sbomag1e.zip。工具校验模型内容和端口顺序。TI 的 SBVM471 文件头引用 TLV713，Part 字段和子电路名称均对应 TLV73333P，实物选型前需向厂商核实。

```powershell
python -m multisim_mcp.opamp_substitution examples/rail-sar-v3.json D:\results\power-001 --timeout 600
```

也可按需发现“电源可靠性”或“启动浪涌”，一次调用 MCP 的 `run_spice_netlist`。将工程 JSON 对象传给 `netlist`，指定 `backend="ngspice"`、`commands="verify_substitution"`、`timeout=600` 和新的 `output_dir`。MCP 客户端的请求超时时间需覆盖整次运行。v3 允许显式指定 1–600 秒，前代复核仍为 1–300 秒。摘要只含主要门限与结果，波形保存在本地。

## 配置与选择

将锁定的 v2 副本的 `kind` 改为 `rail-sar-v3`，保留原有八个模拟门限和固定的 `calibration.correction`，添加示例中完整的 `power` 对象。供电电压采用两档明确的角点。当前固定 1 µF 输入电容，输出电容按有效值输入。

|参数|示例|含义|
|---|---:|---|
|`supply_v`|4.75、5.25|源端输入电压，V，升序|
|`source_ohm`|0.2|电源内阻与连接电阻总和，Ω|
|`ramp_us`、`ramp_options_us`|100、300|从 0 V 线性升到目标电压的时间，µs|
|`cout_uf`、`power.cout_options_uf`|4.7、1|原输出电容及备选值，µF，原值位于顶层|
|`max_inrush_ma`|300|电源输入端浪涌上限，mA，含输入电容充电|
|`max_ready_us`|500|输出持续进入静态误差带的最长时间，µs|
|`max_startup_overshoot_mv`|50|启动电压相对 3.3 V 的最大过冲，mV|
|`min_headroom_mv`|100|扣除 3.3 V 和压差预算后最小剩余电压，mV|
|`ambient_c`、`max_junction_c`|60、110|散热预算使用的环境温度和项目结温上限，°C|

这些数值是示例设计约束。电容与斜率最多组成六种选择。先逐一跑两档启动仿真。启动合格者按最坏就绪时间从短到长排序，时间相同时优先选较小的输入峰值。再按顺序复核带载与采样。相同有效电容在稳态下共用带载结论。找到第一个完整通过的组合后，后续候选的 `load_status` 指明未跑的带载项。只改变副本内的电容和上升时间，并清空备选项。

## 两个独立的实验

1. **上电**。使能端与输入相连，开关负载关闭。以 300 Ω 近似未启动采样的空闲负载，相当于 330 Ω 常载外加标称 1 mA。源端保持 0 V 至 1 µs 后爬升。观察至 2 ms，按 3.3 V ± `max_static_mv` 计算最迟稳定时间，末尾预留约 100 µs。输入峰值由 −I(Vs) 给出，稳压器输出峰值由 I(Vsen) 给出。用电源串联电阻的压降核验输入电流极性和单位。用输出电流扣除空闲负载后的时间积分核验电容电荷变化，容差为 2% 或 0.01 µC。该阶段未仿真 MCU 启动、电源时序器、ADC 上电复位及其它外设启动电流。
2. **稳态带载**。从上电稳定后的直流工作点独立开始。保留源阻抗和输入电容，接回 v2 的精确放大器、开关负载和输入网络。每档电源分别求解所有校准参考点、主输入和独立验证点，逐点运行断开采样开关的对照以及低、高两种预充。Q20 系数保持冻结，检查供电、压降、恢复、回冲、建立、相对码偏移及校准后绝对误差。没有把两段波形拼接成一次连续上电采样，也未覆盖启动期间同步开关的故障。

### 损耗与温度

- 根据 [TI TLV733P 数据手册第 6.4 和 6.5 节](https://www.ti.com/lit/ds/symlink/tlv733p.pdf#page=5)，采用 3.3 V 型号在 300 mA、最高 125°C 测试条件下的 270 mV 最大压差作为筛选预算。带载期间实际输入引脚最低电压扣除 3.3 V 和 0.27 V 后须满足剩余裕量。运行阶段还检查稳压器输出峰值不超过 300 mA。启动短脉冲单列，用户设定的电源端峰值约束独立生效。
- 在负载高平台的 9 µs 处计算持续带载损耗，`P = (Vin − Vout) × Iout + Vin × 0.1 mA`。0.1 mA 是示例增加的接地电流预算。按 DBV 封装 228.4 °C/W 估算持续带载温升。实际 PCB、额外供电负载、环境和器件批次都可能改变结果。
- 按 v2 的帧预算假设每帧有一次 8 µs 高平台的开关脉冲，分别积分漏、栅端有符号功率，再乘以每秒帧数。帧超过 30 µs 时按末尾关断功率补齐。漏端已含导通和开关边沿，不能重复加上 v1 的两个边沿窗口。外部栅极电阻损耗不计入 MOSFET。按 [CSD13380F3 数据手册第 5.2 节](https://www.ti.com/lit/ds/symlink/csd13380f3.pdf#page=3)的最小铜面积条件使用 255 °C/W。
- 两者均按 `Tj = Ta + P × RθJA` 作工程筛查。电气波形保持 27°C，环境温度仅进入热估算。该模型没有热反馈、瞬态热阻、温漂、板上器件互热、铜箔实测或安全工作区验证。电源接近热上限时优先复核实际铜面积、热环境和持续负载，不能据此直接批准投板。

## 证据与复核

启动最大步长 250 ns，副本复算 125 ns。带载最大步长 5 ns，副本复算 2.5 ns。入选副本会被重新反序列化，模型重新核验，每个角点重新求解。复算须再次满足全部设计门限、原码一致性和模拟数值容差。启动指标允许相对差 3% 或各自单位下绝对差 0.3，功率与热估算允许相对差 5% 或绝对差 0.001。门限判定始终使用未舍入值。

通过后写出 `verified-project.json`。完整判据在 `evidence.json`。压缩波形 `traces.jsonl.gz` 按 `phase` 区分，启动读 `startup_columns`，带载读 `columns`，单位为 µs、V、A。条件超限为 `rejected`，缺模型、波形异常、超时或复算不一致为 `unverified`。两者都不会输出通过副本。

## English summary

Use the CLI above or the existing ngspice substitution tool with a locked v2 calibration. V3 searches supply ramp and effective output capacitance. It separates the idle startup model from two loaded supply corners and replays the selected JSON copy at finer steps. The LDO screen assumes sustained on-state current. MOSFET power assumes one pulse per frame. Electrical simulation remains at 27°C. Thermal estimates require PCB and hardware validation.


## 后台资源

rail-sar 系列在 ngspice 子进程中限制 OpenMP 线程数为 1，避免小型瞬态任务因线程竞争耗尽等待时间。父进程环境、全局 spinit 和桌面程序均不改动。单次求解仍受 40 秒和整次调用剩余时间的双重约束。

## 固定器件下的供电与散热余量

[电热示例](../examples/rail-sar-thermal.json)沿用已校准的 TLV73333PDBVR、TLV9062IDR、CSD13380F3 与 MCP3202 输入等效电路。用“电热优化”发现原有工具，仍调用一次 `run_spice_netlist`。不传 `thermal` 时保留原 v3 行为。加上该字段后要先锁定上升时间和输出电容。

- 原电源固定在 4.75–5.25 V 时，把 `supply_options_v` 设为空数组。只有允许换外部电源才填写备选区间，最多三组。程序不会调整供电设备。示例另允许 4.0–4.2 V。
- `max_ambient_c` 为最高环境温度，`min_margin_c` 是相对项目结温上限的最低余量，`theta_scale` 只允许大于等于 1。额外持续负载 `extra_load_ma` 只进入解析预算。
- `load_tolerance_pct` 对常载和开关电阻取低限来计算发热。瞬态加测只改变开关电阻，取 `cout_tolerance_pct` 所定义的有效电容两端值。输入区间仅测两个端点。

按 [TI TLV733P 数据表](https://www.ti.com/lit/ds/symlink/tlv733p.pdf) 中 DBV 的 228.4 °C/W 与 270 mV 压差预算估算。3.3 V 上下各叠加 1.4%、25 mV 负载调整量和项目预留的 2 mV 线性调整量。用输出高限计算最大持续电流 I，再以输出低限计算耗散 P。

```text
I = Vout_hi × (1/330 + 1/Rload) / (1 - tol) + Iextra
P = (Vin_hi - Vout_lo) × I + Vin_hi × 0.0001
Tj = Ta_max + P × 228.4 × theta_scale
```

报告列出保持指定余量所允许的最高环境温度和最大等效热阻。超出工作温度范围的估值只用于淘汰。示例中的 65 °C、1.2 倍热阻、5 mA 附加负载、1% 电阻容差是筛选假设。5 V 方案约 130.90 °C，已超出规格。较低输入方案约 96.74 °C，距 110 °C 限值约 13.26 °C。此时 33 Ω 负载的持续功耗预算为 0.348 W，应按实际器件和板温降额。

### 如果系统电源必须保持 5 V

以同一份数据表对比另一个封装。DQN 用 218.6 °C/W 和 16 mV 负载调整量，其他假设不变。表中均为纸面筛选值，保留 10 °C 余量后的设计目标是 100 °C。

|封装|供电上限|持续耗散|估算结温|允许的最大等效热阻|
|---|---:|---:|---:|---:|
|DBV，5 引脚|5.25 V|240.4 mW|130.90 °C|145.6 °C/W|
|DQN，4 引脚|5.25 V|238.7 mW|127.63 °C|146.6 °C/W|
|DBV，5 引脚|4.20 V|115.8 mW|96.74 °C|302.2 °C/W|
|DQN，4 引脚|4.20 V|114.5 mW|95.02 °C|305.8 °C/W|

固定 5 V 时，单改封装仍超过目标。若保留 DBV 和此处的热阻假设，持续总电流预算仅约 62.9 mA，而本例需要 118.6 mA。应评估前级降压、降低持续负载或实测更低的等效热阻。负载和电源拓扑变化都需要重新验证。DQN 需要重新设计封装与接线，未接入自动替换、仿真或本板。

### 复算与证据

按热余量从高到低复核。名义电容先跑原有上电、带载、校准与细步长回放。每个电源端点各自找出最接近原码跳变的激励，叠加低阻及高低电容再复测启动与采样。误差或电气指标不满足可换下一组，求解超时、证据异常或回放矛盾则停止，不交付副本。`min_code_boundary_lsb` 表示距最近量化边界的距离，和校正后残差是两个指标。小距离意味着少量漂移就可能改变原码。

仿真温度固定为 27 °C。未做连续电压扫描、热场求解、高温器件仿真、全容差组合或实板验证。未覆盖 ADC 的 INL、DNL、失调、数字时序实现和噪声。校准系数不可直接用于实板量产。参见[四层板、引脚和验收命令](../examples/thermal-sar/README.md)。


## 固定 5 V 输入

不允许变更主机供电时，使用 [rail-sar-v4 的降压前级、LDO 和四层板复验流程](../examples/buck-sar/README.md)。该流程会比较原码、热余量、负载恢复与纹波，单独标出冷启动未达标的候选方案。
