"""Select the two series trim resistors and bound the input RC time constants at 25 °C."""
from itertools import product
import math
import xml.etree.ElementTree as ET

from .preferred_values import generate_preferred_values


BASE_OHM = 9760.
CAP_NF = 10.
NOMINAL_TRIM = 243
TARGET_NS = (BASE_OHM + NOMINAL_TRIM) * CAP_NF  # ohm * nF = ns
R_TOL = .001
C_TOL = .01
MAX_R_READ_ERROR = .0001
MAX_C_READ_ERROR = .0002
TRIMS = tuple(int(s) for s in generate_preferred_values("E96", "124", "365"))
PHASE_LIMIT_NS = 125.


def interval(nominal, fraction):
    return nominal*(1-fraction), nominal*(1+fraction)


def number(value, label):
    if type(value) not in (float, int) or not 0 < value <= 1e300:
        raise ValueError(f"{label} must be a positive finite number")
    return float(value)


def select_trim(base_ohm, cap_nf):
    desired = TARGET_NS / cap_nf - base_ohm
    if not TRIMS[0] <= desired <= TRIMS[-1]:
        raise ValueError("The measured RC requires a trim outside the qualified E96 range")
    return min(TRIMS, key=lambda v: (abs(v-desired), v))


def phase_delay_ns(frequency, fast_ns, slow_ns):
    omega = 2*math.pi*frequency
    return (math.atan(omega*slow_ns*1e-9) - math.atan(omega*fast_ns*1e-9)) * 1e9/omega


def population_bound():
    """Continuous bound including absolute reading errors, trim tolerance and nearest-value rounding."""
    rlo, rhi = interval(BASE_OHM, R_TOL)
    clo, chi = interval(CAP_NF, C_TOL)
    desired = [TARGET_NS / (chi*(1+MAX_C_READ_ERROR))-rhi*(1+MAX_R_READ_ERROR),
               TARGET_NS / (clo*(1-MAX_C_READ_ERROR))-rlo*(1-MAX_R_READ_ERROR)]
    if desired[0] < TRIMS[0] or desired[1] > TRIMS[-1]:
        raise ValueError("Trim range does not cover component and instrument extremes")
    gap = max(b-a for a,b in zip(TRIMS, TRIMS[1:]) if a <= desired[1] and b >= desired[0])
    # tau - target = target*(C/Chat-1) + C*(R-Rhat + rounding_error + trim_error).
    error = (TARGET_NS*MAX_C_READ_ERROR/(1-MAX_C_READ_ERROR)
             + chi*(rhi*MAX_R_READ_ERROR + gap/2 + TRIMS[-1]*R_TOL))
    return {"required_trim_range_ohm": desired, "largest_trim_step_ohm": gap, "time_constant_error_ns": error,
            "rc_phase_bound_ns": {str(f): phase_delay_ns(f, TARGET_NS-error, TARGET_NS+error) for f in (1000,10000)}}


def population_cases(slow):
    """Locate one-sided extrema at each E96 decision boundary, including measurement bias.

    Within a bin, C*(R+trim) is monotone in R and C. On a boundary C=K/(a*R+b)
    its derivative with respect to R has constant sign, so only edge intersections matter.
    """
    sign = 1 if slow else -1
    r_bounds, c_bounds = interval(BASE_OHM, R_TOL), interval(CAP_NF, C_TOL)
    r_scale, c_scale = 1-sign*MAX_R_READ_ERROR, 1-sign*MAX_C_READ_ERROR
    pairs = list(product(r_bounds, c_bounds))
    for a,b in zip(TRIMS, TRIMS[1:]):
        for offset in (-1e-6, 1e-6):  # one micro-ohm inside each side of a tie
            threshold = (a+b)/2 + offset
            pairs.extend((r, TARGET_NS/(c_scale*(r*r_scale+threshold))) for r in r_bounds)
            pairs.extend(((TARGET_NS/(c*c_scale)-threshold)/r_scale, c) for c in c_bounds)
    cases = []
    for r,c in pairs:
        if r_bounds[0] <= r <= r_bounds[1] and c_bounds[0] <= c <= c_bounds[1]:
            nominal = select_trim(r*r_scale, c*c_scale)
            trim = nominal*(1+sign*R_TOL)
            cases.append({"base_ohm": r, "cap_nf": c, "trim_ohm": trim, "trim_nominal_ohm": nominal,
                          "read_base_ohm": r*r_scale, "read_cap_nf": c*c_scale, "tau_ns": (r+trim)*c})
    return cases


def _true_range(reading, error, nominal, tolerance):
    lo, hi = interval(nominal, tolerance)
    lo, hi = max(lo, reading/(1+error)), min(hi, reading/(1-error))
    if lo > hi and math.isclose(lo, hi, rel_tol=1e-14):
        lo = hi = (lo+hi)/2
    if lo > hi:
        raise ValueError("Filter measurement and uncertainty are outside the component tolerance")
    return [lo, hi]


def assembly(measurements=None):
    """Produce the assembly record used by both the editable project and its acceptance tests."""
    record = {"population": "nominal_unselected", "nominal_trim_ohm": NOMINAL_TRIM, "target_tau_us": TARGET_NS/1000,
              "trim_positions": {"A": "R6", "B": "R7"}, "permitted_trim_ohm": list(TRIMS),
              "required_max_error_pct": {"base_resistance": MAX_R_READ_ERROR*100, "capacitance": MAX_C_READ_ERROR*100},
              "reference_temperature_c": 25., "base_part_number": "ERA6AEB9761V",
              "capacitor_part_family": "GRM21B5C2E103FWA1", "continuous_rc_bound": population_bound(), "channels": {}}
    if measurements is None:
        for label in ("A","B"):
            record["channels"][label] = {"trim_ohm": NOMINAL_TRIM, "trim_part_number": f"ERA6AEB{NOMINAL_TRIM}0V",
                                          "base_range_ohm": list(interval(BASE_OHM,R_TOL)),
                                          "cap_range_nf": list(interval(CAP_NF,C_TOL))}
        return record
    keys = {"board_id", "resistance_error_pct", "capacitance_error_pct", "A", "B"}
    if not isinstance(measurements, dict) or set(measurements) != keys:
        raise ValueError(f"Filter measurements require exactly {', '.join(sorted(keys))}")
    board = measurements["board_id"]
    if not isinstance(board, str) or not 1 <= len(board.strip()) <= 128:
        raise ValueError("Provide a nonempty board_id of at most 128 characters")
    ur = number(measurements["resistance_error_pct"], "resistance_error_pct")/100
    uc = number(measurements["capacitance_error_pct"], "capacitance_error_pct")/100
    if ur > MAX_R_READ_ERROR or uc > MAX_C_READ_ERROR:
        raise ValueError("Fixture uncertainty exceeds the qualified filter matching budget")
    record.update(population="selected_from_readings", board_id=board.strip(),
                  declared_error_pct={"base_resistance": ur*100, "capacitance": uc*100})
    for label in ("A","B"):
        ch = measurements[label]
        if not isinstance(ch, dict) or set(ch) != {"base_ohm","cap_nf"}:
            raise ValueError(f"Channel {label} requires base_ohm and cap_nf")
        r, c = (number(ch[k], f"{label}.{k}") for k in ("base_ohm","cap_nf"))
        rr = _true_range(r,ur,BASE_OHM,R_TOL)
        cc = _true_range(c,uc,CAP_NF,C_TOL)
        trim = select_trim(r,c)
        record["channels"][label] = {"read_base_ohm": r, "read_cap_nf": c, "trim_ohm": trim,
                                      "trim_part_number": f"ERA6AEB{trim}0V",
                                      "base_range_ohm": rr, "cap_range_nf": cc}
    return record


def lane_overrides(channel, corner, values):
    base, cap, trim = (("R1", "C1", "R6"), ("R2", "C2", "R7"))[channel]
    return {base: str(values["base_range_ohm"][corner]), cap: f'{values["cap_range_nf"][corner]}n',
            trim: str(interval(values["trim_ohm"], R_TOL)[corner])}


def population_overrides(slow_a, fast, slow):
    result = {}
    for refs, case in zip((("R1","C1","R6"), ("R2","C2","R7")), (slow,fast) if slow_a else (fast,slow)):
        base, cap, trim = refs
        result.update({base: str(case["base_ohm"]), cap: f'{case["cap_nf"]}n', trim: str(case["trim_ohm"])})
    return result

def verify_filter_bom(xml, record):
    """Tolerance and select-on-test fields are part of the native assembly contract."""
    components = {c.get("ref"): c for c in ET.parse(xml).findall("components/comp")}
    for base,cap,trim,ch in (("R1","C1","R6","A"), ("R2","C2","R7","B")):
        expected = {base: {"Manufacturer_Part": record.get("base_part_number") or record["base_parts"][base], "Tolerance": "0.1%"},
                    cap: {"Manufacturer_Part": record["capacitor_part_family"], "Tolerance": "1%", "Dielectric": "C0G"},
                    trim: {"Part_Family": "ERA6AEB", "Tolerance": "0.1%", "Assembly": "Select on test, see filter-assembly.json"}}
        if "base_parts" in record:
            entry = {"A": "R8", "B": "R9"}[ch]
            expected[entry] = {"Manufacturer_Part": record["base_parts"][entry], "Tolerance": "0.1%"}
        for ref, fields in expected.items():
            observed = {f.get("name"): f.text for f in components[ref].findall("fields/field")}
            if any(observed.get(k) != v for k,v in fields.items()):
                raise ValueError(f"{ref}: wrong native filter BOM grade or assembly specification")
        if components[trim].findtext("value") != str(record["channels"][ch]["trim_ohm"]):
            raise ValueError(f"{trim}: native population disagrees with the selected resistance")
