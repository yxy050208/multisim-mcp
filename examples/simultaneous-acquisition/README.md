# 双通道同步采样板

J2 和 J3 各输入一路对地模拟电压。两路经独立低通和 OPA2192ID 跟随器，分别送到 AD7866BRUZ 的 VA1 和 VB1。主机将同一根 CS 拉低，片内两个保持器同时采样，两路结果经 DOUTA 和 DOUTB 并行读出。可编辑四层板尺寸为 44 × 40 mm。[电路输入](design.json) · [KiCad 工程](project/simultaneous_sar.kicad_pro)

| 接口 | 接线和工作条件 |
| --- | --- |
| J1 主机，1 至 8 脚 | 5 V、GND、3.3 V、GND、低有效 CS、SCLK、DOUTA、DOUTB。5 V 供运放及 ADC 的 AVDD/DVDD，3.3 V 供 VDRIVE 与 CS 上拉。 |
| J2 / J3，1 至 2 脚 | 信号、GND。量程 0–2.5 V，低阻信号源。每路为 10 kΩ / 10 nF 低通、单位增益缓冲、47 Ω / 1 nF ADC 驱动。输入滤波器选 0.1% 电阻和 1% C0G 电容。 |
| J4 基准，1 至 2 脚 | 外部低噪声 2.5 V、GND。基准源须能稳定驱动两个 470 nF 本地电容。REF SELECT、VREF、RANGE 和 A0 接地，DCAPA 与 DCAPB 接同一外部基准。 |
| 主机读数 | 每 50 µs 采一对，每路 20 kS/s。SCLK 空闲高，20 MHz，CS 下降后 40 ns 发第一个时钟下降沿。在 16 个下降沿同时读取两条数据线。每字由前导零、三个状态位和十二位直二进制结果组成。上电按数据手册完成唤醒并丢弃配置生效前的转换。 |

引脚和时序对应 AD7866 数据手册的参考选择表和图 22。RU-20 为 20 引脚 TSSOP，中心距 0.65 mm。板上铜焊盘尺寸为 1.475 × 0.40 mm，两排中心距 5.725 mm，对照 KiCad 的 MO-153-AC 焊盘几何。[AD7866 数据手册](https://www.analog.com/media/en/technical-documentation/data-sheets/ad7866.pdf) · [KiCad TSSOP-20 封装](https://github.com/KiCad/kicad-footprints/blob/master/Package_SO.pretty/TSSOP-20_4.4x6.5mm_P0.65mm.kicad_mod)

## 生成和复算

从安装后的 CLI 运行。每次使用新的输出目录。`--opamp-model` 指向 TI 原始 SBOM862 Rev F 中的 `OPAx192.LIB`。传入模型时会用 ngspice 验证采样与串扰。省略模型时会生成 PCB 和 KiCad 原生检查报告。[TI OPA2192 模型](https://www.ti.com/product/OPA2192)

```shell
multisim-mcp board design "生成一块双通道同步采样板" --engine-version 9.0.9 --output sync-9 --opamp-model OPAx192.LIB
multisim-mcp board design "dual-channel simultaneous sampling board" --engine-version 10.0.8 --output sync-10 --opamp-model OPAx192.LIB
```

MCP 的 `generate_functional_board` 接受同一描述和 `opamp_model`。KiCad 9.0.9 和 10.0.8 分别导出网表、ERC、全严重级别整板 DRC 和 IPC-2581 制造文件。两个版本均核对 23 个器件、16 个网络和 76 个焊盘，包括 U2 的顶视针序、铜尺寸与平面。报告中 ERC、DRC、未连接项和原理图一致性问题均为 0。

## 两路采样时差与串扰

下表结果来自两版 KiCad 原生网表和 ngspice 47，温度 25 °C。AD7866 的输入模型按厂家图 4 使用每路 10 pF 引脚电容、100 Ω 开关和独立的 20 pF 保持电容。运放使用 TI 宏模型。两路输入在 CS 下降沿进保持，在第 13 个 SCLK 下降沿后的上升沿重新跟踪。

| 测量 | 本地结果 |
| --- | --- |
| 片内采样孔径匹配 | 数据手册给出最大 200 ps，规格表注有 25 °C 抽样测试。模型将 B 相对 A 的延迟分别设为 0、+200、−200 ps。以保持电压差除以采样前实测斜率，再用开关控制波形交叉检查，恢复的最大绝对时差为 0.200 ns。另用下降输入复测极性。 |
| 端到端相位匹配 | 在同相输入下将两路输入电阻、电容分别推到相反的容差端点。按两通道传递函数相位差除以角频率，1 kHz 等效时差为 ±1.577 µs，10 kHz 为 ±54.3 ns。两路标称带宽均约 1.59 kHz。 |
| 双向交流串扰 | 在两个 ADC 输入间假定 2 pF 耦合，单边激励、另一路保持固定。两方向在 1 kHz 约 −124.57 dB，在 10 kHz 约 −104.57 dB。10 Hz–10 kHz 扫频门限为 −78.27 dB，对应满量程的半个 LSB。 |
| 同步保持值中的串扰 | 连续两对样本间隔 50 µs。第二对前约 2.8 µs，A 输入从 1.25 V 跳至 2.25 V 或 B 输入从 1.25 V 跳至 0.25 V。以两输入静止的独立记录校零，静止通道保持值变化幅度最大 0.914 µV，即 0.00150 LSB。 |
| 故障检出 | 注入 3 ns 孔径时差，保持值还原约 2.99 ns，超过本板 1 ns 的采样时差预算。将耦合改为 2 nF，两方向在 10 kHz 均约 −44.57 dB，静止通道每次约变化 1.50 LSB，两种串扰检查均越限。 |

`analog/measurements.json` 包含带符号时差、阶跃前后两对电压、滤波器相位、两向扫频和原始波形 SHA-256。2 pF 是串扰敏感性分析的输入，器件内部隔离、实际布线寄生、共用基准与电源阻抗均需在样板上测量。厂家给出的 −88 dB 为未选输入串入选中通道的典型值，测试条件见数据手册的 Channel-to-Channel Isolation。[AD7866 数据手册](https://www.analog.com/media/en/technical-documentation/data-sheets/ad7866.pdf)

样板复测时，用同一低阻信号等长分送 J2 和 J3，保留两条数据线的原始同帧码、基准电压、输入幅相和温度。互换两根输入线可估计线缆偏差。量片内孔径时需在 ADC 输入处校准幅相并记录测量不确定度。测串扰时固定静止通道，分别驱动 A 和 B，以静止通道中同频分量对驱动通道同频分量的比值计算 dB，同时记录单路阶跃前后的输出码。
