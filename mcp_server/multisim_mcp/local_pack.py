"""Build local templates from licensed samples without shipping any NI assets."""
from __future__ import annotations

import json
import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from . import __version__
from .com_worker_client import MultisimWorkerProcess
from .multisim_client import Ms14Codec
from .template_extraction import (
    extract_structural_templates,
    extract_sample_templates,
    extract_probe_templates,
)
from .template_extensions import extend


@dataclass(frozen=True)
class Extraction:
    sample: str
    refdes: str
    kind: str


RLC_SAMPLE = "LabVIEW Multisim API Toolkit/RLC Values/RLC Values.ms14"
PROBE_SAMPLE = "Analog/SpeechFilter.ms14"


EXTRACTIONS = (
    # LowPassFilter.ms14/R11 looks structurally valid but Multisim 14.3 drops
    # transplanted instances from its native netlist. The API Toolkit's R1 is
    # verified to survive open/save/reverse-netlist generation.
    Extraction(RLC_SAMPLE, "R1", "R"),
    Extraction("LowPassFilter.ms14", "C9", "C"),
    Extraction("LowPassFilter.ms14", "V1", "V"),
    Extraction("Non-InvertingOpAmp.ms14", "V1", "VDC"),
    Extraction("Analyses/Worst Case - Speech Filter.ms14", "V5", "VPULSE"),
    Extraction("LowPassFilter.ms14", "0", "GND"),
    Extraction("Analyses/Monte Carlo - RLC Circuit.ms14", "L1", "L"),
    Extraction(
        "Analyses/Batched Analyses - CMOS Common Source Amplifier.ms14",
        "Iref",
        "I",
    ),
    Extraction("Analog/ClassBPushPullAmp.ms14", "D1", "D"),
    Extraction("Analog/ClassBPushPullAmp.ms14", "Q1", "QNPN"),
    Extraction("Analog/ClassBPushPullAmp.ms14", "Q2", "QPNP"),
    Extraction("Analyses/DC Sweep - CMOS Inverter.ms14", "Q1", "MNMOS"),
    Extraction("Analyses/DC Sweep - CMOS Inverter.ms14", "Q2", "MPMOS"),
    Extraction("LowPassFilter.ms14", "U4", "OPAMP5"),
    Extraction("Non-InvertingOpAmp.ms14", "U3", "LM324AJ"),
    Extraction("Up-DownCounter.ms14", "U13", "DNOT4"),
    Extraction("Up-DownCounter.ms14", "U5", "DAND5"),
    Extraction("Up-DownCounter.ms14", "U14", "DOR5"),
    Extraction("Up-DownCounter.ms14", "U1", "DJK7"),
    Extraction("Getting Started/Getting Started 1.ms14", "R2", "XSUB16"),
    Extraction("Getting Started/Getting Started 1.ms14", "R3", "POT"),
    # Native four-pin connector.  The sample identifies J1 as HDR1X4 and
    # carries four numbered pin symbols; keep it local because the extracted
    # artwork is derived from the user's licensed NI installation.
    Extraction("Getting Started/Getting Started 1.ms14", "J1", "HDR1X4"),
    Extraction("LowPassFilter.ms14", "XSC1", "OSC6"),
    Extraction("Non-InvertingOpAmp.ms14", "XFG1", "XFG3"),
)


def _extract_samples(samples_root: Path, output: Path, temp: Path, codec) -> tuple[Path, list[str]]:
    """Overlap independent decodes only. Release each XML tree after its group."""
    groups: dict[str, list[tuple[str, str]]] = {}
    for item in EXTRACTIONS:
        groups.setdefault(item.sample, []).append((item.refdes, item.kind))

    def decode(index: int, sample: str) -> Path:
        source = samples_root / sample
        copy = temp / f"{index}-{source.name}"
        shutil.copyfile(source, copy)
        # parse_native_xml already handles the decoder's occasional trailing NUL.
        return Path(codec.decode(str(copy))["xml"])

    written = []
    with ThreadPoolExecutor(max_workers=3, thread_name_prefix="multisim-sample") as pool:
        tasks = {name: pool.submit(decode, i, name)
                 for i, name in enumerate(dict.fromkeys([*groups, PROBE_SAMPLE]))}
        try:
            for name, parts in groups.items():
                paths = extract_sample_templates(tasks[name].result(), parts, output)
                written.extend(path.name for path in paths)
            probe = tasks[PROBE_SAMPLE].result()
            written.extend(path.name for path in extract_probe_templates(probe, output))
            return tasks[RLC_SAMPLE].result(), written
        finally:
            for task in tasks.values():
                task.cancel()


def build_pack(samples_root: Path, output: Path, force: bool, *,
               worker: MultisimWorkerProcess | None = None, decoder=None) -> dict:
    samples_root = samples_root.expanduser().resolve()
    output = output.expanduser().resolve()
    missing = [item.sample for item in EXTRACTIONS if not (samples_root / item.sample).is_file()]
    if not (samples_root / PROBE_SAMPLE).is_file():
        missing.append(PROBE_SAMPLE)
    if missing:
        raise FileNotFoundError(
            "Required licensed Multisim samples were not found: " + ", ".join(sorted(set(missing)))
        )
    if not force and output.exists():
        existing = sorted(
            [*output.glob("*.xml"), *output.glob("*manifest.json")]
        )
        if existing:
            raise FileExistsError(
                "Refusing to overwrite existing pack files: "
                + ", ".join(path.name for path in existing)
            )
    output.mkdir(parents=True, exist_ok=True)

    codec = decoder or Ms14Codec()
    with tempfile.TemporaryDirectory(prefix="multisim-mcp-pack-") as temp:
        temp_root = Path(temp)
        rlc, written = _extract_samples(samples_root, output, temp_root, codec)
        # Installed samples may retain a much older file format than the local
        # application. Generate a blank design through the licensed Automation
        # API so structural scaffolding always matches the installed Multisim.
        blank_ms14 = temp_root / "multisim-mcp-blank.ms14"
        owner = worker or MultisimWorkerProcess()
        try:
            # The RPC verifies the private desktop and negotiated capability
            # under the worker lock, including when routed through a task budget.
            connection = owner.call("system", "prepare_template_shell", str(blank_ms14),
                                    rpc_timeout=25.0)
            if not blank_ms14.is_file() or not blank_ms14.stat().st_size:
                raise RuntimeError("Multisim 未保存有效的空白工程。")
        finally:
            if worker is None:
                owner.close()
        blank_xml = Path(codec.decode(str(blank_ms14))["xml"])
        for path in extract_structural_templates(
            rlc, output, minimal_source=blank_xml
        ):
            written.append(path.name)

    extensions = extend(output, samples_root, codec)
    for record in extensions.values():
        written.extend(record.get("sha256", {}))
    manifest = {
        "extensions": extensions,
        "schema_version": 2,
        "generator": {"name": "multisim-mcp", "version": __version__},
        "local_only": True,
        "notice": (
            "Generated from the user's licensed Multisim samples. Do not redistribute "
            "without confirming NI and third-party model terms."
        ),
        "families": [
            {"kind": item.kind, "sample": item.sample, "refdes": item.refdes}
            for item in EXTRACTIONS
        ],
        "structural_source": {
            "kind": "automation_blank",
            "multisim_version": connection["version"],
        },
        "probe_source": PROBE_SAMPLE,
        "files": sorted(set(written)),
    }
    manifest_path = output / "local-pack-manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"output": str(output), "files": len(set(written)), "manifest": str(manifest_path),
            "extensions": {kind: item.get("model", item.get("unavailable")) for kind, item in extensions.items()}}


def repair_extensions(samples_root: Path, output: Path) -> dict:
    """Add missing families offline without opening a design or replacing user files."""

    path = output / "local-pack-manifest.json"
    meta = json.loads(path.read_bytes())
    if meta.get("local_only") is not True or meta.get("schema_version") != 2:
        raise ValueError("仅支持修复本机生成的第二版模板包。")
    if not isinstance(meta.get("files"), list) or not isinstance(meta.get("extensions", {}), dict):
        raise ValueError("本地模板清单格式异常。")
    records = extend(output, samples_root, Ms14Codec())
    if records:
        meta.setdefault("extensions", {}).update(records)
        meta["files"] = sorted(set(meta["files"]).union(*(i.get("sha256", {}) for i in records.values())))
        with tempfile.TemporaryDirectory(dir=output) as stage:
            temp = Path(stage) / path.name
            temp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            temp.replace(path)
    return {k: i.get("model", i.get("unavailable")) for k, i in records.items()}
