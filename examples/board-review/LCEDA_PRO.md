# 嘉立创 EDA 专业版单平台改版复核

本接入面向专业版 **4.1.105**。导出的 V3 工程（`.epro` 或 `.epro2`）同时包含封装、物理焊盘和网络。前端直接读取工程，以位号比较元件值、封装、制造商及供应商料号，以焊盘编号比较网络。对只提供图纸、缺少嵌入封装的输入，会报告缺项。原生规则采集需要已完成厂商首次注册、并已打开工程的专业版桌面编辑器。导入已保存的报告可以离线完成。[厂商 CLI](https://prodocs.lceda.cn/cn/api/guide/cli.html) · [原生文件格式](https://github.com/easyeda/easyeda-client-cli/blob/main/easyeda-format.md)

## 安装与基本比较

```sh
python install.py lceda-pro
multisim-mcp board compare before.epro2 after.epro2 --engine-version 4.1.105 --output review --json
```

MCP 连接名为 `eda-lceda-pro`，包含 `runtime_status` 与 `compare_board_revisions`。命令行和 MCP 使用同一比较器，输出路径请选择新目录。工程含多份 PCB 时，在比较条件 JSON 中指定 `"lceda_pcb": "<两版共有的 PCB 文档 UUID>"`。未选择时会列出可用文档。当前范围为同一逻辑布局；位号改名会显示为位号移除及新增。

## 原生电气与布线检查

### 从工程复核制板铜层

在 64 位 Python 中运行 `python install.py lceda-pro`，安装器会一并安装 Gerber、钻孔和几何解析库。使用嘉立创专业版 4.1.105 的原始 V3 工程和同次一键导出的制板 ZIP，保留顶层、底层、板框、金属化孔、非金属化孔和带网名的 `FlyingProbeTesting.json`。已保存的文件可离线复算。[厂商制板文件说明](https://prodocs.lceda.cn/cn/pcb/export-pcb-fabrication-file-gerber/)

每条待测网络指定一个实际起点。例如将 `{"rails":[{"net":"GND","source":["CN0101","1"]},{"net":"3V3","source":["R0301","2"]}]}` 保存为 `rails.json`。网名、位号和焊盘号应来自自己的工程。

```sh
multisim-mcp board review-fabrication board.epro manufacturing.zip --contract rails.json --drc native-drc.json --engine-version 4.1.105 --output copper-review --json
```

从 `eda-lceda-pro` 连接调用 `compare_board_revisions` 也能执行同一检查。令 `baseline` 为工程、`candidate` 为制板 ZIP，在 `review` 中传入 `scope="fabrication"`、`rails` 和可选的 `drc` 与 `pcb_id`。两种入口均写出 `fabrication.json`。其中每个焊盘带有毫米坐标、可达铜岛和经过的金属化孔。原生 DRC 可以是绑定工程的 `native-rules.json`，也可以是同时记录工程和制板包 SHA-256、PCB 标识及错误分类计数的发布者读回。

四层通孔板需同时提供两张内层铜片 `Gerber_InnerLayer1.G1` 和 `Gerber_InnerLayer2.G2`。检查器交叉核验工程中的物理叠层顺序、Gerber 的图层声明、飞针网名、原点及钻孔尺寸。它按实际孔壁与铜的接触建立连接，并在忽略内层铜的副本上再次求解。`inner_required_pads` 列出只有借助内层才能从起点到达的焊盘，`source_reachable_inner_islands` 给出可达内层铜区面积和相接的孔。单个过孔的内层焊环只能证明在该孔有铜接触。[厂商图层及正片导出说明](https://prodocs.lceda.cn/cn/pcb/tools-layer-manager/)

支持顶面和底面安装器件、具名独立测试焊盘、直线闭合或轴对齐圆角矩形板框、圆形通孔、直槽孔和小圆形非金属化挖槽。工程声明的铜桥须与 Gerber 中的铜区逐一匹配。缺层、缺网名、孔位冲突及未经验证的钻孔跨度会给出具体原因，受影响的结论为 `unassessed`。CLI 通过为 0，发现问题或有未判定项为 1，参数或文件错误为 2。

每个已连通焊盘的 `inner_transits` 给出选定路径所走内铜区、不同的进出孔、CAM 毫米坐标以及可对应的原生过孔 ID。元件金属化通孔也可以成为入口或出口。按网络查看 `inner_layer_removals` 可见分别移除 L2、L3 后的可达数和新失联焊盘。`requires_inner_copper` 为真表示仅保留两张外铜及贯通孔时，该焊盘从起点不可达。该计算从已核验的完整制板包出发。实际输入缺少内铜层时，检查器返回未判定。原生非金属化孔清单为空时，允许厂商省略空钻孔文件。

KC-01-2702 的工程包含多个 PCB，CLI 使用 `--pcb 25ac2f3da5654666adaf31aa4baa6bb0`，MCP 在 `review.pcb_id` 传入同一值。以 `U2.9` 和 `U2.14` 为 5V、GND 起点。可将厂商导出的英文无问题文本传给 `--drc`。此种原生文本只给出整板检查项数、发现数和时间。工具保留这些字段，返回 `native_drc.code=drc_unbound_summary`。独立复核应固定同时提交工程、制板包和报告的公开修订，保存三个原件的摘要。[KC-01-2702 原件](https://github.com/bigJRo/KerbalControllerMk1/tree/ba15996def03956150d97fc6fb275d4f5beb7b4c/Documents/Drawings/source/KC-01-2700)

如果发布者将原生 DRC 与绑定摘要分开保存，同时传入 `--drc 原始结果.json --drc-release 发布索引.json`。MCP 的 `review` 可使用同名的 `drc` 和 `drc_release` 字段。支持的索引需列出 `current_deliverables.native_project`、`current_deliverables.gerber`、`native_origin` 及 `checks.pcb_complete_drc.reports`，用于验证三个原件的 SHA-256 和已保存 PCB 的标识。报告分别返回 `continuity_review`、`connection_comparison` 与整板 `status`。Calxus Rev A 有 0 条飞线，原生 DRC 仍有 4 项，故整板返回失败。[作者发布索引](https://github.com/maxmixalex/calxus/blob/e93e49f9e741716717b1ee6f593ff0619137e8f7/validation/release-summary.json)

### 从编辑器采集原生检查

先在专业版打开要检查的修订，执行 `lceda-pro session list` 获取编辑器会话。下面两条采集命令分别从对应会话导出原始工程、原理图严格检查和 PCB 详细 DRC。每次采集前后核对导出内容。多布局工程请为两次采集加上相应的 `--pcb UUID`。自定义安装路径可用 `MULTISIM_MCP_LCEDA_CLI` 指向厂商原始可执行文件。[原理图检查接口](https://prodocs.easyeda.com/en/api/reference/pro-api.sch_drc.check.html) · [PCB 详细检查接口](https://prodocs.lceda.cn/cn/api/reference/pro-api.pcb_drc.checkdetailed.html)

```sh
multisim-mcp board capture-lceda --session SESSION_A --output before --json
multisim-mcp board capture-lceda --session SESSION_B --output after --json
multisim-mcp board compare before/project.epro2 after/project.epro2 --engine-version 4.1.105 --review conditions.json --output review --json
```

示例 `conditions.json` 如下。每个新增或已解决的问题都保留原始 JSON 路径。原理图问题带图页和图元 ID，PCB 问题带原生对象、图层及 mil 坐标。原始规则文件与修订 SHA-256 一起归档。PCB 检查未结束、部分规则失败或缺报告时，该域记为未判定。已保存两边会话的用户也可传 `"rules":"lceda-pro"` 及 `"sessions":{"baseline":"SESSION_A","candidate":"SESSION_B"}` 在比较时实时采集。

```json
{
  "rules": {"baseline": "before/native-rules.json", "candidate": "after/native-rules.json"},
  "dc_fixture": {
    "resistors": ["R1"], "ground": "GND", "probe_net": "CC1",
    "rails_v": {}, "loads_ohm": {},
    "pullups": {"CC1": {"voltage_v": 5.0, "resistance_ohm": 56000}},
    "tolerance_v": 0.01
  }
}
```

该夹具由 MCP 根据板内两个实际焊盘及阻值做直流节点分析。请将示例网络名换成本板的网络名。缺少模型或对应网络的通道会报告未判定。带 `--review` 的命令退出码为 0 表示所有要求的域均可判定，1 表示缺项或触发显式失败条件，2 表示数据或命令错误。查看 `review.unassessed_domains` 获取缺项。

## 导入公开的原生 ERC

对于已有的 `strictPass/verbose` JSON，使用同一修订的 V3 工程（`.epro` 或 `.epro2`），或作者从该编辑工程导出的 `project_ref.json`。V3 读取器检查归档中的 `project2.json` 和 `.epru` 设计记录。工程引用中的 `projectUuid`、`pcbUuid`、`schUuid` 和 `pages` 可用于只复核原理图的情形。独立编辑的图页和后来合并的整板可能具有不同 UUID。

下面的清单对应 VERSO-2 的 S01 USB 原始图页。把作者的 `project_ref.json`、`drc.json` 与这份 `erc-source.json` 放在同一目录。准备自己的清单时，从同一次导出或固定的发布记录取得工程标识、检查版本、页范围及两个文件的 SHA-256。空报告本身没有页标识，来源由这份清单提供。[示例原件及项目引用](https://github.com/Masafuro/ADX/tree/2b6394b986f940a7857bba2931b3c30043e8d736/hardware/SANDBOX/SPECIAL/VERSO-2/2_pages/S01_USB_OTG_16P)

```json
{
  "schema": "lceda-pro-erc-source-v1",
  "version": "4.1.105",
  "board_sha256": "d287e7e94094bc798abc5ef220fc5f09a6121661981f1c09277f63c8b75f4516",
  "pcb_document": "36480b20c6818d1d",
  "schematic_document": "fadd5119e40a6622",
  "pages": ["d17edac3294e0adb"],
  "report": "drc.json",
  "report_sha256": "3bbce6fd2af2252d6c3ed91c5df0bfef648f7a5763e77d6b448c9998b3a2b2a1"
}
```

```sh
multisim-mcp board import-lceda-erc project_ref.json erc-source.json --output located --json
```

在 `located/evidence.json` 中读取 `strict_pass` 与 `erc`。`location.primitive_pointers` 与 `location.primitives` 一一对应。S01 的告警位于保留原始字节的 `located/native-erc.json`，路径为 `/verbose/0/primitives/0`。成功导入退出 0，即使原生检查有告警。错板、错页、摘要不符或输入损坏退出 2，输出目录只在导入成功后创建。

要比较两个修订，继续使用 `board compare` 或 MCP 的 `compare_board_revisions`。给 `baseline` 和 `candidate` 传实际工程或工程引用，在 `review` 传入下列对象。CLI 用 `--review review.json` 读取它，清单路径相对于该文件。MCP 使用绝对清单路径。仅复核 ERC 时，返回两边的全部图元位置和增减统计，`complete` 专指所选页的 ERC。两边须能对应到同一 PCB、原理图与页范围。做完整板卡比较时可省去 `scope`，以两份 V3 工程为输入，并为每边提供覆盖该原理图所有页的清单。DRC 和仿真按各自的证据判定。

```json
{
  "scope": "erc",
  "rules": {"baseline": "before/erc-source.json", "candidate": "after/erc-source.json"}
}
```

## 定位原生 PCB DRC

已有报告可用 `board import-lceda-drc PROJECT MANIFEST --output located --json`。成对复核使用 `board compare` 或 MCP `compare_board_revisions`，将上例的 `scope` 设置为 `drc`。单份导入退出 0 表示成功定位，退出 1 表示原生检查未完成，退出 2 表示输入有误。成对结果包含两版各自的全部位置、保留数和新增、消除项。

下例绑定 VERSO-4 的布线阶段与作者导出时实际打开的 PCB。将作者的工程引用和报告分别存为 `project_ref.json` 与 `pcb_drc_report.json`。报告没有内嵌版本，来源字段指向作者记录 4.1.105 编辑器的文件。[原始报告](https://github.com/Masafuro/ADX/blob/2b6394b986f940a7857bba2931b3c30043e8d736/hardware/SANDBOX/SPECIAL/VERSO-4/5_route/pcb_drc_report.json) · [导出脚本](https://github.com/Masafuro/ADX/blob/2b6394b986f940a7857bba2931b3c30043e8d736/hardware/SANDBOX/SPECIAL/VERSO-4/scripts/apply_route_batch.mjs)

```json
{
  "schema": "lceda-pro-drc-source-v1",
  "interface": "pcb_Drc.check/verbose-nonconnection",
  "version": "4.1.105",
  "version_source": "Masafuro/ADX@2b6394b986f940a7857bba2931b3c30043e8d736 hardware/SANDBOX/SPECIAL/VERSO-4/0_concept/README.md",
  "board_sha256": "0516ede602d9469296bd5dcbf3e00fb1d8cbad7e9d46833a20bb4fef742b067e",
  "pcb_document": "c6fee9687e67772e",
  "report": "pcb_drc_report.json",
  "report_sha256": "4630320b9d539e89e459db6429d5e9cb33f5ab02f2cdfb95f0037a5090107650"
}
```

| 报告接口 | 坐标及检查范围 |
| --- | --- |
| `pcb_Drc.checkDetailed` | 输入为包含 `state`、`failedItems`、`totalCount`、`violations` 的原生结果。PCB API 使用 mil，每 mil 为 0.0254 mm。未完成检查保留为未判定。 |
| `pcb_Drc.check/verbose-nonconnection` | 输入为作者导出的 `nonConnDrcErrors`。保留 `explanation.errData.position` 原值，每单位为 0.254 mm。逐轴与作者保留两位小数的 `pos_mm` 核对，容差 0.005 mm。该范围只覆盖非连接性违规。 |

定位结果给出 PCB 文档、原始 JSON 指针、原坐标/单位、mil 与 mm。带对象的记录保留原生 ID 与图层；只有 `net_P`、`net_N` 的记录按正负极性返回 `location.net_pair`，若原件仅给网络名，则只输出网络对。要用于整板复核，请提供完整的 `checkDetailed` 结果。[厂商 PCB API 单位](https://prodocs.easyeda.com/en/api/guide/cli.html) · [厂商详细 DRC 接口](https://prodocs.lceda.cn/cn/api/reference/pro-api.pcb_drc.checkdetailed.html)

## 比较专业版导出的波形

在两版工程上使用相同激励、探针、单位和采样设置，导出各自的 CSV。将下例的 `lceda_waveforms` 替换上例的 `dc_fixture`。实际列名与导出标题一致时，复核器逐点比较，返回差异最大处的时间、两版数值及差值。它会核对原始文件摘要，拒绝样本轴、单位约定或文件绑定不完整的输入。单位由复核人按导出设置声明。多布局工程还需在两边波形记录中填入与 `lceda_pcb` 相同的 `pcb_document`。

```json
{
  "lceda_waveforms": {
    "axis": "Time", "axis_unit": "s", "signal": "V(out)", "signal_unit": "V",
    "absolute_tolerance": 0.01,
    "baseline": {
      "file": "before/trace.csv", "sha256": "<旧 CSV SHA-256>", "board_sha256": "<旧工程 SHA-256>",
      "version": "4.1.105", "source": "before/仿真导出记录",
      "conditions": {"analysis": "transient", "solver": "<求解器>", "solver_version": "<精确版本>",
        "stimulus": "0–3.3 V step, rise 1 us", "load": "10 kOhm to GND", "probe": "OUT to GND",
        "axis_unit": "s", "signal_unit": "V", "temperature_C": 25}
    },
    "candidate": {
      "file": "after/trace.csv", "sha256": "<新 CSV SHA-256>", "board_sha256": "<新工程 SHA-256>",
      "version": "4.1.105", "source": "after/仿真导出记录",
      "conditions": {"analysis": "transient", "solver": "<求解器>", "solver_version": "<精确版本>",
        "stimulus": "0–3.3 V step, rise 1 us", "load": "10 kOhm to GND", "probe": "OUT to GND",
        "axis_unit": "s", "signal_unit": "V", "temperature_C": 25}
    }
  }
}
```

从各自导出记录填写求解器、版本、激励、负载、探针及单位。瞬态使用 `transient` 和时间单位，扫频使用 `ac` 和频率单位。所有额外工况字段也参与比较。两个 CSV 的轴值须逐点相同且严格递增。错轴、错求解器或错单位会给出原因；只有旧版自由文字 `test_condition` 的清单返回 `simulation.status=not_run`。可用外部求解器产生的 CSV 验证模型，导出来源与求解器需按实际填写。

在 VERSO-2 公开工程的 17 个留出图页上，CLI 和 MCP stdio 均找回 28 个原生告警图元，每项均可回指原件。先前的独立单引脚网表预测漏掉了全部 10 个阳性图页。这些页分别编辑，作者的集成 ERC 为 0 项，两个整板 DRC 阶段均公布 0 项。Luna 和 VERSO-2 的同板改版原生波形均待取得。[公开原件](https://github.com/Masafuro/ADX/tree/2b6394b986f940a7857bba2931b3c30043e8d736/hardware/SANDBOX/SPECIAL/VERSO-2) · [1.3.2 验收计划](../../docs/PLAN_v1.3.2.md)
