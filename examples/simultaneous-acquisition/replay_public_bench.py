"""Replay published stereo measurements or digital reference tracks against a SAR project."""
import argparse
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


def lindos(originals, stage):
    archive = (originals/"CD1wav-1.zip").resolve()
    if digest(archive) != ARCHIVE_SHA256:
        raise ValueError("The Lindos CD1 ZIP differs from the pinned original")
    src = {"file": str(archive), "sha256": ARCHIVE_SHA256, "url": ARCHIVE}
    captures = []
    with zipfile.ZipFile(archive) as cd:
        for role, number in (("common",1), ("common_swapped",44), ("drive_a",59), ("drive_b",63), ("quiet",9)):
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


def replay(originals, simulation, output, dataset="hfs75"):
    output = output.resolve()
    if output.exists():
        raise FileExistsError(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as work:
        stage = Path(work)/"replay"
        stage.mkdir()
        manifest = {"hfs75": hfs75, "lindos": lindos}[dataset](originals, stage)
        save_json(stage/"manifest.json", manifest)
        report = analyze_sar_bench(stage/"manifest.json", simulation, stage/"bench-report.json")
        timing = report["timing_1khz"]
        rows = report["crosstalk"]["1000"]
        if timing["board_verdict"] != "not_measured":
            raise ValueError("External source was treated as board evidence")
        if dataset == "hfs75":
            for direction, published in (("A_to_B",-22), ("B_to_A",-28)):
                row = rows[direction]
                if row["status"] != "resolved" or abs(row["measured_db"]-published) > 1.5:
                    raise ValueError(f"{direction} differs from the author's approximate channel separation")
            if timing["within_1hz_of_1khz"]:
                raise ValueError("Unexpected HFS75 common-tone frequency")
        elif (timing["interval_verdict"] != "pass" or abs(timing["b_minus_a_ns"]) > 1e-6
              or any(row["status"] != "upper_bound" for row in rows.values())):
            raise ValueError("Digital reference failed its known timing or isolation controls")
        stage.rename(output)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("originals", type=Path, help="directory containing the original public archive or FLAC files")
    parser.add_argument("simulation", type=Path, help="generated simultaneous SAR project with analog/measurements.json")
    parser.add_argument("output", type=Path, help="new local replay directory")
    parser.add_argument("--dataset", choices=("hfs75","lindos"), default="hfs75")
    args = parser.parse_args()
    result = replay(args.originals, args.simulation, args.output, args.dataset)
    print(json.dumps({"timing_1khz": result["timing_1khz"], "crosstalk": result["crosstalk"]}, indent=2))
