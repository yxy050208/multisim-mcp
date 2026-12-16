"""SN74LVC1G17 DBV. Derive a bounded typical driver from a local TI Rev C archive."""
from bisect import bisect_right
import hashlib
import os
from pathlib import Path
import re
import zipfile

from .ti_dual import Unverified

ARCHIVE = "c52a8e29b0087566fa6125bc64ca1c335a7fb78bb9a33f9d01d68da4bddd0a30"
MEMBER = "SN74LVC1G17_IBIS/sn74lvc1g17.ibs"
DIGEST = "8527b05e1cfdb3507e36ebcd046f7354700294847aa33ca81577882b3314548a"


def load():
    path = os.getenv("MULTISIM_MCP_U6_IBIS")
    if not path:
        raise Unverified("missing_scem299c")
    try:
        src = Path(path)
        if src.stat().st_size > 100000 or hashlib.sha256(src.read_bytes()).hexdigest() != ARCHIVE:
            raise Unverified("scem299c_archive_changed")
        with zipfile.ZipFile(src) as z:
            if z.getinfo(MEMBER).file_size > 1000000:
                raise Unverified("scem299c_size")
            data = z.read(MEMBER)
    except (OSError, zipfile.BadZipFile, KeyError) as exc:
        raise Unverified("invalid_scem299c") from exc
    if hashlib.sha256(data).hexdigest() != DIGEST:
        raise Unverified("scem299c_data_changed")
    return parse(data.decode("latin1"))


def parse(text):
    # Only the digest-pinned DBV / OUT_33 tables. Do not interpret arbitrary files.
    pins = text.split("[Component]            LVC1G17_DBV")[1].split("[Pin]")[1].split("[Component]")[0]
    package = {int(row[0]): tuple(float(x) for x in row[3:6]) for row in
               (line.split() for line in pins.splitlines()) if row and row[0] in ("3", "4", "5")}
    body = text.split("[Model]     LVC1G17_OUT_33")[1].split("[Model]")[0]
    cap = float(re.search(r"C_comp\s+([\d.]+)pF", body)[1])*1e-12
    tables = {}
    for part in body.split("[")[1:]:
        name, _, content = part.partition("]")
        if name not in ("Pulldown", "Pullup", "Rising Waveform", "Falling Waveform"):
            continue
        if "Waveform" in name:
            fixture = float(re.search(r"V_fixture\s*=\s*([\d.]+)", content)[1])
            name = (name.split()[0], fixture)
        tables[name] = [tuple(map(float, line.split()[:2])) for line in content.splitlines()
                        if re.match(r"^\s*[-\d]", line)]
    return dict(cap=cap, pins=package, tables=tables)


def interp(rows, x):
    i = bisect_right(rows, (x, float("inf")))
    if not 0 < i < len(rows):
        return rows[-1 if i else 0][1]
    a, b = rows[i-1:i+1]
    return a[1]+(b[1]-a[1])*(x-a[0])/(b[0]-a[0])


def gains(pair):
    """Box-constrained two-column least squares for the two fixture currents."""
    (a, b, y), (c, d, z) = pair
    candidates = []
    det = a*d-b*c
    if abs(det) > 1e-15:
        up, down = (y*d-b*z)/det, (a*z-y*c)/det
        if 0 <= up <= 1 and 0 <= down <= 1:
            return up, down
    for end in (0., 1.):
        u = (a*(y-b*end)+c*(z-d*end))/max(a*a+c*c, 1e-30)
        v = (b*(y-a*end)+d*(z-c*end))/max(b*b+d*d, 1e-30)
        candidates.extend(((min(1., max(0., u)), end), (end, min(1., max(0., v)))))
    return min(candidates, key=lambda p: sum((p[0]*i+p[1]*j-k)**2 for i, j, k in pair))


def weights(model, edge):
    """Extract separate gate functions from both 500-ohm waveforms."""
    tables = model["tables"]
    points = []
    for i in range(161):
        t = i*50e-12
        pair = []
        for bias in (0., 3.3):
            curve = tables[edge, bias]
            v = interp(curve, t)
            dv = interp(curve, t+25e-12)-interp(curve, t-25e-12)
            ip = -interp(tables["Pullup"], 3.3-v)
            down = interp(tables["Pulldown"], v)
            pair.append((ip, -down, (v-bias)/500+model["cap"]*dv/50e-12))
        up, down = gains(pair)
        if i in (0, 160):
            up = float((edge == "Rising") == (i == 160))
            down = 1-up
        points.append((t, up, down))
    return points


def stimulus(model, start, fall=8.02):
    # Time in microseconds. The second transition starts 8.020 us after the first.
    edges = [(start+offset, weights(model, edge)) for edge, offset in (("Rising", 0), ("Falling", fall))]
    return "\n".join(f"Vk{i} k{i} 0 PWL(0 {i-1}\n"+"\n".join(
        f"+ {t+row[0]*1e6:.8f}u {row[i]:.8g}" for t, wave in edges for row in wave)+")" for i in (1, 2))


def stage(model, high, low, out, package=True):
    def table(name):
        return ",".join(f"{v:.7g},{i:.7g}" for v, i in model["tables"][name])
    lines = []
    if package:
        for pin, pad, die in ((3, low, "ulo"), (4, out, "uy"), (5, high, "uhi")):
            r, l, c = model["pins"][pin]
            lines.append(f"Lu{pin} {pad} {die} {l} Rser={r}")
            if pin != 3:
                lines.append(f"Cu{pin} {pad} {low} {c}")
        high, low, out = "uhi", "ulo", "uy"
    lines.extend((f"CuDie {out} {low} {model['cap']}",
                  f"BuUp {out} {high} I=V(k1)*table(V({high},{out}),{table('Pullup')})",
                  f"BuDn {out} {low} I=V(k2)*table(V({out},{low}),{table('Pulldown')})"))
    return "\n".join(lines)


def validate(model, exe, deadline):
    """Replay all four native fixtures at the die. DBV parasitics are board-side."""
    from . import rail_c6 as c
    import math
    import tempfile
    lines = ["* U6 Rev C typical die fixtures", "Vcc cc 0 3.3", stimulus(model, .01, .030)]
    # One die per bias. Keep the two outputs electrically independent.
    for index, bias in enumerate((0., 3.3)):
        out = f"o{index}"
        lines.append(f"R{index} {out} {'cc' if index else '0'} 500")
        for line in stage(model, "cc", "0", out, False).splitlines():
            name, rest = line.split(" ", 1)
            lines.append(f"{name}{index} {rest}")
    lines.extend((".options threads=1 plotwinsize=0 method=gear", ".save V(o0) V(o1)",
                  ".tran 0 .052u 0 5p", ".end"))
    with tempfile.TemporaryDirectory(prefix="u6-") as folder:
        path = Path(folder)/"fixture.cir"
        path.write_text("\n".join(lines)+"\n", encoding="ascii")
        version, trace = c.plane.m.c1.lt.run_native(exe, path, c.board.m.ti.remaining(deadline))
    if version != "26.1.1" or trace["columns"] != ["time", "V(o0)", "V(o1)"]:
        raise Unverified("ibis_solver")
    records = []
    for edge, origin in (("Rising", .01), ("Falling", .04)):
        for channel, bias in enumerate((0., 3.3), 1):
            measured = [(x[0]-origin*1e-6, x[channel]) for x in trace["rows"]
                        if abs(x[0]-origin*1e-6) < 10e-9]
            if not measured or measured[0][0] > 0 or measured[-1][0] < 8e-9:
                raise Unverified("ibis_waveform_incomplete")
            expected = model["tables"][edge, bias]
            def crossing(rows):
                for (a, v), (b, w) in zip(rows, rows[1:]):
                    if (v-1.5)*(w-1.5) <= 0 and v != w:
                        return a+(b-a)*(1.5-v)/(w-v)
                raise Unverified("missing_ibis_crossing")
            errors = [interp(measured, t)-v for t, v in expected if t <= 8e-9]
            records.append(dict(edge=edge, bias_v=bias, samples=len(errors),
                                rms_mv=1000*math.sqrt(sum(x*x for x in errors)/len(errors)),
                                peak_mv=1000*max(map(abs, errors)),
                                crossing_ps=1e12*(crossing(measured)-crossing(expected))))
    return records
