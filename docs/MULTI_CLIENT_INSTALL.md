# EDA-mcp 多客户端接入

客户端负责启动本地 MCP 服务，模型负责理解任务。使用已有客户端的模型时，无需在 EDA-mcp 中再次填写模型密钥。服务不会自动修改客户端配置、授权工具或安装 EDA 软件。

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
| `grok-ui` | 把 JSON 服务加入 [Grok Agents Window](https://docs.grok.com/build/agents-window/mcp) 的 `mcp.json`。 |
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

## 首次验收

让客户端调用 `runtime_status` 核对平台和可见工具。Multisim 仿真需要先成功打开指定文件。上述新客户端默认返回瞬态摘要，有需要时才传 `compact=false` 请求数据。后台执行保持独立桌面隔离。禁止用桌面操作替代连接修复。配置文件包含本机绝对路径，不应提交进共享仓库。
