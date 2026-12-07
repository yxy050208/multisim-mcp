"""Import paired ADC frames without aligning, resampling or repairing either channel."""
from array import array
import csv
from dataclasses import dataclass
import hashlib
import io
import json
import math
import re
import struct
import wave

from .sar_logic_capture import LOGIC_FORMATS, read_logic_capture, status_error


def finite(value, name):
    if type(value) not in (float, int) or not -1e308 < value < 1e308:
        raise ValueError(f"{name} must be a finite number")
    return float(value)


def read_json(path):
    raw = path.read_bytes()
    value = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object in {path.name}")
    return value, hashlib.sha256(raw).hexdigest()


def field_text(data, name):
    value = data.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Provide a nonempty {name}")
    return value.strip()


@dataclass
class Capture:
    a: array
    b: array
    rate: float
    info: dict
    times: array | None = None


def offset(spec, key, default):
    value = spec.get(key, default)
    if type(value) is not int or value < 0:
        raise ValueError(f"{key} must be a nonnegative integer")
    return value


def read_csv(raw, encoding, start, count, *, times=None, rate=None):
    words = encoding == "ad7866_words"
    rows = csv.reader(io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8-sig", newline=""), strict=True)
    expected = ["frame", "word_a", "word_b"] if words else ["frame", "code_a", "code_b"]
    header = next(rows, None)
    timed = header == ["frame", "time_s", *expected[1:]]
    if times is not None and not timed:
        raise ValueError("Synchronized CSV needs the hardware time_s of each frame")
    if not timed and header != expected:
        raise ValueError(f"Expected CSV header {','.join(expected)}")
    a, b = array("h"), array("h")
    first = previous_time = None
    for index, row in enumerate(rows):
        if len(row) != len(header) or not re.fullmatch(r"[0-9]+", row[0]):
            raise ValueError(f"Invalid frame record on CSV line {index+2}")
        frame = int(row[0])
        if first is None:
            first = frame
        if frame != first + index:
            raise ValueError(f"Missing, repeated or out-of-order frame on CSV line {index+2}")
        selected = index >= start and (count is None or index < start+count)
        if timed:
            t = float(row[1])
            if not math.isfinite(t) or (previous_time is not None and
                    (t <= previous_time or (rate is not None and
                     not math.isclose((t-previous_time)*rate, 1., abs_tol=.001000001)))):
                raise ValueError(f"Invalid hardware frame time or interval at frame {frame}")
            previous_time = t
            if selected and times is not None:
                times.append(t)
        values = []
        for cell in row[2 if timed else 1:]:
            if not re.fullmatch(r"(?:[0-9]+|0[xX][a-fA-F0-9]+)", cell):
                raise ValueError(f"Invalid sample at frame {frame}")
            code = int(cell, 16 if cell[:2].lower() == "0x" else 10)
            if not words and code > 4095:
                raise ValueError(f"Sample at frame {frame} is outside the 12-bit ADC range")
            values.append(code)
        if words:
            if status_error(values[0] >> 12, values[1] >> 12):
                raise ValueError(f"Wrong DOUT lane, range or channel status at frame {frame}")
            values = [word & 0xfff for word in values]
        if selected:
            a.append(values[0])
            b.append(values[1])
    return a, b, (first or 0) + start


def read_capture(root, spec, rate, *, synchronized=False):
    if not isinstance(spec, dict):
        raise ValueError("Each capture must be an object")
    name = field_text(spec, "file")
    encoding = spec.get("format")
    start = offset(spec, "start", 0)
    count = offset(spec, "count", 0) if "count" in spec else None
    path = root / name
    details = {}
    times = array("d") if synchronized else None
    if synchronized and encoding == "pcm16_wav":
        raise ValueError("Use hardware-timestamped paired CSV or four-probe logic for synchronous import")
    if encoding in LOGIC_FORMATS:
        a, b, digest, details["logic_trace"] = read_logic_capture(path, spec, rate, start, count, times=times)
    else:
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
    if "sha256" in spec and spec["sha256"] != digest:
        raise ValueError(f"Raw capture SHA-256 mismatch for {name}")
    if encoding in LOGIC_FORMATS:
        first, rails = start, (0, 4095)
    elif encoding == "pcm16_wav":
        try:
            with wave.open(io.BytesIO(raw), "rb") as wav:
                if (wav.getnchannels(), wav.getsampwidth(), wav.getcomptype()) != (2, 2, "NONE") or wav.getframerate() != rate:
                    raise ValueError("Expected stereo PCM16 WAV at the declared paired sample rate")
                if start >= wav.getnframes():
                    raise ValueError(f"Start frame outside {name}")
                wav.setpos(start)
                size = wav.getnframes()-start if count is None else count
                if size > wav.getnframes()-start:
                    raise ValueError(f"Requested window exceeds {name}")
                payload = wav.readframes(size)
                if len(payload) != 4*size:
                    raise ValueError(f"Truncated stereo frames in {name}")
        except (EOFError, wave.Error) as exc:
            raise ValueError(f"Invalid WAV in {name}") from exc
        a, b = array("h"), array("h")
        for left, right in struct.iter_unpack("<hh", payload):
            a.append(left)
            b.append(right)
        first, rails = start, (-32768, 32767)
    elif encoding in ("adc12_codes", "ad7866_words"):
        try:
            a, b, first = read_csv(raw, encoding, start, count, times=times, rate=rate)
        except csv.Error as exc:
            raise ValueError(f"Invalid paired CSV in {name}") from exc
        rails = (0, 4095)
    else:
        raise ValueError("Capture format must be ad7866_words, adc12_codes, pcm16_wav, ad7866_vcd or ad7866_digital_csv")
    if not a or (count is not None and len(a) != count):
        raise ValueError(f"Empty or incomplete frame window in {name}")
    if any(min(ch) <= rails[0] or max(ch) >= rails[1] for ch in (a, b)):
        raise ValueError(f"ADC rail code in {name}. Repeat with headroom on both channels")
    info = {"file": name, "sha256": digest, "format": encoding, "start": start, "frames": len(a),
            "first_frame": first, "last_frame": first+len(a)-1, "sample_rate_hz": rate, **details}
    pcm = bytearray(4*len(a))
    for i, (left, right) in enumerate(zip(a, b)):
        struct.pack_into("<hh", pcm, 4*i, left, right)
    info["paired_counts_sha256"] = hashlib.sha256(pcm).hexdigest()
    if "original" in spec:
        info["original"] = original_source(root, spec["original"])
    return Capture(a, b, rate, info, times)


def original_source(root, original):
    if not isinstance(original, dict):
        raise ValueError("Original source must describe its file, URL and SHA-256")
    name = field_text(original, "file")
    url = field_text(original, "url")
    sha = hashlib.sha256((root/name).read_bytes()).hexdigest()
    if sha != original.get("sha256"):
        raise ValueError("Original source SHA-256 mismatch")
    return {"file": name, "url": url, "sha256": sha}
