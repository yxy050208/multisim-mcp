# 带负载的电阻传感器测量桥

需要可布板的版本时，打开采用 OPA4192ID 和 MCP3201-CI/SN 的四层电桥前端。它含 12 位采样建立时间、有效带宽、封装引脚和 KiCad 9/10 整板 DRC 的本地复测方法。[实体器件与 PCB](sar-board/README.md)

这是一个可复测的 5 V 四分之一桥前端。四个标称 350 Ω 的桥臂产生差分信号，两条 1 kΩ 采样电阻、100 kΩ 差分输入和 100 nF 跨线电容决定负载误差和带宽。电路分为参考桥臂、传感桥臂和采样前端三个子页。输入模型包含 ADC 的等效差分阻抗。报告给出 ADC 两端电压之差、共模电压、传感电阻耗散和小信号带宽。[电路输入](design.json)

| 设计检查 | 参考结果 |
| --- | --- |
| 桥平衡 | 差分输出 0 mV，共模 2.5 V。 |
| 传感臂增加 1% | 输出 +12.152 mV，约为空载输出的 97.70%，传感电阻耗散约 17.86 mW。 |
| 传感臂减小 1% | 输出 −12.274 mV。上下行灵敏度的细微差异来自电桥本身。 |
| 两条采样线接反 | 在 +1% 工况下读到 −12.152 mV。KiCad 网表定位到 `/XREAD/R1` 和 `/XREAD/R2` 的 1 脚。 |
| 输入阻抗误装为 10 kΩ | 输出降至 +10.070 mV，只保留空载值的 80.97%，触发输入负载检查。 |
| 跨线电容误装为 1 µF | 直流输出仍为 +12.152 mV。−3 dB 带宽从约 692 Hz 降到 69 Hz，触发带宽检查。 |

本例的设计指标为保留至少 97% 的空载差分幅度、共模 2.45 至 2.55 V、传感电阻耗散至多 20 mW，以及 650 至 750 Hz 的差分带宽。可根据目标传感器与 ADC 的数据手册替换这些指标。这里的数值来自电路模型和原生工具，实物测试还需计入 ADC 的开关采样负载、器件公差、温漂和噪声。

## 复测

在仓库根目录安装 `./mcp_server`，为每次运行指定新的输出目录。Multisim 使用有授权的 Windows 宿主。Linux 上安装 `gnucap` 及其发行版默认插件和 `ngspice`，无显示的 Linux 主机可用 `xvfb-run -a` 运行 KiCad 命令。可选参数 `--engine-version` 要求精确的运行时版本。[GNUCAP 软件包](https://packages.ubuntu.com/en/noble/gnucap)

```sh
python examples/sensor-bridge/verify.py multisim out/ms --engine-version 14.3
python examples/sensor-bridge/verify.py ngspice out/ng
python examples/sensor-bridge/verify.py gnucap out/gc
python examples/sensor-bridge/verify.py kicad out/kc
python examples/sensor-bridge/compare.py out/ms/bridge.json out/ng/bridge.json out/gc/bridge.json out/kc/bridge.json
```

三个仿真器按节点名核对六种工况的直流工作点。参考解来自两组独立的戴维南等效电路。负载电流等于开路压差除以两臂等效输出电阻、两条采样电阻和差分输入电阻之和。Multisim 和 ngspice 在标称电容和误装电容下额外测量 AC 响应。激励保留 5 V 直流偏置，叠加单位幅值小信号。程序从 10 Hz 到 100 kHz 的 81 个复数样点计算 `(V(adc_p) − V(adc_n)) / V(exc)`，再求 −3 dB 交点。KiCad 导出标称与反接两套工程并运行 ERC，对原生 XML 网表逐一核对 4 个层次路径、9 个器件、6 条网络和 18 个物理引脚。

各宿主的 `bridge.json` 与报告引用的原生产物可以一起复制，在另一台机器上重新核对输入与文件的 SHA-256、故障定位和差分读数。公开 CI 在两个 Ubuntu 版本运行 GNUCAP、ngspice，在 KiCad 9 和 10 上验证连接。[验收程序](verify.py) · [跨宿主复核](compare.py) · [四后端电阻链基准](../../docs/EDA_LADDER_CONFORMANCE.md)

## 三运放前置放大器

`design_bridge_preamplifier` 在给定电桥后增加一个仪表放大器子页。默认增益为 101 V/V，前两级各用一个 10 kΩ 反馈电阻，共用一个 200 Ω 增益电阻。末级通过四个标称 10 kΩ 的电阻作差，并以 1.65 V 为输出基准。三个运放用开环增益 100000 的线性受控电压源表示。桥上原有的输入负载与差分电容继续参与仿真。[三运放拓扑和内部摆幅原理](https://www.analog.com/media/en/training-seminars/tutorials/mt-063.pdf)

从原电路的直流工作点取两端电压，将它们与原始 `CircuitDesign` 一起传给 MCP 工具。两端电压供解析计算使用，返回的电路会接到指定的真实网络。以下 Python 调用与四种平台连接中的同名 MCP 工具共用实现。在仓库根目录执行。

```python
import json
from pathlib import Path
from multisim_mcp.server import design_bridge_preamplifier

bridge = json.loads(Path("examples/sensor-bridge/design.json").read_text(encoding="utf-8"))
result = design_bridge_preamplifier(bridge, positive_v=2.49985721247, negative_v=2.48770508239)
print(result["nominal"]["differential_gain_v_per_v"], result["error_budget"]["output_range_v"])
```

输入节点默认取 `adc_p`、`adc_n`，可通过 `positive_node`、`negative_node` 改为电路的其他顶层网络。`gain` 支持 2 至 1001 V/V。`corner` 可取 `nominal`、`minimum`、`maximum`。将结果的 `design` 传给 `run_spice_netlist` 的 `netlist` 参数运行工作点，或传给 `export_kicad_schematic` 导出五页可编辑工程。KiCad 中的三个 VCVS 保留可核对的四个端子，并从物料表和 PCB 中排除。

| 本例的原生测量 | 结果 |
| --- | --- |
| 平衡、传感臂 +1%、−1% | 输出依次为 1.64997、2.87607、0.41152 V。用正、负工况的实测差分输入与输出求得增益 100.896 V/V。 |
| 传感臂 +1% 和 −1% 的误差边界 | +1% 对应 2.86709 至 2.88506 V，−1% 对应 0.40313 至 0.41990 V。两种极性各有两份边界电路可复算。 |
| 差分输入反接 | +1% 工况降为 0.42386 V。KiCad 网表可定位前置级的 `VOS.2` 和 `E2.3`。 |
| 增益误设为 201 或输入共模抬至 5 V | 前者的线性输出要求超出 ADC 窗口。后者在 ADC 端仍读到约 1.65 V，但两个前级缓冲输出均超过 4.9 V。 |
| 输入失调限值从 50 增至 300 µV | +1% 最大输出达到 2.91032 V，触发本例的 12 mV 输出误差限值。 |
| 跨线电容从 100 nF 增至 1 µF | 完整前端的 −3 dB 带宽从约 692.2 Hz 降至 69.2 Hz。每次 AC 扫描从 10 Hz 到 100 kHz，共 81 个复数采样点。 |

误差预算默认计入四个独立范围，即等效输入失调 ±50 µV、增益电阻 ±0.1%、减法器参考侧电阻比 ±0.1%、输出基准 ±2 mV。报告分别给出各误差源单独作用时的输出偏差、有限开环增益导致的标称误差，以及四项同时作用的 16 个边界组合。固定其余参数时，输出对每个变量均为线性或分母为正的线性分式，因此可用端点求出该模型的上下界。增益级反馈电阻按理想匹配处理。

每个边界同时检查两个前级输出的 0.1 至 4.9 V 窗口，以及 3.3 V ADC 端的 0.1 至 3.2 V 窗口。`swing.worst_margin_v` 为负表示该节点可能超限。越界电压是保持线性所需的摆幅。模型的频响由桥上 RC 网络决定，选定实际运放与 ADC 后还需验证器件的增益带宽、输入共模范围、输出驱动、采样建立时间、温漂和噪声。

```sh
python examples/sensor-bridge/preamplifier.py run multisim out/afe-ms --engine-version 14.3
python examples/sensor-bridge/preamplifier.py run ngspice out/afe-ng
python examples/sensor-bridge/preamplifier.py run gnucap out/afe-gc
python examples/sensor-bridge/preamplifier.py run kicad out/afe-k9 --engine-version 9.0.9
python examples/sensor-bridge/preamplifier.py run kicad out/afe-k10 --engine-version 10.0.8
python examples/sensor-bridge/preamplifier.py check out/afe-ms/preamplifier.json out/afe-ng/preamplifier.json out/afe-gc/preamplifier.json out/afe-k9/preamplifier.json out/afe-k10/preamplifier.json
```

三个求解器各运行 13 个直流工况，Multisim 与 ngspice 另测两个交流工况。KiCad 导出正常接线和反接两个工程，每份核对 5 个页实例、22 个器件、15 条网络、50 个端子和 ERC。跨宿主复核只需报告及其引用的原生文件，程序重读这些文件、校验 SHA-256 并比较三个求解器的输出电压，容差为 5 µV。[验收与复核程序](preamplifier.py)

## 在自己的电路上使用 GNUCAP

把结构化 `CircuitDesign` 传给 MCP 工具 `run_spice_netlist`，指定 `backend="gnucap"`、`commands="op"`。本版支持固定标量的 R、C、L、V、I、E、G 以及嵌套的本地 X 模块，读取所有顶层非地节点电压。运行环境从 PATH 或 `MULTISIM_MCP_GNUCAP` 定位可执行文件。每次调用在输出目录下创建单独的运行子目录，返回 `native_output`、标准化 SPICE3 `raw` 和 `csv` 路径。GNUCAP 使用 12 位输出精度和 10⁻¹⁵ S 的最小电导。通过 `runtime_status` 请求 GNUCAP 的 `tran` 分析，可检查 `analysis-unsupported` 诊断。[GNUCAP 工作点与探针手册](https://www.gnu.org/software/gnucap/gnucap-man.pdf)

## 公开台架数据复算

奥维耶多大学的三分量应变计天平数据以 CC BY 4.0 发布。Luis Santamaría 等人使用已知载荷和 24 位 Adlink USB-2401，以 2 kHz 采集并处理信号。公开的 Data.zip 给出 78 组载荷下的误差和汇总表。脚本从逐工况误差独立复算 7 种标定方法在 Fx、Fy、Mz 上的 21 个 RMSE，与作者汇总表的最大差为 4.45 × 10⁻¹⁶ 个百分点。以三次最小二乘为例，三个方向的 RMSE 分别为 0.02573%、0.05233%、0.06172%。[作者、数据与许可](https://doi.org/10.5281/zenodo.17941442) · [Data.zip](https://zenodo.org/api/records/17941442/files/Data.zip/content)

巴西坎皮纳斯州立大学 F540 课程另提供示波器测得的 RC 低通扫频。可选的 passa-baixas.zip 含 30 组 10 Hz 至 100 kHz 的输入和输出峰峰值。取最初三点增益的中位数作为通带基准，在对数频率和 dB 上插值得 −3.0103 dB 截止频率 **1099.30 Hz**。跨越门限的两个实际采样频率为 853.17 Hz 和 1172.10 Hz。复算只读取幅值列。课程将文件公开用于分析，仓库未标出单独的再分发许可证。原始归档可从作者处获取。[F540 实验指导](https://gwiederhecker.github.io/F540_jbook/guides/exp1/exp1-guide.html) · [固定版本的实验归档](https://raw.githubusercontent.com/gwiederhecker/F540_jbook/75b9bc098eb15dc532f3b0f65d0593d95a44c63b/guides/exp1/dados/passa-baixas.zip)

在装有本项目的环境中，从仓库根目录运行。第一条仅使用开放许可数据，第二条额外复算滤波器带宽。两种用法都先核对来源文件的 SHA-256。

```shell
python examples/sensor-bridge/verify_public_bench.py Data.zip --output calibration.json
python examples/sensor-bridge/verify_public_bench.py Data.zip passa-baixas.zip --output public-bench.json
```

上述结果检验标定统计与带宽测量算法。项目电桥的本板增益、噪声、有效位数和温漂需要板次对应的实测记录。双通道 ADC 的首个输出码与串扰也需要本板同步采集的输入、SPI 及输出码。[双通道设计与仿真](../dual-acquisition/README.md)
