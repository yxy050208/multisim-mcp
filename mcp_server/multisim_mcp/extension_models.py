"""Locally generated electrical equivalents, independent of vendor libraries."""
from __future__ import annotations

# Logical order of the CD4017 netlist and corresponding DIP pin numbers.
COUNTER_PINS = (
    ("CP0", 14), ("INH", 13), ("MR", 15), ("VDD", 16), ("VSS", 8),
    ("Q0", 3), ("Q1", 2), ("Q2", 4), ("Q3", 7), ("Q4", 10),
    ("Q5", 1), ("Q6", 5), ("Q7", 6), ("Q8", 9), ("Q9", 11), ("CO", 12),
)
SWITCH_MODEL = "SW(RON=0.01 ROFF=1e9 VT=3 VH=0.5)"


def counter_card(terminals: tuple[str, ...]) -> str:
    """5 V functional ring counter. No vendor timing, current or loading claim."""
    if len(terminals) != 16:
        raise ValueError("CD4017 requires 16 terminals")
    outputs = " ".join(f"q{i}" for i in range(10))
    lines = [
        "x%p " + " ".join("%t" + name for name in terminals) + " eda4017_%p",
        f".subckt eda4017_%p cp inh mr vp vn {outputs} carry",
        "Bclk clock 0 V=V(cp,vn)",
        "Binh inhibit 0 V=V(inh,vn)",
        "Bmr reset 0 V=V(mr,vn)",
        "Ain [clock inhibit reset] [clk block rst] ad",
        "Aedge [clk ~block] edge gate",
        ".model ad adc_bridge(in_low=1.5 in_high=3.5)",
        ".model gate d_and(rise_delay=1n fall_delay=1n)",
        ".model start d_dff(ic=1 clk_delay=5n set_delay=5n reset_delay=5n)",
        ".model follow d_dff(ic=0 clk_delay=5n set_delay=5n reset_delay=5n)",
        "Ar0 d9 edge rst NULL d0 NULL start",
    ]
    for i in range(1, 10):
        lines.append(f"Ar{i} d{i-1} edge NULL rst d{i} NULL follow")
    lines.extend([
        "Aco [d0 d1 d2 d3 d4] dcarr carrygate",
        ".model carrygate d_or(rise_delay=1n fall_delay=1n)",
        ".model da dac_bridge(out_low=0 out_high=1 t_rise=1n t_fall=1n)",
        "Aout [" + " ".join(f"d{i}" for i in range(10)) + " dcarr] ["
        + " ".join(f"y{i}" for i in range(11)) + "] da",
    ])
    for i, output in enumerate(outputs.split() + ["carry"]):
        lines.append(f"Bq{i} {output} vn V=V(y{i})*V(vp,vn)")
    return "\n".join([*lines, ".ends eda4017_%p"])
