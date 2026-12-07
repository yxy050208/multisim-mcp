# 350 Ω 电桥至 12 位 SPI ADC

可用 `multisim-mcp board design` 从采样、增益和带宽需求生成这块板的变体，保留可编辑工程、改版差异和独立验收记录。[功能描述、命令与验证结果](../../../docs/FUNCTIONAL_BOARDS.md)

打开 [KiCad 工程](project/bridge_sar.kicad_pro) 可查看原理图、四层 PCB 和项目内的器件库。J2 外接一个标称 350 Ω 的应变电阻，与板上的 R1、R2、R3 组成 5 V 四分之一桥。测量范围按传感臂变化 ±1% 验证。原电桥的采样电阻和差分滤波器沿用同一份[输入电路](../design.json)。

| 位号与订购料号 | 电路中的用途 | 封装依据 |
| --- | --- | --- |
| U1，TI OPA4192ID | 四路精密轨到轨运放，5 V 供电。A、B 用两个 10 kΩ 和一个 200 Ω 设定 101 V/V，C 以四个 10 kΩ 实现单位增益减法并加偏置，D 缓冲 1.65 V 中点。 | D0014A，窄体 SOIC-14。[TI 引脚表、供电范围和焊盘图](https://www.ti.com/lit/ds/symlink/opa4192.pdf) |
| U2，Microchip MCP3201-CI/SN | 单通道 12 位 SAR ADC，3.3 V 供电。IN− 接地，IN+ 经 47 Ω 隔离电阻取样，ADC 端有 1 nF 储能电容。VREF 与 VDD 分别就近去耦。 | SN，窄体 SOIC-8。[ADC 数据手册](https://ww1.microchip.com/downloads/aemDocuments/documents/APID/ProductDocuments/DataSheets/21290F.pdf) · [SN 焊盘图](https://ww1.microchip.com/downloads/aemDocuments/documents/product-documents/package-drawings/08L-SOIC-150-3.9mm-SN-C04-00057k.pdf) |

### 供电和接线

| 接口 | 从 1 脚起的顺序 |
| --- | --- |
| J1，2.54 mm 主机接口 | 5 V 激励和运放供电、GND、低噪声 3.3 V、GND、低有效 CS、SCLK、DOUT、GND |
| J2，2.54 mm 传感器接口 | 5 V 激励、传感桥臂中点。外接应变电阻跨接这两脚。 |

主机使用 3.3 V SPI 电平。3.3 V 同时供给 ADC、ADC 基准和中点分压器。5 V 激励与 3.3 V 基准之间的比例变化会进入测量增益。SPI 配置取 500 kHz、每帧 16 个时钟、每秒 20,000 帧，32 µs 时钟串后留出 18 µs。CS 拉低后的第一个时钟上升沿启动采样，1.5 个时钟对应 3.00 µs 建立窗口。[MCP3201 时序，图 5-1](https://ww1.microchip.com/downloads/aemDocuments/documents/APID/ProductDocuments/DataSheets/21290F.pdf)

### 带宽与采样

以下数值来自 ngspice 47 在 25 °C 对两个 KiCad 版本各自导出的原生网表进行的仿真。四个放大器均使用 TI OPAx192 Rev F 宏模型。ADC 输入按 Microchip 图 4-1 建模，含 7 pF 引脚电容、1 kΩ 采样开关和 20 pF 保持电容。将保持电容预充至 0 或 3.3 V，模拟上一次采样留下的电荷。验收阈值取 3.3 V 满量程的半个 LSB，即 402.83 µV。[TI 原始模型](https://www.ti.com/lit/zip/sbom862) · [ADC 模拟输入模型](https://ww1.microchip.com/downloads/aemDocuments/documents/APID/ProductDocuments/DataSheets/21290F.pdf)

| 检查 | 仿真结果 |
| --- | --- |
| 传感臂 −1%、平衡、+1% | ADC 输入分别为 0.4103、1.6500、2.8773 V。四路运放在这三点的输入共模电压介于 1.650 和 2.513 V，均在 5 V 单电源工作范围内。 |
| 增益与半功率带宽 | 实际低频差分增益 100.997 V/V。从传感器到 ADC 为 693.1 Hz，单独从仪表放大器差分输入到其输出为 96.7 kHz。在奈奎斯特频率 10 kHz，整机响应相对低频为 −23.25 dB。 |
| 静态输入 | 三个工作点各测两种预充电压，六组均在 1.05 µs 内进入半个 LSB 并保持至采样结束。 |
| ADC 参数敏感性 | 将开关增至 2 kΩ、保持电容增至 30 pF、引脚电容增至 10 pF，正负端点反向预充均在 1.16 µs 内建立，窗口余量大于 1.84 µs。 |
| 变化中的输入 | 对外接应变电阻施加 ±1% 阶跃，在前端仍以约 +5.14 或 −5.20 mV/µs 变化时采样。与同一时刻、同一电桥的未取样波形比较，保持电容的误差小于 0.110 mV。 |
| 错件对照 | 将 47 Ω 隔离电阻误装为 47 kΩ，采样结束时误差约 52.7 mV，验收能检出超限。将差分滤波电容从 100 nF 增大到 1 µF，带宽降至 69.3 Hz。 |

建立时间按波形**最后一次**越过误差限后持续合格的时刻计算。半个 LSB 衡量采样建立误差。ADC 自身 INL、参考源噪声、阻值比温漂、PCB 寄生和实板有效位数需要各自的误差预算或台架测量。加重的开关和电容是敏感性工况，量产器件的全温极限应以制造商规格为准。

### 封装和整板验证

板框 53 × 34 mm。顶、底层走线，内层 1 为连续地平面，内层 2 为 3.3 V 平面。项目规则的最小线宽和铜间距均为 0.20 mm。两款 IC 的焊盘节距均为 1.27 mm，排距 5.40 mm，铜盘 1.55 × 0.60 mm。U1 的 1 脚为 OUTA，4 脚和 11 脚为正、负电源。U2 的 1 至 8 脚依次为 VREF、IN+、IN−、VSS、CS/SHDN、DOUT、CLK、VDD。[TI 顶视图](https://www.ti.com/lit/ds/symlink/opa4192.pdf) · [Microchip 顶视图](https://ww1.microchip.com/downloads/aemDocuments/documents/APID/ProductDocuments/DataSheets/21290F.pdf)

KiCad 9.0.9 和 10.0.8 在同一份 PCB 上各检查 29 个器件、20 条网络、82 个焊盘。程序从 PCB 制造数据 IPC-2581 独立回读所有焊盘与网络，并逐脚核对 U1、U2 的顶视位置、方向和尺寸。两个版本的 ERC、完整 DRC、未连接项、原理图与 PCB 差异均为零。互换 ADC 的 6、7 脚会报告两个网络冲突，切断 ADC 输入走线会报告开路。两项反例均在临时副本上验证。

### 本地复测

从仓库根目录运行，使用已安装本项目的 Python 3.10+ 环境和全新的输出目录。每次选定一个 KiCad 可执行文件。仿真需要 ngspice 和从 TI 的 SBOM862 下载包中解出的原始 `OPAx192.LIB`。[板级验收程序](verify_board.py) · [仿真程序](simulate.py) · [TI 模型下载](https://www.ti.com/lit/zip/sbom862)

```text
python examples/sensor-bridge/sar-board/verify_board.py out/bridge-k9 --kicad-cli <KiCad-9-kicad-cli>
python examples/sensor-bridge/sar-board/verify_board.py out/bridge-k10 --kicad-cli <KiCad-10-kicad-cli>
python examples/sensor-bridge/sar-board/simulate.py out/bridge-k9/netlist.xml out/bridge-k9/sim --opamp-model <OPAx192.LIB> --ngspice <ngspice>
python examples/sensor-bridge/sar-board/simulate.py out/bridge-k10/netlist.xml out/bridge-k10/sim --opamp-model <OPAx192.LIB> --ngspice <ngspice>
```

`board-result.json` 记录输入工程哈希、引脚核对、ERC、DRC 与反例结果。`measurements.json` 记录仿真用网表、器件模型和波形的 SHA-256。每个工况保留 SPICE 网表、求解日志和数值波形。MCP 用户可将两个完整订购料号传给 `lookup_component_mapping`，或用 `kind="IC"` 和按物理脚号排列的 `nodes` 调用 `export_kicad_schematic`。
