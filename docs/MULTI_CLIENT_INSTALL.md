# EDA-mcp 多客户端接入

客户端负责启动本地 MCP 服务，模型负责理解任务。使用已有客户端的模型时，无需在 EDA-mcp 中再次填写模型密钥。服务不会自动修改客户端配置、授权工具或安装 EDA 软件。

## Windows 源码安装与升级

开发版可在仓库根目录用 Windows PowerShell 5.1 一次生成全部 12 份客户端配置。只需一个客户端时可把 `all` 改为其名称。保留已有的 `-FrontendPython`、`-Output` 和 `-OnDemand` 用法。

```powershell
.\tools\install-agent.ps1 -Client all -Python32 "$env:MULTISIM_MCP_WORKER_PYTHON"
```

32 位检查与全部片段生成共用一个 Python 进程。默认在 `generated-config` 补齐缺少的文件。已有文件按原字节保留，不改宿主设置。需要重新生成已有配置时先检查输出位置，再显式传入 `-Force`。写入失败会撤回本次新增并恢复已替换的片段。若有其他程序同时修改文件，会保留对方的内容并提示本地备份位置。直接使用 Python 生成器的单文件 `--output` 仍会拒绝覆盖冲突。

原有 Multisim 连接继续用已配置的模板目录。开发版后台维护的范围、缺项和回退见[本机模板维护](NATIVE_COMPONENT_PROBING.md)。

开发版在发布截图前核对当前工程、文件格式和图像解码结果。文件尚未写完时只检查新建的暂存文件。若 COM 明确拒绝只读导出且原工程仍匹配，可再试一次。工程切换或失败不会用半成品覆盖原截图。

Multisim 14.3 另存工程后有时仍返回原路径。仅当返回路径、新文件和原绑定都可核实且仿真空闲，才会打开一次新副本并核对绑定。无法确认时清除绑定。仿真启动或保存结果不明时不重放命令。

用 `run_transient` 一次完成网表生成、导图和仿真。打开副本复验时，可把上一次摘要的 `metrics.output` 用作 `output_name`。同时有电压和电流输出时，未指定通道会返回候选项并停止。默认只返回摘要，原始数据写入本地 CSV，需要在响应中查看时传 `compact=false`。

1.3.4 开发版首次使用会在需要原生验证并打开工程时初始化本机模板。纯文件生成（`verify=false`）、只读检查和 MCP 握手不会为此激活 Multisim。若要在首次离线生成前准备模板，可执行 `python -m multisim_mcp doctor --connect`。实验和按需模式的 `runtime_status` 默认精简，传 `compact=false` 查看完整信息。

升级或授权环境变化后，先看 `support_summary` 中的 COM 注册、worker 和连接状态。32 位 worker 可在当前进程加载前端随附的 Python 代码，沿用原解释器和 pywin32。仅在请求发送前意外退出时重试一次。若命令已发出，后续请求会创建新 worker，需重新确认工程绑定。只有 COM 明确返回授权拒绝才标为 `rejected`。确认缺失的 COM 注册或受损的安装文件需用 NI 安装程序修复。

## 快速诊断客户端

在运行 EDA-mcp 的 Python 环境执行。第一条自动查找 WorkBuddy 的用户配置，第二条适合核对尚未导入的本地片段。

```powershell
python -m multisim_mcp doctor --client workbuddy --lang zh --json
python -m multisim_mcp doctor --client grok-ui --config ./eda-multisim.json --lang zh --json
```

- 自动路径覆盖 WorkBuddy、Cursor 桌面入口、Qwen Code、Claude Code、Codex 和 Windows Claude Desktop 的用户配置。项目级设置、Grok CLI 和 CC Switch 导出的 JSON 或 TOML 请用 `--config` 指定。多个服务时可加 `--name eda-multisim`。TOML 需要 Python 3.11+。当前检查不解析 DSH YAML，DSH 继续使用独立的兼容检查。
- 只读检查最多 1 MiB 的文件，识别禁用项、非 stdio 启动方式、解释器或源码目录不匹配、错误平台、工具范围和部分敏感环境字段。只用当前 Python 和本项目的服务入口做独立握手，不执行文件中的命令，不导入其中的路径或密钥，不修改宿主配置。自定义启动器需单独验证。
- `config` 表示静态检查结果。`local_mcp` 表示本地服务探测结果。探测只检查清单与按需刷新，不证明宿主已授权，也不验证 32 位 worker 和 EDA。后两项按实际证据判定，`host_call` 和 `eda` 保留为 `unverified`。检查成功返回 0，失败返回 1，参数冲突返回 2。原有 `doctor`、`doctor --strict` 和 `doctor --connect` 保持独立。
- 如果宿主只读取到配置却没启动服务，先核对宿主的启用、信任和登录状态。不要靠接管桌面、重装 EDA 或反复启动仿真来排查。

## 多频点验收与反馈诊断

开发版在 `full` 或 `core` 连接中复用 `run_ac_sweep`。按需模式可搜索“带宽”或“反馈”。需要已保存的单文件 `.ms14`、有效的交流激励、输入和输出电压探针，以及独立 worker 可读取的本地模型。输出目录必须是新路径。原来的裸扫频调用方式和返回值保持不变。

> 请在副本上检查反相低通的三个频点和半功率截止频率。找出影响最大的反馈支路，试改一个元件，重开后确认所有指标仍合格。只返回超差项、改值和复验结论。

下面的配置对应[反相有源低通](../examples/ac-feedback/filter.cir)。用本地 LM324AJ 模板生成原理图时，依次在 `in` 和 `out` 上加探针。按实际工程替换路径和通道名。

```json
{
  "project_path": "D:/EDA/filter.ms14",
  "output_dir": "D:/EDA/results/filter-01",
  "output_names": ["V(OutProbe)", "V(OutProbe1)"],
  "start_frequency": 10, "stop_frequency": 1000000, "num_points": 160,
  "acceptance": {
    "response": "lowpass", "reference_hz": 10,
    "cutoff_hz": 1061, "tolerance_pct": 3,
    "points": [
      {"hz": 10, "gain": 3, "tolerance_pct": 2, "phase_deg": 180, "phase_tolerance_deg": 3},
      {"hz": 1000, "gain": 2.18, "tolerance_pct": 2, "phase_deg": 137, "phase_tolerance_deg": 3},
      {"hz": 10000, "gain": 0.317, "tolerance_pct": 4, "phase_deg": 96, "phase_tolerance_deg": 3}
    ]
  }
}
```

用[同相放大器](../examples/ac-feedback/amp.cir)做第二个练习时，改为 `bandwidth_hz=380000`，带宽容差 5%，删除 `cutoff_hz`。在 100 Hz、1 kHz 和 10 kHz 三点都要求增益 3 V/V ±2%、相位 0° ±3°。可把带宽改成 480 kHz 并限定 `adjust_component="R1"`、`candidate_values=[20000]`，验证系统能拒绝以带宽超差换取增益合格的方案。目标值用于演示，结果随本机模型而变。

### 判定口径

- 可只填 `points`，最多 16 个不同频点。每点可指定增益和相对容差、相位和绝对角度容差，或两组同时指定。增益使用 V/V，百分比容差大于 0 且小于 100，角度容差大于 0 且不超过 180°。相位按输出相对输入计算，误差取圆周最短距离。
- 提供 `response` 时必须给出通带内的 `reference_hz`。半功率电平取该处幅值的 1/√2，约为相对 −3.0103 dB。低通 `lowpass` 使用上截止频率，带宽按从直流到上截止的约定计算，未实际测量直流。高通 `highpass` 仅给下截止频率。带通 `bandpass` 带宽取上、下交点之差。低通或高通可约束 `cutoff_hz`，低通或带通可约束 `bandwidth_hz`。选一个频率目标，配套给出顶层 `tolerance_pct`。仅查看交点时也须提供至少一个频点目标。
- 验收使用十倍频程扫频（`sweep_type=0`），每十倍频程取 `max(100, num_points)` 点，上限 400。总点数含起点不得超过 `max_points`（默认 2000，最多 4096）。只有同一次扫频、完整对齐的双通道原始数据可用于验收。频点间用对数频率、dB 和展开相位插值。超出采样轴不外推。未覆盖交点、多段通带、零幅值或交点区间跨过验收边界时返回未判定。窄峰或陡变可能落在样本之间，需选足够密的网格。
- 依据原生网络表中单个运放的 `1IN+`、`1IN-` 和 `1OUT` 识别简单同相、反相和反相反馈电容低通。理想闭环增益和反馈 RC 极点仅用于解释。未识别时不推断反馈结构，按通用无源元件规则搜索。默认最多 4 个位号，逐个试验原值 50% 至 150% 范围的 E24 值。明确指定元件可以限制搜索。支持数字位号及 RF、RG、RIN、CF 等常用反馈位号。自定义值使用 Ω、H、F，最多 16 个。
- 先排除会破坏任何原合格指标的候选，再按最差一项的误差与容差之比排序。只有全部达标或最差比值下降才交付副本。重新打开后核对引脚、元件值、全频轴、输入幅值、增益和相位。每次任务的 worker 调用共享约 90 秒预算，超时不自动重放。
- `verdict` 可为 `pass`、`fail` 或 `unverified`。有副本仍可能未达标。查看 `baseline.failed`、`diagnosis`、`change` 和 `reopened`。未判定候选不参与排序。完整轨迹保存在输出目录的 `evidence.json`，`curve.phase_deg` 为展开相位。默认仅返回摘要。报告描述指定工况下的小信号频响，不能推断环路相位裕度、大信号稳定性、故障唯一性或实板表现。

## 运放选型与抽样良率

> 为 1 kHz 四阶反相低通比较 LM324AJ 与 LF356BN。按同一批阻容偏差筛选，计入每级独立封装的成本和静态取电。对符合预算的候选抽查原生频响，按噪声优先选择，再在多种负载和温度假设下复测。

开发版使用 `run_ac_sweep`，以 `output_names=[]` 和 `active_filter.selection` 启用。可直接传入[成本优先](../examples/ac-feedback/selection-cost4.json)、[噪声优先](../examples/ac-feedback/selection-noise4.json)或[放宽公差反例](../examples/ac-feedback/selection-tolerance4.json)中的工具参数。示例数字用于复现取舍，**价格、电流、噪声密度均为假设**。实际使用时请按采购数量、封装、供电和频段统一口径。

- `parts` 为 1–2 款不同器件。各项均须提供 `model`、`unit_cost`（统一币种单价）、`package_iq_ma`（整封装静态电流，mA）、`opamp_nv_sqrt_hz`、`opamp_pa_sqrt_hz`（输入白噪声电压和电流密度）。后两项替代下节 `robustness` 中的同名参数。不能同时在两个位置传入。其余设置沿用下节默认值。
- `max_cost` 限全部运放的金额，`max_idle_mw` 限静态供电功率，默认均不限。每级使用一颗独立封装，按 30 V 总压差计算预算。例中两级即使使用四运放 LM324AJ 也按两颗计算。未计入阻容、PCB、工费或动态负载。运行时另核对原生夹具的静态取电，两项均须满足功率约束。
- `samples` 默认为 128，范围 32–512。整数 `seed` 默认为 1，范围 0 至 2³²−1。各元件独立均匀抽取相对偏差，按相同位号在候选间配对。一块虚拟样板在冷、25 °C、热三点保持同一组偏差，三点都通过才记为一份成功样本。按理想极点与白噪声预算检查整机和各级增益、截止、Q、曲线及设定的纹波上限。失效原因可以重叠。
- `min_yield_pct` 默认为 90，范围 0–100，比较未舍入的双侧 95% [Wilson 区间](https://www.itl.nist.gov/div898/handbook/prc/section2/prc241.htm)下限。128/128 全过时下限约 97.09%。这只是给定分布下的模型抽样通过率。没有量产分布、器件离散、负载变化、瞬态和环路的全样本联合统计。
- 省略顶层 `output_dir` 可离线预览，不启动仿真。full 配置下指定新目录可执行原生流程。在同一 1 Ω 双电源取样夹具中测 100 kΩ 负载下的静态压降，再按最重负载检查标称、跨候选最高风险的中位样本及最高风险样本，所有候选复用相同样本编号和温度。宏模型可能只表示一个通道，测得的电流不等同于封装规格。抽查是针对风险点的复核，不能当作整批逐件原生仿真。
- `prefer` 支持 `cost`（默认）、`power`（整封装预算）、`noise`（三次原生抽查中最坏输出噪声估算）。符合门槛者按首选指标升序、良率下限降序、成本升序和型号排序。入选方案去除取样电阻，执行下节完整验收。只有通过后才提供 `qualified/cascade.ms14`。中途超时、缺少交越或入选方案失败时不自动重放。建议客户端为对照及验收预留超过 300 秒。
- 根目录 `evidence.json` 保留每款报价、抽样偏差、最坏温度、超差分类和原生抽查。每种型号的 `.csv` 是抽查复数频响。入选设计的原生多工况数据在 `qualified/`。默认只返回紧凑摘要，检测不到授权模板的候选会列在排除项中。
- 本地 Multisim 14.3 的 LM324AJ 使用 LM158_4 的 A 单元。LF356BN 取自 `Analog/PhaseControlledRectifier.ms14` 的 U1，使用样例内 LF256 模型，两个平衡脚悬空。LF356BN 环路上限为 100 MHz，以覆盖较高频交越。频率范围不代表厂商模型在全频段的精度保证。旧模板包可在仓库根目录运行 `python tools/bootstrap_local_component_pack.py --repair-extensions --output "已有本地模板目录"`，从授权样例补齐。不会下载或分发器件模型。

## 多级低通鲁棒性验收

> 设计 1 kHz、两倍增益的六阶低通，电阻 ±0.2%、电容 ±0.5%。复核冷热阻容漂移、输出噪声预算、过冲、建立时间和各级摆幅，只交付达标工程。

开发版仍用 `run_ac_sweep`，在四阶或六阶的 `active_filter` 中添加 `robustness`。省略该字段保留原流程。省略顶层 `output_dir` 离线预览，full 配置下指定新目录进行原生验收。举例见[四阶反相](../examples/ac-feedback/robust-inverting4.json)、[12 µV 噪声预算](../examples/ac-feedback/robust-noise-budget4.json)、[六阶两倍增益](../examples/ac-feedback/robust-butterworth6.json)和[过载反例](../examples/ac-feedback/robust-overload6.json)。

```json
{"output_names":[],"active_filter":{"order":6,"cutoff_hz":1000,"gain":2,"robustness":{"resistor_pct":0.2,"capacitor_pct":0.5}}}
```

**选件与对照**。先保留原标称选件作为 `baseline`，再在同一拓扑下比较最多 36 或 216 组离散候选。用理想二阶传递函数、双线性变换阶跃估计和白噪声模型筛选。对各级增益、截止、Q、整机增益、曲线、摆幅、过冲、建立时间与噪声按各自限值归一化，取最大负担并加各项和的 10%，按最差工况选较低分。原方案参与比较，相同分数保留原方案。仅对两套方案做原生对照。分数下降不保证每项指标都更好。下节所述单级独立设计的 `reference` 仍单独存档。

**工况**。下列是 `robustness` 的参数和缺省假设。设置空对象即可采用默认值。

| 项目 | 参数及默认值 | 适用范围 |
|---|---|---|
| 标称误差 | `resistor_pct=0.5`、`capacitor_pct=1` | 各 0 至 10% |
| 线性温度系数 | `resistor_ppm_c=50`、`capacitor_ppm_c=100` | ±2000 ppm/°C 以内 |
| 温度 | `cold_c=-20`、`hot_c=70` | −55 至 125 °C，分处 25 °C 两侧 |
| 双向阶跃 | `input_vpk=0.5`、`min_headroom_v=1` | 峰值 0.05 至 10 V，余量 0 至小于 15 V |
| 响应 | `max_overshoot_pct=30`、`max_settling_us=5000000/cutoff_hz` | 过冲 0 至 100%，建立时间不超过 6000000/cutoff_hz µs，均须为正 |
| 运放输入白噪声密度假设 | `opamp_nv_sqrt_hz=40`、`opamp_pa_sqrt_hz=0.05` | nV/√Hz 与 pA/√Hz，各 0 至 10000 |
| 输出噪声限值 | `max_noise_uv=20` | 模型输出 µV RMS，正值且不超过 1000000 |

标称阻容下遍历原负载表。再在最小负载电阻下测四组角点，低温全负偏差、高温全正偏差、低温反向失配、高温正向失配。正向失配时 Sallen-Key 的 C1、R1、R3 取正偏差，MFB 的 C2、R2、R3 取正偏差，其余取负，反向时颠倒。阻容实设值为标称值乘以偏差因子和线性温漂因子，角点保留 6 位有效数字后写入并核对。仅模拟滤波网络阻容漂移，R9 是外加负载。没有修改芯片模型温度，也未穷举独立误差组合、统计分布或所有负载和温度的笛卡尔积。

**原生证据和边界**

- 在独立副本上先扫频，再注入双极阶跃和 16 个等幅、确定相位的频点（0.2 至 3.2 倍截止频率，总计 10 mV RMS）。同步采集输入、中间输出、末级输出及两条电源。逐点核对实际输入和时间轴。最后一个完整扰动周期去直流后，与原生交流传递函数估计的 RMS 比较，偏差限 5%。此项验证外来扰动的传输。
- 统计双向阶跃 10% 至 90% 时间、1% 建立时间和过冲。逐级比较稳定平台差与低频增益预测，允许偏差 2%。任一级压缩超过 2% 且距供电轨不足 1.5 V 标注疑似饱和。摆幅余量仍按请求独立判定。饱和诊断不等价于芯片内部工作点观测。
- 内部噪声预算按 [ADI MT-047](https://www.analog.com/media/en/training-seminars/tutorials/MT-047.pdf) 的非相关源假设，计算滤波电阻热噪声和运放等效输入白噪声。用理想节点传递求本级贡献，按原生实测下游增益的平方传播，积分 0.01 至 10 倍截止频率。未包含闪烁噪声、外部负载噪声、供电耦合及相关项，默认密度是可替换假设。此项为估算，未调用原生器件噪声分析。
- 入选设计额外逐级检查四个角点的环路裕度。级间开路对照和摘要的 `cutoff_range_hz` 仍限标称元件的多负载扫描，`worst_cutoff_pct` 覆盖全套配对工况。调用方宜预留超过 210 秒的等待时间。任何阶段未判定或入选设计超差均不交付工程。每种设计的工况失败数只包括配对频响、瞬态和估算噪声，最终判定还检查环路及级间负载。
- `evidence.json` 中的 `robust_cases` 含实设值、各级与整机数据，`robust_summary` 给出成对最差指标，`corner_loops` 记录角点环路。压缩瞬态文件按设计及工况命名，列序为时间、输入、各级输出、正电源、负电源。摘要不携带原始波形。

## 多级有源低通设计

> 设计一个六阶巴特沃斯低通。整机增益 2，半功率点 1 kHz。比较接入下一级造成的变化，在 100 kΩ、1 kΩ、10 kΩ 负载下核对各级环路裕度。只返回摘要和工程路径。

开发版按“多级”“四阶”“六阶”发现 `run_ac_sweep`。下列参数可直接用于离线预览。使用 Multisim 和 full 配置时，在参数顶层加上指向新目录的 `output_dir` 即可一次生成、保存重开和复核。不要传已有工程路径或自选探针。原二阶请求继续省略 `order`。

```json
{"output_names":[],"active_filter":{"order":6,"family":"butterworth","cutoff_hz":1000,"gain":2}}
```

- 整机取低频增益的 1/√2 为截止点，`cutoff_hz` 为 100 至 5000 Hz，`gain` 默认为 1，绝对值 1 至 8。按对数等分增益，低 Q 级在前。正增益采用 Sallen-Key，负增益时末级改为反相 MFB。预览列出各级 `pole_hz`、`cutoff_hz`、`q`、增益和阻容值（Ω、F）。例如[两级等 Q 反相](../examples/ac-feedback/cascade-matched4.json)各级目标截止约 1246.5 Hz，串接后为 1 kHz。
- `order` 为 4 或 6。默认 `butterworth`，另支持 `bessel`、`chebyshev1` 和各级 Q 为 1/√2 的 `matched`。切比雪夫 I 型的 `ripple_db` 为原型纹波，默认 0.5，可设 0.1 至 1 dB。需要硬限制时另设正数 `max_ripple_db`。从低频到原型通带边缘取采样极差，网格间峰值可能更高。见[严格纹波反例](../examples/ac-feedback/cascade-chebyshev6.json)。
- 同一 1 kHz、六阶、增益 1 的本地 Multisim 14.3 样例，0.5 dB 原型在三种负载下最坏采样纹波为 0.806 dB。[预留余量示例](../examples/ac-feedback/cascade-chebyshev6-guard.json)改用 0.1 dB 原型，最坏值为 0.311 dB，但原型通带边缘从 955.29 Hz 降至 913.55 Hz。按原通带统计仍有 1.039 dB。若指定了固定通带宽度，应额外复核该频段。
- 按 [TI 有源滤波器拓扑](https://www.ti.com/lit/an/sloa049d/sloa049d.pdf)筛选 E24/E12 值。若某级在 100 pF 至 220 nF 内找不到 6 组误差 ≤5% 的不同标称响应，电容搜索扩展至 1 µF。每级至多保留 6 组，最多比较 216 个组合的增益、曲线、半功率点和分级误差。仅入选方案进入原生复核。对照组在相同拓扑上将每一级独立设计成整机截止频率的二阶巴特沃斯。两组均用 ±15 V 的 LM324AJ 模型，原生复测覆盖 0.01 至 10 倍目标频率，每十倍频程 100 点。按相邻复数通道比求分级响应，Q 的测法见下节。
- 标称负载 100 kΩ，`loads_ohm` 另加最多三个 500 Ω 至 1 MΩ 的不同电阻，默认添加 1 kΩ 和 10 kΩ。副本上逐一将下级输入电阻升至 1 TΩ，比较同一节点至整机截止点的幅相变化。`max_loading_db` 限幅值变化，默认 0.25 dB。`tolerance_pct` 限整机与各级的增益和截止误差，以及各级 Q 误差，默认 5，最大 20。`max_shape_error_db` 限归一化幅频曲线至两倍截止处的最大偏差，默认 1 dB。
- 每级使用独立[交流注入](https://www.analog.com/en/resources/analog-dialogue/articles/loop-response-measurement-options.html)工程，静默输入，负载留在输出端。10 Hz 至 10 MHz 扫描，以 −driver/sense 估计环路增益。`min_phase_deg` 和 `min_gain_db` 默认 45° 和 12 dB。依赖注入点阻抗条件，缺失或多重交越为未判定。结论限标称元件、小信号和指定阻性负载，未覆盖容差、温漂、瞬态、大信号与实板。
- 任务共享 90 秒预算。布局、引脚、保存重开、所有负载的频响、级间影响和各级环路全部通过才交付 `cascade.ms14`。超差为 `fail`，证据不足为 `unverified`。详细设计和判据在 `evidence.json`，完整复数曲线在 `sweeps.csv`。正常扫频通道从 0 起依次为输入、级间节点、输出，环路工况依次为输入、sense、driver。摘要不回传波形。

## 二阶有源低通设计

> 生成一份 1 kHz、增益 −1、Q 为 0.7071 的反相低通工程。检查电阻 ±1%、电容 ±2% 的全部端点组合，截止频率、增益和 Q 相对目标误差各不得超过 5%。只交付重开后仍达标的工程。

在开发版中按“二阶低通”“Sallen-Key”或“MFB”发现 `run_ac_sweep`。指定 `output_names=[]` 和 `active_filter` 即可。使用 `core` 或 `full` 省略 `output_dir`，可离线预览选件和理想计算，不启动 Multisim。用 `full` 和未创建的 `output_dir` 执行生成及原生仿真。保留普通扫频参数默认值，勿混用现有工程、其他验收模式或手动探针。复用本地 Multisim、隔离 worker、编解码器和 LM324AJ 模板。

| 示例请求 | 增益 V/V | 截止频率 | Q | 元件容差 R / C | 验收误差 |
|---|---:|---:|---:|---:|---:|
| [Sallen-Key 跟随器](../examples/ac-feedback/lowpass-sallen-key.json) | 1 | 1 kHz | 1/√2 | 1% / 2% | 5% |
| [反相多重反馈](../examples/ac-feedback/lowpass-mfb.json) | −1 | 1 kHz | 1/√2 | 1% / 2% | 5% |
| [带增益 Sallen-Key](../examples/ac-feedback/lowpass-sallen-key-gain.json) | 2 | 2 kHz | 0.9 | 1% / 2% | 10% |
| [电容容差反例](../examples/ac-feedback/lowpass-wide-tolerance.json) | 1 | 1 kHz | 1/√2 | 1% / 10% | 5% |

- `cutoff_hz` 必填，100 至 10000 Hz。`topology` 默认为 `sallen_key`，`gain` 为 1 至 3，默认 1。`mfb` 为反相，`gain` 为 −3 至 −0.5，默认 −1。`q` 为 0.5 至 1.5，默认 1/√2。`tolerance_pct` 为三个指标各自的相对误差上限，默认 5，最大 20。`resistor_pct` 和 `capacitor_pct` 为元件双向偏差，范围 0 到 10，默认 0，仅核对标称与重开。
- 按 [TI 二阶有源低通设计](https://www.ti.com/lit/an/sloa049d/sloa049d.pdf) 的拓扑计算。有限搜索 E24 电阻 1 kΩ 至 100 kΩ 和 E12 电容 100 pF 至 220 nF。按标称误差初筛，最多取 96 组比较理想容差端点，选最差相对误差较小的一组进入原生仿真。预览中的 `worst_ideal_pct` 是计算估计。不会穷举所有阻容组合，也不保证存在可行解。
- 原生工程采用 ±15 V、理想电压输入、100 kΩ 固定负载。按 `U1A` 原生端口独立核对五个运放引脚、被动元件和电源接线。原生小信号 AC 扫描范围为目标截止频率的 0.01 至 10 倍，每十倍频程 100 点。以最低频点估计有符号通带增益，以幅值降至其 1/√2 的位置为截止频率。去除反相符号后，在相位滞后 90° 处取等效固有频率 `pole_hz`，该点幅值除以通带幅值为等效 Q。两种频率通常不同。此处不测直流增益或反馈环路裕度。
- 先检查生成结果，再重开临时副本，逐个设置并读回独立容差端点。各受控元件都取正、负偏差的全部组合，最多 64 组。R9、运放模型和电源保持固定。端点不覆盖连续区间内部、温漂、寄生和制造分布。90 秒共享任务预算，超时不重放。仅全部达标交付 `filter.ms14`。原生超差为 `fail`，证据不足为 `unverified`。网表、完整响应和逐组值在 `filter.cir`、`sweeps.csv`、`evidence.json`。

## 环路裕度和振铃复核

> 用 1、2.2 和 4.7 nF 检查放大器振铃。要求相位裕度至少 45°，增益裕度至少 12 dB，过冲不超过 15%，回摆不超过 3%，2% 建立时间不超过 10 µs，增益 3 的误差不超过 3%。只改副本的 R4，返回最小达标阻值。

开发版 `core` 和 `full` 可按“环路”“裕度”“振铃”发现 `run_ac_sweep`。用[示例网表](../examples/ac-feedback/loop.cir)和本地 LM324AJ 模板生成独立测试工程。向 `create_schematic_from_netlist` 提供网表原文、`probe_nets=["sense","drive","in","out","fb"]`、新 `output_ms14` 和 `open_after_build=false`。再按实际探针名、工程路径和全新输出目录调用[示例参数](../examples/ac-feedback/loop.json)。已有符合条件的工程可直接验收。

- 仅支持带同相输入的单运放和可识别的原生引脚。输出 drive 通过现有隔离电阻接 out，out 对地并联负载电阻和电容。反馈取自隔离电阻前，V2 串在 drive 和反馈分压器上端 sense 之间。V1 接 in，fb 为反相输入。检查直流工作点、交流注入幅相、低频反馈分压和整个扫频范围内负载的复数分压。禁止同时传 `acceptance` 或 `corners`。
- 采用[串联电压注入法](https://ez.analog.com/adiacademy/university-program/a/studentzone-articles/SA1026/adalm2000-measuring-loop-gain)。V1 直流和交流置零，V2 直流置零、交流 1 V。在低输出阻抗驱动高输入阻抗的注入点，用 `T ≈ −V(drive)/V(sense)` 估计环路增益。对连续展开的相位和 dB 值按对数频率插值。0 dB 处的相位加 180° 得相位裕度，−180° 处的增益取负得增益裕度。用 0 型对数扫描，建议 10 Hz 到 10 MHz，每十倍频程 100 点，最少 60 点。交越缺失、多个交越、相切或探针校验失败时返回 `unverified`。有限扫频和阻抗比限制了估计精度，不适用于任意多环系统的稳定性证明。
- `loop_stability` 可覆盖 `source=V1`、`injection=V2`、`load_cap=C1`。始终含标称电容，`loads_f` 可再给至多五个不同正值。瞬态下 V2 短接，V1 按负、正、负三个 40 µs 平台驱动，`step_peak_v` 默认 0.01，最高 0.05。以实测高低平台差消除偏置，分别计算两次跳变的过冲、过冲后反向回摆和最后一次进入 ±2% 误差带的时间，取较差方向。末段平台不稳时不判达标。默认门限与上例一致，字段依次为 `min_phase_deg`、`min_gain_db`、`max_overshoot_pct`、`max_rebound_pct`、`max_settling_us`、`gain` 和 `gain_error_pct`。
- 同时省略 `adjust_component` 与 `candidate_values` 仅验收。只指定隔离电阻时按 100、150、220、270 Ω 升序试到首次通过。显式给出至多八个正阻值时按所给范围比较。基线已达标时不改。全程含重开最多 24 组，共用约 90 秒 worker 预算，超时不重放。仅在全负载达标、保存后标称电容和引脚不变、重新仿真一致时交付 `candidate.ms14`。负载容差、热效应、寄生参数和器件分散性需要另测。
- 只返回摘要。按需查看本地 `evidence.json` 的逐工况结果、直流电压、文件哈希，以及同名标签的环路和阶跃 CSV。各项最差值可能来自不同负载。默认的隔离电阻优化与反馈补偿分开执行，均不自动增删支路。

### 反馈电容与 RC 补偿

> 保持隔离电阻不变，自动调整反馈上臂的 RC。三种负载都须通过，两个方向的 10% 至 90% 跳变时间均不得超过 2.25 µs。仅交付保存重开后仍达标的副本。

复用上述五个探针和注入电路。按下表选一个网表和配套请求。每份示例独立生成工程，使用自己的新输出目录。三组电路的初始元件及验收门限有差别，不能据此对不同补偿拓扑做性能排名。

| 接法 | 网表 | run_ac_sweep 参数 | 初始补偿支路 | R4 |
|---|---|---|---|---|
| 上臂并联电容 | [反馈电容](../examples/ac-feedback/feedback-cf.cir) | [请求](../examples/ac-feedback/feedback-cf.json) | C2 为 1 pF | 100 Ω |
| 上臂并联串联 RC | [超前网络](../examples/ac-feedback/feedback-lead.cir) | [请求](../examples/ac-feedback/feedback-lead.json) | 1 kΩ 与 1 pF 串联 | 100 Ω |
| 下臂并联串联 RC | [滞后网络](../examples/ac-feedback/feedback-lag.cir) | [请求](../examples/ac-feedback/feedback-lag.json) | 1 kΩ 与 47 pF 串联 | 220 Ω |

- 仅复核时省略 `adjust_component`、`candidate_values` 和 `compensation`。需要自动优化时仅设 `loop_stability.compensation="auto"`。也可以给定 1 到 4 个完整组合，如 `"compensation":[{"R5":1500,"C2":4.7e-11}]`。位号从原生引脚识别，单位为 Ω 和 F。基线通过时不改动，否则按顺序试至首个全部达标的组合。禁止在同一次任务里同时调整输出隔离电阻。
- `loop_stability.max_transition_us` 可选，范围为大于 0 且不超过 35。按实测高低平台插值，分别测上升沿 10% 到 90%、下降沿 90% 到 10%，取较慢方向。该项与 ±2% 建立时间分开判定。省略时只记录跳变时间。
- 自动模式按基线的最低单位增益交越和上臂电阻确定 E12 电容范围。串联电阻也使用 E12，范围为上臂电阻的 1/20 至 5 倍。根据实测反馈分压估计输入负载，用候选分压预测相位、增益裕度。对反馈系数倒数的理想阶跃尾差做预筛，保留最多两个组合。预估不能证明通过，未入选也不等于原生仿真失败。
- `feedback`、`reopened_feedback` 的零极点是忽略输入负载的反馈系数计算值。逐工况实测值见本地 `evidence.json`。反馈探针复数分压相对理想网络偏离超过 5%、串联中点另有抽头、支路歧义时不做推断。仅验收当前宏模型及指定负载，尤其小电容要另行检查寄生、容差与实板响应。

## 大信号和负载验证

开发版在 `core` 和 `full` 中复用 `run_transient`。按需模式可搜索“大信号”“削顶”“压摆率”。不传 `large_signal` 时原有瞬态接口不变。仅支持带独立电压输入源、正负双电源和四个对地电压探针的已保存单文件 `.ms14`。需要可用的本地模型。操作始终在独立会话的临时副本内进行，不改变原工程或当前窗口。

> 检查增益为 3 的放大器能否在 1 kHz、4 V 峰值输入下带动 10 kΩ 和 470 Ω 负载。比较正负电源各为 15 V 和 12 V 的情况，定位削顶区间，核对两个方向的阶跃响应，只返回各工况结论。

可复现输入见[带负载的放大器网表](../examples/ac-feedback/loaded.cir)和[完整 MCP 请求参数](../examples/ac-feedback/large-signal.json)。使用本地 LM324AJ 模板生成工程时，依次为 in、out、vcc、vss 添加电压探针。示例的 R3 接在运放输出和地之间。使用实际路径和未创建的输出目录。示例故意包含会超差的低供电工况。

- 仅传 `project_path`、`output_dir`、`large_signal`，可另设 `timeout`。单次瞬态超时最多 60 秒，所有 worker 调用共享约 90 秒预算。请勿混用普通瞬态的输出、采样、重复运行等参数。任务最多安排 40 次瞬态。无自动超时重放。
- `source` 填独立电压源位号，`probes` 依次为输入、输出、正电源、负电源。每次仿真在同一时间轴采集四个通道，并核对实际输入与请求波形、电源与直流读回值。未找到通道、激励未生效、采样点被截断、读回不符或超时，返回 `unverified`。
- `gain` 是有符号闭环增益，`frequency_hz` 为 10 Hz 至 1 MHz 的正弦频率。`amplitudes_vpk` 是 1–10 个升序的正峰值，单位 V。`required_vpk` 必须在列表中，默认取最大一项。所有不高于要求的已测点和双向阶跃都必须通过。高于要求的压力测试可以失败。用 `refine` 在首个失败点和前一通过点之间最多二分 5 次，默认 0。若没有失败点，只报告测得的通过下界。若最低点失败，不给出通过下界。不推断未采样点或全频段。
- 每次驱动四周期等分段线性正弦。对最后两个周期按每周期 512 点插值再提取基波，增益误差默认上限 `gain_error_pct=2`。去掉输出直流和基波后，剩余有效值与基波有效值之比默认要求 `max_residual_pct=1`，该指标包含噪声和数值误差，不能直接当作 THD。输出落在距任一峰值 0.1% 峰峰值范围内的点占比达到 4% 时，报告 `flat_peak`。这是平顶筛查，不能单凭此项断定饱和或限流。正弦与阶跃的最小供电余量默认 `min_headroom_v=0`。
- `step_peak_v` 是双极阶跃的单边幅度。输入从负峰到正峰，再回负峰，每段保持 `hold_us`（默认 50 µs，范围 20–200 µs）。输入边沿约 0.1 µs。输出按目标增益和输入计算两个目标电平。按目标阶跃的 10%–90% 计算平均转换斜率，要求 `min_slew_v_us=0.3`，该值是本次闭环响应的下限要求。过冲相对于目标阶跃幅度，默认 `max_overshoot_pct=5`。从输入边沿起到最后一次超出误差带之后的首个采样点为建立时间，默认 `settling_band_pct=1`、`max_settling_us=25`。误差带按完整输出阶跃幅度计算，至少保留 20% 保持时间观察是否再次越界。
- 不填负载时保留原电路。要更换负载，同时提供 `load`（例如 R3）和 `loads_ohm`（最多 4 个正数）。仅支持从原生引脚识别出的简单单运放输出到地的独立电阻。报告的负载峰值电流按输出峰值除以该电阻计算，不含反馈支路电流。可选 `supplies` 使用下一节的 DC_POWER 双轨配置和本地编解码器，两个供电探针必须与本次通道匹配。
- 结果的 `cases` 按供电和负载列出 `clean_vpk`、`first_fail_vpk` 和最差方向的阶跃指标。`sine_faults` 指向首个未通过的压力点，具体要求是否达标请看 `pass`。`common_clean_vpk` 为各组已测通过下界的最小值。按需读取 `evidence.json` 和同目录下的四通道 CSV。宏模型结果不能替代实板、热设计、额定值或器件安全工作区核验。

## 元件容差、温漂和供电工况复验

使用开发版 `run_ac_sweep`。可以直接请求“对这个工程检查 R1、R2 各 ±1% 和两种供电，只有所有工况达标才算通过。结果仅告诉我最差项和改值”。工具复用前文的双探针及 `acceptance` 格式。提供 `corners` 后，默认仅验证。需要试改时同时提供 `adjust_component` 和 1–4 个 `candidate_values`，使用 SI 单位。仅在临时副本中施加工况，交付工程保留标称供电和获选元件的标称值。

以下示例可直接复制到 MCP 工具参数中，需替换工程、输出目录及探针名称。

| 示例 | 探针网络顺序 | 测试组合 |
| --- | --- | --- |
| [同相放大器参数](../examples/ac-feedback/amp-corners.json) | in、out、vcc、vss | 标称与 R1/R2 四组容差端点，分别在原供电和 ±12 V 下测量 |
| [反相低通参数](../examples/ac-feedback/filter-corners.json) | in、out | C1 标称、−1%、+1%，分别按 25°C、−20°C、70°C 换算 |

- `tolerances_pct` 为 1–3 个位号的独立正百分比。每组包含标称值及所有正负端点组合。没有列出的元件按原值。元件公差和温度系数由调用方提供，示例数字为演示假设。
- `passive_tempco_ppm_c` 和 `passive_temperatures_c` 成对使用，最多 4 个位号与 2 个额外温度。按 25°C 为基准，仿真值 = 标称值 × (1 + 有符号容差 / 100) × (1 + ppm/°C × (元件温度 − 25) × 10⁻⁶)。未启用 Multisim 全局温度，未改变运放模型温度。未设置温漂时记录中的 25°C 只表示计算基准。
- `supplies` 支持 1–2 路由本地模板生成的标量 DC_POWER 电源。每路指定一个独立电压探针 `probe` 和 1–2 个同极性电压 `values_v`。多路按相同下标配对，自动保留原供电组。需要本地 ewd/ewe 编解码器。程序核对副本与原工程引脚和标称参数，每次扫频前用直流工作点读回所有电源。电源类型不符、探针缺失、通道接反或读数不符时返回未判定。
- 三类工况取笛卡尔积。每个设计的工况数乘以原件、候选及预留的重开次数不得超过 48 次扫频，worker 共用约 90 秒预算。低通或高通的交点区间跨过门限时，最多补测两个门限频点。未能确认频率、读数不一致或带通宽度仍有歧义时返回未判定，不自动重放超时请求。
- 先剔除任何使同一工况下原合格指标超差的方案，再按各工况中最大的误差与容差之比排序。已通过时不保存新工程。有改善的副本仍可能是 `fail`。保存后以新的原生会话重放整组，逐条核对幅相曲线。只把所有已声明工况均合格的版本判为 `pass`。
- `baseline.nominal_pass` 只反映标称参数，`verdict` 为整组最终结论。`worst_case` 从 0 计数，`metric` 给出最差项，`error` 和 `limit` 对相位为度，其余为百分比。`sweeps` 和 `edge_probes` 统计已记录的完整结果。完整读回值和边界补测见本地 `evidence.json`。结果限于离散仿真工况，不能推断连续参数域的全局最坏点、良率或实板可靠性。

## 交流增益验收与改版

在当前开发版的 `full` 或 `core` 连接中使用 `run_ac_single_frequency`。按需模式可搜索“增益”。任务在独立会话中处理已保存的、带电压探针和 AC 激励的单文件 Multisim 工程。可以向客户端提出以下要求。

> 在这份低通电路的副本上，检查 1 kHz 下电压增益能否达到 0.80 V/V，允许相对误差 1%。若不通过，试改一个无源元件，保存后重开复验，并给我原值、改值和误差。

下例使用[首次验证的双探针 RC 工程](../examples/first-use/README.md)。工程路径和探针名称要与实际工程一致。每次使用尚不存在的输出目录。

```json
{
  "project_path": "D:/EDA/rc-1khz.ms14",
  "output_dir": "D:/EDA/results/gain-01",
  "output_names": ["V(OutProbe)", "V(OutProbe1)"],
  "frequency": 1000,
  "target_gain": 0.8,
  "tolerance_pct": 1
}
```

- `output_names` 必须按输入、输出顺序提供两个不同的电压通道。取同一次 AC 分析的复数相量，增益为 `|Vout / Vin|`，相对误差为 `100 × |增益 − 目标| / 目标`。误差等于限值也通过。目标用正数 V/V 表示，频率用 Hz 表示。不要用 dB 值直接代替线性增益。
- 已达标时立即结束。未达标时默认对最多 4 个可调 R、L、C 位号逐个试验，取原值 50% 到 150% 间的 E24 标称值，试验下一个元件前恢复前一个。超过 4 个时请指定 `adjust_component`。如只允许换 R1，可追加 `"adjust_component": "R1", "candidate_values": [1200, 1300, 1500]`。清单只接受 1 至 16 个正数，单位为 Ω、H 或 F。
- 只有相对误差减小才保存候选。系统用新的 worker 重开副本，比较导出的引脚连接、无源元件值、同频双通道幅值与相位。不会把修改写回原工程。工程依赖的外部模型需要在本机可用。不触发桌面操作，超时不重跑。
- `verdict=pass` 表示原件副本已达标，或改版重开后达标。`fail` 表示未达标，也可能包含已改善但仍不合格的 `candidate.ms14`。`unverified` 表示缺探针、无有效输入、超时、读回不一致等，不能当作电路不合格。检查 `stage`、`reason` 和 `message`。
- `responsive_parts` 表示单独试改时增益有变化的元件，`passing_parts_in_trials` 是曾使样本达标的位号。它们能提示调节方向，无法单独证明唯一故障原因。只有 `change` 对应的改版独立重开复验。完整数据见本地 `evidence.json`。默认不把全部候选读进对话。
- 本项核验单一频率的交流小信号增益，不推断截止频率、全频段稳定性、饱和、元件容差、功耗或实板表现。未传工程验收参数时，仍按原接口对已绑定工程执行单频分析。

## 一次调用复核 Multisim 工程

当前开发版扩展了 `run_transient`，保留原有工具名和调用方式。可以直接向客户端提出任务。

> 在一个新目录里复核这份 RC 电路，保留源文件，导出原理图，测量输出端 6 ms 内的峰峰值和有效值。只给我摘要和文件位置。

以下为客户端传给同一个工具的两种参数。使用按需清单时，可先搜索“工程验证”。普通模式只需一次工具调用。

**复核已保存的工程。** 本例对应[首次验证](../examples/first-use/README.md)保存的双探针工程。提供本机实际路径和输出名称，只有探针唯一时才省略 `output_name`。

```json
{
  "project_path": "D:/EDA/rc-1khz.ms14",
  "output_dir": "D:/EDA/results/rc-copy-01",
  "output_name": "V(OutProbe1)",
  "duration": 0.006,
  "sample_rate": 1000000,
  "num_samples": 6000,
  "max_points": 10000
}
```

**从网表绘制并复核。** 本例使用[1 kHz RC 输入](../examples/first-use/rc-1khz.cir)。需要本机模板包、编解码器和原生自动化。探针放置仍属实验能力。任务检查布局、重开后的元件和网络、引脚连接及指定探针，证据不足时停止。不要同时传入 `output_name`。精简的 `core` 配置没有原理图生成工具，请在 `experiment` 或 `full` 中使用网表模式。

```json
{
  "netlist": "* 1 kHz unloaded RC low-pass, peak amplitudes in volts\nV1 in 0 DC 0 AC 1 SIN(0 1 1000)\nR1 in out 1.6k\nC1 out 0 100n\n.end\n",
  "probe_net": "out",
  "output_dir": "D:/EDA/results/rc-new-01",
  "duration": 0.006,
  "sample_rate": 1000000,
  "num_samples": 6000,
  "max_points": 10000
}
```

- 隔离任务要求 `output_dir` 尚不存在。工程模式只复制单个 `.ms14`，不复制相对引用的模型库或其他依赖。需自行提供完整的模型环境。原生宿主忙时不会接管其他工程。若要仿真已经绑定的当前工程，沿用不含这四个新参数的调用。
- 成功时目录内包含 `circuit.ms14`、`schematic.png`、`waveform.csv` 和 `summary.json`。网表模式另存布局和拓扑检查证据。默认不返回原始采样行，需要时显式传 `compact=false`。
- 仅接受时间轴严格递增、覆盖请求时长、未抽稀且数值有限的波形。若返回 `required_points`，说明本次点数超出指定上限，不能把抽样摘要当作完整波形。新任务的 `max_points` 最大 100000，`timeout` 最大 80 秒，禁止循环触发。
- 峰峰值取原生采样的最大值减最小值。有效值按相邻采样点之间的线性插值积分，适用于非均匀时间步。两者覆盖整个仿真窗口，包含启动瞬态。任务成功说明取得了完整结果，电路是否满足设计要求还要对照具体指标。
- 失败时看 `stage`、`message` 和可用的 `diagnostic`。探针有歧义时最多列出 8 个候选。仅在只读导图明确被拒绝为忙且无目标文件时，重新核对绑定并重试一次。仿真超时不自动重跑。发生错误时保留已产生的部分文件，不能只根据存在图片或工程文件判定成功。

## 按需加载工具

已有连接的默认清单保持不变。确认宿主能接收工具清单变更并重新调用 `tools/list` 后，可为该连接单独启用。

```powershell
python -m multisim_mcp config --client qwen --platform multisim --on-demand --output ./eda-small.json
python -m multisim_mcp doctor --client qwen --config ./eda-small.json --lang zh --json
```

`install.py`、`tools/generate_agent_config.py`、`serve` 也支持 `--on-demand`。旧入口 `tools/install-agent.ps1` 使用 `-OnDemand`。已有连接可在服务环境中加入 `MULTISIM_MCP_ON_DEMAND=1`。宿主不能刷新时移除该变量或改为 `0`，重启该 MCP 连接即可。

当平台与工具配置的交集大于 6 项时，初始仅列出 `runtime_status` 和 `discover_tools`。其余连接直接列出原有工具。每个 stdio 进程独立保存当前页。一次命中最多显示 6 项业务工具，原有平台和工具范围仍生效。

1. 调用 `discover_tools`，传入 `{"query":"连接 截图 仿真"}`。支持中英文关键词和完整工具名。查询 `*` 后可用返回的 `next_offset` 作为下一次请求的 `offset`。
2. 宿主刷新 `tools/list` 取得工具参数，仍按原工具名、参数和授权规则调用。搜索本身不执行工程操作。搜索命中会替换上一页，未命中会保留上一页。
3. 如需从其他页面返回仿真页，可再次搜索。避免并行发送会互相替换的搜索。工具可见性只用于减少上下文，不替代授权。

## 分开选择客户端、模型和 EDA

| 选择 | 负责什么 | 修改时保持不变的部分 |
| --- | --- | --- |
| `--client` | 宿主配置格式、连接超时、摘要偏好 | 电路和仿真器 |
| `--model-provider` | 可选的宿主模型、API 地址和密钥环境变量名 | MCP 启动命令、工具及 EDA 环境 |
| `--platform` | 后端、可见工具、运行时路径和 worker | 模型设置和宿主格式 |

一般只选客户端和平台，沿用客户端自己的模型。需要同时生成 Qwen Code 的模型设置时，可用下面的命令。两条命令生成的 `mcpServers` 一致。

```powershell
python -m multisim_mcp config --client qwen --platform kicad
python -m multisim_mcp config --client qwen --platform kicad --model-provider hunyuan
```

`install.py` 和 `tools/generate_agent_config.py` 也接受 `--model-provider`、`--model-id`、`--model-base-url`。模型连接使用 OpenAI 兼容接口。自定义地址需显式指定，不要把密钥放进地址。比如选 `grok` 提供方时需要提供账号可用的 `--model-id`。选 `qwen` 提供方时需要提供工作空间的 `--model-base-url`。旧写法 `--client hunyuan` 等价于 `--client qwen-code --model-provider hunyuan`。

其他宿主在自己的设置里管理模型。对它们显式传模型参数会在安装前报错，避免生成看似有效、实际未生效的设置。CC Switch 负责导入和同步，最终执行工具的是接收配置的客户端。下方的工作台提供方配置独立保存。

## 按平台生成

在仓库根目录用当前 Python 环境执行一条命令。下面几种组合都使用同一个包。

```powershell
python install.py multisim --client qwen
python install.py kicad --client claude-code
python install.py lceda-pro --client workbuddy
python install.py ngspice --client grok
python install.py --client cc-switch
```

指定平台只展示对应工具。省略平台生成通用连接。Multisim 使用 Windows 32 位 worker，64 位前端可追加 `--worker-python "D:\path\python.exe"`。其他平台不需要该 worker。首次生成后按终端打印的文件位置导入。使用已有项目配置时，合并对应服务即可，保留其他服务器和安全设置。

已经从当前源码安装 Python 包时，可以只生成片段。通过 `--tool-profile` 限制工具清单前，请确认所需工具仍可用。

```powershell
python -m multisim_mcp config --platform multisim --client claude-code --output ./eda-claude.json
python -m multisim_mcp config --platform multisim --client grok --output ./eda-grok.toml
python -m multisim_mcp config --platform multisim --client hunyuan --output ./eda-hunyuan.json
```

| 客户端参数 | 导入位置及验证方法 |
| --- | --- |
| `qwen` 或 `qwen-code` | 合并到 [Qwen Code](https://qwenlm.github.io/qwen-code-docs/en/users/features/mcp/) 的 `~/.qwen/settings.json` 或项目 `.qwen/settings.json`，通过 `qwen mcp list` 检查。 |
| `claude-code` | 合并到 [Claude Code](https://code.claude.com/docs/en/mcp) 项目根目录的 `.mcp.json`，通过 `claude mcp list` 检查。项目配置可能等待用户批准。 |
| `grok` | 把 TOML 表加入 [Grok Build 终端](https://docs.grok.com/build/features/mcp-servers) 的 `~/.grok/config.toml`。用 `grok mcp doctor` 检查。 |
| `grok-ui` | [官方桌面安装入口](https://docs.grok.com/build/agents-window/help/getting-started/install) 指向 Cursor。把 JSON 服务合并到 [Agents Window](https://docs.grok.com/build/agents-window/mcp) 的 ~/.cursor/mcp.json，避免与 Grok CLI 的 TOML 混用。 |
| `workbuddy` | 在 [WorkBuddy 连接器](https://open.workbuddy.cn/docs/connector) 中添加自定义 MCP，将 `mcpServers` 条目合并到 `mcp.json`。使用支持本地 stdio 的桌面端。 |
| `cc-switch` | 在 [CC Switch](https://github.com/farion1231/cc-switch/blob/main/docs/user-manual/en/3-extensions/3.1-mcp.md) 的 MCP 管理中新增服务并粘贴完整 JSON。单服务编辑器只粘贴该服务对象。只向需要的客户端同步，避免直接注册和同步重复。 |
| `hunyuan` | 使用 [Qwen Code 模型提供方](https://qwenlm.github.io/qwen-code-docs/en/users/configuration/model-providers/) 连接 [腾讯混元](https://cloud.tencent.com/document/product/1729/111007)，本机运行 EDA-mcp。新建的独立配置需要合并 `modelProviders`、`model`、`security.auth` 和 `mcpServers`。已有配置请追加模型并用 `/model` 选择，避免改动其他模型。密钥通过宿主环境变量 `HUNYUAN_API_KEY` 提供。 |

支持 `claudecode`、`clawcode`、`qwencode`、`gork`、`grok-build`、`workbody`、`ccswitch`、`混元` 别名。旧版 `tools/install-agent.ps1` 及 `tools/generate_agent_config.py` 保留历史名称。旧脚本的 `chatgpt`、`deepseek` 生成通用本地 JSON，不能据此判定云端聊天产品支持本地 stdio。DSH 仍使用独立的 `deepseek-harness` 接入。

## 独立的工作台模型配置

只有使用本项目工作台或自主设计命令时才需要这一步。以下命令默认预览，确认后加 `--apply` 才会写入工作台配置。不会把密钥值存进 JSON。自动发现时优先保留原来的提供方顺序。

| 提供方 | 预览命令 | 环境变量 |
| --- | --- | --- |
| [通义千问](https://help.aliyun.com/en/model-studio/base-url) | `python -m multisim_mcp configure --provider qwen` | `DASHSCOPE_API_KEY`、工作空间的 `DASHSCOPE_BASE_URL`，可用 `QWEN_MODEL` 指定型号 |
| [腾讯混元](https://cloud.tencent.com/document/product/1729/111007) | `python -m multisim_mcp configure --provider hunyuan` | `HUNYUAN_API_KEY`，可选 `HUNYUAN_MODEL`、`HUNYUAN_BASE_URL` |
| [Grok](https://docs.x.ai/developers/rest-api-reference/inference/chat) | `python -m multisim_mcp configure --provider grok` | `XAI_API_KEY`、账号可用的 `XAI_MODEL`，可选 `XAI_BASE_URL` |

模型列表探测与推理是两种请求。提供方不支持 `/models` 时，单次列表探测失败无法证明推理不可用。使用云模型会将提示及返回给模型的工具结果交给相应服务，敏感工程应遵守组织的数据规则。

## 桌面端验证边界

| 客户端 | 可核验的结果 | 还需要单独核对 |
| --- | --- | --- |
| WorkBuddy 5.12.3 | 独立用户目录下，读取 `~/.workbuddy/mcp.json` 后识别了 0、1 和 2 个用户服务。 | 未登录环境没有观察到 EDA 服务握手。配置条目数量不能证明工具可调用。 |
| CC Switch 3.20.3 | 从独立 Claude 配置导入一个服务，保存的命令、参数、环境和 Claude 启用状态均符合预期。 | 已有数据库的合并及其他宿主的实际执行需另测。 |
| Grok 桌面入口 Cursor 3.34.14 | 客户端主动完成 `initialize` 和 `tools/list`，Multisim 连接返回 44 个工具。 | 模型推理、账号权限与工具执行各自独立。 |

接入验证可在启动命令前临时加一层透明的 stdio 记录器，只记握手方法、协议版本和工具数量。不要记录请求参数、密钥和电路内容。发现服务启动失败时，先核对模型宿主日志是否真的启动了子进程，再用同一连接在本地验证 MCP。避免重复注册或自动授权工具。

## 首次验收

让客户端调用 `runtime_status` 核对平台和可见工具。Multisim 仿真需要先成功打开指定文件。上述新客户端默认返回瞬态摘要，有需要时才传 `compact=false` 请求数据。后台执行保持独立桌面隔离。禁止用桌面操作替代连接修复。配置文件包含本机绝对路径，不应提交进共享仓库。
