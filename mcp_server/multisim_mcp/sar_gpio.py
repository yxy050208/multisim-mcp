"""C11. External two-bit GPIO DAC, physical acquisition and dynamic holdouts."""
import math

from . import sar_dither as prev

adc, sar = prev.adc, prev.sar
Unverified = prev.Unverified
PACKET = (0, 2, 3, 1)
# GPIO 0 through R27 and GPIO 1 through R28. The host shares J1 ground.
OHMS = (1720000., 860000.)
TONES = (1000, 2500)
PHASES = (0, 90, 180, 270)
STEPS = (.02, .01)
SCALES = (.99, 1., 1.01)
APERTURES = (*prev.APERTURES, 629.)
TRAIN = tuple(range(0, 360, 45))


def sequence(rows):
    frames = prev.sequence(rows)
    tr = sar.Trace(rows)
    t = APERTURES[-1]
    start, end = prev.previous.prior.window(t)
    volts = [x[1] for x in tr.window(start, end)]
    refs = [tr.at(t+(i+.5)*sar.PERIOD)[1] for i in range(12)]
    return dict(quiet=frames, diagnostic=dict(aperture_us=t, span_v=max(volts)-min(volts),
                                           references_v=refs))


def voltage(hz, phase, us):
    return .4+.24*math.sin(2*math.pi*hz*us*1e-6+math.radians(phase))


def gpio(bit):
    points = []
    for i, code in enumerate((*PACKET, 0)):
        state = 3.3*((code >> bit) & 1)
        points.extend((f"{24*i+.005}u {state}", f"{24*i+24}u {state}"))
    return " ".join(points)


def acquire(exe, deadline, amp, temp, ppm, hz, phase, step, scale):
    # The extra aperture is a switching-window diagnostic, never a replacement
    # for a failed member of a burst. SPI track duration 1.5 clocks at 800 kHz.
    net = f"""Vrail rail 0 3.3
Vsig pos 0 SIN(.4 .24 {hz} 0 0 {phase})
Xamp pos inv rail 0 drive TLV9062
R1 drive inv {30000*(1+ppm*1e-6*(temp-27)):.12g}
R2 inv 0 10000
R3 drive pin 105
R4 pin 0 100000
Cpin pin 0 7p
C5 pin 0 1200p
V0 d0 0 PWL({gpio(0)})
V1 d1 0 PWL({gpio(1)})
R27 d0 pin {OHMS[0]*scale+20}
R28 d1 pin {OHMS[1]*(2-scale)+20}
Vpre pre 0 PULSE(1 0 2u 1n 1n 20u 24u)
Spre h 0 pre 0 SWp
.model SWp SW(Ron=10 Roff=1e13 Vt=.5)
Vtrack track 0 PULSE(0 1 16.1245u 1n 1n 1.874u 24u)
Strack pin h track 0 SWt
.model SWt SW(Ron=1000 Roff=1e13 Vt=.5)
Ch h 0 20p
.temp {temp}
.options reltol=.0001 itl1=500
"""+amp
    tr = adc.base.Trace(adc.base.solver._transient(
        exe, deadline, net, adc.base.COLUMNS, step, 115, temperature=temp))
    held = []
    for i in range(5):
        us = 18+24*i
        _, _, pin, value, stimulus = tr.at(us)
        if (abs(stimulus-voltage(hz, phase, us)) > 1e-6 or not .05 < value < 3.25
                or abs(tr.at(us-2)[3]) > .001 or abs(pin-value) > .001):
            raise Unverified("c11_aperture")
        held.append(value)
    return held


def undither(counts, code):
    # Solve nodal KCL for the input the unmodified DC calibration would see.
    g = 1/105+1/100000
    return counts + sum((counts-4096*((code >> bit) & 1))/(g*(res+20))
                        for bit, res in enumerate(OHMS))


def run(exe, deadline, amp, temp, ppm):
    # Retain the independently acquired DC tables. A separate 2 kHz phase
    # segment estimates aperture lag before evaluating either holdout tone.
    row = adc.run(exe, deadline, amp, temp, ppm)
    if temp not in (0, 27, 65) or ppm:
        return row
    row["dynamic"] = [
        dict(hz=hz, phase=phase, step=step, scale=scale,
             held=acquire(exe, deadline, amp, temp, ppm, hz, phase, step, scale))
        for hz, phase, step, scale in grid()]
    return row


def grid():
    return [(2000, ph, .01, 1.) for ph in TRAIN]+[(hz, phase, step, scale) for hz in TONES for phase in PHASES
                               for step in STEPS for scale in SCALES]


def estimate(held, refs, edges, table, temp, shape):
    _, coeffs = adc.curve(dict(zip(adc.prior.KNOTS, table)), temp)
    corrected, raw = [], []
    for v, frame, state in zip(held, refs, PACKET, strict=True):
        rail = frame["references_v"]
        code = sar.convert(v, rail, shape)
        counts = undither(prev.previous.reconstruct(code, rail, edges), state)
        segment, trimmed = adc.convert(table, temp, code)
        gain = coeffs[segment]["gain_q20"]/adc.base.cal.Q
        corrected.append(trimmed+gain*(counts-code))
        raw.append(code)
    return raw, corrected


def evaluate(cases, references, temperature=27):
    if temperature not in (0, 27, 65):
        raise Unverified("c11_temperature")
    diagnostic = references["diagnostic"]
    references = references["quiet"]
    prev.validate(references)
    if (diagnostic["aperture_us"] != 629 or len(diagnostic["references_v"]) != 12
            or not all(2.7 <= x <= 5.5 for x in diagnostic["references_v"])
            or not max(diagnostic["references_v"])-min(diagnostic["references_v"]) <= diagnostic["span_v"]):
        raise Unverified("c11_switch_reference")
    row = [r for r in cases if r["temperature_c"] == temperature and r["ratio_ppm"] == 0]
    if len(row) != 1:
        raise Unverified("c11_temperature")
    samples = row[0].get("dynamic", [])
    if ([(x["hz"], x["phase"], x["step"], x["scale"]) for x in samples] != grid()
            or any(len(x["held"]) != 5 or not all(.05 < y < 3.25 for y in x["held"]) for x in samples)):
        raise Unverified("c11_grid")
    table = adc.table(cases, 0)
    _, coeffs = adc.curve(dict(zip(adc.prior.KNOTS, table)), temperature)
    scores = []
    ideal = adc.base.cal.ideal
    for shape, edges in prev.previous.model_edges().items():
        def convert(x):
            return estimate(x["held"][:4], references, edges, table, temperature, shape)

        times = (18, 42, 66, 90)
        sine, cosine = 0., 0.
        for x in samples[:len(TRAIN)]:
            _, training = convert(x)
            for y, t in zip(training, times):
                angle = 2*math.pi*2000*t*1e-6+math.radians(x["phase"])
                sine += (y-ideal(.4))*math.sin(angle)
                cosine += (y-ideal(.4))*math.cos(angle)
        if sine < 10000:
            raise Unverified("c11_training_amplitude")
        delay = -math.atan2(cosine, sine)*1e6/(2*math.pi*2000)
        if not 0 <= delay <= 1:
            raise Unverified("c11_group_delay")
        for x in samples[len(TRAIN):]:
            raw, counts = convert(x)
            hz, phase = x["hz"], x["phase"]
            errs = [y-ideal(voltage(hz, phase, t-delay)) for y, t in zip(counts, times)]
            # The last frame crosses the load turn-off. Report it, always veto it.
            rail = diagnostic["references_v"]
            code = sar.convert(x["held"][4], rail, shape)
            value = undither(prev.previous.reconstruct(code, rail, edges), 0)
            segment, y = adc.convert(table, temperature, code)
            y += coeffs[segment]["gain_q20"]/adc.base.cal.Q*(value-code)
            switch = abs(y-ideal(voltage(hz, phase, 114-delay)))
            scores.append(dict(hz=hz, phase=phase, step=x["step"], scale=x["scale"], shape=shape,
                               delay_us=delay, raw=raw, vetoed_lsb=switch, error_lsb=abs(math.fsum(errs)/4),
                               single_lsb=max(map(abs, errs))))
    peak = max(x["error_lsb"] for x in scores)
    return dict(dynamic_mean_lsb=peak, individual_lsb=max(x["single_lsb"] for x in scores),
                vetoed_lsb=max(x["vetoed_lsb"] for x in scores), bursts=len(scores), failed=["dynamic_mean_lsb"] if peak >= .45 else []), scores
