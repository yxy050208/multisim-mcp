# 从逻辑分析仪复测 AD7866 双通道采样板

在 J1 的 5–8 脚依次接 CS、SCLK、DOUTA 和 DOUTB，分析仪与板共地。采集时包含首帧前的 CS 高电平和末帧后的 CS 释放。使用能分辨 20 MHz SCLK 下降沿与随后 DOUT 跳变的数字采样率。把四路原始电平导出为 VCD 或带时间戳的数字 CSV。[板卡接口](README.md) · [AD7866 图 22、表 III](https://www.analog.com/media/en/technical-documentation/data-sheets/ad7866.pdf#page=18) · [Saleae 数字 CSV 格式](https://new.saleae.com/support/logic-software/saving-and-exporting-data/binary-and-csv-export-formats-2025-update)

## 导入一次采集

在原有台架清单的 `captures` 中写入波形文件。下例将导出文件的四个探头列映射到 ADC 引脚。使用默认名称 `CS`、`SCLK`、`DOUTA`、`DOUTB` 时可省略 `signals`。采样率填每秒转换帧数，例如板上的 20,000 对/秒。

```json
{
  "role": "common",
  "format": "ad7866_digital_csv",
  "file": "common/digital.csv",
  "signals": {"cs": "Channel 0", "sclk": "Channel 1", "douta": "Channel 2", "doutb": "Channel 3"}
}
```

数字 CSV 使用一列 `Time [s]` 或 `time_s`，每个时间点一行四路完整电平。支持负的预触发时间，以及 `0`、`1`、`X` 和 `Z`。VCD 使用 `"format": "ad7866_vcd"`，读取文件中的 `$timescale` 和四个单比特信号。信号名区分大小写，重名时填完整层级，例如 `top.adc.CS`。同一 VCD 时刻的变化合并处理。数字 CSV 时间按十进制秒解析，分辨率为 1 fs。

```shell
multisim-mcp board bench capture/manifest.json --simulation generated/simultaneous --output reports/logic.json --json
```

MCP 的 `generate_functional_board` 可用同一份 `bench_manifest` 和 `simulation_dir`。五组接线、样板身份与校准字段沿用原有台架清单。换线时交换 J2/J3 模拟线缆，保持两条数字探头的身份。波形也可用于 `dc_noise` 与 `sine`。[五组采集与 125 ns 判定](BENCH.md) · [噪声和有效位数](SIGNAL_QUALITY.md)

## 帧与异常如何定位

以 CS 下降沿作为每对转换的时间。SCLK 空闲高，整个 CS 低电平窗口内同时读取两路的 16 个下降沿，MSB 在先。第一个沿读前导零，第四个沿读 A/B 身份，第十六个沿读最低位。此板的 RANGE 与 A0 接低，A/B 两字的高四位分别为 0 和 1。

| 现象 | 报告位置 |
| --- | --- |
| 少时钟或多时钟 | CS 释放时报实际下降沿数，或在第 17 个下降沿报错 |
| 两路数据线接反、量程或通道状态不符 | 第四个下降沿读取完状态位时 |
| 丢失整帧或帧周期异常 | 第一个超出声明周期 ±0.1% 的 CS 下降沿 |
| 采样沿同一时间戳内数据跳变、时钟未知、片选中途消失 | 首个无法确定读取值或帧边界的时间 |
| 录制从半帧开始或在半帧结束 | 文件开头的低 CS 或未结束帧的最后时间 |

CLI 输入错误退出码为 2。可定位的总线故障写在 JSON 的 `error.details`，含 `file`、`reason`、`frame` 和 `time_s`。帧号是原始捕获中从 0 起算的转换序号，时间用十进制秒字符串保留原始精度。第二帧之后漏掉一次 CS 时，报告指向间隔异常的下一次可见转换。导入器验证整段波形，再按 `start`、`count` 提取分析窗口。

成功报告保存原始字节哈希和配对码哈希。`captures[].logic_trace` 给出实际信号映射、整段转换数、最短与最长帧周期、观测平均帧率和选中窗口首末 CS 时间。波形中的帧周期用于检查声明的采样率，频率与相位拟合沿用清单的帧率。125 ns 门限比较的是两路模拟输入的等效时差。

## 用已知序列复现

在新的工作目录内编译仓库中的 `logic_control.v` 并运行。Icarus Verilog 生成 `digital.vcd` 和 `digital.csv` 两个文件。将以下清单保存为同目录的 `manifest.json` 后运行上面的 `board bench`，传入这份清单和已有同步板仿真目录。[Icarus 数字激励](logic_control.v)

```shell
iverilog -g2012 -s logic_control -o control.vvp path/to/examples/simultaneous-acquisition/logic_control.v
vvp control.vvp
```

```json
{
  "schema_version": 1, "evidence_kind": "synthetic", "board_id": "four-known-pairs",
  "source": "four known asymmetric 12-bit pairs", "instrument": "Icarus Verilog",
  "sample_rate_hz": 20000,
  "captures": [{"role": "dc_noise", "format": "ad7866_vcd", "file": "digital.vcd"}]
}
```

将同一清单的格式和文件改为 `ad7866_digital_csv`、`digital.csv` 可复算另一份结果。预期依次解出十六进制 A/B 码 `001/FFE`、`800/7FF`、`5A3/C69`、`FED/123`，帧周期均为 50 µs。两份报告的配对码哈希相同。指定 `vvp control.vvp +vectors=vectors.hex +rate_hz=44100` 可发送自备码流，每行两个 12 位十六进制数。

要复算公开对照，先运行 Lindos 采样质量示例，它会核对原件 SHA-256 并提取 `Track No16.wav`。在该 WAV 所在目录运行下面的 Python 代码，截取 1–2 s，将有符号 PCM16 加偏置后就近舍入至 12 位，恰好半码时向上取整。[Lindos 音轨与原件](https://lindos.co.uk/products/la100/lindos-test-cd1) · [原件校验与回放命令](SIGNAL_QUALITY.md)

```python
import struct
import wave

with wave.open("Track No16.wav", "rb") as source:
    assert (source.getnchannels(), source.getsampwidth(), source.getframerate()) == (2, 2, 44100)
    source.setpos(44100)
    samples = source.readframes(44100)
assert len(samples) == 44100 * 4
with open("vectors.hex", "x", encoding="ascii") as output:
    for a, b in struct.iter_unpack("<hh", samples):
        output.write(f"{(a + 32776) // 16:03x} {(b + 32776) // 16:03x}\n")
```

用这份码流运行上面的 `vvp` 命令，在清单中设 `sample_rate_hz` 为 44100、`role` 为 `sine`、`frequency_hz` 为 1000。VCD、数字 CSV 和原始字得到相同的 44,100 对码，配对码 SHA-256 为 `d08fe012a94f7aee4409eab2100b395b77141acd83ec0a30ebce8f6b76f5a81c`。这组数字对照在报告中标记为 `synthetic`。
