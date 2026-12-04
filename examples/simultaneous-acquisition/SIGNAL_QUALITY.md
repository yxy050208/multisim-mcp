# 双通道采样质量和基准电压复测

`board bench` 能在原有时差、串扰报告中附加两路码值噪声、正弦信噪失真比（SINAD）、有效位数（ENOB）和独立仪表采集的参考电压。CLI 和通用、KiCad MCP 连接都接受同一份清单。[接线与同帧格式](BENCH.md)

## 采集与导入

将 J2、J3 以已知低阻接到稳定的量程中点，留出足够稳定时间，再按正常转换帧率保存两路原码。记录偏置源、带宽和板温。测动态性能时改用同源低失真正弦，保留输入频率、幅度和板上实际基准电压。一次采集至少 64 个周期。举例来说，每秒 20,000 对时可选 997 Hz，取约一秒的记录，使采样点覆盖一个周期的不同相位。若在同一时钟下固定使用 1 kHz，一个周期只经过 20 个采样相位。

在现有样板清单里加入以下记录即可。第一个文件的列头为 `frame,word_a,word_b`，已经解包的 12 位码可使用 `adc12_codes` 和 `frame,code_a,code_b`。也可以对既有的 `common`、`common_swapped` 或 `quiet` 记录设置 `"quality": true`，一次读取同一个窗口即可兼做两项分析。

```json
{
  "captures": [
    {"role": "dc_noise", "format": "ad7866_words", "file": "midscale.csv"},
    {"role": "sine", "format": "ad7866_words", "file": "tone.csv", "frequency_hz": 997}
  ],
  "reference_traces": [
    {
      "board_id": "填写与清单相同的板号",
      "point": "C11.1 对 C11.2，ADC 基准端",
      "instrument": "填写独立仪表、探头、量程及校准记录",
      "coupling": "dc",
      "bandwidth": "填写仪表带宽或积分时间",
      "nominal_v": 2.5,
      "file": "reference.csv"
    }
  ]
}
```

参考通道从独立仪器导入 `time_s,voltage_v`，时间以秒计且须严格递增，可与 ADC 使用不同帧率。对带前置放大的交流波形，先按仪器实际增益换算到被测参考节点的伏特值，在仪表说明中注明换算依据。设 `coupling` 为 `ac` 时给出交流 RMS 和峰峰值。直流耦合还给出均值、中位数、相对标称的偏差和窗口首末变化。ppm 以 `nominal_v` 为分母。时间间隔可以不等，报告附最小、中位和最大间隔，统计量按每条读数等权计算。

```shell
multisim-mcp board bench capture/manifest.json --simulation generated/simultaneous --output reports/quality.json --json
```

MCP 入口为 `generate_functional_board` 的 `bench_manifest` 与 `simulation_dir` 参数。`signal_quality.adc_captures[].capture_index` 可直接查到顶层 `captures` 中的文件哈希、帧号和采样率。仅测参考电压时可用空的 `captures` 列表。仅包含独立正弦、静态码或参考曲线的合法清单默认退出 0，`--require-pass` 仍要求 1 kHz 的样板时差通过。质量测量按每路状态判读。

## 读数怎么用

| 读数 | 定义与条件 |
| --- | --- |
| 直流输入噪声 | 每路去均值后的总体 RMS、最大码与最小码之差。AD7866 样板按 `reference_v / 4096` 将码数换成 ADC 输入端等效 µV。恒定输出标记 `no_code_transitions`，模拟噪声可能小于一档量化间隔。 |
| `amplitude_dbfs` 与 `sinad_db` | 在整段同帧数据上拟合单一基波频率，每路独立拟合直流、幅度和相位。SINAD 为基波 RMS 与整段残差 RMS 之比的 20 倍常用对数。残差包含谐波、噪声和未跟随的相位变化。所有频点按采集带宽计入，无频率加权。 |
| `enob_bits` | 按 `log₂(满量程码跨度 / (√12 × 残差 RMS 码数))` 作满量程折算，同时报告实际输入幅度。输入源失真、模拟前端和 ADC 都会影响读数。有限长度记录的量化残差取决于采样相位和码值分布，折算值可略超编码位宽，需结合测试幅度解读。[ADI 关于噪声与 ENOB 的定义](https://www.analog.com/en/resources/technical-articles/2022/07/16/11/27/noise-enob-and-effective-resoluition-in-analog-to-digital-converter-circuits--maxim-integrated.html) |
| 可用性 | 单路基波峰值低于 8 码或残差数值不可分辨时，ENOB 留空。各四分之一窗口的频率估计须在全段拟合频率的 `1 / 记录时长` 范围内。进入全部 32 个相位区间且最大相位间隙 ≤1/32 周期才报告 ENOB。以上是此流程的记录质量检查。`unstable_tone` 和 `limited_phase_coverage` 保留可计算的 SINAD 与残差。 |
| 基准波动 | `ac_rms_v` 为全记录去均值后的 RMS，包含所记录带宽内的慢变。交流耦合的绝对电压与直流偏差留空。独立参考端读数不能从双通道输出码中直接反推。 |

## 公开对照与复现

| 来源 | 原始数据和复算结果 |
| --- | --- |
| Lindos Test CD1，数字对照 | 第 16 轨额定 −1 dBFS，选第 1–2 秒，测得两路 92.308 dB SINAD、15.206 位。固定 1 kHz 的相干 DFT 独立复核正弦拟合。第 9 轨带抖动静音测得每路 0.5001 码 RMS。[发布者音轨表](https://lindos.co.uk/products/la100/lindos-test-cd1) |
| HFS75 实际拾音和声卡链 | 未调制静槽 5–8 秒的两路 RMS 为 93.30、105.39 个 PCM16 码。公共参考音存在转速波动，两路均返回 `unstable_tone`。该记录没有标定码值对应的伏特数。[发布者接线与原始录音](https://delback.co.uk/turntable_tests/) |
| xDevs 10 V ADR1000 参考源研究 | `raw000` 的 10,000 个示波器点复算出 0.1–10 Hz 下 95.97 nV 交流 RMS、616.59 nV 峰峰值。1 kS/s 的仪器界面显示 95.95 nV、616.6 nV。另取阵列文件中 `QVR-ADR1000-1` 的首批 14 条直流读数，19.41 小时均值为 9.999987311 V，较 10 V 低 1.269 ppm。两份记录各自标识测点与时间窗。[原始数据和测量方法](https://github.com/tin-/adr1000/tree/4fdf11e2f1e7bfd5033c2e41b254f1c13eeb5e1f) · [仪器截图](https://github.com/tin-/adr1000/blob/4fdf11e2f1e7bfd5033c2e41b254f1c13eeb5e1f/noise/single_adr1000_10v_premod001.png) |

从仓库根目录运行。Lindos 和 HFS75 的源文件下载命令见复测手册。以下两条额外的 CSV 下载固定到 xDevs 的同一次提交，回放脚本核验原件的 SHA-256。[原始录音下载步骤](BENCH.md#两份可追溯的公开对照)

```powershell
New-Item -ItemType Directory -Force originals | Out-Null
$sourceBase = 'https://raw.githubusercontent.com/tin-/adr1000/4fdf11e2f1e7bfd5033c2e41b254f1c13eeb5e1f'
curl.exe -fL "$sourceBase/noise/single_adr1000_10v_raw000.csv" -o originals/single_adr1000_10v_raw000.csv
curl.exe -fL "$sourceBase/ltd_data_samples.csv" -o originals/ltd_data_samples.csv
```

```shell
python examples/simultaneous-acquisition/replay_public_bench.py originals generated/simultaneous out/quality-lindos --dataset lindos --signal-quality
python examples/simultaneous-acquisition/replay_public_bench.py originals generated/simultaneous out/quality-hfs75 --dataset hfs75 --signal-quality
python examples/simultaneous-acquisition/replay_public_bench.py originals generated/simultaneous out/quality-reference --dataset xdevs
```

公开对照在 `board_verdict` 栏均为 `not_measured`。项目样板的噪声、动态有效位数和 125 ns 时差需用对应板号的原始采集验证。
