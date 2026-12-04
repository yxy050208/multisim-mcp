"""Replay time alignment and both JP1 input contracts with pinned public source files."""
import argparse
import csv
import io
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import wave
import zipfile

from multisim_mcp.board_revisions import digest, save_json
from multisim_mcp.sar_bench import analyze_sar_bench
from replay_public_bench import ARCHIVE, ARCHIVE_SHA256, LINDOS


GRID = "Grid_volt_3ph_2025-10-08.csv"
REVISION = "96e33050877a66a55afec10b72ae6f347408f763"
GRID_URL = f"https://raw.githubusercontent.com/pierre-haessig/grid-voltage/{REVISION}/data/{GRID}"
GRID_SHA = "38722b460d5d1d921c808990021021c844b03ab3d2405354dfdc48bc5d362d21"


def write_csv(path, header, rows):
    with path.open("w", encoding="ascii", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)
    return {"file": path.name, "sha256": digest(path)}


def grid_replay(original, simulation, out):
    if digest(original) != GRID_SHA:
        raise ValueError("Grid recording differs from the pinned CC BY 4.0 source")
    with original.open(encoding="ascii") as stream:
        next(stream)
        next(stream)
        rows = list(csv.DictReader(stream))
    source = {"file": str(original), "sha256": GRID_SHA, "url": GRID_URL}
    def codes(row):
        return [round(2048+64*float(row[name])) for name in ("V1", "V2")]
    adc = write_csv(out/"grid-adc.csv", ("frame", "time_s", "code_a", "code_b"),
                    ((i, row["t_sec"], *codes(row)) for i, row in enumerate(rows)))
    ref = write_csv(out/"grid-probe.csv", ("time_s", "voltage_v"),
                    ((row["t_sec"], row["V3"]) for i, row in enumerate(rows) if i%2 == 0 or i == len(rows)-1))
    identity = {"board_id": "Rennes-scope-2025-10-08", "timeline_id": "Siglent-October-08",
                "reference_source": "onboard"}
    manifest = {"schema_version": 2, "evidence_kind": "public_capture", "board_id": identity["board_id"],
                "reference_source": "onboard", "instrument": "Siglent oscilloscope, published 100 kS/s decimation",
                "source": GRID_URL, "sample_rate_hz": 100000,
                "captures": [{**identity, **adc, "role": "alignment", "format": "adc12_codes", "original": source}],
                "reference_traces": [{**identity, **ref, "original": source, "pins": ["V3", "scope return"],
                    "point": "Transformer output phase V3", "instrument": "Third channel of the same scope capture",
                    "clock_reference": "All three columns share the published t_sec row", "bandwidth": "Published decimation",
                    "coupling": "dc", "nominal_v": 15.4, "max_gap_s": .00002001, "alignment_uncertainty_s": 0}]}
    save_json(out/"grid.json", manifest)
    result = analyze_sar_bench(out/"grid.json", simulation, out/"grid-report.json", include_aligned_frames=True)
    joined = result["captures"][0]["reference_alignment"]
    errors = []
    for index, (sample, row) in enumerate(zip(joined["rows"], rows, strict=True)):
        frame, t, a, b, v = sample
        if frame != index or t != float(row["t_sec"]) or [a, b] != codes(row):
            raise ValueError("Alignment changed an original frame")
        err = abs(v-float(row["V3"]))
        if index % 2 and index < len(rows)-1:
            # The original, uniformly spaced decimal timestamps put each held-out point at the midpoint.
            midpoint = (float(rows[index-1]["V3"])+float(rows[index+1]["V3"]))/2
            if abs(v-midpoint) > 1e-12:
                raise ValueError("Interpolated frame differs from the independent midpoint of the published values")
            errors.append(err)
        elif err:
            raise ValueError("Reference differs at an original probe timestamp")
    if (len(rows) != 5000 or len(errors) != 2499 or joined["interpolated_frames"] != len(errors)
            or joined["exact_frames"] != 2501 or
            result["timing_1khz"]["board_verdict"] != "not_measured"):
        raise ValueError("Unexpected public acquisition or timing verdict")
    return {"source": GRID_URL, "sha256": GRID_SHA, "original_frames": len(rows),
            "exact": joined["exact_frames"], "interpolated": len(errors), "max_holdout_error_v": max(errors),
            "rms_holdout_error_v": (sum(e*e for e in errors)/len(errors))**.5}


def lindos_manifests(archive, out):
    if digest(archive) != ARCHIVE_SHA256:
        raise ValueError("Lindos ZIP differs from the published control")
    original = {"file": str(archive), "sha256": ARCHIVE_SHA256, "url": ARCHIVE}
    rate, count = 44100, 8820
    tracks = (("common", 1, 1000), ("common_swapped", 44, 1000), ("drive_a", 59, 1000), ("drive_b", 63, 1000),
              ("quiet", 9, 1000), ("drive_a", 61, 10000), ("drive_b", 65, 10000), ("quiet", 9, 10000))
    serial = "Lindos-CD1-digital-control"
    with zipfile.ZipFile(archive) as cd:
        for mode, epoch in (("onboard", 0), ("j4", 100000)):
            identity = {"board_id": serial, "reference_source": mode, "timeline_id": "virtual-CD-frame-clock"}
            captures = []
            for slot, (role, track, hz) in enumerate(tracks):
                start = rate*(1+(mode == "j4")) + slot*count
                with wave.open(io.BytesIO(cd.read(f"Track No{track:02}.wav"))) as music:
                    if (music.getnchannels(), music.getsampwidth(), music.getframerate()) != (2, 2, rate):
                        raise ValueError("Unexpected Lindos PCM format")
                    music.setpos(start)
                    frames = list(struct.iter_unpack("<hh", music.readframes(count)))
                if len(frames) != count or (role.startswith("common") and any(a != b for a, b in frames)):
                    raise ValueError("Lindos common-mode lanes must be sample-identical")
                def words():
                    for i, (a, b) in enumerate(frames):
                        if mode == "j4" and role == "drive_a":
                            b += a*.01
                        elif mode == "j4" and role == "drive_b":
                            a += b*.02
                        tick = epoch+slot*count+i
                        bias = 2040+slot
                        yield tick, tick/rate, bias+round(a/4), 0x1000 | (bias+round(b/4))
                raw = write_csv(out/f"{mode}-{slot}.csv", ("frame", "time_s", "word_a", "word_b"), words())
                captures.append({**identity, **raw, "role": role, "frequency_hz": hz, "format": "ad7866_words",
                                 "original": original, "original_track": track, "original_start": start})
            def probes():
                for tick in range(epoch-4, epoch+len(tracks)*count+4, 4):
                    t = tick/rate
                    # Known differential ramp above a moving return checks the two-probe subtraction.
                    ground = .003+.0002*t
                    yield t, ground+2.5+.0001*t, ground
            ref = write_csv(out/f"{mode}-probes.csv", ("time_s", "positive_v", "negative_v"), probes())
            trace = {**identity, **ref, "pins": ["C11.1", "C11.2"], "point": "Synthetic differential reference",
                     "instrument": "Programmed ramp on the virtual frame clock", "bandwidth": "Digital linear ramp",
                     "coupling": "dc", "nominal_v": 2.5, "max_gap_s": 4.001/rate, "alignment_uncertainty_s": 0,
                     "clock_reference": "Virtual CD frame clock shared with generated differential probe data"}
            save_json(out/f"{mode}.json", {"schema_version": 2, "evidence_kind": "synthetic", "board_id": serial,
                      "source": LINDOS, "instrument": "Lindos PCM plus programmed reference and isolation controls",
                      "reference_source": mode, "sample_rate_hz": rate, "captures": captures, "reference_traces": [trace],
                      "calibration": {"reference": "Identical digital lanes and clock; no analog paths", "fixture_bound_ns": 0,
                      "code_bias_reference": "Both common tracks give identical paired input and quantized codes",
                      "code_bias_bound_ns": 0}})
    return serial


def replay(grid, archive, onboard, j4, output):
    if output.exists():
        raise FileExistsError(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as folder:
        stage = Path(folder)/"replay"
        stage.mkdir()
        grid_result = grid_replay(grid.resolve(), onboard, stage)
        serial = lindos_manifests(archive.resolve(), stage)
        entries = {mode: {"manifest": f"{mode}.json", "simulation": str(sim.resolve())}
                   for mode, sim in (("onboard", onboard), ("j4", j4))}
        save_json(stage/"pair.json", {"schema_version": 2, "board_id": serial, "configurations": entries})
        result = analyze_sar_bench(stage/"pair.json", stage, stage/"pair-report.json")
        for mode, run in result["configurations"].items():
            timing = run["timing_1khz"]
            if timing["board_verdict"] != "not_measured" or timing["interval_verdict"] != "pass" or abs(timing["b_minus_a_ns"]) > 1e-6:
                raise ValueError("Unexpected digital zero-delay control result")
            for cap in run["captures"]:
                joined = cap["reference_alignment"]
                expected = 2.5+.0001*(joined["start_s"]+joined["end_s"])/2
                if abs(joined["reference_at_frames_v"]["mean"]-expected) > 1e-12:
                    raise ValueError("Differential ramp alignment failed")
            for freq in ("1000", "10000"):
                for direction, expected in (("A_to_B", -40), ("B_to_A", -33.9794)):
                    row = run["crosstalk"][freq][direction]
                    if mode == "onboard" and row["status"] != "upper_bound":
                        raise ValueError("Unexpected resolved leakage in the isolated digital control")
                    if mode == "j4" and (row["status"] != "resolved" or abs(row["measured_db"]-expected) > .15):
                        raise ValueError("Failed to recover injected directional coupling")
        save_json(stage/"public-check.json", grid_result)
        stage.rename(output)
    return grid_result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("grid_csv", "lindos_zip", "onboard_simulation", "j4_simulation", "output"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    print(json.dumps(replay(*vars(args).values()), indent=2))
