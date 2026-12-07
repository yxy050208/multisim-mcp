"""Replay published stereo measurements or digital reference tracks against a SAR project."""
import argparse
import math
import struct
import hashlib
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import wave
import zipfile

from multisim_mcp.board_revisions import digest, save_json
from multisim_mcp.sar_bench import analyze_sar_bench


SOURCE = "https://delback.co.uk/turntable_tests/"
# Original FLAC and entire decoded little-endian, interleaved signed PCM16 respectively.
RECORDINGS = {
    "rumble_1khz_10cmps_ref": ("017aef22ff0cdf83be92f26d8ed9f45a0d5384e17f5d0071563ec117d2e337d1",
                              "efeea5b937ff2b100d7bf9d5173c55f097f59d1ba4c401f914fde26c6c509788"),
    "left_only_1khz_5cmps": ("94309cd1d9970b138576ece88e7c89a4f52462f16bd140f12f46dfef8c6c88b1",
                            "4dfcad5166a70a13b29937c1c1438a302a3ae4d7a30df70d6e8603726b87ccb1"),
    "right_only_1khz_5cmps": ("4a65c8b55ecfd66bcf86765953da65beeb5f7b0eb908401fb2fb21351ccd186f",
                             "aad30c9b71f431305812b5e41b348049c8c0f370fa5ae1a95eb2053b2be5a868"),
}


LINDOS = "https://lindos.co.uk/products/la100/lindos-test-cd1"
ARCHIVE = "https://lindos.co.uk/wp-content/uploads/2023/09/CD1wav-1.zip"
ARCHIVE_SHA256 = "6d386b06551eb2c2bfb48bdc1265ab9e11f5b17f50723b22e74e5504546345bd"


def hfs75(originals, stage):
    sources = {}
    for stem, (encoded, decoded) in RECORDINGS.items():
        file = (originals/(stem+".flac")).resolve()
        if digest(file) != encoded:
            raise ValueError(f"{file.name} differs from the pinned recording")
        wav = stage/(stem+".wav")
        subprocess.run(["ffmpeg","-nostdin","-v","error","-i",str(file),"-map_metadata","-1",
                        "-c:a","pcm_s16le",str(wav)],check=True,timeout=60)
        with wave.open(str(wav),"rb") as f:
            if (f.getnchannels(), f.getsampwidth(), f.getframerate()) != (2, 2, 44100):
                raise ValueError("Unexpected source sample format")
            if hashlib.sha256(f.readframes(f.getnframes())).hexdigest() != decoded:
                raise ValueError("Lossless decode did not reproduce the pinned stereo frames")
        sources[stem] = {"file": wav.name, "sha256": digest(wav), "format": "pcm16_wav",
                         "original": {"file": str(file), "sha256": encoded, "url": SOURCE+file.name}}
    captures = []
    # The split rumble capture contains the reference tone, followed by unmodulated grooves.
    for role, stem, start, count in (
            ("common", "rumble_1khz_10cmps_ref", 22050, 66150),
            ("quiet", "rumble_1khz_10cmps_ref", 220500, 132300),
            ("drive_a", "left_only_1khz_5cmps", 22050, 176400),
            ("drive_b", "right_only_1khz_5cmps", 22050, 176400)):
        captures.append({**sources[stem], "role": role, "frequency_hz": 1000, "start": start, "count": count})
    manifest = {"schema_version": 1, "evidence_kind": "public_capture", "board_id": "Delback-HFS75",
                "instrument": "Linn Karma / Naim 42.5 / M-Audio Audiophile 2496", "sample_rate_hz": 44100,
                "source": SOURCE, "captures": captures}
    return manifest


def lindos(originals, stage, signal_quality=False):
    archive = (originals/"CD1wav-1.zip").resolve()
    if digest(archive) != ARCHIVE_SHA256:
        raise ValueError("The Lindos CD1 ZIP differs from the pinned original")
    src = {"file": str(archive), "sha256": ARCHIVE_SHA256, "url": ARCHIVE}
    captures = []
    with zipfile.ZipFile(archive) as cd:
        tracks = [("common",1), ("common_swapped",44), ("drive_a",59), ("drive_b",63), ("quiet",9)]
        if signal_quality:
            tracks.append(("sine",16))
        for role, number in tracks:
            file = stage/f"Track No{number:02}.wav"
            file.write_bytes(cd.read(file.name))
            if role.startswith("common"):
                with wave.open(str(file), "rb") as wav:
                    if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (2, 2, 44100):
                        raise ValueError("Unexpected Lindos stereo format")
                    data = wav.readframes(wav.getnframes())
                # Both independent digital references are invariant under exchange of L and R.
                if data[::4] != data[2::4] or data[1::4] != data[3::4]:
                    raise ValueError("Digital zero-delay control requires identical channel codes")
            captures.append({"role": role, "file": file.name, "sha256": digest(file), "format": "pcm16_wav",
                             "original": src, "start": 44100, "count": 44100})
    return {"schema_version": 1, "evidence_kind": "synthetic", "board_id": "Lindos-CD1-digital-reference",
            "instrument": "Lindos Test CD1 PCM16 reference tracks", "sample_rate_hz": 44100, "source": LINDOS,
            "calibration": {"reference": "Identical L/R bytes verified on tracks 01 and 44. Digital path has no cables.",
                            "fixture_bound_ns": 0}, "captures": captures}


def verify_lindos_quality(report, stage):
    # Exactly one second at 1 kHz permits a second method: the coherent DFT and Parseval.
    with wave.open(str(stage/"Track No16.wav"), "rb") as stream:
        rate = stream.getframerate()
        stream.setpos(rate)
        pairs = list(struct.iter_unpack("<hh", stream.readframes(rate)))
    sine = next(m for m in report["signal_quality"]["adc_captures"] if m["role"] == "sine")
    quiet = next(m for m in report["signal_quality"]["adc_captures"] if m["kind"] == "dc_noise")
    for i, lane in enumerate("AB"):
        idle = quiet["channels"][lane]
        if abs(idle["ac_rms_counts"]-.5) > .015 or idle["peak_to_peak_counts"] != 2:
            raise ValueError("Unexpected code distribution on the dithered silence track")
        samples = [row[i] for row in pairs]
        dc = math.fsum(samples)/rate
        power = math.fsum((v-dc)**2 for v in samples)/rate
        omega = math.tau*1000/rate
        real = math.fsum(v*math.cos(omega*k) for k,v in enumerate(samples))/rate
        imag = math.fsum(v*math.sin(omega*k) for k,v in enumerate(samples))/rate
        fundamental = 2*(real*real+imag*imag)
        error = power-fundamental
        sinad = 10*math.log10(fundamental/error)
        bits = math.log2(65536/math.sqrt(12*error))
        channel = sine["channels"][lane]
        if (channel["status"] != "measured" or abs(channel["amplitude_dbfs"]+1) > .02 or
                abs(channel["sinad_db"]-sinad) > .01 or abs(channel["enob_bits"]-bits) > .002):
            raise ValueError(f"Channel {lane} differs from the published level or coherent DFT")


def replay(originals, simulation, output, dataset="hfs75", signal_quality=False):
    output = output.resolve()
    if output.exists():
        raise FileExistsError(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as work:
        stage = Path(work)/"replay"
        stage.mkdir()
        if dataset == "xdevs":
            from xdevs_reference import xdevs, verify_xdevs
            manifest = xdevs(originals, stage)
        elif dataset == "lindos":
            manifest = lindos(originals, stage, signal_quality)
        elif dataset == "hfs75":
            manifest = hfs75(originals, stage)
        else:
            raise ValueError(f"Unknown public dataset {dataset}")
        if signal_quality:
            for capture in manifest["captures"]:
                if capture["role"] in ("common", "quiet"):
                    capture["quality"] = True
        save_json(stage/"manifest.json", manifest)
        report = analyze_sar_bench(stage/"manifest.json", simulation, stage/"bench-report.json")
        timing = report["timing_1khz"]
        rows = report["crosstalk"].get("1000", {})
        if timing["board_verdict"] != "not_measured":
            raise ValueError("External source was treated as board evidence")
        if dataset == "hfs75":
            for direction, published in (("A_to_B",-22), ("B_to_A",-28)):
                row = rows[direction]
                if row["status"] != "resolved" or abs(row["measured_db"]-published) > 1.5:
                    raise ValueError(f"{direction} differs from the author's approximate channel separation")
            if signal_quality:
                common = next(m for m in report["signal_quality"]["adc_captures"] if m["role"] == "common")
                if any(row["status"] != "unstable_tone" or row["enob_bits"] is not None
                       for row in common["channels"].values()):
                    raise ValueError("Frequency drift in the mechanical recording was missed")
            if timing["within_1hz_of_1khz"]:
                raise ValueError("Unexpected HFS75 common-tone frequency")
        elif dataset == "xdevs":
            verify_xdevs(report)
        elif (timing["interval_verdict"] != "pass" or abs(timing["b_minus_a_ns"]) > 1e-6
              or any(row["status"] != "upper_bound" for row in rows.values())):
            raise ValueError("Digital reference failed its known timing or isolation controls")
        if signal_quality and dataset == "lindos":
            verify_lindos_quality(report, stage)
        stage.rename(output)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("originals", type=Path, help="directory containing the original public archive or FLAC files")
    parser.add_argument("simulation", type=Path, help="generated simultaneous SAR project with analog/measurements.json")
    parser.add_argument("output", type=Path, help="new local replay directory")
    parser.add_argument("--dataset", choices=("hfs75", "lindos", "xdevs"), default="hfs75")
    parser.add_argument("--signal-quality", action="store_true", help="also analyze sine and idle stereo codes")
    args = parser.parse_args()
    result = replay(args.originals, args.simulation, args.output, args.dataset, args.signal_quality)
    print(json.dumps({k: result[k] for k in ("timing_1khz", "crosstalk", "signal_quality") if k in result}, indent=2))
