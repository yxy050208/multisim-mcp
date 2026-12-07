# 双通道轮询采集板

J2 和 J3 各接一路对地电压。每路使用 1 kΩ / 100 nF 输入低通、OPA2192ID 跟随器和 47 Ω / 1 nF ADC 驱动网络。MCP3202-BI/SN 用单端模式交替采样。可编辑工程包括四层 PCB、原理图和本地符号封装库。[电路输入](design.json) · [KiCad 工程](project/dual_sar.kicad_pro)

| 接口 | 条件 |
| --- | --- |
| J1 主机接口，按针号 1–8 | 5 V、地、3.3 V、地、低有效 CS、SCLK、DOUT、DIN。主机提供两路电源，ADC 使用 3.3 V 作参考。 |
| J2、J3，按针号 1–2 | 信号、地。验证输入为低阻源，范围 0.25–3.05 V。 |
| SPI | 模式 0，500 kHz，24 位一帧。CH0 发送 `01 A0 00`，CH1 发送 `01 E0 00`。总帧率 20 kS/s，每路 10 kS/s，相邻通道相差 50 µs。 |

### 生成与复测

在仓库安装的环境中运行。每次选择新的输出目录。使用 TI SBOM862 中原始的 `OPAx192.LIB` 可同时运行模拟测量。省略 `--opamp-model` 时仍运行 KiCad 原生检查。[TI 模型与数据手册](https://www.ti.com/product/OPA2192) · [MCP3202 数据手册，图 4-1、5-1](https://www.microchip.com/content/dam/mchp/documents/APID/ProductDocuments/DataSheets/21034F.pdf)

```shell
multisim-mcp board design "用OPA2192ID和MCP3202-BI/SN生成双通道轮询采集板" --output dual-9 --engine-version 9.0.9 --opamp-model OPAx192.LIB
multisim-mcp board design "dual-channel alternating acquisition board" --output dual-10 --engine-version 10.0.8 --opamp-model OPAx192.LIB
```

KiCad 9.0.9 和 10.0.8 使用同一块 40 × 33 mm PCB，检查 18 个器件、15 个网络和 54 个焊盘。ERC 和整板 DRC 包含全部严重级别、逐线段检查和原理图一致性。IPC-2581 回读检查每个焊盘的网络、两个 SOIC-8 的顶视针序、铜焊盘尺寸及内层地与 3.3 V 铺铜。输出目录中有 `erc.json`、`drc.json`、`netlist.xml` 和 `fabrication.xml`。

### 通道切换与串扰

ngspice 从原生网表装配阻容、两路跟随器及采样开关。SPI 波形按时钟上升沿解码。共享保持电容沿用上一通道的电压，在开始位后的第二个时钟上升沿接入，持续 1.5 个时钟。每个测试记录四帧，低高、高低两种激励覆盖 6 次通道切换。另用等低和等高的输入复测同一通道，以估计前一通道的影响。

| 25 °C 模型工况 | 两版 KiCad 网表的 ngspice 47 结果 |
| --- | --- |
| 两路输入低通 | 每路 −3 dB 带宽约 1.591 kHz |
| 切换后首次采样 | 距理想输入最大 0.00281 LSB，最后一次进入 ±0.5 LSB 的最慢时间为 0.663 µs，采样窗为 3 µs |
| 交流串扰敏感性 | 假定通道间有 2 pF，1 kHz 约 −124.6 dB，10 kHz 约 −104.6 dB。门限取半个满量程 LSB 对应的 −78.27 dB。 |
| 故障对照 | 两个驱动电阻增至 47 kΩ，三次切换分别产生约 63.6、61.7、70.0 LSB 误差。耦合电容增至 2 nF 时，交流串扰也越限。 |

`analog/measurements.json` 包含每帧采样误差、最后越限时刻、两向交流串扰、故障结果和波形 SHA-256。采样开关 1 kΩ、保持电容 20 pF、每个通道输入电容 7 pF 取自器件典型模型。SPI 测量读取模拟保持电压，串扰取决于指定耦合电容和独立运放模型。实物 PCB 寄生、芯片内部通道隔离、ADC 的 INL、输出码噪声及参考电压波动需要样板复测。

### 跨仿真器复算

在已配置 LTspice 和 ngspice 的 Windows 主机上，从仓库根目录运行以下命令。脚本从设计中取出两路输入 RC 和输入端口，在各自激励下向两个原生引擎送入字节一致的网表。每路比较 13 个直流点和 201 个交流复数点，额外对照一阶低通解析式。项目的 33 节点层次电阻链另用于验收 LTspice 的工作点分析。[平台安装](../../docs/EDA_INSTALL.md)

```shell
python examples/dual-acquisition/compare_solvers.py dual-comparison
python -m multisim_mcp.conformance run ltspice ladder-lt
python -m multisim_mcp.conformance check ladder-lt/report.json
```

跨引擎基准的电路范围是两个无负载输入 RC。含运放和采样开关的完整前端由上面的 ngspice 测量覆盖。独立的高校应变计及滤波器实测数据提供另一种检验测量算法的办法。[公开实测数据复算](../sensor-bridge/README.md#公开台架数据复算)
