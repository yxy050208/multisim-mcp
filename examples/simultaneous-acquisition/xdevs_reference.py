"""Prepare two pinned public xDevs voltage reference traces for board bench."""
import csv
from datetime import datetime
from itertools import islice
from pathlib import Path

from multisim_mcp.board_revisions import digest

REPO = "https://github.com/tin-/adr1000"
REVISION = "4fdf11e2f1e7bfd5033c2e41b254f1c13eeb5e1f"
RAW = f"https://raw.githubusercontent.com/tin-/adr1000/{REVISION}/"
BOARD = "xDevs-QVR-single-ADR1000-10V-study"


def pinned_file(originals, name, expected):
    path = (originals / Path(name).name).resolve()
    if digest(path) != expected:
        raise ValueError(f"{path.name} differs from the published reference record")
    return {"file": str(path), "sha256": expected, "url": RAW + name}


def prepare_trace(stage, original, name, rows, coupling, point, instrument, bandwidth):
    file = stage/name
    with file.open("w", encoding="ascii", newline="") as out:
        writer = csv.writer(out, lineterminator="\n")
        writer.writerow(["time_s", "voltage_v"])
        writer.writerows(rows)
    return {"file": name, "sha256": digest(file), "original": original, "board_id": BOARD,
            "point": point, "instrument": instrument, "bandwidth": bandwidth, "nominal_v": 10,
            "coupling": coupling}


def xdevs(originals, stage):
    ac = pinned_file(originals, "noise/single_adr1000_10v_raw000.csv",
                     "bbaffc40b1b320398aaa6302ebd95469f04a552e2283bdca40717436087038a3")
    with open(ac["file"], encoding="ascii", newline="") as stream:
        # The last two columns on every row contain scope time and input-referred volts.
        samples = (row[-2:] for row in csv.reader(stream))
        noise = prepare_trace(stage, ac, "scope-ac.csv", samples, "ac", "sADR1000 QVR 10 V output",
                              "Tektronix DPO7104C with 80 dB LNA", "0.1-10 Hz analog passband")

    dc = pinned_file(originals, "ltd_data_samples.csv",
                     "542f39b0dbc0cfb3ce15ef221126b0d48b072966b4d6a960837fed85b20574f3")
    with open(dc["file"], encoding="latin-1", newline="") as stream:
        records = csv.reader(stream)
        column = next(records).index("QVR-ADR1000-1")
        batch = list(islice(records, 14))  # Complete first batch, before the author's summary rows.
        if next(records)[0] != "JVS REFERENCED":
            raise ValueError("First DC measurement batch did not end at its published marker")
    times = [datetime.strptime(row[0], "%m/%d/%Y-%H:%M:%S.%f") for row in batch]
    rows = [((t-times[0]).total_seconds(), row[column]) for t, row in zip(times, batch)]
    trend = prepare_trace(stage, dc, "array-dc.csv", rows, "dc", "QVR-ADR1000-1 10 V column",
                          "xDevs DC reference array, timestamped opposite-difference measurements",
                          "Long-term DC readings approximately 90 min apart, analog bandwidth unspecified")
    return {"schema_version": 1, "evidence_kind": "public_capture", "board_id": BOARD,
            "source": f"{REPO}/tree/{REVISION}", "instrument": "xDevs reference study",
            "captures": [], "reference_traces": [noise, trend]}


def verify_xdevs(report):
    noise, dc = report["signal_quality"]["reference_traces"]
    # Independently displayed on the publisher's 1 kS/s, 10 kpoint scope screen, premod001.
    if (noise["readings"] != 10000 or abs(noise["peak_to_peak_v"]*1e9-616.6) > .1
            or abs(noise["ac_rms_v"]*1e9-95.95) > .1 or noise["dc_mean_v"] is not None):
        raise ValueError("Scope trace disagrees with the displayed peak-to-peak or AC RMS measurement")
    if dc["readings"] != 14 or abs(dc["dc_median_v"]-9.99998725) > 1e-8:
        raise ValueError("DC trace disagrees with the publisher's first batch median")
