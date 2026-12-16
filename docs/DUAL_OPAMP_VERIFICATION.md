# 双运放换料验证 / Dual op-amp substitution

本地开发版在同一份 [dual-opamp-v1 示例工程](../examples/dual-opamp-v1.json) 上比较器件和反馈电阻。使用 Python 与 ngspice 即可。当前已验证 ngspice 47。原工程保持只读，输出到新目录。

需要比较容性负载、阶跃、噪声和温度工况时，请使用 [v2 工程与多工况验证](TI_MULTI_CONDITION.md)。

## 准备模型

按 TI 的使用条件获取以下两个 PSpice 模型，原样放入同一目录。可直接放入 ZIP，或仅放解包后的指定 LIB 文件。程序不联网获取模型，也不向 MCP 返回模型文本。

| 料号与引脚依据 | 原厂模型下载 | 文件名 |
|---|---|---|
| [TLV9002IDR，TI SOIC-8](https://www.ti.com/lit/ds/symlink/tlv9002.pdf) | [SBOMAL2D，Rev. D](https://www.ti.com/lit/zip/sbomal2d) | `sbomal2d.zip` 或 `tlv9002.lib` |
| [TLV9062IDR，TI SOIC-8](https://www.ti.com/lit/ds/symlink/tlv9062.pdf) | [SBOMAG1E，Rev. E](https://www.ti.com/lit/zip/sbomag1e) | `sbomag1e.zip` 或 `tlv9062.lib` |

若 ZIP 与 LIB 同时存在，优先校验 ZIP 内的库。使用库文件的原始字节核对 [SHA-256 与端口顺序](../mcp_server/multisim_mcp/ti_dual.py)，换行变化也会导致校验失败。型号、修订或摘要不符时请保留未判定结果，核对实际下载版本。

## 运行

在当前开发源码对应的 Python 环境运行。ngspice 可在 PATH 中，或设置 `MULTISIM_MCP_NGSPICE` 为可执行文件路径。

```sh
python -m multisim_mcp.opamp_substitution examples/dual-opamp-v1.json out/dual-01 --models ./ti-models
```

MCP 连接使用 ngspice 后端，将 `MULTISIM_MCP_TI_MODELS` 写入服务进程的环境变量，指向同一个模型目录。通过 `run_spice_netlist` 一次完成，按需发现可搜索“换料验证”。

- `netlist` 传入示例的 JSON 对象。
- `commands` 传入 `verify_substitution`，`backend` 传入 `ngspice`。
- `output_dir` 填写尚不存在的目录。有导出根目录限制时必须在其下方。
- `engine_version` 可选，例如字符串 `47`。任务总超时 `timeout` 默认 120 秒。禁止覆盖和不安全命令。

成功时 `verified-project.json` 是可重新输入的工程副本。它保留电路、验收目标、BOM 和替代方案。模型仍由本机提供。完整的 `evidence.json` 保存输入、每组直流和交流数据、报价结果与复测结果。CLI 验证通过返回 0，拒绝或证据不足返回 1，参数或路径错误返回 2。

## 验收边界

- 只处理单电源同相放大器 U1。A 通道按同相、反相、正电源、负电源、输出依次接 3、2、8、4、1 脚，B 通道接 5、6、8、4、7 脚，以电源电压的五分之一作跟随器偏置。两路分别使用同一型号的单通道宏模型，未建模芯片内部通道间耦合。
- `rf_options_ohm` 最多提供三个反馈电阻值。每个组合使用相同电源、输入范围、负载和目标。夹具为理想电压源与纯电阻负载，名义温度 27 °C。直流扫描输入范围内的 41 点，检查输出相对目标增益直线的最大绝对误差。输出范围只代表该次输入扫描。
- 交流激励在输入区间中点偏置，从 10 Hz 至 10 MHz 每十倍频程 24 点。以 10 Hz 增益作为参考，记录首次降到参考幅度除以 √2 的相邻频率。目标落在两点之间且缺少确定证据时，标为未判定。全段未降至门限时，仅报告测得下限。
- ngspice 在隔离目录启用 PSpice 兼容模式。为通过原有网表校验，程序将 TLV9002 模型一处内部标识符及引用中的加号写为字母，保留公式。若常规迭代失败后由瞬态工作点求解成功，报告中的 `recovered` 会标注相应扫描。中断、缺点、轴错位及无法复测均阻止交付。
- 仅在通过上述指标且符合[采购约束](PART_SOURCING.md)的组合中排序。价格相同时优先保留原件和原阻值。示例采用虚构报价，金额只含 U1，不含电阻、布板或人工。使用真实报价时需更新 `as_of`、库存和报价日期。报价缺失的组合不会按零成本获选。
- 筛选出的工程序列化后再次执行两种扫描，逐点比较结果并重新核对指标。验证范围不含瞬态、容差、温漂、噪声、环路裕度、整板走线、实板测量或采购放行。本功能不改变 Multisim 原生器件支持范围。

## English quick reference

Use the command above with the two pinned TI PSpice archives or the original LIB files. The offline MCP route takes the example JSON as `netlist`, with `commands="verify_substitution"`, `backend="ngspice"` and a fresh `output_dir`. Set `MULTISIM_MCP_TI_MODELS` on the server. The example prices are synthetic.

Only the single-supply non-inverting fixture is supported. An eligible design must meet sampled DC and AC limits and declared sourcing constraints. The serialized selection must pass a second run before delivery. Inspect `evidence.json` for sampled cutoff brackets, solver recovery and rejected candidates. A successful run does not authorize a board change or purchase.
