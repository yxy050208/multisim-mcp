"""Time-aligned metrics for a loaded rail shared by a driver and SAR reference."""
from bisect import bisect_left, bisect_right

from .rail_sar_solver import acquisition
from .ti_dual import Unverified


class Trace:
    def __init__(self, rows):
        self.rows = rows
        self.times = [r[0] for r in rows]

    def at(self, t):
        i = bisect_left(self.times, t)
        if i == len(self.rows) or t < self.times[0]:
            raise Unverified("outside_trace")
        b = self.rows[i]
        if b[0] == t:
            return b
        a = self.rows[i-1]
        k = (t-a[0])/(b[0]-a[0])
        return [t] + [x+(y-x)*k for x, y in zip(a[1:], b[1:])]

    def window(self, start, end):
        yield self.at(start)
        yield from self.rows[bisect_right(self.times, start):bisect_left(self.times, end)]
        yield self.at(end)


def energy(trace, start, voltage, current):
    # W * us -> nJ. Signed terminal energy includes displacement current.
    edge = list(trace.window(start, start+.25))
    powers = [row[voltage]*row[current] for row in edge]
    return 500 * sum((x+y)*(b[0]-a[0]) for x, y, a, b in zip(powers, powers[1:], edge, edge[1:]))


def measure(project, control, trace, preload):
    start, end = acquisition(project)
    _, base, pin, *_ = trace.at(1)
    # A dead driver can have an excellent *relative* delta. Reject gross bias
    # errors before using the initial operating point as the reference.
    ideal_pin = 4*project["input_v"]*100000/(100000+project["isolation_ohm"])
    if abs(pin-ideal_pin) > .03:
        raise Unverified("driver_bias_mismatch")
    on = trace.at(9)
    off = trace.at(15)
    if (abs(base-control.at(1)[1]) > .0001 or abs(pin-control.at(1)[2]) > .0001
            or abs(trace.at(start-.002)[3] - (base if preload == "high" else 0)) > .001
            or not .90 < on[5]*project["load_ohm"]/on[1] < 1.01
            or on[6] < 3 or off[6] > .1 or abs(off[5]) > .0001
            or abs(off[4]-off[1]) > .005):
        raise Unverified("unmatched_preload_or_load_step")
    rail = [row[1] for row in trace.rows if row[0] >= 2]
    recovery = 0.
    previous = trace.at(10.04)
    for row in trace.rows[bisect_right(trace.times, 10.04):]:
        if abs(previous[1]-base) > .001 or abs(row[1]-base) > .001:
            recovery = row[0]-10.04
        previous = row
    eon, eoff = (energy(trace, t, 4, 5) for t in (2, 10.02))
    gate = sum(energy(trace, t, 6, 7) for t in (2, 10.02))
    if eon + eoff <= 0:
        raise Unverified("invalid_switch_energy")
    kick = 0.
    settled = 0.
    # With piecewise linear interpolation the extremum may occur at either
    # adaptive grid's knots. Always include the exact sampling aperture.
    knots = {row[0] for row in control.window(start, end)}
    knots.update(row[0] for row in trace.window(start, end))
    for t in sorted(knots):
        _, v, node, hold, *_ = trace.at(t)
        ref_pin = control.at(t)[2]
        kick = max(kick, abs(node-ref_pin))
        acquisition_error = abs(hold-ref_pin)*4096/v
        if acquisition_error > project["limits"]["max_acquisition_lsb"]:
            settled = None
        elif settled is None:
            settled = t-start
    return dict(rail_before_v=base, rail_sample_v=v, load_ma=on[5]*1000,
                pin_before_v=pin, held_v=hold, track_us=[start, end],
                ideal_gain_error_lsb=4096*abs(hold/v-4*project["input_v"]/3.3),
                static_mv=abs(base-3.3)*1000, droop_mv=max(0., base-min(rail))*1000,
                overshoot_mv=max(0., max(rail)-base)*1000,
                recovery_us=recovery if recovery <= 18.96 else None,
                on_mw=1000*on[4]*on[5], turn_on_nj=eon, turn_off_nj=eoff,
                edge_energy_nj=eon+eoff, gate_terminal_nj=gate,
                pin_kick_mv=kick*1000, settling_us=settled,
                acquisition_lsb=acquisition_error,
                reference_shift_lsb=4096*abs(pin/v-pin/base),
                code_shift_lsb=4096*abs(hold/v-pin/base))


def assess(project, runs):
    worst = {}
    failed = []
    for key, limit in project["limits"].items():
        name = key[4:]
        values = [runs[pre][name] for pre in ("low", "high")]
        worst[name] = None if None in values else max(values)
        if worst[name] is None or worst[name] > limit:
            failed.append(name)
    return dict(regulator=project["regulator"], delay_us=project["delay_us"],
                worst=worst, failed=failed, runs=runs)
