"""Segmented calibration for the TLV9062 and MCP3202 sample-and-hold equivalent."""
from __future__ import annotations

from . import rail_drive as drive
from .rail_sar_metrics import Trace

cal = drive.cal
solver = drive.m.solver
TEMPS = (-40, 0, 27, 65, 85)
ANCHORS = (.04, .22, .4, .58, .76)
HOLDOUT = (.06, .12, .2, .25, .333, .334443, .375, .45, .5, .55, .61, .64, .72, .75)
BLIND = (.09, .31, .49, .67)
STEPS = 32
COLUMNS = ["time", "v(rail)", "v(pin)", "v(h)", "v(pos)"]


def sweep(exe, deadline, amp, temp, values, high=False, step=.05, ratio_ppm=0):
    # One settled input per frame, independent track/hold preloads. The
    # fixed 3.3 V supply isolates calibration from the separate PDN experiment.
    if (temp not in TEMPS or ratio_ppm not in (-10, 0, 10) or not 1 <= len(values) <= STEPS
            or not all(.03 <= x <= .77 for x in values)):
        raise ValueError("ADC sweep outside fixture")
    points = "0u 0.1 " + " ".join(f"{30*i if i else 2}u {v:.15g} {30*i+29}u {v:.15g}" for i, v in enumerate(values))
    net = f"""Vrail rail 0 3.3
Vsig pos 0 PWL({points})
Xamp pos inv rail 0 drive TLV9062
R1 drive inv {30000*(1+ratio_ppm*1e-6*(temp-27)):.12g}
R2 inv 0 10000
Riso drive pin 105
Rl pin 0 100000
Cpin pin 0 7p
Cext pin 0 1200p
Vpre pre 0 PULSE(1 0 1.5u 1n 1n 26u 30u)
Spre h {'rail' if high else '0'} pre 0 SWp
.model SWp SW(Ron=10 Roff=1e13 Vt=.5)
Vtrack track 0 PULSE(0 1 16.9995u 1n 1n 1.874u 30u)
Strack pin h track 0 SWt
.model SWt SW(Ron=1000 Roff=1e13 Vt=.5)
Ch h 0 20p
.temp {temp}
.nodeset V(inv)=.1 V(drive)=.4 V(pin)=.4
.options reltol=1e-3 itl1=500
"""+amp
    tr = Trace(solver._transient(exe, deadline, net, COLUMNS, step, 30*len(values), temperature=temp))
    samples = []
    for i, v in enumerate(values):
        t = 30*i
        _, rail, pin, held, stimulus = tr.at(t+18.875)
        if (abs(stimulus-v) > 1e-7 or abs(rail-3.3) > 1e-5 or abs(pin-4*v) > .02
                or abs(tr.at(t+16.9)[3]-(rail if high else 0)) > .001 or abs(held-pin)*4096/rail > .5):
            raise drive.Unverified("temperature_sample_aperture")
        record = dict(input_v=v, rail_sample_v=rail, pin_v=pin, held_v=held)
        samples.append(dict(record, raw=cal.raw_code(record)))
    return samples


def fit(data):
    if tuple(x["input_v"] for x in data) != ANCHORS:
        raise drive.Unverified("thermal_anchor_matrix")
    for x in data:
        codes = [v["raw"] for v in x["samples"]]
        if (len(codes) != STEPS or codes != sorted(codes) or codes[-1]-codes[0] > 1
                or x["mean_code"] != sum(codes)/STEPS):
            raise drive.Unverified("thermal_code_sequence")
    return [cal.fit(pair) for pair in zip(data, data[1:])]


def corrected(code, refs, coeff):
    # Choose by measured code, never by the unknown input voltage.
    if not refs[0]["mean_code"] <= code <= refs[-1]["mean_code"]:
        raise drive.Unverified("thermal_extrapolation")
    index = next(i for i in range(len(coeff)) if code <= refs[i+1]["mean_code"])
    return index, cal.correct(code, coeff[index])


def characterize(exe, deadline, amp, temp, ratio_ppm=0):
    refs = []
    for center in ANCHORS:
        values = [center+(2*i+1-STEPS)/(2*STEPS)*3.3/(4*4096) for i in range(STEPS)]
        samples = [row for j in (0, 16)
                   for row in sweep(exe, deadline, amp, temp, values[j:j+16], ratio_ppm=ratio_ppm)]
        refs.append(dict(input_v=center, samples=samples, mean_code=sum(x["raw"] for x in samples)/STEPS))
    coeff = fit(refs)
    checks = []
    failed = []
    baseline = {}
    for step in (.05, .025):
        for high in (False, True):
            points = [row for subset in (HOLDOUT, BLIND)
                      for row in sweep(exe, deadline, amp, temp, subset, high, step, ratio_ppm)]
            for point in points:
                v, code = point["input_v"], point["raw"]
                i, value = corrected(code, refs, coeff)
                if baseline.setdefault(v, code) != code:
                    failed.append("thermal_code_disagreement")
                err = abs(value-cal.ideal(v))
                checks.append(dict(point, blind=v in BLIND, step_us=step, high=high, segment=i, residual_lsb=err))
                if err > .5:
                    failed.append("absolute_error")
    return dict(temperature_c=temp, ratio_ppm=ratio_ppm, references=refs, q20=coeff, validation=checks,
                max_error_lsb=max(x["residual_lsb"] for x in checks),
                blind_lsb=max(x["residual_lsb"] for x in checks if x["blind"]), failed=sorted(set(failed)))


CONDITIONS = [(t, 0) for t in TEMPS]+[(t, ppm) for t in TEMPS if t != 27 for ppm in (-10, 10)]


def summary(cases):
    if [(c["temperature_c"], c["ratio_ppm"]) for c in cases] != CONDITIONS:
        raise drive.Unverified("incomplete_temperature_matrix")
    for case in cases:
        expected = [(v, high, step) for step in (.05, .025) for high in (False, True) for v in HOLDOUT+BLIND]
        if ([(x["input_v"], x["high"], x["step_us"]) for x in case["validation"]] != expected
                or fit(case["references"]) != case["q20"]):
            raise drive.Unverified("thermal_validation_matrix")
    nominal = [c for c in cases if not c["ratio_ppm"]]
    failed = sorted({x for c in cases for x in c["failed"]})
    return dict(nominal_lsb=max(x["max_error_lsb"] for x in nominal),
                worst_lsb=max(x["max_error_lsb"] for x in cases),
                blind_lsb=max(x["blind_lsb"] for x in cases),
                invariant_nominal_codes=all(x["q20"] == nominal[0]["q20"] for x in nominal),
                calibration_codes=sum(len(y["samples"]) for x in cases for y in x["references"]),
                validation_codes=sum(len(x["validation"]) for x in cases), failed=failed)


def campaign(report, deadline, engine_version=None, models=None):
    import os

    exe, report["ngspice"] = drive.m.ti.solver(deadline, engine_version)
    amp = drive.m.ti.load_model("TLV9062IDR", models or os.getenv("MULTISIM_MCP_TI_MODELS"))
    report.update(model_sha256=drive.m.ti.MODELS["TLV9062IDR"][2], cases=[], missing=[])
    for temp, ppm in CONDITIONS:
        try:
            report["cases"].append(characterize(exe, deadline, amp, temp, ppm))
        except drive.Unverified as exc:
            report["missing"].append(dict(temperature_c=temp, ratio_ppm=ppm, reason=str(exc)))
            drive.m.ti.remaining(deadline)
    return summary(report["cases"])
