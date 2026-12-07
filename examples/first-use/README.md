# 用一套 EDA 完成第一次验证

选择与本机软件对应的实例。脚本需要 Python 3.10 或更高版本，每次使用一个新的输出目录，以便保存本次原件和计时。从仓库根目录执行下列命令，Python 包使用公开稳定版 1.3.2。

## Multisim 14.3 的 1 kHz RC 低通

用 1 V 峰值、1 kHz 正弦信号驱动 1.6 kΩ 串联电阻，输出端接 100 nF 对地电容。检查点为输入、输出与地。此例需要 Windows 上已授权的 Multisim 14.3、32 位 Python COM worker、本机生成的元件模板包（含 AC_VOLTAGE 和电压探针），以及可用的 ewd/ewe 编解码器。[本地模板生成器](../../tools/bootstrap_local_component_pack.py) · [输入网表](rc-1khz.cir)

已有本地模板包时，把下例的路径换成该目录。如果是第一次使用，先保存打开的工程。在建好下例的 Python 环境并安装核心后，执行 `npm install --global electronics-workbench-decoder@0.2.0`，再运行 `& $py -I .\tools\bootstrap_local_component_pack.py --output .\multisim-local-pack`。把 `MULTISIM_MCP_TEMPLATE_DIR` 指向生成的目录即可。生成器从已授权安装的示例提取器件和探针，并创建与本机版本一致的空白电路骨架。

```powershell
py -3.12-32 -m venv .venv-multisim
$py = (Resolve-Path .venv-multisim\Scripts\python.exe).Path
& $py -m pip install "multisim-mcp==1.3.2"
$env:MULTISIM_MCP_WORKER_PYTHON = $py
$env:MULTISIM_MCP_TEMPLATE_DIR = "D:\path\to\your\licensed-component-pack"
& $py -I examples\first-use\multisim_rc.py .\results\rc-first
```

脚本生成原理图，用 Multisim 保存为 `rc-1khz.ms14`，结束第一个 worker，在新的 worker 中重开同一文件，核对六个物理引脚并运行原生瞬态分析。`schematic.png` 是重开后从 Multisim 导出的原图。`transient/data.csv` 包含原生采样时刻以及两路电压，`transient/native-connectivity.txt` 为同一工程的原生网表。`result.json` 记录运行版本、文件 SHA-256、实得增益、相移和波形误差。

理想空载传递函数为 `H(jω) = 1 / (1 + jωRC)`。1 kHz 的理论增益为 0.705232，相移为 −45.1517°。分析时长 6 ms，取 3 至 6 ms 的三个完整周期，在两路原生时间轴上插值，再提取基波。预设验收门限为输入峰值误差 ≤10 mV、增益相对误差 ≤1%、相移误差 ≤1°、输出波形相对解析解的均方根误差 ≤10 mV。命令返回 0 表示全部通过。

## 嘉立创 EDA 专业版 4.1.105 的真实焊盘改版

选用 Mars 公开的 Facemo Luna Rev. A、Rev. B。两份 .epro2 都有多个设计对象，目标 PCB 文档 UUID 为 `da3e49e068f8c8da`。本例复核两版原生工程文件，使用嘉立创专用 MCP 连接。Python 核心即可读取这些文件。使用其他项目的制板铜层功能时，可安装 64 位的 `multisim-mcp[pcb-geometry]==1.3.2`。[作者的固定提交与许可](https://github.com/maoawa/facemo-tracker/tree/5b2642744c6ba6d946692fe04550c43c32934b5e)

```powershell
py -3.13 -m venv .venv-lceda
$py = (Resolve-Path .venv-lceda\Scripts\python.exe).Path
& $py -m pip install "multisim-mcp==1.3.2"
$source = "https://api.github.com/repos/maoawa/facemo-tracker/contents/luna"
$commit = "5b2642744c6ba6d946692fe04550c43c32934b5e"
$headers = @{Accept="application/vnd.github.raw+json"}
Invoke-WebRequest -UseBasicParsing -Headers $headers -Uri "$source/facemo-luna-rev-a.epro2?ref=$commit" -OutFile luna-a.epro2
Invoke-WebRequest -UseBasicParsing -Headers $headers -Uri "$source/facemo-luna-rev-b.epro2?ref=$commit" -OutFile luna-b.epro2
& $py -I examples\first-use\luna_revision.py .\luna-a.epro2 .\luna-b.epro2 .\results\luna-first
```

Rev. A 的 SHA-256 为 `2a560efa416020286fd603bb190dbd6f75c98b272f1fd24c7f3738bd2b11eea1`，Rev. B 为 `cfad5206a66d685f28916ba03853a769651e31e59cf3a2accb7382dd664b27ab`。

脚本检查两个工程的 SHA-256，实际调用 `compare_board_revisions`，再从同一 PCB 的原生日志读出 C10 的元件及焊盘记录。打开 Rev. A 的 `PCB (TWO-LAYERS)` 和 Rev. B 的 `PCB`，在 PCB 中搜索 C10，依次选中 1、2 号焊盘，查看属性面板的网络名。

| 位号与焊盘 | Rev. A | Rev. B |
| --- | --- | --- |
| C10.1 | GND | CSI_1.2V |
| C10.2 | +3V3 | GND |

`result.json` 给出两版的 PCB、C10 元件记录 ID、封装原点、旋转角及两个 `PAD_NET` 原件 ID。坐标是原文件中的封装原点，单位 mil。`review/revision.json` 保留整板差异和未检查范围。上游两版缺少配套的原生 ERC、DRC 和波形，本例对这三项均返回未判定。这个实例复用已知可核查的改版，供首次使用和回归。[嘉立创原生输入能力](../board-review/LCEDA_PRO.md)

两例的 `engineering_seconds` 从读取规定输入到计算验收结果计时。安装、准备正版宿主或下载工程所花的时间应单列。自动执行时间和工程师人工用时分别记录。
