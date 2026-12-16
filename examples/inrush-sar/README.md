# C1 四层 SAR 板的预充、限流与冷启动

从固定 5 V 输入开始，目标是 3.3 V 电源在 500 µs 内进入 ±10 mV 并保持到加载前，主机峰值电流不超过 300 mA。这个时间不包含 MCU 初始化或首个有效 ADC 码。主机电压范围 4.75–5.25 V，等效内阻 0.2 Ω，线性爬升 100 µs。J1.1 为 5 V，数字接口为 3.3 V。请勿沿用不同输入电压的板卡接线。

[工程](project/rail.kicad_pro)与[电气输入](../rail-sar-inrush.json)采用固定设计。U5 使用 [LT3065IDD](https://www.analog.com/media/en/technical-documentation/data-sheets/LT3065.pdf)，R12 设置限流。两个 [BC817-40](https://assets.nexperia.com/documents/data-sheet/BC817_SER.pdf) 分别承担预充与关断。U4 使用 [LTC3601IUD](https://www.analog.com/media/en/technical-documentation/data-sheets/3601fc.pdf)，3、4 脚接 SW，5 脚空置，裸露焊盘接地。R10/R11 为 59.5 kΩ 和 10 kΩ。U3 使用 TLV73333PDBVR，3.3 V 侧计入 C2 的 1 µF 以及 C3、C4 各 100 nF。采样驱动隔离为 105 Ω。

[C2 高温复验与副本改版](ROBUST.md)增加 1% 电阻搜索、温漂和偏压包络、全板供电路径回读及负载端判定。

## 本地复验

从源码根目录执行，使用已装本项目的 Python。只做图板检查时仅需 KiCad 9 或 10，任选一个版本。输出路径必须全新。

```powershell
python tools/verify_inrush_sar.py D:/results/c1-layout --major 10
```

需要两版交叉验证时传入 `--major 9 10`。检查器复制工程，在独立目录运行 ERC、DRC、图板一致性检查，核对原生网表、IPC-2581 的器件、焊盘位置和网络。输出包含工程、BOM、原生报告、局部回路和更新后的 input.json。回读 C7.1 经 R9 至 U3.1、U3.2 经 In1.Cu 至 C7.2 的供电与回流，假设 1 mm 回流带和 20 µm 孔壁铜，计入两颗地过孔和带方向互感。模型边界见 [B0 回流说明](../buck-sar/CLOSED_LOOP.md)。

电气复验沿用 [v5 环境](../buck-sar/CLOSED_LOOP.md)和 [TI 本机模型](../../docs/POWER_RELIABILITY.md)。Windows LTspice 26.1.1 的原始 lib.zip 提供 LT3065、LTC3601 和 BC817-40，分别核验摘要。需要 TLV73333P、CSD13380F3 及 TLV9062 对应模型和 ngspice 47。保留 SBVM471 模型头与目标料号差异的限制。不要把本地模型放入工程。模型缺失、版本不符或求解异常时返回未判定。

```powershell
python tools/verify_inrush_sar.py D:/results/c1-review --major 10 --simulate --stress --timeout 600
```

两个选项可独立使用，超时预算按阶段计算。`--simulate` 运行额定阻值的闭环与采样，`--stress` 运行独立的短窗电阻偏差检查。图板脚本退出码 0 表示请求的有限检查完成且选定规格满足门限。仍须查看 review.json 中的 standard_exceeded 和 purchase_approved。

无需安装 KiCad 即可重放已提取的额定工况。MCP 按需发现“预充限流”，调用一次 `run_spice_netlist`，以示例 JSON 对象作为 netlist，传入 `backend="ngspice"`、`engine_version="47"`、`commands="verify_substitution"`、`timeout=600` 和新的 output_dir。等价的电气入口如下。

```powershell
python -m multisim_mcp.opamp_substitution examples/rail-sar-inrush.json D:/results/c1-electrical --timeout 600
```

电气入口只返回小摘要，完整证据保存在 evidence.json 和 input-*.json.gz，时间单位为 µs。达到已建模门限时仍返回 `verdict=partial`、`success=false`、`purchase_approved=false`，电气 CLI 退出码为 1。不会修改输入或生成放行文件。电气重放不检查外部 PCB 身份，改板后需重新执行图板检查。

## 测量范围与剩余风险

- 闭环用 I(Vs) 读主机电流，未施加理想限流。0 和 27 °C 各跑两个输入端点，650 µs 窗口。622 µs 处施加 100 mA、8 µs 负载，末 5 µs 取峰峰值。只在 27 °C 将供电波形单向送入 ngspice，五个输入点、两种步长、低高两种预充。MCP3202 为采样保持与理想量化近似，未覆盖实际 INL、噪声、参考动态或双向负载耦合。
- R12、R17、R18、R19、R20 选 0.1%。短窗从 0 至 175 µs，最大步长 8.75 ns。按 −、−、+、+、− 方向联动，并检查反向，含额定、0.1% 与 1% 共 20 组。0 °C、4.75 V 的 1% 反例约 354.64 mA，0.1% 两方向所测最高约 296.50 mA。未穷举五个电阻的独立组合，未覆盖晶体管增益、限流误差、电容偏压、温漂或短窗后的偏差响应。
- 65 °C 热预算采用 1.2 倍热阻、80% 效率假设。65 °C 两端点的 LTspice 初始工作点未收敛，不能用热估算补齐。C11 仅 100 nF，依赖近端有储能的低阻主机。更长电源线或改变输入电容均需重新仿真。量产前还需检查 Q2 反向发射结电压、脉冲安全工作区、输入稳定性、裸露焊盘塞孔与钢网、实际叠层和全板电源完整性，并做台架复测。
