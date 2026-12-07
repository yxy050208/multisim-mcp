# EDA-mcp 1.3.2

## 中文

供升级复核的候选版本。Python 包、CLI、Registry 标识和 DSH 插件沿用原有名称。已有 1.3.1 用户可以在原 Python 环境中安装候选 wheel，并继续使用保存的客户端配置。

- **嘉立创专业版 4.1.105**。CLI 与 MCP 按内容识别 `.epro` 和 `.epro2`。VERSO-2 的 17 张图页可定位 28 条原生 ERC 告警。VERSO-4 的 13 条原生 DRC 记录包括 7 条间距违规；保留原始单位、坐标及 JSON 指针，仅有差分网络名的两条记录返回网络对。报告没有记录导出程序版本时，单独标明工程提供的版本出处。[公开样本与复核步骤](../examples/board-review/LCEDA_PRO.md)
- **四层板电源与地复核**。报告按焊盘列出内铜路径的入口、出口及毫米坐标，并可分别移除每张内铜复算。留出的 KC-01-2702 上，L2 为 13 个 5 V 焊盘中的 9 个提供必要路径。移除 L3 后，53 个地焊盘仍可从起点到达。作者同次提交的原生 DRC 记录 141 个检查项、0 个问题，未提供逐焊盘结果。缺铜层或关键网名时，报告标出受影响的未判定项。[同版工程、制板包与 DRC](https://github.com/bigJRo/KerbalControllerMk1/tree/ba15996def03956150d97fc6fb275d4f5beb7b4c/Documents/Drawings/source/KC-01-2700)
- **波形与板卡**。比较前核对激励、负载、探针、单位、求解器和时间或频率轴。Luna 的公开工程可复算 ngspice 夹具；其两版嘉立创编辑器导出的原始波形仍待取得。双通道板的 125 ns 门限需要同一块板的实际采集数据。[板卡工作流](FUNCTIONAL_BOARDS.md)
- **Multisim worker**。`multisim-mcp doctor` 和 `runtime_status` 显示前端与 32 位 worker 的包版本。版本相异会提示在具体解释器中安装同版 wheel，或用 `MULTISIM_MCP_WORKER_PYTHON` 选择已配好的解释器。原有 `multisim_mcp` 字段仍代表 worker 报出的版本。
- **Python 与元器件索引**。Python 下限为 3.10。CI 在三个操作系统上以 3.12 演练升级，另外覆盖 Linux 上较新解释器以及 Windows 32 位协议。按料号、后端和版本查询已有引脚、封装和证据。采购后缀及相邻 EDA 版本分别验证。[索引用法](COMPONENT_COVERAGE.md#look-up-a-part-by-backend-and-version)
- **候选包**。使用同一目录下的 wheel、sdist、npm tarball 和 `SHA256SUMS.txt`。Linux 用 `sha256sum -c SHA256SUMS.txt`，macOS 用 `shasum -a 256 -c SHA256SUMS.txt`。Windows 可用 `Get-FileHash -Algorithm SHA256` 核对清单。插件在现有 DSH web profile 中升级后需重启该 profile。[DSH 安装说明](../integrations/deepseek-harness/README.md)

## English

This 1.3.2 candidate upgrades the existing `multisim-mcp` distribution and `multisim-mcp-dsh-plugin` bundle in place. The Registry ID remains `io.github.yxy050208/multisim-mcp`. Retain the client entry created by 1.3.1.

- **EasyEDA Pro 4.1.105** identifies both project extensions by content. The public VERSO-2 corpus resolves 28 native ERC warnings across 17 sheets. The VERSO-4 DRC report contains 13 records, including seven clearance violations. Findings retain source coordinates, units and JSON pointers. Two records identify only a differential net pair. Project and report version provenance are labelled separately. [Source formats and examples](../examples/board-review/LCEDA_PRO.md)
- **Four-layer power and ground** reports the entry and exit holes of each inner-plane path in millimetres and identifies pads lost when each inner film is removed. On the held-out KC-01-2702, nine of 13 pads on 5 V require L2. All 53 ground pads remain reachable without L3. The author's native DRC from the same commit records 141 checks and zero findings, with no per-pad results. Missing copper films or critical net labels leave the affected checks unassessed. [Original project, fabrication files and DRC](https://github.com/bigJRo/KerbalControllerMk1/tree/ba15996def03956150d97fc6fb275d4f5beb7b4c/Documents/Drawings/source/KC-01-2700)
- **Waveform comparison** requires matching stimulus, load, probes, units, solver and sample grid. The Luna revisions have reproducible ngspice fixtures. Editor-native Luna traces and physical dual-channel board samples for the 125 ns criterion are still outstanding. [Board workflows](FUNCTIONAL_BOARDS.md)
- **Multisim diagnostics** report the frontend and worker versions separately. If they differ, install the matching wheel into the reported 32-bit interpreter or select an existing interpreter with `MULTISIM_MCP_WORKER_PYTHON`. The version warning is advisory.
- **Python and parts** retain the Python 3.10 floor. The upgrade matrix uses Python 3.12 on Windows, Linux and macOS, with additional Linux interpreters and a separate Windows x86 protocol job. Exact backend/version part lookup exposes recorded pin, footprint and model evidence. [Component index](COMPONENT_COVERAGE.md#look-up-a-part-by-backend-and-version)
- **Install the candidate** after verifying all three archives against the accompanying SHA-256 list. Run the commands below from the archive directory in an environment that already uses 1.3.1. The second command is for the DSH web profile. Restart the profile after installation. To restore 1.3.1, explicitly reinstall its wheel and `multisim-mcp-dsh-plugin@1.3.1` in the same environment and profile. [DSH installation](../integrations/deepseek-harness/README.md)

```sh
python -m pip install --upgrade ./multisim_mcp-1.3.2-py3-none-any.whl
dsh plugin --profile web add ./multisim-mcp-dsh-plugin-1.3.2.tgz
```
