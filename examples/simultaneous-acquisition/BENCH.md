# AD7866 双通道同帧台架复测

从 J2、J3 输入到同帧 ADC 输出，测量 1 kHz 下 B 相对 A 的等效时差，以及单边激励向另一路传入的基波。125 ns 相当于 0.045°，在每秒 20,000 对的采样率下仅为 0.0025 帧。处理程序按原始帧拟合相位，保留 B 滞后为正的符号。板上的两个滤波器、运放、ADC 和夹具都会影响端到端读数。[板卡和引脚](README.md) · [AD7866 数据手册，表 III](https://www.analog.com/media/en/technical-documentation/data-sheets/ad7866.pdf#page=19)

同一清单还可测两路码值噪声、SINAD、有效位数和独立基准电压，或只导入质量测量记录。[采样质量与可复现的公开对照](SIGNAL_QUALITY.md)

从逻辑分析仪导出的四线 VCD 和数字 CSV 可直接填入各组采集项。报告保留 CS 时间、帧周期与原件哈希，采集异常可定位至具体帧和时刻。[探头映射、导入与已知序列](LOGIC_CAPTURE.md)

保护板可按同一板号与硬件时钟联合导入 C11 电压、两路 ADC 原码和两种跳帽配置，并与两套求解器对照。[板载与 J4 基准的同步台架复测](REFERENCE_BENCH.md)

## 采集五组数据

1. 给 J1 提供 5 V 和 3.3 V。原版由 J4 提供 2.5 V。保护板按装配记录设置 JP1，板载模式可留空 J4，两种模式都可在 C11.1 对 C11.2 核对 ADC 端基准。测量并记录基准电压、板温和帧率。用同一个校准的低阻正弦源经过分配器和两条标有编号的线，驱动 J2/A 与 J3/B。可从 1.25 V 偏置、1 V 峰值、1 kHz 开始，检查两个通道均有余量。记录信号源、时钟、源阻抗、幅度及线缆组合。
2. 按板卡协议从同一 CS 转换帧、同一组 16 个时钟同时读取 DOUTA、DOUTB。以采集端产生的连续原始帧号写一行。每组建议记录至少 1 秒，采集多轮以观察温漂和重复性。保持帧号和两路列的原始顺序，发现在传输中丢帧时重采该组。USB 包到达时间不适合作为转换时刻。
3. 按下表接线。互换发生在 J2/J3 的模拟线缆端，两路 DOUT 的身份始终跟随 ADC。单边测量时，将未激励输入通过与驱动端相当的源阻抗接到中点直流偏置，记录空载底噪和夹具自身泄漏。对低于夹具隔离能力的结果，报告整套接线能分辨的上限。

| 清单中的 `role` | J2 / ADC A | J3 / ADC B | 用途 |
| --- | --- | --- | --- |
| `common` | 分配器线 1 | 分配器线 2 | 同源基波相位 |
| `common_swapped` | 分配器线 2 | 分配器线 1 | 抵消两条激励路径的可互换时差 |
| `drive_a` | 正弦 | 直流偏置 | A→B 串扰 |
| `drive_b` | 直流偏置 | 正弦 | B→A 串扰 |
| `quiet` | 直流偏置 | 直流偏置 | 两路背景和测量下限 |

原始串行字可用十六进制或十进制，列名如下。此板选择 VA1/VB1、RANGE=0、A0=0。A 字高四位应为 `0`，B 字应为 `1`。若采集器已解包，可用 `adc12_codes` 和列名 `frame,code_a,code_b` 导入 0–4095 的直二进制码。此时保留采集器的列映射记录。导入器会检查两路帧顺序、所选窗口的端点码和哈希。立体声 PCM16 WAV 可用作外部参考。

```csv
frame,word_a,word_b
90001,0x0800,0x1800
90002,0x0849,0x184A
```

## 清单与调用

以下为清单结构示例。将示例身份、读数、文件名、校准记录和界限替换为本次采集值。`board_sha256` 取对应生成工程 `board-report.json` 中的 `verification.board_sha256`。用阻容读数生成了专用装配记录时，`board_id` 应与 `filter-assembly.json` 一致。

```json
{
  "schema_version": 1,
  "evidence_kind": "project_board",
  "board_id": "填写样板编号",
  "board_sha256": "填写本次装配对应的 PCB SHA-256",
  "source": "填写信号源、幅度、偏置、阻抗和接线记录编号",
  "instrument": "填写采集器、固件、时钟和帧率测量记录",
  "captured_at": "2026-12-04T12:00:00+08:00",
  "temperature_c": 25,
  "reference_v": 2.5,
  "sample_rate_hz": 20000,
  "calibration": {
    "reference": "填写夹具校准记录编号，数值按实际记录填写",
    "fixture_bound_ns": 10
  },
  "captures": [
    {"role": "common", "format": "ad7866_words", "file": "common.csv"},
    {"role": "common_swapped", "format": "ad7866_words", "file": "swapped.csv"},
    {"role": "drive_a", "format": "ad7866_words", "file": "drive-a.csv"},
    {"role": "drive_b", "format": "ad7866_words", "file": "drive-b.csv"},
    {"role": "quiet", "format": "ad7866_words", "file": "quiet.csv"}
  ]
}
```

文件路径相对清单解析。每组可指定 `sha256` 与窗口 `start`、`count`，单位均为一对原始帧，`start` 从文件内第 0 帧起算。原文件、变换前的来源文件和配对码可分别追踪。导入报告保存文件 SHA-256、选中窗口首末帧号和交错码 SHA-256。重复数据、重叠窗口、丢帧或削顶会报错。原始频率默认 1 kHz，每组至少 64 个周期。10 kHz 串扰需要单独采集高于 20 k 对/秒的 `drive_a`、`drive_b` 和 `quiet`，例如每组都设置 `"frequency_hz": 10000, "sample_rate_hz": 80000` 并记录更改后的采集工况。

以已经运行原生模拟、含 `analog/measurements.json` 的同步采样板生成目录为参照。

```shell
multisim-mcp board bench capture/manifest.json --simulation generated/simultaneous --output reports/bench.json --json
multisim-mcp board bench capture/manifest.json --simulation generated/simultaneous --require-pass --json
```

通用和 KiCad MCP 连接可调用现有板级工具 `generate_functional_board`，沿用原有的工具列表。MCP 调用参数示例如下。

```json
{"description":"双通道同步采样板","bench_manifest":"capture/manifest.json","simulation_dir":"generated/simultaneous","bench_report":"reports/mcp-bench.json"}
```

`bench_report` 可省略，指定时需要新的文件名。CLI 退出码 0 表示完成外部回放或样板时差通过，1 表示样板未通过或 `--require-pass` 缺乏样板通过证据，2 表示输入或执行错误。`--require-pass` 的判据为时差，串扰的实测值或上限在每个方向的条目中提供。

## 时差和串扰怎么判读

- 每组按连续原始帧分块，从激励通道估计各块实际频率，同频拟合两个通道的直流、正弦和余弦分量。等效时差取一个周期内的主值。两次接线的时差取平均，半差给出线缆贡献。`repeatability_ns` 取两次接线的最大块偏差的平均。所有时差块须在 1 kHz ±1 Hz 内，样板配对帧率须在 20 k 对/秒的 ±0.1% 内。
- `guard_ns` 由块间偏差、码值量化界限和 `fixture_bound_ns` 相加。夹具界限应覆盖校准后残余的源相位、时基与接线误差。默认按每个原始码 ±0.5 LSB 推导相位误差上界。若有独立实验约束同等幅度、帧率和采样相位覆盖下的量化偏差，可填 `code_bias_bound_ns` 及对应的 `code_bias_reference`。增加相同相位的重复采样不会自动缩小这项系统误差。
- `absolute_interval_ns` 是带上述界限的绝对时差区间。上端 ≤125 ns 为 `pass`，下端 >125 ns 为 `fail`，跨门限或缺少校准/互换记录为 `inconclusive`。`interval_verdict` 供数值对照，`board_verdict` 只接受声明为 `project_board`、身份匹配的本板原始数据。公开外部数据和数字控制在样板栏均为 `not_measured`。
- 串扰按 `20 log10(|静止通道基波 / 激励通道基波|)` 计算，保留复数相位后再合成各块结果。`resolution_db` 综合空载基波、块间散布和量化界限。可分辨时给出 `measured_db` 和界限，低于分辨能力时 `measured_db` 为空，仅给 `upper_bound_db`。缺少单边激励或空载记录时标记缺项。
- 原生参照逐一核对 PCB、网表、装配记录和两个方向的 ngspice 波形，在同一频点从原始幅值重新计算 dB。该模型假设输入间有 2 pF 耦合，跟踪态 AC 结果与台架采样属于不同观测条件。样板结果保留夹具泄漏，解读差值时要同时查看参考电压、板温、驱动阻抗和采样条件。外部硬件只并列显示各自读数，`measured_minus_simulated_db` 为空。

## 两份可追溯的公开对照

| 来源 | 所用数据 | 独立核对结果 |
| --- | --- | --- |
| Delback 的 HFS75 实际采集链，44.1 kHz / 16 bit | 单左、单右各取 0.5–4.5 s，公共参考取 0.5–2 s，静槽取 5–8 s | A→B −22.15 dB、B→A −28.85 dB。作者给出的隔离度约为 22、28 dB。公共音调分块实测 976.02–983.69 Hz，无法用于 1 kHz 时差验收。 |
| Lindos Test CD1 原始数字参考，44.1 kHz / 16 bit | 01、44 为两条 1 kHz 双声道音轨，互换列后逐码相同。59、63 为单边激励，09 为空载。各取第 1–2 s | 共模时差约 0 ns，保守绝对上界 54.63 ns。两个单边音轨的静止通道均只能报告约 −68.93 dB 的上限。 |

复现时从发布者下载原件。HFS75 的三个 FLAC 与完整解码后的交错 PCM 均有固定 SHA-256。Lindos 的 ZIP 固定 SHA-256，脚本直接读取其中的 WAV 并检查共模音轨的左右码。原始数据和本地采集记录保存在工作目录。[HFS75 采集链、原始录音和作者读数](https://delback.co.uk/turntable_tests/) · [Lindos 官方音轨表及下载](https://lindos.co.uk/products/la100/lindos-test-cd1)

从仓库根目录执行。Windows PowerShell 可使用系统自带的 `curl.exe`。在 Linux 或 macOS 上，用 `mkdir -p originals` 建目录并使用 `curl`。

```powershell
New-Item -ItemType Directory -Force originals | Out-Null
curl.exe -fL https://delback.co.uk/turntable_tests/rumble_1khz_10cmps_ref.flac -o originals/rumble_1khz_10cmps_ref.flac
curl.exe -fL https://delback.co.uk/turntable_tests/left_only_1khz_5cmps.flac -o originals/left_only_1khz_5cmps.flac
curl.exe -fL https://delback.co.uk/turntable_tests/right_only_1khz_5cmps.flac -o originals/right_only_1khz_5cmps.flac
curl.exe -fL https://lindos.co.uk/wp-content/uploads/2023/09/CD1wav-1.zip -o originals/CD1wav-1.zip
```

安装项目后，从仓库根目录执行下面的脚本。第二个路径参数指向已运行仿真的板工程。源文件目录可在两次回放间复用，输出目录各自独立。HFS75 的无损解码需要本机 FFmpeg。

```shell
python examples/simultaneous-acquisition/replay_public_bench.py originals generated/simultaneous out/hfs75 --dataset hfs75
python examples/simultaneous-acquisition/replay_public_bench.py originals generated/simultaneous out/lindos --dataset lindos
```
