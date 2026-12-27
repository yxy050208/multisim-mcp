# EDA-mcp 的 DeepSeek Harness 插件

DSH 通过 stdio 调用 Python 核心，默认以 `experiment` 配置注册 `mcp__multisim__*` 工具。

使用同版的 Python 核心和 DSH 插件。离线安装可从同一 GitHub Release 下载 wheel 和插件 tgz。

## 从 PyPI 和 npm 安装已发布的 1.3.4

请同步升级前端和 32 位 worker。保留原有模板目录，1.3.4 会在后台检查支持的 Multisim 14.3 模板包，从本机授权来源补齐缺项，并保留原包供回退。

在已装 Multisim 的 Windows 主机上，下例使用已准备好的 32 位 Python 环境。把解释器路径替换为本机路径，在同一个 PowerShell 窗口启动或重启 web profile。

```powershell
$env:MULTISIM_MCP_PYTHON = "C:\path\to\python32\python.exe"
& $env:MULTISIM_MCP_PYTHON -m pip install "multisim-mcp==1.3.4"
dsh plugin --profile web add "multisim-mcp-dsh-plugin@1.3.4"
dsh web --dump-config
dsh web
```

在该 profile 中调用 `mcp__multisim__runtime_status`，核对 `api_contract.server_version` 与 `multisim_mcp` 均为 `1.3.4`，并确认 `worker_version_check.status` 为 `match`。使用 64 位前端时，另以 `MULTISIM_MCP_WORKER_PYTHON` 指定安装同版核心的 32 位解释器。

也可从同一 [GitHub Release](https://github.com/yxy050208/multisim-mcp/releases/tag/v1.3.4) 下载 wheel、插件归档与 SHA-256 清单，在本地校验后从文件安装。

```powershell
& $env:MULTISIM_MCP_PYTHON -m pip install .\multisim_mcp-1.3.4-py3-none-any.whl
dsh plugin --profile web add (Resolve-Path .\multisim-mcp-dsh-plugin-1.3.4.tgz).Path
```

### 安装陷阱（实测记录，务必逐条核对）

只执行 `dsh plugin ... add` 常常**不会**让 `mcp__multisim__*` 出现，而且
**不产生任何错误日志**——工具就是静默缺失。以下两条是硬性要求。

**① bundle 必须进入 `dsh.profile.bundles`。**
`pnpm add` / `dsh plugin add` 只会写进 `dependencies`，而 profile 目录下
`cordis.yml` 的规则是"由 `dsh.profile.bundles` 中每个 bundle 的 patch，再加
`cordis.patch.yml`"组成。只进 `dependencies` 的包，其 `cordis.patch.yml`
不会被执行。确认 `profiles/<profile>/package.json` 里有：

```json
"dsh": {
  "profile": {
    "bundles": ["...", "multisim-mcp-dsh-plugin"]
  }
}
```

**② `@deepseek-ai/dsh-mcp-client` 必须与宿主同版本。**
该包有 9 个 peer 依赖全部指向宿主核心包（`cordis`、`dsh-llm`、`dsh-scope`、
`dsh-tools`、`dsh-timeout`、`dsh-attachment`、`dsh-subprocess`、
`dsh-mcp-resources`、`dsh-system-prompt`），靠宿主路由解析。宿主版本由
`~/.dsh/dsh-runtimes/dsh-primary-runtime/runtime.json` 的 `desktopVersion`
给出；profile 中安装的 client 及 `pnpm-workspace.yaml` 里的 override 必须与之
一致，否则节点激活失败且依然无日志：

```powershell
(Get-Content "$env:USERPROFILE\.dsh\dsh-runtimes\dsh-primary-runtime\runtime.json" -Raw |
  ConvertFrom-Json).desktopVersion     # 例：0.2.1-rc.3
```

```yaml
# pnpm-workspace.yaml
overrides:
  '@deepseek-ai/dsh-mcp-client': 0.2.1-rc.3   # 与上面的 desktopVersion 相同
```

已验证的症状：宿主自动升级到 `0.2.1-rc.3` 而 override 仍固定 `0.2.1-rc.2` 时，
所有 `mcp__multisim__*` 变为 unknown tool；把 override 与实装版本同步到
`0.2.1-rc.3` 并重启 profile 后立即恢复（同 profile 下 92 个工具全部注册，进程链为
`DSH host → python -m multisim_mcp.server → com_worker`）。

因为宿主小版本会随 Harness 更新变化，升级 Harness 后请重新核对这两条。

维护者发布前必须运行 Registry 与包边界守卫。首次发布需要本地 2FA；后续版本使用
OIDC 暂存并由维护者 2FA 审批。完整步骤见
[`docs/DEEPSEEK_HARNESS_NPM_RELEASE.md`](../../docs/DEEPSEEK_HARNESS_NPM_RELEASE.md)。

可选环境变量：

- `MULTISIM_MCP_TOOL_PROFILE`：`core`、`experiment`、`optimization` 或 `full`；
  `experiment` profile 还包含 `build_behavioral_reference` 和
  `run_behavioral_reference`，用于明确的 DFF 行为级 ngspice 参考实验；
  使用 `optimize_design`、`global_optimize_design`、`autonomous_correct_design`、
  `submit_global_optimization`、`submit_autonomous_correction` 或
  `compare_design_variants` 时选择 `optimization`（或 `full`）；
  `evaluate_design_patch` 在 `experiment`、`optimization` 和 `full` 中可用；
  `diagnose_design` 在四种 profile 中均可用；
- `MULTISIM_MCP_TEMPLATE_DIR` 指向原有本机模板目录。1.3.4 会在后台检查支持的 14.3 本机包。运行 `runtime_status` 可查看 `template_maintenance`。
- 未设置模板目录时，首次生成电路可用本机授权样例和 ewd/ewe 在隔离桌面自动初始化，`MULTISIM_MCP_PACK_HOME` 可指定存放目录。实验模式默认返回精简诊断，传 `compact=false` 获取完整结果。
- `MULTISIM_MCP_TEMPLATE_AUTO_REPAIR=0` 可关闭自动补齐。自定义目录可设置 `MULTISIM_MCP_SAMPLES_ROOT` 和 `MULTISIM_MCP_LICENSED_PACK`。编解码器可通过 `MULTISIM_MCP_EWD`、`MULTISIM_MCP_EWE` 指定。详见[本机模板维护](../../docs/NATIVE_COMPONENT_PROBING.md)。
- `MULTISIM_MCP_WORKDIR`：实验工作目录；
- `MULTISIM_MCP_ARTIFACT_EXPORT_DIR`：允许导出产物的根目录。
- 自然语言工程工具包括 RC、RLC 和 OPAMP 的 plan/run 入口；后台运行使用
  `submit_natural_engineering_job`，`kind` 为 `rc`、`rlc` 或 `opamp`。
- 后台任务通过 `get_experiment_job` 和 `multisim://jobs/{job_id}` 查询阶段、取消和证据。
- 未验证元件模型和未通过拓扑/数值验收的任务会失败关闭，不会仅因生成 `.ms14` 就报告成功。
- `MULTISIM_MCP_MODEL_ROOT`：`compile_executable_netlist` 重新哈希获批外部模型时唯一允许
  读取的本地根目录；模型 URI 必须是该目录内的相对路径。

`experiment` profile 现在包含 `compile_executable_netlist` 和
`approve_executable_netlist`。它们目前只对 `signal-passive` 生成并确认内存中的引脚级
`CircuitDesign` / SPICE 预览，其他方案失败关闭；批准凭证只开放成图准备，不会写文件、
添加激励、执行分析或启动仿真。要消费审批凭证，调用
`create_schematic_from_netlist` 时同时传入完整预览 `executable_netlist`、审批凭证
`netlist_approval` 和预览中原样的 `spice_netlist`；工具会在写入 `.ms14` 前重新校验绑定，
拒绝缺凭证或被修改的网表，且不会启动仿真。
随后调用 `approve_simulation_plan`，把同一网表审批绑定到经过安全校验的
`ExperimentSpec`（分析命令、测量和验收限制）；执行时将三份凭证传给
`run_verified_circuit_experiment`，它会在成图和仿真前再次验证绑定。

不要把 `DEEPSEEK_API_KEY` 放入 MCP 子进程配置。该凭据只属于 Harness。
MCP 服务器命令在 agent 沙箱之外执行，应当只安装可信发布物并固定版本。

## English summary

This package is an installable DeepSeek Harness bundle for Multisim MCP. Install
it with `dsh plugin --profile web add multisim-mcp-dsh-plugin@1.3.4`, set
`MULTISIM_MCP_PYTHON` to the 32-bit Python interpreter containing the matching
`multisim-mcp==1.3.4` release, and restart the profile. Model credentials remain in
Harness and are never forwarded to the MCP child process. Maintainer release
instructions are in `docs/DEEPSEEK_HARNESS_NPM_RELEASE.md`.

## 当前工程的后台仿真

在默认 `experiment` 配置中，使用 `open_circuit` 成功绑定指定文件后，直接调用 `run_transient`。这里的当前工程只指本次 MCP 会话绑定的工程。Windows 后台进程在独立桌面启动，不切换用户桌面。工具不会接管用户已打开的窗口。若目标工程无法绑定，旧绑定会失效。

- 探针唯一时可省略名称。多个候选时由代理调用 `enum_outputs` 核对通道。不会自动选第一条曲线。
- 默认只返回时间范围、点数、所返采样点的极值和末值。用 `compact=false` 可取得数据行，仍受 `max_points` 限制。降采样后的极值不能用于确认窄脉冲峰值。
- 本配置只允许单次仿真，等待上限 80 秒。普通超时会尝试停止本次运行并撤销请求。检查 `stop_succeeded` 和 `request_cleared`。后台进程超时意味着结果未知，下一次调用会重新启动进程，须重新绑定工程。禁止自动重放。
- 若提示其他会话正在使用 Multisim，保留原工程与任务。可继续离线生成或检查文件。截图只使用工程导出，禁止模拟键鼠、切换窗口和抓取桌面。
