# 原生元器件探测 / Native component probing

本页记录课程设计从行为级参考走向原生 Multisim 器件时的安全边界。数据库路径只是
本机 Multisim 14.3 的候选元数据，不包含、也不授权重新发布 NI 或第三方模型。

## 本机模板维护（1.3.4 开发版）

保留 `MULTISIM_MCP_TEMPLATE_DIR`。通用和 Multisim 连接启动时在后台预检，MCP 握手无需等待。首次用到模板时会等待本次校验完成。CLI 的 `doctor` 和直接生成电路也使用同一份校验结果。KiCad 等其他单平台连接不执行维护。

- 支持本机 1.3.2、1.3.3 生成的 schema 2 包，要求保留本机清单、Multisim 14.3 的空白工程骨架及完整核心文件。自定义目录、未知清单或核心文件损坏时不会自动重建或覆盖。
- Windows 首次使用且未指定模板目录时，`pending` 表示尚未生成。默认目标为 `%LOCALAPPDATA%\multisim-mcp\packs\multisim-14.3`，可把 `MULTISIM_MCP_PACK_HOME` 设为绝对目录，例如 `D:\EDA\packs`。设置 `MULTISIM_MCP_TEMPLATE_AUTO_REPAIR=0` 可同时禁用首次生成及自动补齐。
- 明确安装 Multisim 接入（`python install.py multisim` 或指定 `--worker-python`）、首次生成原理图或执行 `python -m multisim_mcp doctor --connect --json` 时，使用已安装的 ewd/ewe 解码本机授权样例，由隔离的 32 位 worker 创建临时空白工程。验证清单、XML 和扩展摘要后才整体启用。无兼容 worker、样例不完整、超时或当前工程已绑定时，保留现有配置，下次显式使用时可重试。普通自检、预览、服务握手均不会为建包而激活 COM。
- 自动检查只读本机模板及授权来源，不启动 Multisim，不下载模型或编解码器。默认查找公共文档中的 NI 14.3 样例，可用 `MULTISIM_MCP_SAMPLES_ROOT` 指向其他样例根目录。解码器可用 `MULTISIM_MCP_EWD` 指定。缺少可核验的 LM555CN 时单独列出 TIMER8 缺项。
- 原目录始终优先。新增文件在同卷暂存，检查 XML、文件集合、用户覆盖记录和 SHA-256 后才整体启用。只在原目录旁写入 `.multisim-mcp-<摘要>` 缓存，不改原清单或配置。授权派生缓存请留在本机。旧版程序直接读取原包。
- 通用连接在 `runtime_status.template_maintenance` 查看状态。Multisim 单平台连接在 `native_runtime.checks` 中查看 `schematic.template_pack` 的 `local_pack.maintenance`。也可运行 `python -m multisim_mcp doctor --lang zh --json` 查看同一项。
- `ready` 表示原包齐备，`repaired` 表示本次已补齐可生成的文件，`cached` 表示复用校验过的缓存，`limited` 表示仅剩无法从本机授权来源生成的文件。判断所有系列是否可用时，请同时检查缺失系列和 `reason`，尤其是 `timer_source_unavailable`。
- 缺少必要样例、解码超时、写入失败或校验冲突时保留原包并报告 `fallback`。先确认本机授权样例、解码器和父目录写权限。运行中的服务在下次检查时重试，最长缓存检查结果 60 秒。设置 `MULTISIM_MCP_TEMPLATE_AUTO_REPAIR=0` 并重启服务可停用自动维护并跳过缓存。

## 本机扩展模板

新建本机包时自动尝试五个系列。维护者如需直接向原目录补写模板，可备份后在已配置 Python 与编解码器的源码目录中使用以下命令。不要将生成的 XML、工程、模型正文或本机清单加入 Git。

```powershell
python tools/bootstrap_local_component_pack.py --repair-extensions --output "$env:MULTISIM_MCP_TEMPLATE_DIR"
```

| 系列 | 来源与核验范围 |
| --- | --- |
| DFF8 | 从已授权的 QuizShowVariants 样例提取 7474N 的 A 单元。核对 D、低有效预置和清零、时钟、两输出及电源。原生报告可能省略该单元，需解码保存后的工程逐项核对。命令模型只对明确的 GND/0 与 VCC 使用隐式电源。 |
| TIMER8 | 从带有本机来源记录和 SHA-256 的 LM555CN 模板包导入。优先检查 `MULTISIM_MCP_LICENSED_PACK`，再检查指定模板目录和本机课程包。仅对已识别的旧宏恢复换行。 |
| SWB | 复用本机四端载体，按主端正、主端负、控制正、控制负绑定。采用理想电压控制开关，未模拟触点抖动。 |
| CD4017 | 采用 5 V 功能模型。网表顺序为 CP0、INH、MR、VDD、VSS、Q0 至 Q9、CO。报告中的 R1A 至 R8A、R8B 至 R1B 按此顺序映射。未验证厂商传播延迟、驱动或功耗。 |
| LF356BN | 从已授权的 PhaseControlledRectifier 样例提取 U1，核对 LF256 子电路和七个引脚，包括两个调零端。 |

缺少授权材料时只报告缺项。已有完整系列保持原样，与已有部分文件冲突时跳过该系列。清单的 `extensions` 记录本次生成的型号、哈希或不可用原因。模板齐备、能重开、节点正确和波形验证是不同的检查。

## 三脚电位器

在已配置好本机 Multisim、解码工具和 Python 的环境中，`tools/bootstrap_local_component_pack.py` 会从 NI 自带的 `Getting Started/Getting Started 1.ms14` 提取 R3 的 POTENTIOMETER 元件、符号和三个端口。已有模板包可增量补齐。在仓库根目录用 PowerShell 运行以下命令。

```powershell
$env:MULTISIM_MCP_TEMPLATE_DIR = Join-Path $env:LOCALAPPDATA 'multisim-mcp/component-pack-14.3'
$potSample = Join-Path $env:PUBLIC 'Documents/National Instruments/Circuit Design Suite 14.3/samples/Getting Started/Getting Started 1.ms14'
py -3.12-32 tools/overlay_local_component_pack.py --pack $env:MULTISIM_MCP_TEMPLATE_DIR --source $potSample --refdes R3 --kind POT --identity-token POTENTIOMETER
$env:PYTHONPATH = (Resolve-Path mcp_server).Path
py -3.12-32 -m unittest tests.test_potentiometer.PotBuildTest -v
```

对 `POT R5 top tap 0 50k 25` 和 75% 变体，Multisim 14.3 重开各自保存的工程后，回导网表的 1、2、3 脚依次连接 top、tap、地。12 V 激励、滑臂对地 10 MΩ 时，25% 和 75% 的滑臂电压分别为 8.991570 V 和 2.997190 V。这里的百分比表示从 1 脚到滑臂所占的电阻比例。模板由用户本机的 NI 安装提供。

## 当前本机结果

| 课程器件 | Master Database 候选路径 | 本机结果 | 可否形成元件级声明 |
| --- | --- | --- | --- |
| 1N4007 | `Diodes / DIODE / 1N4007` | 已完成替换、保存、BOM、反向网表和解码身份检查 | 仍需绑定课程原生电路和 12/12 实验 |
| LM324 | `Analog / OPAMP / LM324M` | 已完成替换、保存、A 节、反向网表和解码模型身份检查 | 仍需放入三个课程模块并跑 12/12 |
| 74LS74 | `TTL / 74LS / 74LS74N` 或 `74LS74D` | 精确 74LS 替换仍不兼容；已找到同功能 `74STD / 7474N` 的 8 引脚 A 节载体 `DFF8` | 仅可作有明确替代说明的功能级证据 |
| HE555 | 本机无精确 `HE555` 名称；候选 `Mixed / TIMER / LM555CN` | LM555CN 已在 8 引脚载体上完成替换、保存和身份解码；ReportNetlist 不展开宏体 | 仅在课程允许且证据写明兼容理由后 |

这些结果不会预填 `status=verified`。用户必须从自己的授权安装生成本地产物和 SHA-256，
再填入 `course-component-evidence.template.json`。项目不会把提取的原理图模板、宏模型或
主数据库记录提交到 Git。

当前开发机的用户包位于 `%LOCALAPPDATA%\multisim-mcp\course-native-pack`，已覆盖三个仅限
本机的模板：`OPAMP5 ← LM324M`、`D ← 1N4007`、`TIMER8 ← LM555CN` 和
`DFF8 ← 7474N`。它们的来源文件、安装文件与备份哈希均
记录在该目录的 `local-pack-manifest.json`；这不是仓库资产，也不应上传到 GitHub。

## 将已验证型号覆盖到本地包

`bootstrap_local_component_pack.py` 生成的是可运行的本机包；对已经完成替换、保存和身份
检查的临时 `.ms14`，可以用覆盖工具安装更精确的本地模板。覆盖工具只写入用户指定的包，
先备份原模板，并在 `local-pack-manifest.json` 中记录源文件和安装文件的 SHA-256：

```powershell
python tools/overlay_local_component_pack.py `
  --pack C:\MultisimMcp\component-pack `
  --source C:\path\to\verified-lm324.ms14 `
  --refdes U5 --kind OPAMP5 --identity-token LM324M --force
python tools/overlay_local_component_pack.py `
  --pack C:\MultisimMcp\component-pack `
  --source C:\path\to\verified-1n4007.ms14 `
  --refdes D3 --kind D --identity-token 1N4007 --force
python tools/overlay_local_component_pack.py `
  --pack C:\MultisimMcp\component-pack `
  --source C:\path\to\verified-lm555cn.ms14 `
  --refdes U1 --kind TIMER8 --identity-token LM555CN --force
python tools/overlay_local_component_pack.py `
  --pack C:\MultisimMcp\component-pack `
  --source C:\path\to\verified-7474n.ms14 `
  --refdes U1 --kind DFF8 --identity-token 7474N --force
$env:MULTISIM_MCP_TEMPLATE_DIR = 'C:\MultisimMcp\component-pack'
$env:MULTISIM_MCP_TEMPLATE_ONLY = 'true'
```

`refdes` 必须填写探针工程保存后实际出现的引用编号，不能凭课程网表猜测。覆盖不会将
`.ms14`、解码 XML 或模型正文复制进仓库；`overlay-backups/` 和来源文件也应留在本机。
生成器会把模板引用的 `CiModel` 占位项加入工程，避免 Multisim 在原生反向网表中静默
丢失宏模型器件。对于 TIMER8，Multisim 的 `EnumComponents`/节枚举是原生存在证据；
`ReportNetlist` 可能只列出外围连接而不展开供应商宏体，这一差异会记录在验证结果中。
精确型号仍需绑定课程原生电路并通过 12/12 验收后，才能更新证据声明。

为继续缩小 74LS74 缺口，本机样例中的 `74LS273N`（八路 D 触发器）和 `74LS373N`
（八路 D 锁存器）已分别作为载体进行隔离替换；两者对 `74LS74N/74LS74D` 都返回
`worker_crashed`，探针已清理对应的 Multisim 子进程。因此不能把“同属 74LS 家族”误当作
引脚/内部类型兼容，下一步需要找到真正的 D 型双触发器载体或走受控的原生放置接口。

另一个样例 `QuizShowVariants.ms14` 含有 `7474N` 双 D 触发器。提取其 A 节后，生成器以
`DFF8` 暴露 8 个逻辑端子（D、~PR、~CLR、CLK、Q、~Q、GND、VCC），真实 Multisim 回归
已确认 `U1` 可打开并枚举。它是 `74STD/7474N` 功能替代，不是 `74LS74N/74LS74D` 的
精确型号证明；第二个内部触发器也没有实例化。直接命令引擎瞬态可返回 `state=0`，但
当前导出的 raw 变量不包含 `Q/~Q`，因此这只能算打开/枚举证据，不能算输出时序仿真证据。
进一步的 COM 探查显示该工程的 `EnumOutputs(0)`、`EnumOutputs(digital)` 均为空，直接请求
`V(q)`/`V(nq)` 也被 Multisim 拒绝；这不是把缺失列当作零值，而是当前输出采集接口没有
暴露该数字宏的观测点。
结构化设计在经过纠错或优化后重新编译时，会保留为严格 8 端子的 `XU...` 记录；端子数
不匹配会立即失败，避免把载体错误降级成普通子电路。

## 隔离替换探针工具

对未知载体不要直接在主 Multisim 会话调用 `ReplaceComponent`。项目提供隔离探针，默认
使用 Multisim 主数据库枚举值 `0`（不是 typelib 中显示的变量 memid `1073741824`）：

```powershell
python tools/probe_native_replacement.py `
  --source C:\path\to\carrier.ms14 `
  --output C:\path\to\probe-result.ms14 `
  --component U1 --section '' --database 0 `
  --group Mixed --family TIMER --source-name LM555CN --model ''
```

探针在独立 32 位 Python 进程中运行；若 Multisim 因不兼容载体崩溃或超时，只清理本次新
启动且路径核验为 Multisim 的进程，并返回结构化 `worker_crashed`/`timed_out` 结果。

## 为什么替换探测必须隔离

Multisim Automation API 的 `ReplaceComponent` 要求目标元件与载体类型、节名和引脚名称
兼容。错误的数据库路径或不兼容载体在 Multisim 14.3 中可能使 32 位 COM 进程直接退出，
而不是返回普通异常。因此产品实现必须遵守以下门禁：

1. 只在临时副本上探测，不修改用户原文件。
2. 一次候选使用一个隔离工作进程，设置超时并记录退出码。
3. 仅使用 pywin32 生成的强类型 Multisim wrapper；损坏的 `gen_py` 缓存会退回动态
   dispatch，不能用于数据库写操作。
4. 替换后重新枚举元件/节、保存为新文件、导出 BOM 和原生网表，并解码检查准确型号。
5. 只有随后通过同一课程的 12 项真实 Multisim 验收，才把实验和模型证据交给声明门禁。

`component_level_claim` 由产品根据证据计算，调用方不能直接设置。候选路径成功也只说明
模型进入了临时原理图，不说明频率、幅度、THD、容差或实物面包板已经通过。

## 许可证边界

- 可以开源：数据库路径候选、适配代码、散列、验证结果、错误分类和不含模型正文的报告。
- 默认只留本机：由 Master Database 复制出的 `.ms14`、解码 XML、SPICE 模型正文和符号模板。
- 可发布前提：模型自身许可证明确允许再分发，并在 provenance 中记录来源、版本和许可证。

## English summary

Native database replacement is feasible but must run in an isolated local worker. On the current
licensed Multisim 14.3 installation, `1N4007`, `LM324M`, and `LM555CN` were successfully replaced
and round-tripped. The LM555CN carrier is now available locally as `TIMER8`; its native component
enumerates correctly even though `ReportNetlist` does not expand the vendor macro body. `74LS74`
still needs an exact compatible 74LS carrier. A generic `7474N` A-section from the
`QuizShowVariants.ms14` sample is now available locally as `DFF8` and opens/enumerates in a real
Multisim regression, but it is a `74STD` functional substitute rather than exact `74LS74N/74LS74D`
evidence; the second internal flip-flop is not instantiated. The exact `HE555` name is absent;
the current command-engine raw export also omits `Q/~Q`, so no native timing claim is made.
The exact `HE555` name is absent; an LM555 substitution requires explicit course approval and an
electrical-compatibility rationale.
The sample `74LS273N` and `74LS373N` parts were also tested as carriers for `74LS74N/74LS74D`;
both safely returned isolated worker crashes, confirming that same-family membership is not enough
to establish pin/type compatibility.
The DFF8 COM output surface is also empty for both general and digital output enumeration, and
explicit `V(q)`/`V(nq)` requests are rejected; the current limitation is therefore an unavailable
observation point rather than a zero-valued output claim.
No extracted NI or third-party model is redistributed. A successful replacement is never equivalent
to the complete component-level 12/12 course claim.
