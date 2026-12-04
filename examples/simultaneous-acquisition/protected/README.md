# 带输入保护的 AD7866 双通道同步采样板

J2、J3 输入 0–2.5 V，共用 CS 的下降沿采样。四层板尺寸为 53 × 50 mm，39 个器件、25 条网络、115 个焊盘。两种装配使用同一铜层，生成器按功能描述设置跳帽、原理图和 PCB 的 JP1 装配值。[电路输入](design.json) · [KiCad 工程](project/simultaneous_sar.kicad_pro)

| 功能描述 | JP1 跳帽 | J4 |
| --- | --- | --- |
| 双通道同步采样板，板载 2.5 V 基准 | 1–2 | 可留空 |
| 双通道同步采样板，J4 外接 2.5 V 基准 | 2–3 | 1 脚接 2.5 V，2 脚接地 |

断电后装一只 2.54 mm 跳帽再上电。JP1 的 1、2、3 脚依次接板载参考输出、缓冲器正输入和 J4.1。仅要求“输入保护”时默认选择 J4。仅要求“双通道同步采样板”时仍生成原有的 25 器件板。

## 器件、接线和装配

| 器件 | 从 1 脚开始的顶视图引脚 | 板上连接 |
| --- | --- | --- |
| U3 · REF3125AIDBZR，TI DBZ，SOT-23-3 | VIN、VOUT、GND | 5 V、JP1.1、模拟地。C13 为 470 nF 输入旁路。[TI REF31xx](https://www.ti.com/lit/ds/symlink/ref31.pdf) |
| U4 · OPA192IDBVR，TI DBV，SOT-23-5 | OUT、V−、+IN、−IN、V+ | 输出经 R11（2.2 Ω）驱动两只 470 nF。R12（10 kΩ）从 ADC 基准端反馈，C15（1 nF C0G）从运放输出反馈，C14 在 5 V 供电脚旁路。[TI OPA192](https://www.ti.com/lit/ds/symlink/opa192.pdf) |
| D1 / D2 · Nexperia BAS70-04,215，SOT-23 | A1、K2、K1/A2 | 1 脚接地、2 脚接 5 V、3 脚接该通道的限流节点。使用与该 SOT-23 引脚排列匹配的三焊盘图形。1、2 脚中心距 1.90 mm。[Nexperia BAS70-04](https://assets.nexperia.com/documents/data-sheet/BAS70-04.pdf) |
| U2 · AD7866BRUZ，RU-20 | 1 脚 REF SELECT、2 脚 DCAPB、9 脚 DCAPA、10 脚 VREF | 1、10 脚接模拟地，2、9 脚由同一个缓冲器驱动。量测 ADC 端基准时，可在 C11 或 C12 的 1 脚对本电容 2 脚测量。[ADI AD7866 表 II、图 13](https://www.analog.com/media/en/technical-documentation/data-sheets/AD7866.pdf#page=14) |

每路固定基阻拆成 1.10 kΩ 和 8.66 kΩ，均为 ±0.1%；两者之间接钳位和串联选配电阻。配料的 `base_ohm` 填两只固定阻值的独立测量和，排除钳位支路和选配电阻。按原工艺选 R6/R7 和 10 nF C0G 电容。25 °C 按手册 100 nA 反向漏电上限估算，单侧净漏电在 1.10 kΩ 入口上产生约 110 µV 偏置；板温、两路源阻抗以及实际二极管漏电都会影响读数。[滤波器配料](../README.md) · [二极管特性表](https://assets.nexperia.com/documents/data-sheet/BAS70-04.pdf#page=3)

保护工况为已上电的 5 V ±5% 电源，两路低阻源同时施加 −5 V 或 +10 V。R10（390 Ω、±1%、额定功率至少 125 mW）给正向注入提供直流回路。按最小限流阻值、最低电源且忽略二极管正向压降计算，双路最多注入 9.56 mA，泄放支路至少吸收 12.06 mA。在最高电源和最小泄放阻值下 R10 耗散 71.4 mW。该工况覆盖通电限流与钳位；掉电反灌、ESD 和浪涌等级需专项测试。

## 生成和复现

```console
multisim-mcp board design "双通道同步采样板，板载 2.5 V 基准和输入保护" --engine-version 9.0.9 --output sar-onboard
multisim-mcp board design "dual-channel simultaneous sampling board with J4 external reference and input protection" --engine-version 10.0.8 --output sar-j4 --opamp-model OPAx192.LIB --compare-solvers
```

`generate_functional_board` 支持相同描述及参数 `engine_version`、`output_dir`、`opamp_model`、`compare_solvers`。指定本地 TI SBOM862 中的 OPAx192 Rev F 原始模型，安装 ngspice 和 Windows LTspice 后即可复算。需要按器件读数生成装配时，用 CLI 的 `--filter-measurements` 或 MCP 的 `filter_measurements`。[TI OPA192 模型下载](https://www.ti.com/product/OPA192#design-tools-simulation)

`reference-assembly.json` 记录选源和跳帽，`fabrication.xml` 保存 IPC-2581 制造数据，`erc.json`、`drc.json` 是原生报告。生成器核对制造数据上的焊盘网络、IC 和二极管的顶视图、JP1 的方形 1 脚及 2.54 mm 间距。每个仿真工况在两个原生程序中使用同一个网表文件。`solver-comparison/comparison.json` 包含版本、激励、绝对差允许值、网表、模型及原始波形的 SHA-256。

## 模型验收

下表为 KiCad 9.0.9、10.0.8 的相同装配。配料夹具采用 9.76 kΩ 和 9.96 / 10.04 nF 的示例读数，分别选出 280 / 205 Ω。每项数据取自 25 °C 下的本地仿真。

| 工况 | ngspice 47 | LTspice 24.0.12 |
| --- | ---: | ---: |
| 基准负载 50 µA → 1.05 mA，下冲 | 2.937 mV | 2.937 mV |
| 卸载过冲 | 2.937 mV | 2.937 mV |
| 加载 / 卸载后回到 ±305.18 µV 并保持 | 14.45 / 14.45 µs | 14.45 / 14.45 µs |
| J2、J3 同时从 1.25 V 跳到 2.25 V，A / B 建立到半 LSB | 约 810.8 / 811.2 µs | 约 810.8 / 811.2 µs |
| A→B、B→A 输入路径串扰，1 / 10 kHz | −124.57 / −104.57 dB | −124.57 / −104.57 dB |
| 加上共享基准调制的双向串扰，1 / 10 kHz | −116.74 / −97.37 dB | −116.74 / −97.37 dB |

基准阶跃的边沿为 100 ns，满幅载荷维持 100 µs。持续时间按最后一次回到半 LSB 容差带计算。板载源和 J4 分别采用 2.5 V、输出电阻 0.05 Ω 和 1 Ω 的端口假设，缓冲器使用 TI 宏模型。将 J4 从 2.48 V 扫至 2.52 V，可区分板载模式和 J4 模式，稳态传输斜率分别接近 0 和 1 V/V。该模型覆盖缓冲器动态；REF3125 的启动、噪声、绝对精度及温漂需在样板上验证。

串扰激励逐次互换，另一输入保持 1.25 V。输入路径使用 2 pF 通道间耦合假设及保持器跟踪电阻。另在公共基准端注入每伏激励通道保持电压对应 10 µA 的同相小信号负载，叠加安静通道的 `Vin/Vref` 响应；未知相位时，1 / 10 kHz 的幅度上界为 −116.74 / −97.12 dB。这一电流系数是灵敏度测试激励，实板需测量共享基准、供电和地回路耦合。建模的滤波带宽 A/B 为 1590.5 / 1589.7 Hz。在每个反偏结 0–2 pF 的假设内，按规定精度选配后 1 kHz 的两路等效时差上界为 118.54 ns。未配料板应使用其自身的装配报告和同帧数据判定。[板载与 J4 的同步台架复测](../REFERENCE_BENCH.md)
