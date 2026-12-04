"""Read four scalar digital probes with their original timestamps in femtoseconds."""
import csv
from decimal import Decimal, InvalidOperation
import re


FS = 10**15
PROBES = ("cs", "sclk", "douta", "doutb")
_SCALE = {"s": FS, "ms": 10**12, "us": 10**9, "ns": 10**6, "ps": 10**3, "fs": 1}


def seconds_text(fs):
    whole, part = divmod(abs(fs), FS)
    return ("-" if fs < 0 else "") + f"{whole}.{part:015d}".rstrip("0").rstrip(".")


class LogicEventError(ValueError):
    def __init__(self, reason, stamp, message):
        self.reason, self.stamp = reason, stamp
        super().__init__(message)


def probe_names(spec):
    supplied = spec.get("signals", {})
    if not isinstance(supplied, dict) or supplied.keys() - set(PROBES):
        raise ValueError("signals must map cs, sclk, douta or doutb to probe names")
    names = [supplied.get(key, key.upper()) for key in PROBES]
    if any(not isinstance(name, str) or not name.strip() for name in names) or len(set(names)) != 4:
        raise ValueError("Use four distinct, nonempty logic probe names")
    return names


def _seconds_fs(cell, line):
    try:
        value = Decimal(cell)
        if value.is_finite() and (value.is_zero() or -15 <= value.adjusted() <= 18):
            numerator, denominator = value.as_integer_ratio()
            ticks, remainder = divmod(numerator * FS, denominator)
            if not remainder:
                return ticks
    except (InvalidOperation, ValueError):
        pass
    raise ValueError(f"Invalid time in seconds on digital CSV line {line} (resolution is 1 fs)")


def csv_events(lines, names):
    reader = csv.reader(lines, strict=True)
    header = [cell.strip() for cell in next(reader, [])]
    times = [i for i, name in enumerate(header) if name in ("Time [s]", "time_s")]
    if len(times) != 1 or any(header.count(name) != 1 for name in names):
        raise ValueError("Digital CSV needs one time_s or Time [s] column and all four distinct named probes")
    columns = [header.index(name) for name in names]
    if times[0] in columns:
        raise ValueError("The digital CSV time column cannot also be a probe")

    def snapshots():
        last_time, last_state = None, None
        for row in reader:
            line = reader.line_num
            if len(row) != len(header):
                raise ValueError(f"Wrong column count on digital CSV line {line}")
            stamp = _seconds_fs(row[times[0]], line)
            state = tuple(row[i].strip().lower() for i in columns)
            if any(level not in ("0", "1", "x", "z") for level in state):
                raise LogicEventError("invalid_level", stamp, f"Expected 0, 1, X or Z on digital CSV line {line}")
            if last_time is not None and (stamp < last_time or (stamp == last_time and state != last_state)):
                raise LogicEventError("timestamp_order", stamp, f"Out-of-order or conflicting snapshots on digital CSV line {line}")
            yield stamp, state
            last_time, last_state = stamp, state

    return dict(zip(PROBES, names)), snapshots()


def _vcd_fields(tokens):
    for field in tokens:
        if field == "$end":
            return
        yield field
    raise ValueError("Unterminated VCD directive")


def _vcd_header(tokens, names):
    scopes, matches = [], [[] for _ in names]
    tick = None
    for tag in tokens:
        if not tag.startswith("$"):
            raise ValueError("Expected a VCD header directive")
        fields = list(_vcd_fields(tokens))
        if tag == "$timescale":
            match = re.fullmatch(r"(1|10|100)(s|ms|us|ns|ps|fs)", "".join(fields))
            if not match or tick is not None:
                raise ValueError("Invalid or duplicate VCD timescale")
            tick = int(match[1]) * _SCALE[match[2]]
        elif tag == "$scope" and len(fields) == 2:
            scopes.append(fields[1])
        elif tag == "$upscope" and scopes:
            scopes.pop()
        elif tag == "$var" and len(fields) >= 4:
            _, width, identifier, *reference = fields
            name = "".join(reference)
            path = ".".join((*scopes, name))
            for i, requested in enumerate(names):
                if requested == path or requested == name:
                    matches[i].append((path, identifier, width))
        elif tag == "$enddefinitions":
            if tick is None or scopes:
                raise ValueError("Missing VCD timescale or unclosed scope")
            break
        elif tag not in ("$date", "$version", "$comment"):
            raise ValueError(f"Unsupported or malformed VCD header directive {tag}")
    else:
        raise ValueError("Missing VCD enddefinitions")

    resolved, ids = {}, {}
    for i, (requested, options) in enumerate(zip(names, matches)):
        if len(options) != 1:
            raise ValueError(f"Missing or ambiguous VCD probe {requested!r}. Use its full scope and name")
        path, identifier, width = options[0]
        if width != "1" or identifier in ids:
            raise ValueError("VCD probe mapping must select four distinct one-bit signals")
        resolved[PROBES[i]], ids[identifier] = path, i
    return tick, resolved, ids


def _vcd_snapshots(tokens, tick, ids):
    state = ["x"] * 4
    changes = {}
    stamp = 0
    for item in tokens:
        if item.startswith("#"):
            if not item[1:].isascii() or not item[1:].isdigit():
                raise ValueError("Expected an unsigned integer VCD timestamp")
            when = int(item[1:]) * tick
            if when < stamp:
                raise LogicEventError("timestamp_order", when, "Out-of-order VCD timestamp")
            if when > stamp:
                if changes:
                    yield stamp, tuple(state)
                changes.clear()
                stamp = when
            continue
        if item in ("$dumpvars", "$dumpall", "$dumpon", "$end"):
            continue
        if item == "$dumpoff":
            state[:] = ["x"] * 4
            changes.clear()
            changes.update(enumerate(state))
            continue
        if item == "$comment":
            for _ in _vcd_fields(tokens):
                pass
            continue
        coding = item[0].lower()
        if coding in "01xz":
            level, identifier = coding, item[1:]
        elif coding in "brs":
            level, identifier = item[1:].lower(), next(tokens, None)
        else:
            raise ValueError(f"Unexpected VCD value change {item!r}")
        if not identifier:
            raise ValueError("Missing VCD identifier")
        if identifier in ids:
            index = ids[identifier]
            if level not in ("0", "1", "x", "z") or coding in "rs":
                raise ValueError("Expected a one-bit VCD probe value")
            if state[index] == level:
                continue  # A repeated value in a dump snapshot is not an edge.
            if index in changes:
                raise LogicEventError("ambiguous_edge", stamp, f"Conflicting values for {PROBES[index]} at one VCD timestamp")
            state[index] = changes[index] = level
    yield stamp, tuple(state)


def vcd_events(lines, names):
    tokens = (token for line in lines for token in line.split())
    tick, resolved, ids = _vcd_header(tokens, names)
    return resolved, _vcd_snapshots(tokens, tick, ids)
