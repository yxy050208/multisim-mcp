# 带负载的电阻传感器测量桥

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

## 在自己的电路上使用 GNUCAP

把结构化 `CircuitDesign` 传给 MCP 工具 `run_spice_netlist`，指定 `backend="gnucap"`、`commands="op"`。本版支持固定标量的 R、C、L、V、I、E、G 以及嵌套的本地 X 模块，读取所有顶层非地节点电压。运行环境从 PATH 或 `MULTISIM_MCP_GNUCAP` 定位可执行文件。每次调用在输出目录下创建单独的运行子目录，返回 `native_output`、标准化 SPICE3 `raw` 和 `csv` 路径。GNUCAP 使用 12 位输出精度和 10⁻¹⁵ S 的最小电导。通过 `runtime_status` 请求 GNUCAP 的 `tran` 分析，可检查 `analysis-unsupported` 诊断。[GNUCAP 工作点与探针手册](https://www.gnu.org/software/gnucap/gnucap-man.pdf)
