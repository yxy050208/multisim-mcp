# 兼容性矩阵 / Compatibility matrix

## 1.3.4 开发验证

Windows 上的 Python 3.10.0、3.11.9、3.12.10、3.13.14、3.14.0 和 3.15.0 均通过两代 stdio 握手、通用工具发现和版本映射测试。3.12 使用 32 位解释器，其他前端使用 64 位。3.11、3.14 和 3.15 使用临时嵌入式环境，仅验证本地依赖、导入、协议与回放。以上结果不覆盖每种 Python 安装方式。

本轮实机使用 Multisim 14.3 和 Python 3.12.10 32 位 worker。14.0、14.1、14.2、14.3.1、14.4 仅验证缺少匹配证据时的降级。历史测试记录单独列出。现场复测请保留采集目录和清单，再使用下方的离线核对命令。

本表区分“协议可发现”“无 COM 测试”“真实 Multisim 打开/回导”“真实仿真”四个层级。
`derived` 表示公开宏展开为已支持原语；它不等于 Multisim 数据库中的专用外观元件。
数字器件的端口契约同时记录在 `compatibility/components-14.3.json`，并由复杂数字
回归矩阵验证 `ReportNetlist` 信号行和重开 XML 的 `CiNode` 映射。

| 能力 | Windows 32-bit + Multisim 14.3 | Windows 64-bit | Linux/Docker | 证据状态 |
| --- | --- | --- | --- | --- |
| MCP 2026-07-28 / legacy 初始化 | 支持 | 支持 | 支持 | 协议回归 |
| COM 自动化与 `.ms14` 生成 | 支持 | 支持，使用独立 32 位 worker | 不支持 | 真实回归 |
| 安全 SPICE 工作点/DC/AC/瞬态 | 支持 | 支持，使用独立 32 位 worker | 不支持 | 真实回归 |
| RLC、源、半导体、受控源、传输线 | 支持 | 支持，使用独立 32 位 worker | 仅解析 | 真实回归 |
| NOT/AND/OR/NAND/NOR/XOR/XNOR/JK | 支持 | 支持，使用独立 32 位 worker | 仅展开 | 真实时序回归 |
| XFG 函数发生器 / XSC 示波器 | 支持 | 支持，使用独立 32 位 worker | 仅解析 | 真实仪器回归 |
| 变压器/电位器/继电器/晶振宏 | derived | derived | 仅展开 | 14.3 打开/回导；真实瞬态/工作点/AC 回归 |
| 功率二极管/NMOS/PMOS 宏 | derived | derived | 仅展开 | 14.3 打开/回导；二极管/NMOS 工作点回归；需按实物校准 |
| D/T、COUNTER4、SHIFT_REGISTER4 | derived | derived | 仅展开 | 14.3 打开/回导；DFF 瞬态回归；5 V XSPICE 桥 |
| ADC1/DAC1 | derived | derived | 仅展开 | 14.3 打开/回导；单比特行为模型 |
| ADC4/DAC4 | derived | derived | 仅展开 | 14.3 原生重开、引脚和瞬态已验证；真实多位器件模型仍待校准 |
| 数据万用表/Bode/逻辑分析仪 | 支持 | 支持 | 支持已有 raw 文件 | 无 COM 数值回归 |
| 中英 HTML/PDF 与 `manifest.json` | 支持 | 支持 | 支持已有实验目录 | 无 COM 产物回归 |

注意：ASCII raw 解析器同时支持 `real` 和 `complex` 数据。Bode 适配器从复数输出/输入
传递函数计算幅频、相位、峰值和 -3 dB 交点；只有实值列时返回
`phase_available=false`，不会猜测相位。通用 `rows`/CSV 对复数数据使用幅值，解析结果
另保留实部、虚部与相位供 Bode 等复数感知工具使用。中文 PDF 使用
标准 CJK CID 字体描述，极少数缺少 CJK 字体资源的查看器可能需要安装中文字体。

## Multisim 14.0 的 API 限制（实测）

2026-11-04 与 2026-11-07 分别在 Multisim 14.0 和 14.3 上做了对照实测：

| 调用 | 14.0 | 14.3 |
| --- | --- | --- |
| `ReportNetlist(path, False, 0)` | 对任意文档均返回 `E_ACCESSDENIED`（-2147024891），包括 NI 自带样例；改用相对路径调用还会令 COM 进程崩溃（0xC0000005） | 正常 |
| `ReportBOM(...)` | 同样 `E_ACCESSDENIED` | 正常 |
| `GetCircuitImage(...)` | 正常 | 正常 |
| `EnumComponents` 与 `DoCommandLine` 命令引擎 | 正常 | 正常 |

由于 `Report*` 一族整体被拒，14.0 上无法取得网表级回读证据。当前实现把该失败降级为
`verification.netlist_export.available=false`，并把拓扑与引脚比对记为 `unverified`，
使 `run_circuit_experiment` 与自然语言工程入口在此版本上仍可使用；14.3 上的严格校验
行为保持不变。此外，`components-14.3.json` 之外没有 14.0 的器件映射表，代码按设计
不静默回退，因此依赖映射表的工程向导在 14.0 上仍不可用。

## Release gate

标记为“真实门槛进行中”的适配器在完成 Multisim 14.3 打开、反向网表和仿真回归前
保持 `portable-model`/实验性状态。兼容性问题请附 Multisim 版本、Python 位数、去隐私
后的 `manifest.json` 和最小网表，不要上传授权模板或 NI 安装文件。

## English summary

The table separates protocol discovery, COM-free validation, native open/export,
and real simulation. Portable adapters are derived SPICE models rather than NI
database parts. Missing Bode phase data remains explicitly unavailable.

Digital mappings are versioned in the component manifest. A Multisim version without
an exact verified manifest is rejected by the automatic mapping resolver; it is not
silently treated as compatible with 14.3.

## Version-scoped native evidence

### 在多个 Python 环境中离线复核

在项目根目录用已装好项目依赖的解释器运行 `python tools/verify_version_matrix.py`。默认核对 14.0、14.1、14.2、14.3、14.3.1、14.4 的组件映射、引脚顺序与 MCP 目录是否一致。可重复传入 `--target-version` 选择其他版本。没有采集记录时，API 保留为 `unverified`。

已有本地可信采集目录时，按下例指定 `--evidence`。脚本核对清单中三个文件的长度和 SHA-256，交叉检查 32 位运行环境与报告中的版本，按原始成员表重新计算 API 能力。清单可发现内容变化，其来源仍须由维护者确认。

```powershell
python tools/verify_version_matrix.py --evidence D:\EDA\captures\multisim-14.3
```

输出中的 `python` 与 `bits` 属于回放环境，`native_run=false` 表示未启动 Multisim。`recorded_api` 只描述此前采集到的 Automation API。`mapping_count` 是精确版本的映射条数，`recorded_verified_count` 是其中标有原生验证记录的条数。缺少对应清单时返回 `manifest-unavailable`。例如 14.3 的证据适用于 `NI Multisim 14.3.0`，不适用于 `14.3.1`。四段版本号或混合多个版本的字符串会被拒绝。

如果已有多个独立版本的采集目录，可以重复传入 `--evidence`。每个版本只接受一份记录，14.3 与 14.3.0 视为重复。任一目录不完整、校验失败或明确记载运行环境异常，整次回放都会停止。回放不会检查当前授权。

原生探测前后会核对同一后台进程、独立桌面及 32 位 COM 注册信息。检查失败时，`matrix.json` 记录 `capture_failure`，命令以非零状态退出，不生成有效的 `native-api.json`。运行期间遇到明确的 COM 授权拒绝时，插件释放自己管理的会话，保留失败信息，不重放操作。后续需重新绑定目标工程。普通访问拒绝保留授权状态为未知。

### Capture a fresh Automation API record

The capture command starts a supervised 32-bit Python worker on Windows. It checks
worker isolation and the private desktop before requesting a blank circuit. Pick a
new output directory for each capture.

```powershell
py -3.12-32 tools/run_compatibility_matrix.py `
  --target-version "Multisim 14.3" `
  --target-version "Multisim 14.2" `
  --output D:\EDA\captures\multisim-14.3
```

The tool creates an unsaved blank circuit, writes `native-api.json`, and records
`matrix.json` plus a SHA-256 `manifest.json`. `api-verified` means that the requested
version matches the installed version and its type library was inspected. It does
not certify every component family or complete circuit flow. A known version without
its own probe remains `unverified`; an unrecognized version is `unsupported`.

The 2026-10-03 local probe detected Multisim 14.3. The 14.3 entry is
`api-verified`; 14.2 remains `unverified` until that version is installed and probed.
The evidence is retained locally and does not include NI templates or installation
files.

## 2026-10-16 version gate refresh

The local 32-bit worker detected `Multisim 14.3`. The refreshed matrix requested
three exact targets:

| Requested version | Status | Meaning |
| --- | --- | --- |
| `Multisim 14.3` | `api-verified` | Native Automation API probe matched the installed version |
| `Multisim 14.2` | `unverified` | No 14.2 probe or component manifest is available |
| `Multisim 14.3.1` | `unverified` | Patch-level drift is not borrowed from 14.3 |

The machine reported 32-bit Python and Multisim 14.3. The evidence directory is
`release/multisim-compatibility-20261016-v2`; its `matrix.json`, `native-api.json`,
and `runtime.json` are bound by a SHA-256 `manifest.json`. This proves the API
surface probe only. It does not certify component mappings, schematic round-trip,
or transient behavior for 14.2 or 14.3.1. Those versions require their own
licensed installation, extracted templates, exact manifest, and native regression
before being marked verified.

## Component mapping matrix

The component layer now exposes a separate exact-version mapping matrix. It records
the manifest SHA-256, logical family, native name, pin signature, model source and
per-entry `native-verified`/`native-unverified` status. It never copies a mapping from
a neighboring version:

```powershell
$env:PYTHONPATH = '.;mcp_server'
python tools/build_component_mapping_matrix.py `
  --target-version 14.3 `
  --target-version 14.2 `
  --target-version 14.3.1 `
  --output C:\Temp\component-mapping-matrix.json
```

The current source matrix contains an exact `14.3` manifest with 18 component
entries, 16 marked `native-verified`. Both `14.2` and `14.3.1` remain
`manifest-unavailable` with empty mappings. This is a manifest evidence report,
not a claim that the current machine can execute every listed component.
