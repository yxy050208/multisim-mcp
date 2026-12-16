# C2 · 5 V 采样板的高温复核和工程副本改版

[原工程 C1](README.md) 不变。输入固定为 [rail-sar-v7](../rail-sar-robust.json)，运行时及受校验的本地模型与 C1 相同。下面的命令从源码根目录运行，均使用全新输出目录。不要将原厂模型、原始波形或临时工程加入仓库。

## 运行方式

- 只装 KiCad 时可在 9 或 10 上生成预选副本、核对 BOM、焊盘、ERC、DRC、图板一致性和铜路径。缺少电气仿真时结果为 `layout_only`。将 `--major 10` 换成 `--major 9 10` 可比较两个版本。
- 只做电气仿真时，MCP 搜索“浪涌优化”，调用一次 `run_spice_netlist`。传入 netlist 为示例 JSON 对象，backend 为 ngspice，engine_version 为 47，commands 为 verify_substitution，timeout 为 600，并指定新的 output_dir。此入口使用 LTspice 26.1.1 和 ngspice 47，沿用 C1 的局部供电参数，无需 KiCad。详细结果在 evidence.json 和以 µs 为时间单位的压缩波形。电气入口无权判定整板通过。
- 需要图板与电气联合复验时，使用第三条命令。仿真、回读复验和独立偏差扫描分别计时。波形可能占用数百 MiB。可去掉 `--corners` 省去独立扫描，或去掉 `--simulate` 只做图板和独立短窗复核。

```powershell
python tools/verify_robust_sar.py D:/results/c2-layout --major 10
python -m multisim_mcp.opamp_substitution examples/rail-sar-robust.json D:/results/c2-electric --timeout 600
python tools/verify_robust_sar.py D:/results/c2-full --major 9 10 --simulate --corners --timeout 600
```

电气入口沿用保守退出码，部分通过时仍为 1。图板命令在 rejected 或 unverified 时返回 1。查看 review.json 的 verdict、load_screen_passed 和 max_load_error_mv。两类入口均不批准采购。

## 选型与边界

1. 以输入电容有效值、限流和 Q3 导通阈值的估算筛选 80 组 R12、R19、C6，按充电时间代理值排序。用两次 175 µs、步长上限 8.75 ns 的原生仿真筛掉浪涌余量不足的候选。对首个通过者做全程复验，后续失败会阻止放行。首选值为 1.30 kΩ、4.42 kΩ、5.6 µF。R12 和 R17–R20 按 1% 复核。其余阻值保留标称值。
2. 两个输入端点分别在 0、27、65 °C 执行额定检查。高低温端点另做两种联动偏差，共 14 组完整瞬态。电阻包络为 1% 加 100 ppm/°C，电容包络为 ±10%、距 27 °C 每 38 °C 再变化 ±5%、直流偏压损失 0 或 20%。作用于 C1–C4、C6、C7、C11。用等效 R12 对 [LT3065](https://www.analog.com/media/en/technical-documentation/data-sheets/LT3065.pdf) 限流增益作 ±10% 灵敏度分析。C6 有效下限按 3.3 µF 筛选。这些均为设计假设，未绑定某家 MLCC 曲线、统计分布或具体批次。
3. 独立扫描在 0 °C、两个电压端点检查五个电阻的 32 种正负组合，取高限流增益和高电容，记录前 175 µs。它补充了联动反向偏差，未穷举其余参数。ADC 仅在 27 °C 按 C1 的单向回放方法核对 40 次带载结果。
4. 原始 SBVM471 模型与升降温外推存在兼容问题。65 °C 时，原始整链初始求解失败。仅在内存中将输出钳位二极管的实例温度固定为 27 °C，检查模型摘要及预期结构。其他器件仍用 65 °C，电源从零启动，不使用预充初值或降温整机。原文件未改。保留 `unmodified_hot_verified=false` 和原模型头标识限制，不能把结果视为原厂高温精度承诺。
5. 工程副本仅修改三处器件的图板值，重新导出 IPC-2581，并核对局部回路与电气输入。对主机入口、预充、母线、储能、开关、电感输出、阻尼、稳压输入、驱动器、ADC 和脉冲负载分别估算铜阻、自感和互感。路径取单支路和连续 0.4 mm 平面带，假设 35 µm 铜厚、20 µm 孔铜和 65 °C 铜温。各支路存在共用回流，不能相加。找不到层、孔或连续回流带时不判通过。
6. 将主机路径集中在分流前、脉冲负载回路集中在负载前，在 65 °C 复算额定、慢启动和快启动三组。仅这两段及原有局部回路参与电气反馈。以 623–629 µs 的负载平台相对 3.3 V 的最大偏差作独立筛查。复用 ±10 mV 电源预算作为保守参考。理想 20 ns 电流边沿的极值单列，未作实板尖峰判定。R7 为测试负载，负载端越界不等于 ADC 引脚越界。需要分布式平面、封装、实际 MOSFET 电流和实测数据进一步复核。

[下一版 C3](../plane-sar/README.md) 采用独立的两级线性稳压设计，增加动态负载、分布式平面和近端去耦对照。
