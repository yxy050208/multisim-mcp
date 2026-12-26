# EDA-mcp

[![Glama MCP server score](https://glama.ai/mcp/servers/yxy050208/multisim-mcp/badges/score.svg)](https://glama.ai/mcp/servers/yxy050208/multisim-mcp)
[![DeepSeek Harness npm bundle](https://img.shields.io/npm/v/multisim-mcp-dsh-plugin.svg?label=dsh%20plugin)](https://www.npmjs.com/package/multisim-mcp-dsh-plugin)

[中文（当前）](README.md) | [English](README.en.md)

多平台电路设计、仿真与改版复核。可以用 Multisim 生成可编辑电路，用 KiCad 验证板卡，或从嘉立创 EDA 专业版的原生报告追查 ERC 告警。公开安装包和原有命令继续使用 `multisim-mcp`。[平台与能力](docs/EDA_INSTALL.md)

本地开发版支持[按 BOM 核对替代料、引脚与采购预算](docs/PART_SOURCING.md)，可直接运行[五类器件示例](examples/sourcing-v1.json)。 [用 TI 模型验证双运放换料和反馈电阻](docs/DUAL_OPAMP_VERIFICATION.md)。 [联合复核电源阶跃、开关能量与 ADC 采样](docs/RAIL_SAR.md)。 [自动校准 ADC 增益与偏置，联合选择 RC 和时钟](docs/SAR_CALIBRATION.md)。

[复核上电浪涌、供电裕量和热负荷](docs/POWER_RELIABILITY.md)。

[多工况换料与温度预算](docs/TI_MULTI_CONDITION.md) · [稳压器、MOSFET 与 ADC 工况初筛](docs/PART_SOURCING.md#低压器件工况初筛)

[Qwen Code、Claude Code、Grok、WorkBuddy、混元与 CC Switch 接入指南](docs/MULTI_CLIENT_INSTALL.md)

## 按 EDA 平台安装

从仓库根目录运行 `python install.py` 安装通用 MCP 接入。只用一个平台时，可以运行 `python install.py lceda-pro` 接入嘉立创专业版，或选择 `kicad`、`multisim`、`ngspice`、`gnucap`、`ltspice`。用 `python install.py kicad ngspice --client codex` 可以一次生成两条独立连接。安装器复用本机已有的 EDA 软件，并打印客户端配置片段的位置。[平台安装](docs/EDA_INSTALL.md) · [首次使用：Multisim 的 1 kHz RC 波形与嘉立创的真实焊盘改版](examples/first-use/README.md)

## 开源发布状态

EDA-mcp 1.3.3 增加 Multisim 会话隔离、工程绑定、失败诊断和工程副本验收。原有客户端配置可以沿用。升级前端和 32 位 worker 后，请在新目录重新生成本地模板，保留原目录供回退。C11 仅供实验。[中英文发布说明](docs/RELEASE_NOTES_v1.3.3.md)

安装 Python 核心用 `python -m pip install --upgrade "multisim-mcp==1.3.3"`。GitHub Release 提供 wheel、源码包、DSH 插件和 SHA-256 清单。[GitHub Release](https://github.com/yxy050208/multisim-mcp/releases/tag/v1.3.3) · [PyPI](https://pypi.org/project/multisim-mcp/1.3.3/) · [MCP Registry](https://registry.modelcontextprotocol.io/v0.1/servers/io.github.yxy050208%2Fmultisim-mcp/versions/1.3.3)

主干已验证 Multisim 14.3 的原生保存重开、分层电路的 ngspice 仿真，以及 KiCad 9.0.9 和 10.0.8 的可编辑原理图。两款移位寄存器另有整板 DRC 与时序样例。其他 Multisim 版本按操作分别记录支持范围。[文档导航](docs/README.md) · [兼容矩阵](docs/EDA_COMPATIBILITY.md) · [整板样例](examples/kicad/shift-register-board/README.md) · [开发路线图](docs/ROADMAP_TO_2.0.md)

GNUCAP 是第四个 EDA 后端，可在 Linux 上求解分层线性电路的直流工作点。传感器电桥样例使用同一份设计，跨工具复核毫伏级输出、输入负载、滤波带宽和原理图引脚。[测量桥与复测命令](examples/sensor-bridge/README.md)

本项目由社区独立维护。Multisim 原生操作需要本机授权安装，COM 在独立的 32 位 Python worker 中运行，MCP 前端可用 32 或 64 位 Python。通过 `tools/bootstrap_local_component_pack.py` 从自己的安装生成模板包。NI 模板、原始工程与实验输出保存在本地。[公开工件范围](docs/OPEN_SOURCE_SCOPE.md) · [发布流程](docs/PUBLISHING.md)

开发分支新增只读的 `review_design_requirements` 需求契约审查：在基线实验前区分硬约束、
软目标、偏好和假设，并拦截同一信号上的明显冲突。接口说明见
[`需求契约审查`](docs/REQUIREMENT_ENGINEERING.md)。
开发分支还新增 `bind_requirement_review_to_design`，把契约绑定到已有设计快照并报告
缺失信号与可优化参数，以及 `snapshot_open_circuit` 的 COM 导入快照入口；已发布的
`v1.2.0` 提供 78 个工具。当前源码的 `full` profile 提供 128 个工具。用 `lookup_component_mapping` 查询指定平台和版本的料号与引脚依据，用 `export_kicad_schematic` 生成可编辑的 KiCad 分层原理图。Multisim、KiCad、ngspice、LTspice 和 GNUCAP 连接都能用 `design_bridge_preamplifier` 为已有电桥添加前置放大器，计算增益、摆幅和直流误差预算。[KiCad 导出与验收](docs/KICAD_SCHEMATICS.md) · [传感器测量前端](examples/sensor-bridge/README.md#三运放前置放大器)

从功能描述生成 PCB 可用 `multisim-mcp board design`。例如“350 Ω电桥采集板，带宽1 kHz，增益81倍”会筛选标准阻容值并生成可编辑工程。“双通道轮询采集板”会生成 OPA2192 与 MCP3202 前端并可验证切换后的首次采样。“至少12位移位寄存器板”会选择可串行写入和读回的 16 位实现。`board compare` 支持 KiCad、Altium、嘉立创 EDA 标准版、PADS、EAGLE XML 和 IPC-2581 板文件的改版检查。[命令、实测指标和适用范围](docs/FUNCTIONAL_BOARDS.md)

开发分支已提供 [自然语言 RC/RLC/OPAMP 工程入口](docs/NATURAL_ENGINEERING.md)：从明确的中文/英文需求生成
可编辑 Multisim 工程，原生仿真并比较 E24 候选，导出带验收状态的报告。当前为有限规则解析，
尚不代表通用 AI 自动设计或任意电路支持。
可选 `--planner model` 接入已配置的模型，先检查原始需求与提案的一致性，再执行原生实验。
模型调用、拒绝原因和原生实验会共同留档；本机 Ollama/Qwen3 与 Multisim 14.3 已完成一次真实联合测试。
绑定结果中的 `native_optimization_readiness` 带有完整性摘要；在用户明确批准、通过运行时门禁后，
`run_native_parameter_sweep` 才会对当前打开工程执行有界 R/C/L 参数扫描，并在每次运行后恢复原值。
扫描完成后可用 `rank_native_sweep_results` 按均值、峰峰值、RMS 或目标值距离自动排序候选方案。
`prepare_native_sweep_patch` 会把最佳候选转换为现有审批体系可处理的标准可逆 `DesignPatch`。
通过显式审批后，`apply_native_sweep_patch_to_copy` 只写入新的 `.ms14` 副本，并重新打开源工程。
`compare_native_sweep_baseline` 会自动识别原始参数组并计算改进量；
`export_native_sweep_report` 导出中文为主的 Markdown、JSON 和 SHA-256 清单；传入已批准生成的
`.ms14` 副本后，还会把优化工程复制到报告目录并建立相对链接，形成可移交的证据包；传入原始
扫描结果后，还会生成基线/优化波形 CSV 与 SVG 对照图。

## 已实现的完整闭环

`run_circuit_experiment` 可以从同一份受限 SPICE 网表完成：

1. 网表和实验命令安全校验。
2. 生成可编辑 `.ms14` 原理图。
3. 由真实 Multisim 打开并反向枚举验证。
4. 导出原理图 PNG。
5. 运行 DC、AC、瞬态或工作点实验。
6. 导出 raw、CSV、SVG 波形和命令日志。
7. 生成 Markdown、中英双语独立 HTML/PDF 报告及带 SHA-256 的 `manifest.json`。

对于较长实验，`submit_circuit_experiment` 持久任务接口会立即返回
`job_id`，可通过 `get_experiment_job`、`list_experiment_jobs`、
`cancel_experiment_job`、`retry_experiment_job` 或 `multisim://jobs/{job_id}` 查询、
取消和重试任务。每个实验
运行在隔离任务进程中；全部 Multisim COM/编解码操作还会进入长期驻留的 32 位
COM worker。worker 崩溃、RPC 超时或心跳超时不会拖垮 MCP 服务，后续调用可重启
COM worker，服务重启后未完成任务会安全地重新排队。

1.0 还加入了可计算的设计验收与批量实验：

- `run_verified_circuit_experiment` 接收版本化 `ExperimentSpec`，自动测量时域频率、
  THD、增益、带宽、截止频率、上升时间、过冲、纹波、功耗等指标，并把逐项
  `pass` / `fail` / `unverified` 结论写入 `verification.json` 和实验报告。
- `measure_experiment` 与 `verify_experiment_requirements` 可对已注册实验重新计算
  指标；信号或证据缺失时只返回 `unverified`，不会猜测结果。
- `plan_experiment_sweep`、`run_experiment_sweep`、`submit_experiment_sweep` 支持
  参数、容差、温度与可复现 Monte Carlo 扫描。每次扫描最多 100 个运行点，长扫描
  复用持久任务的取消、超时、崩溃恢复与输出锁。
- 扫描输出 `summary.json`、扁平 `data.csv` 和每个运行点的原始产物，并通过
  `multisim://sweeps/{sweep_id}/summary|data` 读取。

验收请求的核心结构如下；`operator` 支持 `at_least`、`at_most`、`between` 和
`approximately`：

```json
{
  "spec": {
    "schema_version": 1,
    "title": "分压器验收",
    "netlist": "VIN vin 0 DC 10\nR1 vin vout 1k\nR2 vout 0 1k\n.end\n",
    "commands": "dc VIN 0 10 1",
    "requirements": [
      {
        "id": "gain",
        "metric": "gain",
        "signal": "V(vout)",
        "reference_signal": "V(vin)",
        "operator": "approximately",
        "target": 0.5,
        "tolerance_percent": 1
      }
    ],
    "theoretical_values": {"gain": 0.5}
  },
  "output_dir": "C:\\experiments\\divider-verified"
}
```

扫描的 `mode` 可设为 `parameter`、`tolerance`、`temperature` 或
`monte_carlo`。元件数值使用有限数字替换已声明的 `{{NAME}}` 占位符；建议先调用
`plan_experiment_sweep` 检查完整展开结果，再提交真实运行。

已经在 Multisim 14.3 上完成分压器、耦合电感、数字门/JK 时序以及
函数发生器 + 示波器联合实验的真实验证。

1.0 加入不分发 NI 数据库资产的可移植元件与数据仪器：

- `@TRANSFORMER`、`@POTENTIOMETER`、`@RELAY`、`@CRYSTAL`、功率二极管/MOS；
- `@DFF`、`@TFF`、`@COUNTER4`、`@SHIFT_REGISTER4`、`@ADC1`、`@DAC1`；
- `read_virtual_multimeter`、`analyze_bode_response` 和 `analyze_logic_signals`；
- `export_formal_experiment_report`，以及 5 个新的正式报告/清单 Resource。

适配器语法与社区 JSON 接口见 [`docs/COMPONENT_ADAPTERS.md`](docs/COMPONENT_ADAPTERS.md)，
真实版本边界见 [`docs/COMPATIBILITY.md`](docs/COMPATIBILITY.md)。
工作目录持久化格式见 [`docs/WORKSPACE_MANIFESTS.md`](docs/WORKSPACE_MANIFESTS.md)。
1.0 真实回归覆盖适配器原理图打开/回导、变压器瞬态、继电器与功率器件工作点、
晶振 AC、DFF 瞬态以及双语正式报告的完整事务发布。

## 能力成熟度

稳定：

- Multisim COM 连接、打开、保存、枚举和导出。
- DC/AC/瞬态分析、波形输入注入、RLC 读写。
- 安全子集 SPICE 实验和 raw/CSV 解析。
- MCP stdio、运行环境诊断和报告生成。
- 持久实验队列、进度/取消/超时、输出锁和崩溃/无响应 worker 恢复。
- 版本化实验指标、严格 PASS/FAIL/未验证判定，以及四类确定性批量扫描。
- 项目、实验和优化目录共用的版本化 manifest，支持修订、状态恢复和 SHA-256 完整性校验。

实验性：

- 自动原理图支持 R/L/C、标量及波形电压/电流源、B/E/F/G/H 受控源、
  K/T/O/U 耦合与传输线、二极管、NPN/PNP、NMOS/PMOS、JFET/MESFET、
  电压/电流控制开关、五端运放及 2–16 端通用 X 子电路；扩展族暂用通用载体符号。生成后会通过
  Multisim 反向网表确认器件没有被静默丢弃。
- 直接粘贴的厂商 `.subckt` 宏模型可递归展开为可编辑原生器件，保留嵌套依赖、
  局部节点和 `PARAMS:` 参数；`editable_model_coverage` 会区分完整展开、部分展开和
  仅载体状态，详见 [`docs/VENDOR_SPICE_MODELS.md`](docs/VENDOR_SPICE_MODELS.md)。
- 已加入原生 NOT/AND/OR/NAND/NOR/XOR/XNOR 和 JK 触发器预览；
  原理图打开/回导、组合逻辑真值表和 JK 翻转时序均已真实验证。
- 支持原生 XFG 函数发生器和四通道 XSC 示波器状态，实验波形同时导出为
  CSV、SVG 和 Markdown 报告。
- 自动生成的原理图探针暂不作为实验数据来源；实验数据来自同一网表经 Multisim
  命令引擎执行的结果。

## 快速开始

### AI Agent Preview 安装

在源码目录运行以下命令可为多个 Agent 生成 MCP 配置。Agent 可以是 64 位，
`-Python32` 必须指向已安装 pywin32 且能连接 Multisim 的 32 位 Python：

```powershell
.\tools\install-agent.ps1 `
  -Client all `
  -Python32 C:\path\to\python32\python.exe
```

开发版一次启动 Python 即可生成 12 份配置。重复执行默认保留 `generated-config/` 中已有的文件，只补缺项。显式指定 `-Force` 才会替换，写入失败会回退本批改动。将对应 JSON 的 `mcpServers.multisim` 节点复制到
Qwen、ChatGPT、DeepSeek 或其他支持 MCP 的 Agent 配置后重启客户端，再调用
`runtime_status` 自检。完整边界见 [`多 Agent 安装说明`](docs/MULTI_CLIENT_INSTALL.md)。

最简单的兼容部署仍是直接安装到 32 位 Python：

```powershell
C:\path\to\python32\python.exe -m pip install "multisim-mcp==1.3.3"
C:\path\to\python32\Scripts\multisim-mcp.exe
```

也可以把 MCP 前端安装到 64 位 Python，并为 COM worker 单独保留一套安装了本项目和
`pywin32` 的 32 位 Python。若系统 `py` launcher 能发现 32 位 Python，会自动选择；
否则设置：

```powershell
$env:MULTISIM_MCP_WORKER_PYTHON = 'C:\path\to\python32\python.exe'
C:\path\to\python64\python.exe -m multisim_mcp.server
```

Linux/Docker 仅提供 MCP 工具发现和兼容性诊断，不能运行 Multisim 仿真。容器中的
`runtime_status` 会返回 `introspection-only`；所有 COM 自动化能力仍要求上述 Windows
环境。根目录 `Dockerfile` 用于 Glama 等目录验证 MCP 协议和工具定义。

**已有本机模板包的用户**使用开发版时，保留原来的 `MULTISIM_MCP_TEMPLATE_DIR` 即可。服务在后台检查 1.3.2 起已验证的 Multisim 14.3 本机包，离线补齐缺失的扩展，失败时继续使用原包。首次生成及缺少授权来源的处理见[本机模板维护](docs/NATIVE_COMPONENT_PROBING.md)。

**1.3.4 开发版首次安装**。Windows 上已有授权的 Multisim 14.3、随附样例、32 位 worker 和本机 ewd/ewe 时，运行 `python install.py multisim` 会尝试在独立桌面生成模板。pip、DSH 和通用安装在首次生成电路或显式执行 `python -m multisim_mcp doctor --connect` 时初始化。普通自检和 MCP 握手不会启动 Multisim。可设置 `MULTISIM_MCP_PACK_HOME` 将新包放到 D 盘，已有自定义模板路径始终优先。

遇到授权或连接变化时，先看 `runtime_status` 的 `support_summary`。实验和按需模式默认返回摘要，传 `compact=false` 可看完整诊断。恢复仅限当前进程和独立 worker，系统注册表、授权与客户端配置保持原样。

开发版重复安装会核对依赖、命令入口和项目文件，检查通过的环境会跳过 pip。前端与 worker 同时安装时共用一次构建。Multisim 14.3 另存后仍指向原件时，程序会核验新副本并在空闲时重新绑定。[安装复用与回退](docs/EDA_INSTALL.md) · [截图与仿真恢复](docs/MULTI_CLIENT_INSTALL.md) · [版本验证范围](docs/COMPATIBILITY.md)

使用已发布版本或需要指定输出目录时，仍可从源码手动生成本地元件模板包。

```powershell
cd mcp_server
.\setup.ps1 -Python C:\path\to\python32\python.exe
npm install --global electronics-workbench-decoder@0.2.0
cd ..
$env:PYTHONPATH = (Resolve-Path .\mcp_server).Path
C:\path\to\python32\python.exe .\tools\bootstrap_local_component_pack.py `
  --output C:\MultisimMcp\component-pack
$env:MULTISIM_MCP_TEMPLATE_DIR = 'C:\MultisimMcp\component-pack'
cd mcp_server
.\run_server.ps1
```

模板包生成器会连接已授权的 Multisim，并新建一个临时空白电路以取得与当前安装版本
一致的工程骨架；执行前请保存正在编辑的工作。alpha 版本生成的 schema 1 包需要重建。

**能生成电路文件，但无法导图或仿真？** 可以直接告诉 AI「检查这次 Multisim 调用失败在哪一步，保留当前工程，不操作桌面」。
客户端可以从工具错误和 `runtime_status` 读取诊断，无需你运行命令。生成文件、连接宿主、导出图片和取得波形分别验证。
`get_circuit_image` 导出原理图，`snapshot_open_circuit` 导出网表快照。若当前客户端未提供 `run_transient`，
应明确告知无法直接运行当前电路的瞬态仿真。需要反馈时，只分享核对过的 `support_summary` 和错误阶段，完整状态可能包含本机路径。

开发版可按[抽样良率、成本和静态功耗选运放](docs/MULTI_CLIENT_INSTALL.md#运放选型与抽样良率)。在 `run_ac_sweep` 中对比 LM324AJ 与 LF356BN。先用同一批阻容偏差筛选，再用 Multisim 抽查并复核入选设计。见[成本优先](examples/ac-feedback/selection-cost4.json)和[噪声优先](examples/ac-feedback/selection-noise4.json)。示例的价格、电流、噪声密度都是假设值。

开发版新增[多工况鲁棒性验收](docs/MULTI_CLIENT_INSTALL.md#多级低通鲁棒性验收)。在原有 `active_filter` 内加入 `"robustness": {}`，即可对照标称设计和联合选件方案，复核阻容偏差、被动元件温漂、双向阶跃、过载、带限扰动与估算噪声。见[六阶示例](examples/ac-feedback/robust-butterworth6.json)。

开发版支持[四阶和六阶有源低通](docs/MULTI_CLIENT_INSTALL.md#多级有源低通设计)。给出整机截止频率、增益和响应类型，即可预览逐级增益、截止频率、Q 和阻容值。用同一个 `run_ac_sweep` 调用还可生成工程、比较级间负载、测各级环路裕度。见[六阶巴特沃斯示例](examples/ac-feedback/cascade-butterworth6.json)。

开发版可从截止频率、带符号的增益和 Q 值[设计二阶有源低通](docs/MULTI_CLIENT_INSTALL.md#二阶有源低通设计)。支持 Sallen-Key 和 MFB，离线预览 E24/E12 选件，或在 Multisim 中生成、重开并核对元件容差端点。见[反相低通示例](examples/ac-feedback/lowpass-mfb.json)。

开发版可在单运放同相电路副本上做[环路裕度和振铃复核](docs/MULTI_CLIENT_INSTALL.md#环路裕度和振铃复核)。一次 `run_ac_sweep` 调用比较多种容性负载，结合双向阶跃和增益误差筛选输出隔离电阻。也支持[反馈电容与 RC 补偿](docs/MULTI_CLIENT_INSTALL.md#反馈电容与-rc-补偿)，可同时限制最慢边沿。保存后重新打开验证，原工程保持不变。见[隔离电阻示例](examples/ac-feedback/loop.json)和[反馈上臂示例](examples/ac-feedback/feedback-lead.json)。

开发版支持[大信号和负载验证](docs/MULTI_CLIENT_INSTALL.md#大信号和负载验证)。用一次 `run_transient` 调用在双电源放大器副本上测量输入幅度范围、平顶迹象、负载电流和双向阶跃响应。完整四通道波形保留在本地。

开发版支持[元件容差、温漂和供电工况复验](docs/MULTI_CLIENT_INSTALL.md#元件容差温漂和供电工况复验)。`run_ac_sweep` 的可选参数 `corners` 会区分标称通过与整组通过，并报告已测工况中的最差项。温漂仅模拟指定无源元件的参数变化。

[多频点验收与反馈诊断](docs/MULTI_CLIENT_INSTALL.md#多频点验收与反馈诊断)可在一次 `run_ac_sweep` 调用中核对增益、相位、截止频率和带宽。系统读取原生引脚连接，识别简单运放反馈支路，试改单个无源元件，并在新进程中重开副本复核整条频响。

当前开发版还支持[交流增益验收与改版](docs/MULTI_CLIENT_INSTALL.md#交流增益验收与改版)。
提供输入、输出电压探针、目标频率、增益和误差后，`run_ac_single_frequency` 可在工程副本上试改一个 R、L 或 C，保存并重开复验。原工程保持不变。

当前开发版支持[一次调用完成工程复核](docs/MULTI_CLIENT_INSTALL.md#一次调用复核-multisim-工程)。给 `run_transient` 传入
`project_path` 或 `netlist` 与 `probe_net`，并指定一个新的 `output_dir`。任务在隔离会话中导出原理图、
采集完整瞬态波形并返回摘要。省略这些新增参数时仍使用原来绑定的工程。

维护者可使用以下命令诊断安装并生成客户端配置。默认情况下它们不会启动
Multisim，也不会修改现有客户端配置：

```powershell
# 人类可读诊断；完整工作流未就绪时给出逐项修复建议
C:\path\to\python32\Scripts\multisim-mcp.exe doctor --lang zh

# 可选：显式启动或连接 Multisim，验证 COM 连接。此检查不判定许可证权益
C:\path\to\python32\Scripts\multisim-mcp.exe doctor --lang zh --connect

# 便于 Agent/脚本解析的稳定 JSON；--strict 可用于 CI
C:\path\to\python32\Scripts\multisim-mcp.exe --json doctor

# 输出 Claude Desktop JSON 片段
C:\path\to\python32\Scripts\multisim-mcp.exe config `
  --client claude-desktop `
  --python C:\path\to\python32\python.exe `
  --template-dir C:\MultisimMcp\component-pack

# 输出 Codex config.toml 片段
C:\path\to\python32\Scripts\multisim-mcp.exe config `
  --client codex `
  --python C:\path\to\python64\python.exe `
  --worker-python C:\path\to\python32\python.exe `
  --template-dir C:\MultisimMcp\component-pack

# 输出 DeepSeek Harness Cordis 插件片段
C:\path\to\python32\Scripts\multisim-mcp.exe config `
  --client deepseek-harness `
  --python C:\path\to\python32\python.exe `
  --template-dir C:\MultisimMcp\component-pack `
  --work-dir C:\msre_exp `
  --artifact-export-dir C:\MultisimMcp\exports `
  --tool-profile experiment

# 在 Harness 项目根安装五个双语实验 Skill
C:\path\to\python32\Scripts\multisim-mcp.exe harness-skills --output .dsh/skills

# 自动发现模型 Provider 并安全预览（不写文件、不联网）
C:\path\to\python32\Scripts\multisim-mcp.exe configure --auto --json

# 确认后写入仅含环境变量引用的配置
C:\path\to\python32\Scripts\multisim-mcp.exe configure --auto --apply

# 使用 UTF-8 文件做一次明确、无工具的模型调用
C:\path\to\python32\Scripts\multisim-mcp.exe model `
  --input .\prompt.txt `
  --json

# 显式启用四个只读 EDA 工具分析安全 SPICE 网表（不会执行网表）
C:\path\to\python32\Scripts\multisim-mcp.exe model-diagnose `
  --input .\diagnosis-prompt.txt `
  --netlist .\circuit.cir `
  --json
```

配置生成器默认只打印可复制片段；`--output` 写入新文件，除非再传入 `--force`，
否则不会覆盖已有文件。它不会自动合并 Claude Desktop、Codex 或 Harness 的现有配置。
DeepSeek 模型与官方 Harness 的分层、凭据边界和版本兼容性见
[`DeepSeek / Harness 适配说明`](docs/DEEPSEEK_HARNESS.md)。
`--tool-profile core|experiment|optimization|full` 可限制客户端发现的工具；
省略时保持 122 个工具全部可用的 `full` 兼容模式。产物导出只有在设置
`--artifact-export-dir` 后可用，并且只能写入该目录之下。
Harness Skill 安装默认不覆盖现有文件；需要恢复打包版本时显式增加 `--force`。
模型 Provider 自助配置支持 DeepSeek、OpenAI、Ollama 和任意
OpenAI-compatible 服务；默认只预览，`--apply` 才原子写入，`--probe` 才联网。
配置文件不会保存 API Key 值。完整变量表、手动配置和安全边界见
[`模型 Provider 自助配置`](docs/MODEL_PROVIDER_CONFIGURATION.md)。
第一版模型运行时支持非流式 Chat Completions、用量、取消、显式失败回退和白名单
有界工具循环；普通 `model` 命令不公开工具。独立的 `model-diagnose` 可对严格
`CircuitDesign` JSON 或安全 SPICE 网表启用四个只读 EDA 工具，不执行仿真或修改设计。
详见 [`模型 Provider 运行时`](docs/MODEL_PROVIDER_RUNTIME.md) 与
[`只读 EDA 模型诊断`](docs/READ_ONLY_EDA_DIAGNOSIS.md)。
仓库维护者可用 `python tools/check_deepseek_harness_compat.py --json` 验证固定的
Harness 本地契约；版本与上游检查细节见适配说明。
DSH 插件沿用 npm 包名 `multisim-mcp-dsh-plugin`。固定版本安装命令是
`dsh plugin --profile web add multisim-mcp-dsh-plugin@1.3.3`。也可下载同版
`.tgz`，核对 SHA-256，再运行 `dsh plugin --profile web add ./multisim-mcp-dsh-plugin-1.3.3.tgz`。
安装后重启 web profile。[插件下载](https://github.com/yxy050208/multisim-mcp/releases/tag/v1.3.3) · [发布手册](docs/DEEPSEEK_HARNESS_NPM_RELEASE.md)

手工 MCP 客户端配置：

```json
{
  "mcpServers": {
    "multisim": {
      "command": "C:\\path\\to\\python32\\python.exe",
      "args": ["-m", "multisim_mcp.server"]
    }
  }
}
```

详细安装、工具、安全开关和测试说明见 [`mcp_server/README.md`](mcp_server/README.md)。
元件覆盖和剩余边界见 [`docs/COMPONENT_COVERAGE.md`](docs/COMPONENT_COVERAGE.md)。
从 alpha 升级请阅读 [`docs/MIGRATION_TO_1.0.md`](docs/MIGRATION_TO_1.0.md)；任务与
实验恢复流程见 [`docs/RECOVERY.md`](docs/RECOVERY.md)。
1.x 的纠错、优化和工作台设计记录见[阶段记录](docs/ROADMAP_1_X_HISTORY.md)。当前内核提供传输无关的工程对象和受限 SPICE 转换器。[EDA 核心与后端边界](docs/EDA_CORE.md)
原理图生成与独立
SPICE 仿真、同步/验证/持久任务完整实验均已通过应用服务执行，现有 MCP 工具签名与
job 存储格式保持兼容；实验 staging、报告、原子发布和回滚已移入独立流水线。
面向 DeepSeek Harness、其他 Agent 和未来 Workbench 的稳定返回值约定见
[`Agent API 契约`](docs/AGENT_API.md)，可从 `runtime_status.api_contract` 读取。
产品定位、标准审批流程、极简界面原则和“AI 工程电路控制台”路线见
[`产品愿景`](docs/PRODUCT_VISION.md)。

## 仓库结构

- `mcp_server/` 包含 Python 核心、CLI、MCP 服务、EDA 后端和测试。
- `compatibility/` 保存分版本的兼容性证据，`examples/` 提供可复现的电路和整板样例。
- `integrations/` 包含平台集成，`skills/` 提供面向 Agent 的工作流。
- `tools/` 包含本地模板生成、验证和发布工具。架构、能力边界和历史验收见[文档导航](docs/README.md)。

## 安全

- 默认只允许 `op`、`dc`、`ac`、`tran` 实验命令。
- 任意 Multisim 命令文件默认关闭，需要显式不安全环境开关。
- MCP 启动过程不会自动安装 Python 或 npm 依赖。
- 默认拒绝覆盖已有实验文件。
- 仅适合可信本机 stdio 使用，不应直接暴露到网络。

详见 [`SECURITY.md`](SECURITY.md)。

## License

项目自有代码采用 MIT License。NI Multisim、商标、格式以及本地安装样本仍受其各自
权利和许可条款约束。本仓库不应提交 NI 二进制、许可证材料或未确认可再分发的样本。
