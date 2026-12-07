# 1.3.2 三天开发与发布计划

目标是在北京时间 **2026 年 12 月 8 日 18:00 前**交付可上线的兼容更新。已有用户照常从 PyPI 或 DeepSeek Harness 市场安装。嘉立创 EDA 专业版 4.1.105 用户能从改版报告追到原始图页、对象和证据文件。发布日期取决于候选包验收和发布渠道回读。

## 起点与范围

12 月 5 日查询时，GitHub Release、PyPI、MCP Registry 和 DSH 插件 npm 的 `latest` 均为 1.3.1。本地评估所用提交为 `d41e87f`，比公开主干 `fc01cc1` 多 21 个提交，主干是其祖先。第一天逐项记录这些提交的依赖和验收面，尤其是 AD7866 台架、原生模板、板卡复核和公开包边界。[GitHub Release](https://github.com/yxy050208/multisim-mcp/releases/tag/v1.3.1) · [PyPI](https://pypi.org/project/multisim-mcp/) · [DSH 插件](https://www.npmjs.com/package/multisim-mcp-dsh-plugin) · [MCP Registry](https://registry.modelcontextprotocol.io/v0.1/servers/io.github.yxy050208%2Fmultisim-mcp/versions/latest)

本次优先交付嘉立创单平台安装、带来源的规则报告导入、受相同采样条件约束的波形比较，以及原有用户的升级路径。采样板的实测指标按有实板数据的工况列示。新 EDA 后端、桌面工作环境迁移和包名迁移另排版本。

已有实现的 21 个提交已按父提交顺序核对，逐项列出功能依赖和验收范围。[候选提交清单](RELEASE_1_3_2_COMMITS.md)

| 截止时间（北京） | 开发任务 | 验收产物 |
| --- | --- | --- |
| **12 月 6 日 18:00** | 从公开主干建立候选清单。识别采用 V3 内容的 `.epro` 与 `.epro2`，用归档目录与文档结构判别。为公开的 `strictPass/verbose` 原理图报告补导入入口，保存原件摘要、图页 UUID、规则、图元 ID 和原始 JSON 指针。项目或范围不匹配时给出具体原因。 | 候选提交清单、解析回归和可追溯报告。VERSO-2 的 17 个留出图页应重现 28 个原生图元。可复用既有样本作回归，再冻结一组未参与修复的资料作验收。 |
| **12 月 7 日 18:00** | 校验 PCB 报告的接口类型、单位和对象粒度。补查间距违规与仅有差分网络名的报告。完善波形 CSV 的来源、版本、激励、负载、探针、单位、频率或时间轴校验。用 1.3.1 用户的配置安装候选包，演练同步更新 DSH 插件。 | 正负样例分别覆盖错板、错页、不同轴和不同求解器。PCB 位置能回到原始坐标，缺图元 ID 时显示网络对。若取得同板同版的嘉立创波形，逐点复算并标注误差。缺原件时，相关工况标为待验证。 |
| **12 月 8 日 18:00** | 同步 Python 包、运行时版本、MCP Registry 元数据、DSH 包与固定兼容契约中的 1.3.2。构建干净的 wheel、sdist、npm tarball。跑完整 CI、市场安装演练、单平台与通用 stdio，并复查中英文发布说明。 | 生成带 SHA-256 的候选清单。发布阶段依次核对 PyPI 实际下载、Registry 发现及 GitHub Release 附件。按 DSH 现有 staged publishing 流程由维护者确认，再从市场重新安装并调用 `runtime_status`。 |

## 上线判定

第一天的本地验收已完成。CLI 与 MCP stdio 在 VERSO-2 的 17 个留出图页定位了 28 条原生告警，9 组错配输入均被拒绝。原始 V3 整板工程使用两种扩展名读得相同的 127 个元件、386 个有编号引脚和 73 个网络。两种协议的通用、嘉立创连接分别列出 128 和 2 个工具。[原生 ERC 用法及样本](../examples/board-review/LCEDA_PRO.md#导入公开的原生-erc)

第二天接入了两种 PCB DRC 导出。VERSO-4 作者的布线脚本和原件复现了 13 条非连接性违规。7 条间距违规的坐标、实际间距和规则下限均可回查，另有 2 条定位到带正负极性的网络对。13 条坐标与作者两位小数毫米标注的最大单轴差为 0.00449 mm。该项目记录了 4.1.105 桥接环境，原始阳性报告自身未嵌入构建号。[原生 DRC 用法与来源](../examples/board-review/LCEDA_PRO.md#定位原生-pcb-drc)

Luna 两版的 CC1 夹具用 ngspice 47 各生成 101 个瞬态点和 41 个频点。匹配工况下两版逐点差为零。真实 LTspice 26.1.1 输出、不同时间网格及不相符的激励、负载、探针和单位均受到校验。两版的嘉立创编辑器原生波形仍待取得。Windows 和本机 Linux 已从公开 1.3.1 演练隔离升级和回退，原客户端配置逐字节一致；DSH 已通过正式宿主安装本地候选包并调用 `mcp__multisim__runtime_status`。仅演练包使用预发布版本号。[波形工况](../examples/board-review/LCEDA_PRO.md#比较专业版导出的波形) · [DSH 安装入口](../integrations/deepseek-harness/README.md)

- **电路证据**。原生报告回读、离线规则推断、仿真模型和台架测量分别注明来源。VERSO-2 的独立页可能出现跨页端口悬空警告，集成工程应使用自己的 ERC。缺原生报告时返回未判定。单引脚网表推断本轮漏掉 10 个告警页，在其他独立样本验证前保持实验状态。[原始单页设计和报告](https://github.com/Masafuro/ADX/tree/2b6394b986f940a7857bba2931b3c30043e8d736/hardware/SANDBOX/SPECIAL/VERSO-2/2_pages)
- **安装与兼容**。Windows、Linux、macOS 验证通用安装及 1.3.1 → 候选包升级。嘉立创专用连接验证 2 个工具，通用连接验证当前 128 个工具及名称，分别跑现代与兼容协议。KiCad 9/10 Linux、ngspice、GNUCAP 和已受影响的 Windows 原生路径按现有 CI 与实机条件复核，缺项写入版本说明。[平台安装](EDA_INSTALL.md) · [CI](../.github/workflows/ci.yml)
- **分发**。核对 `mcp_server/pyproject.toml`、`multisim_mcp.__version__`、`server.json` 的两个版本字段、`integrations/deepseek-harness/package.json` 和 `compatibility/deepseek-harness.json`。CI 里的已发布升级起点继续指向 1.3.1。检查公开包内容、许可证、发布审计和下载哈希。DSH 用既有包名、客户端注册名及启动参数做真实安装。安装回归、错误通过规则检查或哈希冲突均阻断上线。某个渠道延迟时，在发布说明单独记录各渠道的实际状态。[发布说明](PUBLISHING.md) · [DSH 发布流程](DEEPSEEK_HARNESS_NPM_RELEASE.md)
- **恢复路径**。保留 1.3.1 的安装说明、包版本、配置和哈希，发布前在隔离环境验证显式安装旧版并恢复原有连接。已发布的版本如需修正，按发布渠道的版本规则另发修正版。

## 全渠道发布时间表

2026 年 12 月 6 日核对时，GitHub、PyPI、MCP Registry 和 DSH 的 npm 安装入口均指向 1.3.1。本地候选已加入四层板检查，早期候选包的散列不能用于本轮发布。目标为 **12 月 11 日星期五 18:00（北京时间）** 完成全渠道发布验收，以下时刻均为北京时间。

| 截止 | 交付与判定 |
| --- | --- |
| 12 月 7 日 18:00 | 冻结 1.3.2 范围、四层板证据和中英文说明。在一个带独立电源内层的留出工程上补原生复验，记录所需跨层路径及不可判定对象。 |
| 12 月 8 日 18:00 | 收敛本地领先 main 的提交，锁定发布提交，从该提交重建 wheel、sdist、npm 包及 SHA-256。核对版本、原安装名、公共包内容及 DSH 兼容契约。 |
| 12 月 9 日 18:00 | 在同一提交完成远端 Windows、Linux、macOS 真实 1.3.1 升级与回退、两代 MCP 握手、32 位 worker、KiCad 9/10 Linux 和嘉立创单平台安装。 |
| 12 月 10 日 18:00 | 在独立环境安装锁定包，核验 DSH 宿主、三份包摘要、Registry 元数据和两份发布说明。修复涉及代码或包的阻断项后重新构建和跑检查。 |
| 12 月 11 日 10:00 / 18:00 | 10:00 复核放行。获得发布授权后按既有流程上线，在 18:00 前核对 PyPI 下载散列、GitHub 附件、Registry 可发现性、DSH 市场实际安装与调用。 |

12 月 7 日的本地四层板验收已取得独立电源内层实例。KC-01-2702 从 U2.9 出发的 13 个 5 V 焊盘中，移除 L2 后有 9 个失联。从 U2.14 出发的 53 个地焊盘在只保留外层时仍全部可达。作者同版 DRC 记录 141 个检查项、0 个问题。逐孔路径和失联清单来自盲测铜图。中英文说明已更新，锁定发布提交、远端三平台升级回退和正式渠道验收按表推进。[1.3.2 发布说明](RELEASE_NOTES_v1.3.2.md)

任何阻断检查失败、候选字节不一致或安装渠道尚未验证时，保留候选状态。备用放行窗口为 **12 月 14 日 18:00**，在缺项关闭并重新校验后启用。外部市场审核取决于实际处理进度。

## 项目名称

1.3.2 采用展示名 **EDA-mcp**，英文说明为 “Multi-platform circuit design, simulation and board revision review”。中英文 README、Python 包和市场元数据使用这个名称。安装命令继续用 `multisim-mcp`，Python 模块沿用 `multisim_mcp`。仓库地址、`io.github.yxy050208/multisim-mcp`、`multisim-mcp-dsh-plugin`、DSH 客户端注册名和原有环境变量继续承接现有用户升级。

`eda-mcp` 在 PyPI 已指向探索性数据分析工具，GitHub 也有同名的 KiCad 项目。用户执行 `pip install eda-mcp` 会装到别的项目。另一个考虑过的名称 CircuitBench 已用于 AI 电路设计评估。1.3.2 发布前以现有安装命令做回归。如后续要迁移包名，应单独安排旧 CLI、PyPI 升级、Registry 发现、DSH 商店入口和回滚演练。[PyPI 上现有的 eda-mcp](https://pypi.org/project/eda-mcp/) · [GitHub 上同名的 KiCad 项目](https://github.com/SaeronLab/eda-mcp) · [CircuitBench 项目](https://github.com/ksaad20/Circuit-Bench)
