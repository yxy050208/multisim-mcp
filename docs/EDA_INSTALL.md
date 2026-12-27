# 按 EDA 平台安装 MCP 接入

从仓库根目录运行下表中的一条命令。使用 Python 3.10 或更高版本的虚拟环境。安装器用当前解释器安装仓库中的 Python 包，为选定的平台生成 stdio 客户端配置。各平台接入共用一个 wheel，已有的 EDA 软件继续由用户管理。

| 需要的接入 | 仓库内安装命令 | 可以做什么 |
| --- | --- | --- |
| 通用 | `python install.py` | 使用完整工具集，按操作选择后端 |
| Multisim | `python install.py multisim` | 在已授权的 Windows 主机上生成、打开和仿真原理图，读取实验结果 |
| KiCad | `python install.py kicad` | 生成可编辑原理图，使用本机 KiCad 9/10 检查引脚、运行 ERC、导出 BOM 和 PDF |
| 嘉立创 EDA 专业版 4.1.105 | `python install.py lceda-pro` | 复核原生工程 BOM、物理引脚和直流夹具，定位原生 ERC/DRC 报告并对比波形。[使用说明](../examples/board-review/LCEDA_PRO.md) |
| ngspice | `python install.py ngspice` | SPICE 仿真、完整电路实验与波形测量 |
| LTspice | `python install.py ltspice` | 在 Windows 上对结构化线性电路运行工作点、直流与交流扫描 |
| GNUCAP | `python install.py gnucap` | 在 Linux 上运行结构化线性电路的直流工作点分析 |

组合安装只运行一次前端 pip 安装。下面的命令为 Codex 生成两条独立的连接。

```sh
python install.py kicad ngspice --client codex
```

安装命令打印配置文件的路径。默认生成 Claude Desktop 的 `mcpServers` JSON，目录为 `.multisim-mcp/connections/claude-desktop/`。将所选文件里的条目加入客户端现有配置，重启客户端即可使用。`--client` 也支持 `codex`、`deepseek-harness`、`generic` 以及 [Qwen Code、Claude Code、Grok、WorkBuddy、混元与 CC Switch](MULTI_CLIENT_INSTALL.md)。通用连接名为 `eda`，各平台分别使用 `eda-kicad` 等名字。重复安装可以复用相同的配置。用 `--output-dir` 指定其他目录，或用 `--force` 更新安装器生成的片段。

## 开发版 1.3.4 的重复安装

首次安装会优先检查本机构建依赖。前端和 32 位 worker 均需更新时，共用本次构建的一份纯 Python wheel。各解释器仍独立安装自己的依赖，嘉立创的几何扩展只安装到 64 位前端。

再次运行原命令时，安装器核对解释器、包版本、依赖版本约束、命令入口、项目源文件、附带的板卡资源和安装记录。看到 `Reusing` 表示对应环境可复用。无法确认时交给 pip 处理。同版本包内容变化也会触发重新安装。已有客户端配置继续受 `--force` 保护。

初始化 Multisim 时每个核心样例仅解码一次。同一样例中的元件共享解析结果，最多并发执行三个独立解码任务。COM 调用仍由一个私有 worker 串行执行。MCP 握手和纯文件操作不触发原生建包。

初次安装若显示 `Multisim templates limited 207`，已生成的模板仍可用，缺少独立授权来源的 `TIMER8` 暂不可用。只有需要该器件时，才需要把 `MULTISIM_MCP_LICENSED_PACK` 指向本机包含可核验 LM555CN 来源和清单的授权模板包。使用同一环境运行 `python -m multisim_mcp doctor` 复核缺项，保留原有模板目录。

## 复用本机软件

- **Multisim** 接入使用 Windows 上的 32 位 COM worker。可直接用装有 pywin32 的 32 位 Python 运行安装命令。64 位前端可以用 `python install.py multisim --worker-python "C:\path\to\python32\python.exe"` 同时安装 worker 的 Python 包。配置会记录这个解释器的位置。1.3.4 开发版首次安装会尝试用本机授权的 14.3 样例与 ewd/ewe 自动初始化模板，暂时无法生成时保留安装和配置，首次原生生成时再试。[Multisim 安装说明](MULTI_CLIENT_INSTALL.md)
- **KiCad** 接入可在没有 CLI 时生成原理图。原生引脚、ERC、BOM 和 PDF 检查需要本机 `kicad-cli`。安装器识别显式设置的 `MULTISIM_MCP_KICAD_CLI`，服务也支持从 PATH 和常见安装目录查找。[KiCad 导出说明](KICAD_SCHEMATICS.md)
- **ngspice** 接入使用 PATH 中的 `ngspice` 或 `MULTISIM_MCP_NGSPICE` 指向的可执行文件。该连接中的 `run_spice_netlist` 和 `run_circuit_experiment` 都使用 ngspice。[ngspice 实验说明](OPEN_EDA_BACKENDS.md)
- **LTspice** 接入使用 Windows 上的 `LTspice.exe`。可通过 `MULTISIM_MCP_LTSPICE` 指定版本。运行 `runtime_status` 会用小型电路探测批处理求解器。[同网表对照](../examples/dual-acquisition/README.md#跨仿真器复算)
- **GNUCAP** 接入使用 Linux 上带发行版插件的 `gnucap`。自定义安装可以设置 `MULTISIM_MCP_GNUCAP` 和 `GNUCAP_PLUGPATH`。[支持的器件和分析](EDA_COMPATIBILITY.md)

安装前设置的上述后端路径会写入对应的客户端片段，供从桌面启动的客户端使用。在客户端调用 `runtime_status` 可以查看连接选择的平台和 `native_runtime.available`。原生电路验证使用同一份分层电阻链。[各平台的验收命令](EDA_LADDER_CONFORMANCE.md)

PyPI 稳定版可用 `python -m pip install "multisim-mcp==1.3.3"` 安装。运行 `multisim-mcp serve --platform lceda-pro` 或将平台名换为 `multisim` 即可复用已有宿主。从源码运行上表的平台安装器可额外生成客户端配置片段。两个首次使用实例分别给出 Multisim 波形和嘉立创焊盘的复核方法。[复现实例](../examples/first-use/README.md)

DSH web profile 使用 `dsh plugin --profile web add "multisim-mcp-dsh-plugin@1.3.3"`。将 `MULTISIM_MCP_PYTHON` 指向安装了同版 Python 核心的解释器，重启 profile 后调用 `mcp__multisim__runtime_status`。默认工具配置为 `experiment`。[插件安装说明](../integrations/deepseek-harness/README.md)

## 缩短安装和启动等待

1.3.4 开发版在本机依赖已经满足、构建工具可用且打包规则匹配时，直接将源码和板卡资源写入临时 wheel，用本次构建的 SHA-256 限定 pip 安装。两个解释器可共用一次构建。缺依赖、构建配置变化或快速构建失败时继续走标准 pip 流程。复装仍会核对当前解释器、依赖、入口和文件内容。

支持动态刷新工具列表的客户端可用 `python install.py multisim --on-demand` 生成按需连接。启动时先提供 `runtime_status` 和 `discover_tools`，查找工具时才生成所选页的参数定义。只在启动时获取一次工具列表的客户端请保留默认配置。已安装的客户端配置不会被自动覆盖。

同一连接内请等待打开或切换工程完成后再读写。忙时遇到“未提交”可在确认目标工程后发起新请求。若操作已经发出且结果未知，先复核文件和仿真状态，避免重复提交。授权被明确拒绝时会释放当前受管会话，不修改 NI 授权或注册表。

[维护者复测方法](MULTISIM_SOAK.md)覆盖原生连续仿真、跨工程切换、并发和 Token 计量。

## 本地升级与回退验证

维护者可以在源码根目录用已有 Python 依赖和可信的本地 wheel 演练升级与回退。以下 PowerShell 示例使用两个历史包和一个开发包。将路径换成本机文件，临时目录需已存在。开发包与历史包即使版本号相同，也会核对包内容和安装文件。省略 `--template-dir` 可复测空模板环境。

```powershell
python tools/verify_local_upgrade.py --scratch D:\EDA\tmp `
  --baseline D:\EDA\old\multisim_mcp-1.3.2-py3-none-any.whl `
  --baseline D:\EDA\stable\multisim_mcp-1.3.3-py3-none-any.whl `
  --candidate D:\EDA\dev\multisim_mcp-1.3.3-py3-none-any.whl `
  --worker-python D:\EDA\worker32\Scripts\python.exe `
  --template-dir D:\EDA\packs\original
```

脚本在临时虚拟环境中运行离线安装、两代 MCP 握手和普通自检，不激活 Multisim。提供模板时会复制原包，要求开发版能补齐全部必需文件，回退后核对工具清单和缺项是否恢复到对应历史版本的状态。客户端配置由脚本生成，不读取实际客户端配置。原生生成需另行复验。

## 单平台改版复核

嘉立创专业版用户可用 64 位 Python 运行 `python install.py lceda-pro`，取得该平台连接和制板文件解析库。对于 4.1.105 的双层及四层通孔板，`multisim-mcp board review-fabrication` 可关联同版原生工程、制板 ZIP 和 DRC 报告，追踪电源和地的跨层路径。[制板连通性命令与输入范围](../examples/board-review/LCEDA_PRO.md#从工程复核制板铜层)

五种连接都提供 `compare_board_revisions`。只装 KiCad 9 或 10 中的一个版本即可完成低压板的 BOM、引脚、ERC、DRC 和指定工况 DC 改版复核。已有 Multisim、ngspice、LTspice 或 GNUCAP 的用户可在该连接中使用自己的求解器、导入板级规则报告或运行内置线性计算。报告注明每项证据来自本次原生运行、导入文件或内置计算。[单平台改版复核及支持范围](../examples/board-review/README.md)

## 接入下一个平台

在应用服务注册后端，在 `PLATFORM_PROFILES` 添加同名条目，列出能执行的工具、本机探测方法和可传递给客户端的运行时环境变量。安装器、CLI 和工具发现都会读取这份目录。提供完整电路实验的平台还需接入实验执行器。给新操作添加真实的 MCP 调用测试，并根据它支持的操作通过共享电阻链的仿真或引脚验收。[平台目录](../mcp_server/multisim_mcp/platform_profiles.py) · [后端验收约定](EDA_LADDER_CONFORMANCE.md)
