# 保护版 AD7866 的板载 / J4 基准复测

在同一块板上分别测 JP1 的两种装配。每帧保留原始 A、B 码和转换时刻，再将 C11.1 相对 C11.2 的端电压插值到该时刻。报告给出 1 kHz 等效时差的带误差区间、双向串扰的实测值或上限，以及该配置的 ngspice 和 LTspice 预测。[采样接线与五组激励](BENCH.md) · [跳帽、保护器件与仿真条件](protected/README.md)

## 生成可带到台架的离线包

用同一装配的板载 / J4 原生工程制包。已知实物板号时加上 `--board-id SAR-017`，会一并生成十组采集清单和目录。省略该参数可由操作员在首次启动时录入板号。输出路径可为新目录或 ZIP 文件。

```console
multisim-mcp board bench-kit --onboard-simulation models/board-onboard --j4-simulation models/board-j4 --output AD7866-bench.zip
```

在测量机解压 ZIP，Windows 双击 `start.cmd`，其他系统运行 `python3 bench.py`。填一份 `session/setup.json`，每个采集组放入 ADC 与 C11 两个原始文件。采满十组后再启动一次，即可得到中文摘要、原件快照、逐帧 CSV 和双求解器对照。已装项目 CLI 时也可运行 `multisim-mcp board bench-import <解压目录> --json`。选配板用实物板号的两份仿真工程；标称装配包可在录入板号后记录实装 R6/R7，保留外部模型的比较条件。默认导入 16 位串行字，生成阶段可用 `--adc-format` 选择 12 位码、四线 VCD 或数字 CSV。[包内操作说明](../../mcp_server/multisim_mcp/bench_station/README.md)

MCP 的 `generate_functional_board` 使用通用的“双通道同步采样板”描述，`bench_kit` 传 `{"action":"prepare","directory":"AD7866-bench.zip","onboard_simulation":"models/board-onboard","j4_simulation":"models/board-j4"}` 即可生成。导入时传 `{"action":"import","directory":"解压后的目录"}`。

## 接线与采集

1. 记下板号、R6/R7 的装配记录、板温、基准电压、信号源和线缆。断电切换 JP1。板载 REF3125 用 1–2，J4 外接用 2–3，J4.1 加 2.5 V，J4.2 接地。每种装配用相应阻容读数生成模型，并开启 `--compare-solvers`。两次运行可以使用同一块 PCB、同一对阻容和不同的硬件触发。
2. 在 C11 的两个焊盘作直流耦合差分测量。可用一个差分探头，也可保存两个通道对同一仪器地的读数。后一种方式在每个示波器采样点计算正端减负端。记录探头带宽、连接方向、仪器型号和时间对准的不确定度。
3. 用共享采集时钟或可校准的公共触发记录 C11 与 ADC 的 CS 下降沿；在采集端校正有证据支持的固定触发偏移和时钟漂移。为同一时基下的记录分配同一 `timeline_id`。使用以触发为原点的秒数，保留触发前后余量，电压记录须覆盖首末帧及其对准不确定度。两个文件各自从零开始或 USB 包到达时间不足以建立共同时间轴。
4. 每种装配采集 `common`、`common_swapped`、`drive_a`、`drive_b`、`quiet`。时差用约 20,000 对/秒下的同一 1 kHz 信号，互换的是两根模拟线。单侧激励时，安静端保持 1.25 V，保留同频的安静对照。每组至少 64 个周期。要补测 10 kHz 串扰，另取高于 20,000 对/秒的三组单侧和安静记录，并单独声明帧率。

**ADC 原码**可直接用四线 VCD / 数字 CSV，或在解码后保存下列一帧一行的 CSV。若已去除状态位，用 `adc12_codes` 和 `code_a,code_b`。时间戳始终对应同一个 CS 下降沿。[逻辑分析仪格式](LOGIC_CAPTURE.md)

```csv
frame,time_s,word_a,word_b
90001,0.00010000,0x0800,0x1801
90002,0.00015000,0x0850,0x1851
```

**电压探头**使用 `time_s,voltage_v`（差分探头）或 `time_s,positive_v,negative_v`（两探头）。例如下列首行的端电压为 2.50000 V。

```csv
time_s,positive_v,negative_v
0.00008000,2.50220,0.00220
0.00013000,2.50225,0.00223
0.00018000,2.50221,0.00222
```

## 同板两种装配的清单

`pair.json` 中的 `manifest` 相对于该文件，`simulation` 相对于 CLI 的 `--simulation` 或 MCP 的 `simulation_dir`。已有绝对路径也可用。每种模式均可单独提交一份清单。

```json
{
  "schema_version": 2,
  "board_id": "SAR-017",
  "configurations": {
    "onboard": {"manifest": "onboard.json", "simulation": "board-onboard"},
    "j4": {"manifest": "j4.json", "simulation": "board-j4"}
  }
}
```

下面是一份单次采集的清单示例。文件名、板号、实际采集时刻、板温、探头设置、允许的最大采样间隔和触发误差界都应换成本次台架记录。没有夹具校准时可省略 `calibration`，此时时差保留估计值，实板结论为 `inconclusive`。

```json
{
  "schema_version": 2, "evidence_kind": "project_board",
  "board_id": "SAR-017", "reference_source": "onboard",
  "board_sha256": "<该装配 board-report.json 的 verification.board_sha256>",
  "source": "<信号源、分配器及线缆标识>", "instrument": "<ADC 采集器及示波器标识>",
  "captured_at": "<实际 ISO 8601 时间及其时区>", "temperature_c": 25.0,
  "reference_v": 2.500, "sample_rate_hz": 20000,
  "captures": [
    {"board_id":"SAR-017", "reference_source":"onboard", "timeline_id":"trigger-01",
     "role":"common", "frequency_hz":1000, "file":"onboard/common.csv", "format":"ad7866_words"}
  ],
  "reference_traces": [
    {"board_id":"SAR-017", "reference_source":"onboard", "timeline_id":"trigger-01",
     "pins":["C11.1","C11.2"], "file":"onboard/common-scope.csv", "point":"C11",
     "instrument":"<实测仪器及探头>", "bandwidth":"<实际带宽>",
     "coupling":"dc", "nominal_v":2.5, "max_gap_s":0.000051,
     "clock_reference":"<公共触发标记、时钟校准记录>", "alignment_uncertainty_s":0.000000020}
  ]
}
```

其余四组各追加 ADC 记录与对应的 C11 记录。若示波器贯穿多个激励组连续采集，只需为同一时间轴提供一份电压轨迹；可用 `start`、`count` 选择同一个 ADC 文件中互不重叠的窗口。若时钟在两次采集之间复位，使用新的时间轴 ID。J4 清单将各处模式换成 `j4`，填写对应的 PCB 哈希。软件核对板号、JP1、除 JP1 装配值以外的完整 PCB、滤波器装配及原生网表。可在每个 ADC 或电压文件上声明 `sha256`，也可通过 `original` 保存原件的文件、来源 URL 和 SHA-256。

在 `calibration` 中写入 `reference`（校准记录）和 `fixture_bound_ns`（互换后剩余夹具时差的上界）。若另有独立码值偏差标定，可提供 `code_bias_reference`、`code_bias_bound_ns`。仪器间触发不确定度用于约束 C11 观测；A、B 两路在同一转换帧内拟合。[时差预算与分辨限](BENCH.md)

```console
multisim-mcp board bench pair.json --simulation ./models --output bench-report.json --require-pass
multisim-mcp board bench onboard.json --simulation ./models/board-onboard --include-aligned-frames --output onboard-frames.json
```

MCP 使用 `generate_functional_board(description="双通道同步采样板", bench_manifest=".../pair.json", simulation_dir=".../models", bench_report=".../bench-report.json")`。需要逐帧数据时传入 `include_aligned_frames=true`。旧版独立波形与录音可继续用版本 1 清单。

## 读取报告

- 每个 `captures[].reference_alignment` 保留探头极性、原件哈希、首末时刻、原点匹配和插值的帧数、C11 极值与均值，以及包含帧号、转换时刻、两路码和端电压的有序摘要。可选的 `columns`、`rows` 给出全部对应关系。只有电压轨迹执行线性插值。超出电压轨迹覆盖、时间倒退、丢帧或窗口中存在超限电压采样间隔时，导入会给出错误。
- `timing_1khz.absolute_interval_ns` 包含互换线缆、码值和分段重复性的误差预算。上界 ≤125 ns 为通过，下界 >125 ns 为超限，跨越门限则待定。实板两次共模采集还须在 AD7866 指定性能的 2.5 V ±1% 基准范围内。整板两种跳帽均通过时，`--require-pass` 才返回 0；公开或合成对照的整板状态为 `not_measured`。[AD7866 数据手册，第 2、14 页](https://www.analog.com/media/en/technical-documentation/data-sheets/AD7866.pdf)
- `crosstalk["1000"].A_to_B` 和 `B_to_A` 分别给出基波比值、`resolution_db` 和上下界。未分辨时读 `upper_bound_db`。每个方向的 `solvers.ngspice` 与 `solvers.ltspice` 列出输入路径预测、包含共享基准的复数叠加预测，以及未知相位的幅度上界。对同板、同配置、规定基准与模型温度、频率相符且已分辨的读数，`measured_minus_combined_db` 给出差值。两套模型均假设 2 pF 通道间耦合、安静端 1.25 V、每伏激励对应 10 µA 同相基准负载。

## 重放公开对照

下载 Pierre Haessig 在 Rennes 发布的三相同钟记录，以及 Lindos Test CD1 原始 ZIP。脚本核对两个原件的 SHA-256，保存转换后的输入、清单及报告。原件可放在仓库外。[Haessig 数据与 CC BY 4.0 许可](https://github.com/pierre-haessig/grid-voltage/tree/96e33050877a66a55afec10b72ae6f347408f763) · [Lindos 数据与轨道表](https://lindos.co.uk/products/la100/lindos-test-cd1)

```console
python examples/simultaneous-acquisition/replay_reference_bench.py Grid_volt_3ph_2025-10-08.csv CD1wav-1.zip models/board-onboard models/board-j4 new-replay
```

Haessig 对照保留原始时间，将 V1、V2 按 `round(2048 + 64·V)` 转成码值，V3 仍用实测伏特。5,000 帧中留出 2,499 个 V3 点，用原件检验插值误差。数据的基波约为 50 Hz，此项只验证对齐。Lindos 对照以 44.1 kHz 数字轨道构造带状态位的 12 位字：码值为每段固定直流偏置加 `round(PCM16/4)`，两种虚拟配置使用不同原始窗口。虚拟探头在同一帧时钟上生成已知的差分斜坡。板载分支用左右隔离的数字轨道验证上限，J4 分支人为加入 1% 和 2% 的双向耦合验证幅比与方向。测试原件、数字注入和实板采集使用各自的证据类型。
