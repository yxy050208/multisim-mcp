# Multisim 连续运行与接口复测

## 批量仿真已保存的工程

1.3.4 候选版在 `run_transient` 中增加可选的 `batch`。把已保存的 .ms14 工程交给独立的后台任务，每个工程只打开一次副本，每个输出只请求一次。当前工程、未保存编辑、参数扫描和带连续状态的分析不参与自动回收。已有 Multisim 会话占用宿主时，任务不会尝试接管窗口或关闭原工程。

下面是一次 MCP 调用的参数。客户端应保持服务在线，收到任务编号后按需查询。

```json
{
  "batch": {"projects": ["D:/boards/a.ms14", "D:/boards/b.ms14"]},
  "output_dir": "D:/results/rc-001",
  "output_name": "V(OutProbe)",
  "sample_rate": 1000000, "duration": 0.005, "num_samples": 5000,
  "max_points": 20000
}
```

长清单可改用 `"batch": {"file": "D:/boards/list.json"}`。文件内容是 UTF-8 JSON 数组，例如 `["a.ms14", {"path":"b.ms14","outputs":["V(OUT1)","V(OUT2)"]}]`。相对路径以清单所在目录为准。每组最多 1024 个不同文件，单文件至多 64 MiB，合计至多 1 GiB。每个工程 1–16 个不重复的输出，总计至多 4096 次分析。每路独立运行，不用于同帧联合测量。默认只返回精简状态，采样不足、波形抽稀、工程变动或执行结果不明都会中止任务。

继续调用 `run_transient` 并传入 `{"batch":{"job_id":"返回的任务编号"}}` 查看进度，加入 `"cancel":true` 可请求取消。本地 `journal.jsonl` 记录派发意图、测量摘要和会话释放。各路波形存入 `run-0001/waveform.csv` 等文件。仅当任务状态为 `succeeded` 且日志出现 `finished` 才算整批完成。有意图无结果时，先核验现场，不能推断仿真未执行。输出目录必须是新目录，切勿为绕过保护而自动换目录重试。

每个独立会话最多完成 288 次分析或打开 128 份工程副本。首 32 次成功请求的处理时间中位数作为参考，累计至少 64 次后，若最近 32 次中位数超过参考值两倍且多出 100 ms 以上，则在下一份工程前提前回收。处理时间不含排队，复杂度变化也可能触发此策略。切换前先核对当前绑定、空闲状态、原件和结果，释放后确认宿主退出，再启动下一代。旧请求不会自动重放。普通交互工程仅在 `runtime_status(compact=false)` 提供 `transient_session`，精简模式仅在变慢时提示。

## 原生压力测试

在 Windows 上准备已授权的 Multisim、可用的本机模板或授权样例、编解码器和 32 位 worker。运行测试的前端也要有 pywin32，供只读检查前台进程。测试不接管正在运行的 Multisim，不向用户的工程写入文件。请为每次测试使用新目录。

```powershell
python tools/soak_multisim.py --output .\local-soak --rounds 10 --callers 4
python tools/soak_multisim.py --output .\local-hour --minutes 61 --callers 8
python tools/soak_multisim.py --output .\local-batched --minutes 61 --callers 8 --batch-size 288
```

省略 `--batch-size` 保留单会话对照。指定上限后，使用与后台批处理相同的副本和回收逻辑。每次故意并发提交相同测量用于压力测试。通过 `events.jsonl` 核对每代进程的连接和释放。负载时长包含中间切换和排队，分窗请求延迟不含打开工程和换代。

按轮数和按时间运行二选一，默认运行 10 轮。范围为 1–2000 轮或 1–120 分钟，每个工程可同时提交 1–16 个请求。计时从准备工程和验证独占连接后开始，达到时长后跑完最后一轮。计时模式下，单个工程从打开到全部请求完成并核验绑定必须少于 60 秒，避免休眠或卡住后把空闲时间算成连续负载。

每轮依次打开三份同名工程。三者均用 1 V 峰值、1 kHz 正弦输入和 100 nF 电容，串联电阻分别为 1、2 和 3 kΩ。每个工程同时提交指定数量的 worker 请求，COM 按顺序运行。全部完成后才允许切换工程。每次分析的模拟时间为 5 ms，取最后 2 ms 的半峰峰值与一阶 RC 理论值比较。误差超过 1%、时间轴缺失、发生抽稀、原件变动、工程绑定错误或无法确认独立桌面，测试均失败。

`summary.json` 中 `completed` 只统计通过波形校验的原生仿真，`opens` 包含首次打开。请求延迟包含等待同组其他请求的时间。前台抽样只记录计数，`unreadable` 表示无法确认的样本。测试还会尝试第二个受管连接，验证其因宿主已被占用而退出。该工具不模拟连续数小时的单次电路积分。原始工程、模板、截图和波形保留在本机，勿随报告发布。

首轮、随后约每分钟和结束时复核 worker 进程与桌面隔离，原子更新 `summary.json`。其中 `windows` 按时间段记录本段请求数、中位数、P95 和最大延迟，P95 取向上取整的样本排名。根节点的延迟字段按全体请求计算。`rounds` 是已完成轮数，`run_seconds` 是实测负载时长。中途的 `passed: false` 只代表尚未验收，最终需检查程序退出码为 0、报告 `passed: true`，并单独核对不可读前台样本数。

## 故障注入与版本

在源码根目录设置 `PYTHONPATH` 指向 `mcp_server`，再运行以下命令。它们覆盖真实子进程管道的意外退出、损坏响应、排队、取消和授权状态模拟，不需要改变本机授权。

```powershell
python -m unittest tests.test_worker_pressure tests.test_multisim_soak tests.test_license_transition tests.test_cold_start tests.test_version_matrix_replay
```

每种 Multisim 版本的原生采集各自保存。参见[兼容性核验](COMPATIBILITY.md)。历史回放和模拟只能证明处理逻辑，不能证明本机具备其他版本或授权。

## 工具与响应的 Token 计量

使用已安装项目依赖和可选 `tiktoken` 的独立开发环境。首次加载编码表可能需要下载数据。分词器不属于 MCP 运行时依赖。可用 `--source` 指向不同检出目录下的 `mcp_server` 做同输入对照。

```powershell
python tools/measure_mcp_tokens.py --mode 2026-07-28 --output modern.json
python tools/measure_mcp_tokens.py --mode legacy --output legacy.json
```

工具会访问本地 stdio 服务，不提交模型请求。默认用 `o200k_base` 统计 SDK 返回对象的紧凑 JSON 和文本块，保留工具契约及结果摘要。文本已经包含在响应内，两项不可相加。实际客户端封装、缓存和账单需独立测量。
