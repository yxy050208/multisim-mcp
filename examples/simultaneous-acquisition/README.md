# 双通道同步采样板

J2 和 J3 各输入一路对地模拟电压。两路经独立低通和 OPA2192ID 跟随器，分别送到 AD7866BRUZ 的 VA1 和 VB1。主机将同一根 CS 拉低，片内两个保持器同时采样，两路结果经 DOUTA 和 DOUTB 并行读出。可编辑四层板尺寸为 44 × 40 mm。[电路输入](design.json) · [KiCad 工程](project/simultaneous_sar.kicad_pro)

带板载基准或 J4 可选基准、独立缓冲和两路输入钳位的 39 器件版本，可按功能描述生成。[保护板接线与双求解器验证](protected/README.md)

| 接口 | 接线和工作条件 |
| --- | --- |
| J1 主机，1 至 8 脚 | 5 V、GND、3.3 V、GND、低有效 CS、SCLK、DOUTA、DOUTB。5 V 供运放及 ADC 的 AVDD/DVDD，3.3 V 供 VDRIVE 与 CS 上拉。 |
| J2 / J3，1 至 2 脚 | 信号、GND。量程 0–2.5 V，低阻信号源。每路用 9.76 kΩ 基阻、串联选配电阻和 10 nF C0G 组成低通，再经单位增益缓冲、47 Ω / 1 nF 驱动 ADC。 |
| J4 基准，1 至 2 脚 | 外部低噪声 2.5 V、GND。基准源须能稳定驱动两个 470 nF 本地电容。REF SELECT、VREF、RANGE 和 A0 接地，DCAPA 与 DCAPB 接同一外部基准。 |
| 主机读数 | 每 50 µs 采一对，每路 20 kS/s。SCLK 空闲高，20 MHz，CS 下降后 40 ns 发第一个时钟下降沿。在 16 个下降沿同时读取两条数据线。每字由前导零、三个状态位和十二位直二进制结果组成。上电按数据手册完成唤醒并丢弃配置生效前的转换。 |

引脚和时序对应 AD7866 数据手册的参考选择表和图 22。RU-20 为 20 引脚 TSSOP，中心距 0.65 mm。板上铜焊盘尺寸为 1.475 × 0.40 mm，两排中心距 5.725 mm，对照 KiCad 的 MO-153-AC 焊盘几何。[AD7866 数据手册](https://www.analog.com/media/en/technical-documentation/data-sheets/ad7866.pdf) · [KiCad TSSOP-20 封装](https://github.com/KiCad/kicad-footprints/blob/master/Package_SO.pretty/TSSOP-20_4.4x6.5mm_P0.65mm.kicad_mod)

## 输入滤波器的配料与生成

R1、R2 为 9.76 kΩ、±0.1% 的 Panasonic ERA6AEB9761V。C1、C2 采用 10 nF、±1% 的 Murata C0G 电容，目录型号为 GRM21B5C2E103FWA1，订货时还需指定包装。R6、R7 各占一个 0805 焊位，按该通道的实测值从 124–365 Ω 的 E96 系列选一个 ±0.1% 固定电阻。标称组合为 9.76 kΩ + 243 Ω，目标时间常数为 100.03 µs。[基阻规格](https://industrial.panasonic.com/ww/products/pt/high-precision-chip-resistors/models/ERA6AEB9761V) · [243 Ω 规格](https://industrial.panasonic.com/ww/products/pt/high-precision-chip-resistors/models/ERA6AEB2430V) · [村田电容目录第 194 页](https://www.murata.com/-/media/webrenewal/tool/library/common-pdf/static-model/component-list-s-mlcc-2608.ashx?cvid=20261106010000000000&la=en-sg#page=194)

1. 在 25 °C 下分别测量待装的 R1/C1、R2/C2，记录板号与通道。电阻读数总相对误差上限为 ±0.01%，电容为 ±0.02%。装前测量或隔离元件后测量，校正夹具的引线与寄生。
2. 按每路的读数计算所需串联电阻，单位为 Ω。计算式为 `100030 / 电容读数(nF) − 基阻读数(Ω)`，取最近的 E96 值。保存两个通道的元件与对应焊位。
3. 将读数保存为 `readings.json`。以下是演示数据，A 通道选 348 Ω，B 通道选 143 Ω。用于装板时应换成本板的实际读数。

```json
{
  "board_id": "MODEL-EXAMPLE-25C",
  "resistance_error_pct": 0.01,
  "capacitance_error_pct": 0.02,
  "A": {"base_ohm": 9760, "cap_nf": 9.90},
  "B": {"base_ohm": 9760, "cap_nf": 10.10}
}
```

在安装后的 CLI 中指定新的输出目录。传入 TI SBOM862 Rev F 原始 `OPAx192.LIB` 后会运行 ngspice。省略模型时仍会生成工程、装配记录和 KiCad 原生检查。MCP 的 `generate_functional_board` 接受同结构的 `filter_measurements` 对象和 `opamp_model` 路径。[TI OPA2192 模型](https://www.ti.com/product/OPA2192)

```shell
multisim-mcp board design "生成一块双通道同步采样板" --engine-version 9.0.9 --output sync-9 --filter-measurements readings.json --opamp-model OPAx192.LIB
multisim-mcp board design "dual-channel simultaneous sampling board" --engine-version 10.0.8 --output sync-10 --filter-measurements readings.json --opamp-model OPAx192.LIB
```

生成器把 R6、R7 的阻值写入原理图和 PCB，回读网表核对装配值，并从 IPC-2581 核对焊盘与连线。`filter-assembly.json` 保存板号、读数、误差范围与两个订货号。省略读数会生成两个 243 Ω 的标称工程，记录标记为 `nominal_unselected`。这种直接装配的 1 kHz 最坏时差仍为 1.577 µs，仿真摘要会将 `populated_filter_meets_1khz_limit` 标为 `false`。

## 带宽、两路等效时差与串扰

以下结果来自相同的 25 °C、理想低阻驱动、2.5 V 外部基准、20 k 对/秒条件。KiCad 导出的两版网表使用同一 TI 运放宏模型与 ngspice 47。按 AD7866 数据手册图 4，模型的每个 ADC 输入有 10 pF 引脚电容、100 Ω 采样开关和 20 pF 保持电容。两个 ADC 输入之间的耦合取 2 pF。带宽按每路直通响应相对低频增益的 −3 dB 点计算，等效时差取两路相位差绝对值除以角频率。

| 指标 | 原版 10 kΩ / 10 nF | 新版按阻容读数选配 |
| --- | ---: | ---: |
| 标称 −3 dB 带宽，两路 | 1590.45 Hz | 1589.98 Hz |
| 时差最不利的已复算组合，A / B 带宽 | 1572.99 / 1607.76 Hz | 1588.77 / 1591.10 Hz |
| 1 kHz 滤波器等效时差 | 1576.82 ns | 容差上界 114.23 ns，直接仿真 107.92 ns |
| 10 kHz 滤波器等效时差 | 54.29 ns | 容差上界 3.931 ns，直接仿真 3.714 ns |
| A→B、B→A 交流串扰，1 kHz / 10 kHz | −124.57 / −104.57 dB | −124.57 / −104.57 dB |
| 时差最不利的已复算组合，静止通道阶跃串扰，两方向较大绝对值 | 0.001513 LSB | 0.001497 LSB |

1 kHz 设计门限为 125 ns。上界包括阻容初始容差、两种读数误差、E96 分档和选配电阻自身的容差。由 ngspice 提取两路缓冲和跟踪状态 ADC 的复数导纳、传递函数，再对覆盖所有合格装配的电阻和时间常数范围取相位上界。另在各选阻分界附近寻找时差较大的组合，用完整网表交换快慢通道复算。示例装配在读数误差端点的 1 kHz 时差最大为 82.15 ns。原版对照可从提交 `d0e3f97` 用相同的输入与模型复现。

两个 ADC 保持器由同一 CS 下降沿触发，在第 13 个 SCLK 下降沿后的上升沿恢复跟踪。数据手册给出 200 ps 的孔径匹配规格，注明 25 °C 抽样测试。模型分别施加 0、+200 和 −200 ps，并以保持电压与采样前斜率复算。注入 3 ns 孔径时差会超过板级 1 ns 门限。单路 1 V 阶跃在第二对采样前约 2.8 µs 施加，以双路静止记录校零。将假设耦合从 2 pF 提高到 2 nF 后，10 kHz 串扰升至约 −44.57 dB，保持值变化约 1.50 LSB，超过半个 LSB 的门限。[AD7866 数据手册](https://www.analog.com/media/en/technical-documentation/data-sheets/ad7866.pdf)

KiCad 9.0.9 和 10.0.8 均已完成 ERC、全严重级别整板 DRC、原理图与 PCB 一致性检查及 IPC-2581 回读。新版含 25 个器件、18 个网络、80 个焊盘，包括 U2 的顶视针序、铜焊盘尺寸与平面。两版的 ERC、DRC、未连接项和原理图一致性问题均为 0。`analog/measurements.json` 保存两向扫频、带符号时差、阶跃保持值、原始波形 SHA-256，并分别给出本板装配结果和选配工艺的上界。

实板还需核验信号源输出阻抗、两路运放个体差异、板上寄生、温漂与共用参考源的影响。数据手册的 −88 dB 为未选输入串入选中通道的典型值，测试条件见 Channel-to-Channel Isolation。[AD7866 数据手册](https://www.analog.com/media/en/technical-documentation/data-sheets/ad7866.pdf)

样板复测时，用同一低阻信号等长分送 J2 和 J3，保留两条数据线的原始同帧码、基准电压、输入幅相和温度。互换两根输入线可估计线缆偏差。量片内孔径时需在 ADC 输入处校准幅相并记录测量不确定度。测串扰时固定静止通道，分别驱动 A 和 B，以静止通道中同频分量对驱动通道同频分量的比值计算 dB，同时记录单路阶跃前后的输出码。

CLI 和 MCP 可导入原始同帧码，以及 J1 四路探头的 VCD 和数字 CSV，取得带测量界限的 125 ns 判定和双向串扰报告。公开原始录音和数字参考音轨均可本地复现。[台架接线与公开数据回放](BENCH.md) · [逻辑分析仪导入](LOGIC_CAPTURE.md)
