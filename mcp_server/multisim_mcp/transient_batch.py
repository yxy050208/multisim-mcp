"""Durable, at-most-once transient analysis of independent saved projects."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import time

from .circuit_task import _digest, _waveform
from .transient_session import TransientSessions


def _inputs(batch: dict, default_output: str) -> list[dict]:
    root = Path.cwd()
    if set(batch) == {"file"} and isinstance(batch["file"], str):
        manifest = Path(batch["file"]).expanduser().resolve(strict=True)
        if not manifest.is_file() or manifest.stat().st_size > 1024 * 1024:
            raise ValueError("工程清单必须是至多 1 MiB 的 JSON 文件。")
        items = json.loads(manifest.read_text(encoding="utf-8-sig"))
        root = manifest.parent
    elif set(batch) == {"projects"}:
        items = batch["projects"]
    else:
        raise ValueError("batch 需要 projects 或 file，查询进度请提供 job_id。")
    if not isinstance(items, list) or not 1 <= len(items) <= 1024:
        raise ValueError("请提供 1 到 1024 个独立的已保存工程。")
    entries, seen = [], set()
    size = count = 0
    for item in items:
        if isinstance(item, str):
            item = {"path": item}
        if (not isinstance(item, dict) or set(item) - {"path", "outputs"}
                or not isinstance(item.get("path"), str) or not item["path"].strip()):
            raise ValueError("清单项应为 .ms14 文件路径或含 path、outputs 的对象。")
        source = (root / Path(item["path"]).expanduser()).resolve(strict=True)
        stat = source.stat()
        key = (stat.st_dev, stat.st_ino) if stat.st_ino else source
        if source.suffix.lower() != ".ms14" or not source.is_file() or not 0 < stat.st_size <= 64 * 1024**2:
            raise ValueError("只接受已保存、非空且不超过 64 MiB 的 .ms14 工程。")
        if key in seen:
            raise ValueError("清单含重复工程。同一工程的多个输出请放在同一项。")
        seen.add(key)
        outputs = item.get("outputs", [default_output])
        if (not isinstance(outputs, list) or not 1 <= len(outputs) <= 16
                or not all(isinstance(x, str) and len(x) <= 256 and "\x00" not in x for x in outputs)):
            raise ValueError("每份工程请指定 1–16 个输出。")
        signals = [x.strip() for x in outputs]
        if len(set(x.casefold() for x in signals)) != len(outputs) or (len(signals) > 1 and "" in signals):
            raise ValueError("请指定不重复的明确输出名称。")
        size += stat.st_size
        count += len(outputs)
        if size > 1024**3 or count > 4096:
            raise ValueError("单批工程总量不超过 1 GiB 和 4096 次分析。")
        entries.append(dict(path=str(source), sha256=_digest(source), outputs=signals))
    return entries


def request(manager, batch: dict, output_dir: str | None, output_name: str,
            sample_rate: float, num_samples: int, duration: float, timeout: float, max_points: int) -> dict:
    """Queue one manifest, or read a compact snapshot without reading other job kinds."""
    if not isinstance(batch, dict):
        raise ValueError("batch 必须是对象。")
    if "job_id" in batch:
        if (not isinstance(batch["job_id"], str) or set(batch) - {"job_id", "cancel"}
                or output_dir is not None or output_name):
            raise ValueError("进度查询只需 job_id 和可选的 cancel。")
        job = manager.get_transient_batch(batch["job_id"], cancel=batch.get("cancel", False))
        return {k: job[k] for k in ("job_id", "state", "stage", "progress", "result", "failure")
                if job.get(k) is not None}
    if not output_dir or not output_dir.strip():
        raise ValueError("请为批处理指定一个新 output_dir。")
    target = Path(output_dir).expanduser().resolve()
    if target.exists() or target == Path(target.anchor):
        raise FileExistsError("输出目录已存在，未重新提交。请核对原任务或本地执行记录。")
    if not (0 < sample_rate <= 1e10 and 0 < duration <= 3600 and 0 < timeout <= 80
            and type(num_samples) is int and 2 <= num_samples <= 1_000_000
            and type(max_points) is int and 2 <= max_points <= 100_000):
        raise ValueError("检查采样参数。单次 timeout 上限 80 秒。")
    projects = _inputs(batch, output_name)
    count = sum(len(entry["outputs"]) for entry in projects)
    submission = manager.submit(dict(
        job_kind="transient_batch", output_dir=str(target), projects=projects,
        parameters=[sample_rate, num_samples, duration, False, timeout, max_points],
        job_timeout=min(86400, 120 + count * (math.ceil(timeout) + 30)), heartbeat_timeout=180,
    ))
    return dict(job_id=submission["job_id"], state=submission["state"], runs=count)


def run(spec, *, checkpoint, cancelled) -> dict:
    """Reserve the output directory once. Persist intent before dispatch and never resume by guessing."""
    root = Path(spec["output_dir"])
    items = spec["projects"]
    total = sum(len(entry["outputs"]) for entry in items)
    started = time.monotonic()
    completed = 0
    checkpoint("prepare", 0, "正在核对工程副本")
    root.mkdir(parents=True, exist_ok=False)
    with (root / "journal.jsonl").open("x", encoding="utf8") as stream:
        def record(event):
            print(json.dumps(event, ensure_ascii=False, allow_nan=False, separators=(",", ":")),
                  file=stream, flush=True)
            os.fsync(stream.fileno())

        with TransientSessions(cancelled=cancelled, event=record) as sessions:
            for index, item in enumerate(items, 1):
                source = Path(item["path"])
                with sessions.project(source, len(item["outputs"]), sha256=item["sha256"]) as simulate:
                    for output in item["outputs"]:
                        checkpoint("simulate", int(99 * completed / total), f"{completed}/{total}")
                        run_id = completed + 1
                        folder = root / f"run-{run_id:04d}"
                        folder.mkdir()
                        record(dict(event="intent", run=run_id, project=index, source=source.name,
                                    sha256=item["sha256"], output=output))
                        data = simulate(output, *spec["parameters"])
                        metrics = _waveform(data, spec["parameters"][2], output, folder)
                        record(dict(event="measured", run=run_id, metrics=metrics))
                        completed += 1
                checkpoint("saved", int(99 * completed / total), f"{completed}/{total}")
        if sessions.completed != total:
            raise RuntimeError("Incomplete transient batch")
        result = dict(success=True, completed=completed, sessions=sessions.sessions,
                      output_dir=str(root), seconds=round(time.monotonic() - started, 3))
        record(dict(event="finished", **result))
        return result
