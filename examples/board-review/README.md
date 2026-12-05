# 低压采集与控制板改版复核

对同一块板的两份工程运行 `board compare`，可得到装配值、封装、物理焊盘网络、新增或消除的规则问题，以及指定工况下的仿真差值。客户端使用工具 `compare_board_revisions`。各平台连接都提供这一入口。嘉立创 EDA 专业版 4.1.105 可直接复核 `.epro2`，并从原生报告定位问题。[嘉立创单平台复核](LCEDA_PRO.md)

## 在一个 KiCad 版本上复核

从仓库根目录执行 `python install.py kicad`。将改版前后的 PCB、同名原理图、工程规则及用到的本地库保存在各自的工程目录。将下面的文件保存为 `conditions.json`。示例对应 Soldered ADS1115 板的 ALERT 输出，10 kΩ 对地负载是为比较两版而指定的外部测试条件。

```json
{
  "rules": "kicad",
  "dc_engine": "kicad-ngspice",
  "dc_fixture": {
    "resistors": ["R1"],
    "ground": "GND",
    "rails_v": {"VCC": 3.3},
    "loads_ohm": {"ALERT{slash}RDY": 10000},
    "probe_net": "ALERT{slash}RDY",
    "tolerance_v": 0.01
  }
}
```

```sh
multisim-mcp board compare before/ADS1115_ADC.kicad_pcb after/ADS1115_ADC.kicad_pcb --review conditions.json --output review --json
```

安装一个受支持的版本即可。需要复现指定版本时加 `--engine-version 9.0.9` 或 `--engine-version 10.0.8`，每次只选一个。KiCad 在工程副本上运行 ERC 以及包含未布通、铜箔和原理图一致性的 DRC，比较错误和警告。项目目录内的层次图纸、规则与库文件随报告记录摘要。依赖外部库的工程需保留相同的本机库配置。原生验收本轮覆盖 Windows 上这两个版本。KiCad 所用的 ngspice 共享库计算工作点，内置节点分析独立核对电压。可用 `dc_engine: "nodal"` 单独运行该线性模型。

`revision.json` 给出五项的 `changed_domains`、`unassessed_domains` 和总体 `outcome`。规则按类型、严重度、图纸和受影响对象比较，保留原生报告中的豁免语义。初次发现的差异供工程师判断是否符合改版意图。默认退出码 0 表示检查完整且显式合约通过，1 表示合约失败或证据不全，2 表示参数、输入或工具执行错误。使用 `--fail-on-change`，发现差异也返回 1。输出路径必须是新目录。

## 在已有平台上使用

| 本机条件 | 可直接获得的证据 |
| --- | --- |
| KiCad 自带 CLI 和 ngspice 共享库 | 当前版本的原生 ERC、DRC、制造网表和夹具 DC 结果。Windows 随安装提供的共享库可直接使用。 |
| ngspice、LTspice 或 GNUCAP 之一 | 将 `dc_engine` 设为所选平台名，在本机求解同一 R/V 电路，归档原始输出及摘要。命令会检查当前连接所选的平台。PCB 规则可用已有导出。 |
| NI Multisim | 在同一连接用 `run_spice_netlist` 执行生成的 `fixture.cir` 的 `op` 分析，提取指定节点工作点。用下面的指标接口复核两份结果。Windows 14.3 的本地验证使用了这条路径。 |
| 只有工程与供应方报告 | 从原始 KiCad 板、EAGLE XML 板或 IPC-2581 单板导出读入元件和焊盘，选择内置节点计算或导入已有仿真指标。可在没有任何 EDA 可执行文件的环境中复核。 |

在这种复核中，纯仿真器提供电路计算。PCB 的几何规则、层叠和布线问题需要板级编辑器的原生结果。没有 ERC、DRC 或所请求的测量数据时，相应项标记为 `not_run`。通过 KiCad 10 导入 Altium、PADS 或 EasyEDA 文件的原有能力位于通用或 KiCad 连接；单平台用户也可从自己的编辑器导出含元件、封装和物理焊盘的 IPC-2581。元件值缺失会在复核结果中列出。

### 使用随工程交付的规则和仿真报告

`rules` 接受 `{"baseline":"before/evidence.json","candidate":"after/evidence.json"}`。CLI 从条件文件所在目录解析相对路径，MCP 调用可直接使用绝对路径。`dc_fixture` 与 `metric_tolerances` 二选一。两份规则记录采用相同的引擎、版本和规则范围。下面示意一个导出适配器的记录结构。实际使用时应从原始文件计算摘要，按实际运行填写数据。字段值为 `[]` 表示该范围已运行且没有发现，`null` 或省略表示证据缺失。

```json
{
  "schema": "eda-review-evidence-v1",
  "engine": "KiCad",
  "version": "9.0.9",
  "scope": "warnings and errors with schematic parity",
  "board_sha256": "<PCB 或 IPC-2581 文件的 SHA-256>",
  "inputs_sha256": {"board.kicad_sch": "<原理图的 SHA-256>"},
  "erc": [],
  "drc": [{"section": "schematic_parity", "rule": "net_conflict", "severity": "error", "objects": ["<稳定的焊盘标识>"]}],
  "test_condition": "3.3 V, 10 kohm load, RESET DC operating point",
  "simulation_source": {"engine": "NI Multisim", "version": "14.3", "file": "solver/result.raw", "sha256": "<原始结果 SHA-256>"},
  "metrics": {"bias": {"value": 1.65, "unit": "V"}}
}
```

在条件文件中填写 `"metric_tolerances": {"bias": {"absolute": 0.01, "unit": "V"}}`。两份结果须具有相同的工况、量纲和声明的求解器版本。声明 `simulation_source` 时会复制并校验原始文件。只交付数值的记录用 `supplied_metrics` 标识。指标的提取与规则归一化由导出适配器负责。对于目标 EDA 的新规则应保留原始诊断，给每个受影响对象提供稳定标识。对同一图纸或同一板号，使用不同设计修订时仍需分别计算文件摘要。

## 复现首轮盲测

三份公开板按提交与文件 SHA-256 固定，包含原始许可。ADS1115、ADS1219 负责采集，MCP23017 负责 GPIO 控制。十二个匿名工单包括正常对照、阻值替代、焊盘交换、断线以及复合缺陷。复核运行器只读取 `inbox`。评分器校验封存答案、输入和两次输出之后才开盲。每个版本分别报告工单级和五项检查级的混淆矩阵，未判定项单列。各版本使用同一批工单。[工程清单和许可](sources.json)

```sh
python examples/board-review/prepare.py source-cache round1
python examples/board-review/run.py round1/inbox run9 --engine-version 9.0.9
python examples/board-review/run.py round1/inbox run10 --engine-version 10.0.8
python examples/board-review/score.py round1 run9 run10 --output scored
```

只装一个版本时只执行对应的 `run.py`，评分时也只传这一份输出。准备器首次下载需联网，完整缓存可以离线复跑。归档的一轮使用代码提交 `fbb4466`。首轮两个 Soldered 工单只改了图纸字段和 PCB 阻值，同一原理图的旧格式实例表保留了旧值。为新一轮准备工单时，加 `--sync-legacy-instances` 同步实例表，保留原轮次以便复核初始统计。机构的人工盲审还可独立保管答案与抽样脚本，由其他人操作复核和记时。
