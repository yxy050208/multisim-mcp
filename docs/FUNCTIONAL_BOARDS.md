# 从功能描述生成板级工程

`multisim-mcp board design` 接受中文或英文需求。省略 `--output` 时只生成方案。给出新的输出目录时，它会交付可编辑的 KiCad 原理图、PCB、工程库和 `board-report.json`，并调用本机 KiCad 做 ERC、整板 DRC 和原理图一致性检查。MCP 工具名为 `generate_functional_board`。通用连接和 KiCad 连接均可调用。

## 双通道同步采样板

“生成一块双通道同步采样板”选用 OPA2192ID 与 AD7866BRUZ，每个 CS 下降沿同时采集 VA1 和 VB1。两路各为 20 kS/s，使用独立的数据输出。用 `--filter-measurements` 或 MCP 的 `filter_measurements` 传入两路阻容读数，可生成该板专用的 R6/R7 阻值和装配记录。传入 TI 模型后可复算 ADC 孔径时差、输入滤波器相位失配及保持电容上的双向串扰。25 °C 选配模型的 1 kHz 时差上界为 114.23 ns。[接线、命令与验收结果](../examples/simultaneous-acquisition/README.md)

功能描述中加入“板载 2.5 V 基准”或“J4 外接基准”，可生成带 REF3125、OPA192 和两路 BAS70-04 的四层板。使用 `--compare-solvers` 可在 ngspice 和 LTspice 复算负载阶跃、建立时间以及包含共享基准影响的双向串扰。[保护板工况与装配](../examples/simultaneous-acquisition/protected/README.md)

输入同帧 AD7866 原始数据后，`board bench` 和 MCP 工具 `generate_functional_board` 的 `bench_manifest` 参数可给出 1 kHz 的 125 ns 时差判定、双向串扰和可分辨上限。[台架清单及公开数据复现](../examples/simultaneous-acquisition/BENCH.md) · 用 `board bench-kit` 可打包两种 JP1 配置各五组的离线采集任务。[C11、同帧原码与台架包](../examples/simultaneous-acquisition/REFERENCE_BENCH.md)

同一入口可追加静态码值噪声、正弦 SINAD/ENOB 和独立基准源记录。报告按通道给出实际幅度、残差、相位覆盖及可用性。[采集格式、判读和公开回放](../examples/simultaneous-acquisition/SIGNAL_QUALITY.md)

## 双通道轮询采集板

“用OPA2192ID和MCP3202-BI/SN生成双通道轮询采集板”会生成两路低通与跟随器、复用 SAR ADC 和主机 SPI 接口。KiCad 9/10 可核对全部 54 个焊盘及两层电源平面。传入 TI 模型后，还会测量通道切换后首次采样、建立时间和串扰。[接线、命令与验收结果](../examples/dual-acquisition/README.md)

## 电桥采集板

“采集350欧应变片的信号，放大81倍，带宽为1千赫”会选用电桥采集拓扑。也可以点名电路、器件和阻带要求。

```shell
multisim-mcp board design "生成一块350 Ω电桥采集板，带宽1 kHz，增益81倍，10 kHz衰减至少18 dB，ADC用MCP3201-BI/SN，运放选用OPA4192IDR" --output bridge-1k --engine-version 10.0.8 --opamp-model /path/to/OPAx192.LIB --json
```

该板将外接 350 Ω 应变片、差分输入滤波、三运放仪表放大器、缓冲偏置、隔离电阻、采样电容与 12 位 SPI ADC 集成在同一张四层板上。固定条件包括 5 V 激励、3.3 V ADC、500 kHz SPI 时钟和 20 kS/s 帧率。未指定的指标可在 `plan.requirements` 中查看，`specified_fields` 单列用户给出的参数。系统会报告无法解析的要求。

优化器在 E24 电容与 E96 电阻的 6,902 个组合中，按带宽误差 ±5%、增益误差 ±2.5%、两个应变端点的输出余量以及 10 kHz 衰减筛选，再按归一化误差排序。当前设计沿用已验证的拓扑和铜线。上述需求有两个可行解，首选 C1 为 68 nF、R9 为 249 Ω。KiCad 9.0.9 与 10.0.8 均核对了 29 个器件、20 个网络和 82 个焊盘。两版在例示需求下的板级引脚改动均为零。将 10 kHz 衰减提高到 40 dB，在该拓扑和 1 kHz 带宽约束下返回 `infeasible`。

提供 TI 的 OPAx192 Rev F 模型后，ngspice 从导出的原理图网表测量。例示设计在 25 °C 仿真中的 −3 dB 带宽为 1,019.15 Hz，差分增益为 81.32 V/V，10 kHz 衰减为 19.91 dB。六组初始状态及两组加重负载中，最慢建立时间为 1.151 µs，采集窗口为 3 µs，判据为半个 LSB。波形、模型摘要和故障对照在 `analog/measurements.json`。省略模型时报告记录 `analog: not-run`。板上实测、电磁兼容及全温性能是独立验收项。[器件模型与采样网络](../examples/sensor-bridge/sar-board/README.md)

## 串行写入与读回板

“将串行输入数据转为16路并行输出，锁存后可串行读回”会选择成对的写入、读回寄存器。

```shell
multisim-mcp board design "至少12位移位寄存器板，支持串行写入和读回" --output serial-bank --engine-version 9.0.9 --digital-timing --json
```

此系列用 SN74HC595DWR 写入、SN74HC165DBR 读回。可选 8 位和跨页 16 位两种已布线工程。最低位宽按 IC 数量选择最小可行实现，精确位宽按等值匹配。因此“至少12位”选择四个寄存器的 16 位板，“12位”返回无解。省略位宽时默认 8 位。两套工程均从独立的结构化电路输入核对器件及引脚。每次生成都会在工作副本中故意切断、缩窄铜线，16 位板还会交换 DATA7/DATA8，检查规则是否能抓到设计错误。

安装 Icarus Verilog 并把 `iverilog`、`vvp` 放在 PATH 后，`--digital-timing` 从原生网表构造连接，在典型与最大延迟下读回数据，保留 VCD 和故障结果。MCP 同名参数为 `digital_timing`。时序条件和测试字说明见[数字参考设计](../examples/kicad/shift-register-board/README.md)。

## 审核 PCB 改版

```shell
multisim-mcp board compare baseline.PcbDoc revised.kicad_pcb --output eco-review --contract expectations.json --engine-version 10.0.8 --json
```

两侧输入格式可不同。`compare_board_revisions` 输出器件增删、数值、封装名和物理引脚的网络变化，逐条记录候选板是否满足要求。元件参考标号及焊盘号用于配对。相同的本地封装名可来自不同库。铜线几何、材料和制造规则需另行检查。原文件的 SHA-256、实际读取方式、转换器警告及缺少的 BOM 值随报告保存。无法唯一识别的参考标号或冲突焊盘会报错。

```json
{"components":[{"ref":"U1","value":"OPA4192IDR","package":"D0014A"}],"pins":[{"ref":"U1","pin":"4","net":"exc"}]}
```

按实际工程的网络名填写契约，可用 JSON `null` 表示焊盘存在且无连接。`contract_passed` 为 `null` 表示未指定判据。命令退出码 0 表示完成且给定判据通过，1 表示无可行板或候选板违反契约，2 表示输入、工具或执行错误。输出目录须为新路径，失败的生成不会交付半成品。[已实测的输入与边界](EDA_COMPATIBILITY.md#pcb-revision-inputs)

### 使用 KiCad 工程复核共享子图和板图一致性

将 `{"rules":"kicad"}` 保存为 `rules.json`。对于分别解压在 `before`、`after` 下的两版工程，可运行以下命令。

```sh
multisim-mcp board compare before/boards/io/io.kicad_pcb after/boards/io/io.kicad_pcb --baseline-project-root before --candidate-project-root after --review rules.json --output eco-review --json
```

MCP 工具 `compare_board_revisions` 接受对应的 `baseline_project_root` 和 `candidate_project_root`。省略时使用各版最近的 Git 工作树根目录，没有 Git 元数据时使用 PCB 所在目录。工程根目录须包含该版 PCB、共享子图和工程自带的库。`${KIPRJMOD}` 按 KiCad 的工程文件目录展开。归档证据记录相对根目录的路径与 SHA-256，重放时提供同一目录结构。

`revision.json` 的 `summary.schematic_pcb_parity` 直接列出原理图网表变化，以及原生 DRC 报出的新增、已解决和持续存在的板图不一致。每条记录带位号、可用的原理图数值和图页、PCB 封装及原生 JSON 位置。KiCad 提供对象位置时，同时保存坐标和单位。

`has_changes` 仅覆盖 PCB 的 BOM 字段与带编号焊盘的网络。`summary.pcb_file_bytes_differ` 单独说明输入文件的字节是否不同。使用 `summary.checked` 和 `summary.unassessed` 确认已查和待查范围。仅有 PCB 文件、缺少共享子图或缺少指定版本 KiCad 时，仍可取得文件差异。请求的规则复核缺证据时退出码为 1，原因在 `summary.fallback_reasons`。单独执行文件比较沿用原有退出码。

### 复核走线、孔位、丝印和裁切后的供电

两侧 KiCad 原生规则证据齐全时，比较会附上 `layout-delta.json`。只有 PCB 源文件时可显式请求 `{"geometry":true}`。记录包含走线段、圆弧与过孔、板框图元、通孔与非金属化孔，以及正反面丝印对象的增删、数量、层和位置。坐标采用 KiCad 板坐标，Y 轴向下。孔位同时保存封装局部坐标与焊盘板上坐标，有偏移的钻孔另列偏移。封装图元保留局部位置和封装放置变换。最终丝印印刷效果和整板填铜差异仍需单独的制造输出。

Corne Mini 示例使用保留区间、实际槽宽和每条供电或回流网的源端焊盘。可在运行 MCP 的 64 位 Python 环境从仓库根目录安装计算几何依赖，再执行下列命令。只需已选的 KiCad 版本。[完整裁切配置](../examples/board-review/corne-mini-cut.json)

```sh
python -m pip install "./mcp_server[pcb-geometry]"
multisim-mcp board compare before/pcbs/corne-cherry/hotswap/corne-cherry.kicad_pcb after/pcbs/corne-cherry/hotswap/corne-cherry.kicad_pcb --baseline-project-root before --candidate-project-root after --review examples/board-review/corne-mini-cut.json --engine-version 10.0.8 --output mini-review --json
```

MCP 工具 `compare_board_revisions` 接受相同的 `review` 对象。当前裁切模型适用于双层板、两条沿 Y 方向的直裁线，以及可在板框中查证的成对槽壁。上下铜层须有 X2 焊盘与网络标注，金属化孔、非金属化孔须各有钻孔文件。裁切线穿过受测焊盘或金属化孔、槽壁无法核对、坐标原点不一致等情形，报告会列出无法判定的原因。

各版 `cut-artwork/continuity.json` 列出裁切前后每个保留焊盘的可达性、异网接触、导电区域和跨层镀孔。沿 `path` 的顺序查找 `islands.geojson` 里的同名铜区；`through_hole_mm` 表示进入下一铜区的位置，`cut_contacts` 标出铜箔经过裁切面的区间。这两份制造图形文件使用 Gerber 坐标，单位毫米、Y 轴向上，须先配准生产文件的辅助原点。该计算复核铜箔电气拓扑。实际接触电阻、载流能力和按键功能需要相应模型或台架测量。
