# DeepSeek 与 DeepSeek Harness 适配

本文说明 Multisim MCP 如何接入 DeepSeek 模型和 DeepSeek 官方 Harness，
并记录当前兼容边界。DeepSeek API 和 DeepSeek Harness 是两层不同能力：

- DeepSeek API 提供模型、推理和函数工具调用；
- DeepSeek Harness (`dsh`) 提供代理循环、工具、会话、审批和 Web UI；
- Multisim MCP 继续作为本地工程工具服务器，不保存模型 API Key。

## 当前兼容基线

1.3.2 插件对 DSH 和 MCP Client 声明的版本范围为 `>=0.2.1-rc.2 <0.3.0`。仓库持续测试固定基线 `0.2.1-rc.2`，另在 `0.2.2-rc.5` 上从 npm 安装并验证过运行时调用。每次升级宿主后，可按下文复查实际注册结果。[插件清单](../integrations/deepseek-harness/package.json)

已确认的 MCP Client 行为：

- 支持 `stdio` 和 `streamable-http`；
- 外部工具注册为 `mcp__<serverName>__<rawName>`；
- 支持工具列表变化、断线重连、超时和完整世代替换；
- 当前只桥接 MCP Tools；Resources 和 Prompts 尚无 Harness 消费接口；
- 工具结果保留结构化内容，但较大的二进制产物不应直接进入模型上下文。

因此目前可直接使用 Multisim MCP 的工具层；实验 Resource 已有 Tool 等价入口，
五个 MCP Prompt 也已经通过 Harness Skill Bundle 提供等价工作流。

### 安装后必须核对的两件事（实测）

只执行 `dsh plugin --profile <p> add ...` 往往**不会**让 `mcp__multisim__*` 出现，
而且**没有任何错误日志**。两个原因都已实测复现：

1. **bundle 必须列入 `dsh.profile.bundles`**。profile 下 `cordis.yml` 说明配置树由
   "`dsh.profile.bundles` 中每个 bundle 的 patch，再加 `cordis.patch.yml`"组成；
   仅存在于 `dependencies` 的包，其 `cordis.patch.yml` 不会被执行。
2. **`@deepseek-ai/dsh-mcp-client` 必须与宿主同版本**。它声明的 9 个 peer 依赖全部
   指向宿主核心包，靠宿主路由解析。宿主版本见
   `~/.dsh/dsh-runtimes/dsh-primary-runtime/runtime.json` 的 `desktopVersion`；
   profile 实装版本与 `pnpm-workspace.yaml` 的 override 都必须等于它。

宿主随 Harness 更新升版后（例如 `0.2.1-rc.2` → `0.2.1-rc.3`），若 override 未同步，
就会出现"工具全部 unknown tool 且无日志"；同步版本并重启 profile 后即恢复。因此每次
升级 Harness 后请重新核对插件声明的 `engines.dsh` 与实装 client 版本。

上游资料：

- <https://github.com/deepseek-ai/deepseek-harness>
- <https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/mcp/mcp-client/README.zh.md>
- <https://github.com/deepseek-ai/deepseek-harness/blob/master/apps/cli/README.zh.md>
- <https://github.com/deepseek-ai/deepseek-harness/blob/master/apps/cli/reference/README.zh.md>
- <https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/subsystems/skills.zh.md>
- <https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/subsystems/workflow.zh.md>
- <https://api-docs.deepseek.com/api/create-chat-completion/>

## 生成 Harness 配置片段

使用安装了 `multisim-mcp` 的 32 位 Python 运行：

```powershell
C:\path\to\python32\Scripts\multisim-mcp.exe config `
  --client deepseek-harness `
  --python C:\path\to\python32\python.exe `
  --template-dir C:\MultisimMcp\component-pack `
  --work-dir C:\msre_exp `
  --artifact-export-dir C:\MultisimMcp\exports `
  --tool-profile experiment
```

命令输出一个 Cordis 插件配置片段，不会修改 Harness 的现有 profile，
也不会读取或输出 `DEEPSEEK_API_KEY`。把片段加入所选 profile 的 Cordis
配置层后，可用以下命令检查最终组合：

```powershell
dsh --profile web --dump-config
```

片段形状：

```yaml
- insert:
    - id: "mcp-multisim"
      name: "@deepseek-ai/dsh-mcp-client"
      config:
        serverName: "multisim"
        transport: "stdio"
        command: "C:\\path\\to\\python32\\python.exe"
        args:
          - "-m"
          - "multisim_mcp.server"
        env:
          MULTISIM_MCP_ARTIFACT_EXPORT_DIR: "C:\\MultisimMcp\\exports"
          MULTISIM_MCP_TEMPLATE_DIR: "C:\\MultisimMcp\\component-pack"
          MULTISIM_MCP_TOOL_PROFILE: "experiment"
          MULTISIM_MCP_WORKDIR: "C:\\msre_exp"
        failOnStartupError: true
        toolCallTimeoutMs: 120000
        reconnect:
          enabled: true
          initialDelayMs: 500
          maxDelayMs: 30000
          maxAttempts: 10
```

Harness 的 `serverName` 当前只接受 1--32 个字母、数字、下划线或连字符；
配置生成器会单独执行这个限制，不会生成上游无法加载的名称。

## DeepSeek API Key 边界

正确的凭据流向：

```text
DEEPSEEK_API_KEY -> DeepSeek Harness -> DeepSeek API
Multisim license -> local Multisim installation -> 32-bit worker
```

不要把 `DEEPSEEK_API_KEY` 放入 Multisim MCP 的 `env`、实验 manifest、报告
或诊断输出。Multisim MCP 不需要也不应该直接调用模型 API。

## 模型与工具规模

DeepSeek Chat Completions 当前允许最多 128 个函数工具，函数名最长 64 个
字符。当前源码的完整工具集含 128 个工具，完整 schema 会占用模型
上下文，也会降低工具选择稳定性。当前已经提供以下服务端 Tool Profile：

| Profile | 工具数 | 用途 |
| --- | ---: | --- |
| `core` | 36 | 确定性设计诊断、连接、电路检查、SPICE 兼容性审计、文件和基础仿真 |
| `experiment` | 98 | 已绑定工程单次瞬态仿真、 设计诊断、技术方案规划、方案选择、电气规格准备、逻辑网表草案、器件候选与额定值解析、器件解析明确审批、受限引脚级网表预览、网表人工确认、仿真计划审批、电路生成、多板 DC 原生验收、电桥前置放大器误差预算、行为级参考实验、实验任务、SPICE 审计、测量、验证、报告和产物访问 |
| `optimization` | 73 | 设计诊断、技术方案规划、方案选择、电气规格准备、逻辑网表草案、器件候选与额定值解析、器件解析明确审批、受限引脚级网表预览、网表人工确认、仿真计划审批、同步/持久自治纠错、参数/拓扑全局优化、完整设计比较、SPICE 审计、基础仿真、指标验证、实验扫描和产物访问 |
| `full` | 128 | 完整兼容模式，也是默认值 |

通过配置生成器的 `--tool-profile` 设置，或手工设置
`MULTISIM_MCP_TOOL_PROFILE`。Profile 在服务端生成稳定的 `tools/list`；没有被
选择的工具不会注册到该进程，但原有 Python 内部调用保持不变。`runtime_status`
会返回当前 profile、工具数和可选 profile。

Harness bundle 默认使用 `experiment`，因此需要让 Agent 发现有预算参数优化时，应在
启动 profile 前设置 `MULTISIM_MCP_TOOL_PROFILE=optimization`（或 `full`）。
对于新需求，Agent 应先调用 `plan_design_options` 展示 2--4 个技术方案并等待用户
确认 `plan_id` 与 `option_id`，再调用 `select_design_option` 校验摘要并锁定交接，随后
用 `prepare_design_specification` 补齐并审阅电气参数；用户明确确认规格摘要后，调用
`prepare_netlist_draft` 查看不可执行的逻辑模块网络、待选器件和派生约束，再用
`resolve_component_requirements` 查看候选族、额定值计算和模型来源状态；完成选择后用
`approve_component_resolution` 绑定人工审阅凭证。这些前置工具都不生成 SPICE、原理图、
文件或仿真。审批完成后，仅当方案在支持矩阵中时调用 `compile_executable_netlist` 生成
内存中的引脚级 `CircuitDesign` / SPICE 预览；当前支持 `signal-passive` 与显式理想运放的
`signal-active`。有源模板的范围和原生未验收状态见
[`ACTIVE_SIGNAL_COMPILER.md`](ACTIVE_SIGNAL_COMPILER.md)；结果必须再经
`approve_executable_netlist` 人工确认，且不能直接仿真。契约和示例见
[`DESIGN_PLANNING.md`](DESIGN_PLANNING.md)。
成图时把完整编译预览作为 `executable_netlist`、审批凭证作为 `netlist_approval`，并将
预览中的 `spice_netlist` 原样传给 `create_schematic_from_netlist`；它会在写入 `.ms14` 前
重新验证摘要，缺少凭证或网表被改动会失败关闭，成功也不会启动仿真。
随后用 `approve_simulation_plan` 将同一网表审批绑定到经过安全校验的 `ExperimentSpec`，
明确确认分析命令、测量信号和验收限制；执行时把三份凭证交给
`run_verified_circuit_experiment`，入口会在成图和仿真前再次验证，任何改动都会失败关闭。
`optimize_design` 会写完整实验与优化证据，但不会修改源设计；选中的补丁仍需在模型外
通过本机审批流程提交。它支持 E12/E24/E48/E96 范围、料号/库存/单价和采购硬约束；
较长搜索应使用 `submit_design_optimization`，随后通过现有 job 工具查询、取消或重试。
MCP 重新连接后任务记录和候选级检查点仍可恢复。规范见
[`DESIGN_OPTIMIZATION.md`](DESIGN_OPTIMIZATION.md)。
对已枚举但无法直接导出数字输出的本地 `DFF8/7474N` 载体，可在
`experiment` profile 中使用 `build_behavioral_reference` 预览转换，或使用
`run_behavioral_reference` 一步显式转换并运行 ngspice 行为级参考。该路径不会修改
源设计、不会静默切换后端，也不构成原生 74LS74 时序/电气等价证据。
`compare_design_variants` 同样位于 `optimization` / `full`，用于在一个验收计划下比较
2–16 个完整设计或拓扑，不会自动采纳排名第一的版本。规范见
[`DESIGN_COMPARISON.md`](DESIGN_COMPARISON.md)。
`diagnose_design` 在四个 profile 中都可发现；它不调用模型、不启动 COM，也不修改
设计。附加实验目录时，只有目录 manifest 完整且保存的规范化网表与输入设计匹配，
才会使用验收、日志和工作点证据。详见
[`DESIGN_DIAGNOSIS.md`](DESIGN_DIAGNOSIS.md)。
`evaluate_design_patch` 位于 `experiment` / `optimization` / `full`。它固定运行原设计与
一个明确内存候选，在同一硬性验收计划下输出前后诊断、逆补丁和完整证据，但不自动
采用候选。详见 [`DESIGN_PATCH_EVALUATION.md`](DESIGN_PATCH_EVALUATION.md)。

Tool Profile 是上下文与工作流优化机制，不是安全权限系统。任意命令、路径边界、
输出目录和危险功能仍由现有安全策略独立控制。

## Resources 和 Prompts 的兼容

Harness 当前不消费 MCP Resources 和 Prompts。现已提供四个 Tool 等价入口：

- `list_experiment_artifacts`：列出名称、URI、MIME、大小和 SHA-256；
- `read_experiment_artifact`：只读取有界文本或分页内容；
- `export_experiment_artifact`：把二进制产物复制到用户批准的位置；
- `get_experiment_summary`：汇总测量、验证和报告入口；

其中 `read_experiment_artifact` 只接受固定文本产物，并以字符偏移分页；二进制
产物不会以内联 base64 返回。`export_experiment_artifact` 只允许复制固定产物到
`MULTISIM_MCP_ARTIFACT_EXPORT_DIR` 下的相对子目录，默认拒绝覆盖。该目录必须由
用户或客户端配置明确批准。

## 安装 Harness Skill Bundle

在 Harness 项目根目录运行：

```powershell
multisim-mcp harness-skills --output .dsh/skills
```

安装器会写入五个随 Python 包版本化发布的项目级 Skill：

- `/multisim-create-experiment`：根据需求创建并运行实验；
- `/multisim-debug-circuit`：诊断电路、证据和失败原因；
- `/multisim-compare-experiments`：比较两个实验及其产物；
- `/multisim-write-lab-report`：基于已记录证据编写实验报告；
- `/multisim-verify-requirements`：逐条验证工程指标。

Harness 会从项目的 `.dsh/skills` 自动发现这些 Skill。用户可以用上述斜杠名称
显式调用，模型也可以根据 Skill 描述自行加载。MCP 工具在 Harness 中通常显示为
`mcp__multisim__<tool-name>`；Skill 正文使用原始工具名描述步骤，避免把
`serverName` 硬编码进工作流。

安装器默认拒绝覆盖已有 `SKILL.md`。只有明确希望恢复打包版本时才使用
`--force`；自动化环境可增加 `--json` 获得稳定的安装结果。之所以采用 Skill
而不是动态 Workflow，是因为这五项能力是固定、可审查的实验说明。Harness 的
Workflow seam 更适合由模型生成编排脚本和子代理的动态任务，后续复杂优化流程
确有这种需求时再单独引入。

## 独立 Harness Bundle

`multisim-mcp-dsh-plugin@1.3.2` 已在 npm 发布。把解释器路径换成本机已准备好的 32 位 Python 环境，然后在同一窗口运行以下命令。

```powershell
$env:MULTISIM_MCP_PYTHON = "C:\path\to\python32\python.exe"
& $env:MULTISIM_MCP_PYTHON -m pip install "multisim-mcp==1.3.2"
dsh plugin --profile web add "multisim-mcp-dsh-plugin@1.3.2"
dsh web --dump-config
dsh web
```

重启后在 web profile 调用 `mcp__multisim__runtime_status`。核对前端版本、worker 版本及 `worker_version_check`。配置只把项目运行参数传给 MCP 子进程。文件安装及 64 位前端的配置见[插件安装说明](../integrations/deepseek-harness/README.md)。

## 官方 dsh 端到端烟雾测试

维护者可以运行：

```powershell
python tools/smoke_deepseek_harness.py --json
```

该脚本使用临时 `DSH_HOME`，删除子进程环境中的 `DEEPSEEK_API_KEY`，强制关闭
Harness 遥测，并固定运行 `@deepseek-ai/dsh@0.2.1-rc.2`。它先验证配置组合，再
启动 Web profile；由于 MCP 配置启用了 `failOnStartupError`，只有官方 MCP Client
成功连接、完成初始工具同步并且 Web 服务就绪才算通过。脚本不执行模型请求，也不
需要 DeepSeek API Key。

真实启动测试只在每周或手动 GitHub Workflow 中运行，避免 npm 首次下载时间和
上游注册表波动拖慢普通 PR。它与非阻塞的版本漂移检查不同：固定版真实启动失败会
让烟雾测试 job 失败，作为需要处理的兼容信号。

PDF、图片、raw 和 `.ms14` 默认只返回元数据与本地引用，不应把完整 base64
塞入模型历史。所有路径继续经过实验注册表和工作区边界检查。

## 验证矩阵

每个已支持的 Harness 基线应验证：

1. stdio initialize 和分页 `tools/list`；
2. `runtime_status` 和一个无 COM 工具调用；
3. Windows 32 位环境中的持久实验提交与状态查询；
4. 工具名不超过 DeepSeek 函数命名限制；
5. 工具参数 schema 能被 Harness 接受；
6. 子进程崩溃后的重连不会重复注册工具；
7. stdout 没有日志、编码或 pywin32 诊断污染；
8. 配置和产物中不存在 DeepSeek API Key。

固定版本测试负责发布门禁；跟踪 Harness 最新版本的定时任务只报告兼容
状态，不应在上游发生破坏性变更时阻塞 Multisim MCP 的普通提交。

## 版本门禁与上游监控

仓库使用 [`compatibility/deepseek-harness.json`](../compatibility/deepseek-harness.json)
记录已验证基线。当前固定值包括 Harness 与 MCP Client `0.2.1-rc.2`、Node
`^22.19.0 || >=24.0.0`、pnpm `11.28.5` 和上游 MCP Client `2.2.0`。

维护者可以执行确定性的本地契约检查；该命令不访问网络：

```powershell
python tools/check_deepseek_harness_compat.py --json
```

准备发布或调整固定版本时，执行严格上游检查：

```powershell
python tools/check_deepseek_harness_compat.py --check-upstream --json
```

每周 GitHub Actions 使用 `--warn-only` 比较官方仓库。版本、Node 范围、包管理器、
MCP Client 名称或 MCP SDK 范围发生变化时，它会写入 Job Summary，但不阻塞普通
开发。出现漂移不等于已经不兼容；维护者需要先运行 stdio、工具 schema、Skill
发现和 Windows 32 位实验矩阵，再更新固定值与核对日期。

## 独立平台中的 DeepSeek

第一版通用 `ModelProvider` 已通过 OpenAI-compatible Chat Completions 接入
DeepSeek，负责严格消息、用量、取消、显式回退和有界工具循环，不负责电路或仿真
逻辑。当前 CLI 不公开工具，库级工具循环也要求逐项白名单与独立参数验证；后续由
可视化工作台绑定受约束的 EDA 应用服务。同一 EDA Core 仍必须可以由 DeepSeek、
其他模型或完全无模型的确定性脚本调用。详见
[`MODEL_PROVIDER_RUNTIME.md`](MODEL_PROVIDER_RUNTIME.md)。

## English summary

DeepSeek is a model provider; DeepSeek Harness is an agent runtime. The initial
integration generates a version-gated Cordis MCP client fragment and keeps all
model credentials outside Multisim MCP. The current Harness bridge consumes MCP
tools but not resources or prompts. Bounded artifact tools, tool profiles, and a
five-skill project bundle now provide equivalent access. Pinned compatibility
checks now cover the local contract, while real Windows Harness
execution remains part of the release matrix. A separate bounded provider
runtime now supports direct DeepSeek calls without coupling model formats to the
EDA core.

## 当前工程的后台仿真

在默认 `experiment` 配置中，使用 `open_circuit` 成功绑定指定文件后，直接调用 `run_transient`。这里的当前工程只指本次 MCP 会话绑定的工程。Windows 后台进程在独立桌面启动，不切换用户桌面。工具不会接管用户已打开的窗口。若目标工程无法绑定，旧绑定会失效。

- 探针唯一时可省略名称。多个候选时由代理调用 `enum_outputs` 核对通道。不会自动选第一条曲线。
- 默认只返回时间范围、点数、所返采样点的极值和末值。用 `compact=false` 可取得数据行，仍受 `max_points` 限制。降采样后的极值不能用于确认窄脉冲峰值。
- 本配置只允许单次仿真，等待上限 80 秒。普通超时会尝试停止本次运行并撤销请求。检查 `stop_succeeded` 和 `request_cleared`。后台进程超时意味着结果未知，下一次调用会重新启动进程，须重新绑定工程。禁止自动重放。
- 若提示其他会话正在使用 Multisim，保留原工程与任务。可继续离线生成或检查文件。截图只使用工程导出，禁止模拟键鼠、切换窗口和抓取桌面。
