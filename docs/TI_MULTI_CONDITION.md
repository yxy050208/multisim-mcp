# 多工况双运放选型 / Multi-condition dual op-amp qualification

使用 [TI 双运放验证](DUAL_OPAMP_VERIFICATION.md) 的同一套模型与 ngspice。模型版本、文件摘要和引脚顺序沿用 v1。服务仅从本地读取已核对的模型。示例采用虚构的 U1 单价和库存，不包括电阻费用。

```sh
python -m multisim_mcp.opamp_substitution examples/dual-opamp-corners.json out/corners --models ./ti-models
```

MCP 按需发现可搜“多工况换料”。用 `run_spice_netlist` 一次调用，传入 `backend="ngspice"`、`commands="verify_substitution"`、新目录 `output_dir`，以及 [v2 工程](../examples/dual-opamp-corners.json) 的 JSON 对象作为 `netlist`。较多工况可以设置 `timeout=240`，同时给客户端预留足够时间。单工况超时上限为 20 秒，总时限最大 300 秒。请勿重用输出目录。

## 如何设置

1. `circuit` 和 `targets` 保留 v1 的单电源同相放大器、固定负载电阻、增益、直流误差和最低带宽要求。第二通道接为跟随器。负载电容从输出端接到地，隔离电阻位于反馈采样点与负载之间。所有输出指标均在负载端读取，串阻引入的分压也计入误差。
2. `qualification.load_pf` 为 1 至 4 个负载电容，范围 0–5000 pF。`temperatures_c` 为 2 至 5 个温度，范围 −40 至 125 °C，必须含 25 °C。按两者的笛卡尔积验证同一个方案。电阻按 `R(T) = R(25) × (1 + ppm × 10⁻⁶ × (T − 25))` 计算，反馈和接地电阻分别使用 `rf_ppm_c` 与 `rg_ppm_c`。负载和隔离电阻取标称值。
3. `isolation_ohm` 是现有串阻，零表示直连。`isolation_options_ohm` 与 `rf_options_ohm` 各允许最多 3 个备选值。每次请求最多 48 个候选与工况组合，另有获选工程的独立复测。
4. 只有各工况都达标、报价符合限制且波形复测一致的方案才交付。按 U1 总价、是否换料、是否更改反馈和隔离电阻、最大增益误差排序。搜索限于指定备选项。缺失波形、未收敛、轴异常或模型摘要不符会产生未判定项。源方案证据不足时不交付。未验证的备选可能更便宜。

### 复现六工况

将示例的 `qualification.load_pf` 改为 `[100, 470]`、`isolation_options_ohm` 改为 `[150, 200]`，其余字段不变。保留 2 dB 增益峰值上限。这样会评估两种器件、三个串阻和六个工况，并在入选副本上复跑六个工况。若在 470 pF 单独达标的方案在 100 pF 下反而出现峰值超标，必须按两种负载中较差的一组判断。

衔接 [ADC 工况初筛](PART_SOURCING.md#低压器件工况初筛) 时，取 `evidence.json` 中 `replay.corners` 各工况的 `tran` 和 `dc` 点列第二列最小、最大值，分别填入 `signal_min_v`、`signal_max_v`。这些量代表 ADC 接入前的输出范围，实际电路仍需验证采样回冲与建立。

## 判据与证据

| 指标 | 计算口径 |
|---|---|
| 直流与增益 | 41 个输入点，目标为输入乘指定增益。以 10 Hz 小信号幅值计算增益误差。直流最大误差还要叠加用户填写的失调漂移预算。 |
| 带宽和峰值 | 10 Hz–10 MHz，每十倍频程 24 点。报告第一处 −3 dB 交叉的保守下限和相对 10 Hz 增益的最大峰值。跨越目标频率且不能确定是否达标时标记未判定。 |
| 阶跃 | 输入在上下限之间切换，边沿 50 ns，仿真 40 µs，最大步长 20 ns。上升和下降分别从 2、20.05 µs 算起。使用两端直流值之差作为幅度，取最坏过冲或下冲。建立时间要求连续留在终值 ±1% 阶跃幅度内至该边沿观察结束，且至少保留 1 µs。 |
| 噪声 | 固定输入偏置下的 10 Hz–100 kHz 输出噪声，单位 µV RMS。用 81 点输出幅度谱密度平方后做梯形积分，与 ngspice 输出总噪声比较，相对差超过 1% 则未判定。 |
| 温度预算 | 每个电容使用自己的 25 °C 基准，取对应 41 个直流点的最大变化，再加 `abs(T−25) × offset_allowance_uv_c × (1+Rf(T)/Rg(T))` 得到带预算的输出漂移，注意微伏与毫伏的单位转换。 |

`max_peaking_db`、`max_overshoot_pct`、`max_settling_us`、`max_noise_uv`、`max_drift_mv` 分别限定峰值、过冲、建立、噪声与带预算的温度漂移。`evidence.json` 包含每个候选的完整工况、原始点列、失效项、工作点恢复次数、模型摘要和复测数据。MCP 仅返回紧凑摘要及本地路径。已交付的 `verified-project.json` 可直接作为下一次输入。

**温漂边界**　TI 数据手册中，[TLV9002 第 7.10 节](https://www.ti.com/lit/ds/symlink/tlv9002.pdf) 与 [TLV9062 电气特性](https://www.ti.com/lit/gpn/TLV9062) 分别列出约 0.60 和 0.53 µV/°C 的典型输入失调漂移。示例按工程假设预留 2 µV/°C。宏模型没有明确承诺覆盖失调随温度的变化，故始终保留 `offset_drift_verified=false`。读数仅代表温扫响应与附加预算，不能据此保证量产极限或湿热、老化等表现。

该夹具不包含板级寄生、外部信号源阻抗、ADC 采样反冲、双通道耦合或稳压器纹波。峰值是离散闭环响应，不能替代环路相位裕度。通过表示这组指定仿真条件和预算达标。

## English

Pass the [v2 project](../examples/dual-opamp-corners.json) to the same offline CLI or MCP call used for v1. Every candidate is checked over all specified temperature and capacitance pairs. The chosen hardware configuration must pass a serialized replay. Output noise is integrated over 10 Hz to 100 kHz. Both pulse edges use a 1% settling band. Temperature-dependent resistor values and an explicit input-offset allowance supplement the model sweep. Device offset drift remains unverified. Prices in the example are synthetic.
