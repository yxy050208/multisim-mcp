# 嘉立创 EDA 专业版单平台改版复核

本接入面向专业版 **4.1.105**。一个项目导出的 `.epro2` 同时包含封装、物理焊盘和网络。前端直接读取工程，以位号比较元件值、封装、制造商及供应商料号，以焊盘编号比较网络。对只提供图纸、缺少嵌入封装的输入，会报告缺项。原生规则采集需要已完成厂商首次注册、并已打开工程的专业版桌面编辑器。[厂商 CLI](https://prodocs.lceda.cn/cn/api/guide/cli.html) · [原生文件格式](https://github.com/easyeda/easyeda-client-cli/blob/main/easyeda-format.md)

## 安装与基本比较

```sh
python install.py lceda-pro
multisim-mcp board compare before.epro2 after.epro2 --engine-version 4.1.105 --output review --json
```

MCP 连接名为 `eda-lceda-pro`，包含 `runtime_status` 与 `compare_board_revisions`。命令行和 MCP 使用同一比较器，输出路径请选择新目录。工程含多份 PCB 时，在比较条件 JSON 中指定 `"lceda_pcb": "<两版共有的 PCB 文档 UUID>"`。未选择时会列出可用文档。当前范围为同一逻辑布局；位号改名会显示为位号移除及新增。

## 原生电气与布线检查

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

## 比较专业版导出的波形

在两版工程上使用相同激励、探针、单位和采样设置，导出各自的 CSV。将下例的 `lceda_waveforms` 替换上例的 `dc_fixture`。实际列名与导出标题一致时，复核器逐点比较，返回差异最大处的时间、两版数值及差值。它会核对原始文件摘要，拒绝样本轴、单位约定或文件绑定不完整的输入。单位由复核人按导出设置声明。多布局工程还需在两边波形记录中填入与 `lceda_pcb` 相同的 `pcb_document`。

```json
{
  "lceda_waveforms": {
    "axis": "Time", "axis_unit": "s", "signal": "V(out)", "signal_unit": "V",
    "absolute_tolerance": 0.01,
    "baseline": {"file": "before/trace.csv", "sha256": "<CSV SHA-256>", "board_sha256": "<工程 SHA-256>", "version": "4.1.105", "test_condition": "3.3 V step, 10 kOhm load"},
    "candidate": {"file": "after/trace.csv", "sha256": "<CSV SHA-256>", "board_sha256": "<工程 SHA-256>", "version": "4.1.105", "test_condition": "3.3 V step, 10 kOhm load"}
  }
}
```

本地验收使用 Linux x64 发行版验证了客户端版本和协议桥，文件读取、直流夹具和 MCP 调用在 Windows 上验证。原生报告定位与 CSV 比较使用带已知答案的接口样例测试。第二轮公开板卡的原生 ERC/DRC 和厂商仿真波形尚缺实采报告。

第三轮使用新选的 VERSO-2 公开工程和作者在 4.1.105 上保存的逐页原理图规则结果。研究用导入程序将作者的 `strictPass/verbose` 格式接到现有解析器，在 17 个留出图页中找回 28 个原生告警图元，每一项都能回指原件。独立的单引脚网表预测漏掉了全部 10 个有告警的图页。这些页分别编辑，作者的集成 ERC 为 0 项，两个整板 DRC 阶段均公布 0 项。Luna 和 VERSO-2 的同板改版原生波形均待取得。研究用格式的常规 CLI/MCP 接入列入 1.3.2 计划。[公开原件](https://github.com/Masafuro/ADX/tree/2b6394b986f940a7857bba2931b3c30043e8d736/hardware/SANDBOX/SPECIAL/VERSO-2) · [1.3.2 验收计划](../../docs/PLAN_v1.3.2.md)
