"""Project-local IC land patterns, dimensioned in mm from the package drawings."""

from dataclasses import dataclass
from pathlib import Path
import re


@dataclass(frozen=True)
class LandPattern:
    name: str
    pitch: float
    row_spacing: float
    pad_length: float
    pad_width: float
    body_width: float
    body_length: float
    pin_count: int = 16
    roundrect_ratio: float = 0.2

    def pads(self):
        per_side = self.pin_count // 2
        for number in range(1, self.pin_count + 1):
            left = number <= per_side
            row = number - 1 if left else self.pin_count - number
            yield str(number), ((-1 if left else 1) * self.row_spacing / 2,
                                round((row - (per_side - 1) / 2) * self.pitch, 4))

    def render(self):
        def rect(x, y, layer, width):
            return (f'(fp_rect (start {-x:g} {-y:g}) (end {x:g} {y:g})'
                    f' (stroke (width {width}) (type default)) (fill none) (layer "{layer}"))')

        bx, by = self.body_width / 2, self.body_length / 2
        text_y = max(by, (self.pin_count // 2 - 1) * self.pitch / 2 + self.pad_width / 2) + 1.5
        lines = [f'(footprint "{self.name}" (version 20240108) (generator multisim_mcp) (layer "F.Cu") (attr smd)',
                 f'(fp_text reference "REF**" (at 0 {-text_y:g}) (layer "F.SilkS") (effects (font (size 1 1) (thickness 0.15))))',
                 f'(fp_text value "{self.name}" (at 0 {text_y:g}) (layer "F.Fab") (effects (font (size 1 1) (thickness 0.15))))',
                 rect(bx, by, "F.Fab", 0.1),
                 rect((self.row_spacing + self.pad_length) / 2 + 0.25, text_y - 1.25, "F.CrtYd", 0.05)]
        for y in (-by, by):
            lines.append(f'(fp_line (start {-bx + 0.3:g} {y:g}) (end {bx - 0.3:g} {y:g})'
                         ' (stroke (width 0.12) (type default)) (layer "F.SilkS"))')
        lines.append(f'(fp_circle (center {-bx+0.5:g} {-by+0.4:g})'
                     f' (end {-bx+0.62:g} {-by+0.4:g})'
                     ' (stroke (width 0.12) (type default)) (fill solid) (layer "F.SilkS"))')
        for number, (x, y) in self.pads():
            lines.append(f'(pad "{number}" smd roundrect (at {x:g} {y:g}) (size {self.pad_length} {self.pad_width})'
                         f' (layers "F.Cu" "F.Paste" "F.Mask") (roundrect_rratio {self.roundrect_ratio:g}))')
        return "\n".join([*lines, ")", ""])

    def verify_resaved(self, path: Path):
        # Read the KiCad CLI's canonical footprint, including every pad and its layers.
        records = re.split(r'\(pad\s+', path.read_text(encoding="utf-8"))[1:]
        received = {}
        for record in records:
            pin = re.match(r'"(\d+)"\s+smd\s+roundrect\b', record)
            at = re.search(r'\(at\s+([-\d.]+)\s+([-\d.]+)\)', record)
            size = re.search(r'\(size\s+([\d.]+)\s+([\d.]+)\)', record)
            layers = re.search(r'\(layers\s+([^)]+)\)', record)
            if not (pin and at and size and layers) or pin[1] in received:
                raise ValueError(f"{self.name}: invalid native SMD pad")
            if set(re.findall(r'"([^"]+)"', layers[1])) != {"F.Cu", "F.Mask", "F.Paste"}:
                raise ValueError(f"{self.name}: unexpected pad layers")
            received[pin[1]] = tuple(map(float, (*at.groups(), *size.groups())))
        expected = {n: (*xy, self.pad_length, self.pad_width) for n, xy in self.pads()}
        if received != expected:
            raise ValueError(f"{self.name}: native pad numbers, positions or dimensions differ")
        return len(received)


# TI DW0016A and DB0016A, "Example Board Layout" in the respective datasheets.
PATTERNS = {
    # ADI RU-20 (MO-153-AC), IPC gull-wing lands for the 4.4 x 6.5 mm TSSOP.
    "RU20": LandPattern("RU20", .65, 5.725, 1.475, .40, 4.4, 6.5, 20, .25),
    "DW0016A": LandPattern("DW0016A", 1.27, 9.3, 2.0, 0.6, 7.5, 10.3),
    "DB0016A": LandPattern("DB0016A", 0.65, 7.0, 1.85, 0.45, 5.3, 6.2),
    # TI drawing D0014A and Microchip drawing C04-2057-SN, respectively.
    "D0014A": LandPattern("D0014A", 1.27, 5.4, 1.55, 0.60, 3.9, 8.65, 14, 0.05 / 0.60),
    "D0008A": LandPattern("D0008A", 1.27, 5.4, 1.55, 0.60, 3.9, 4.9, 8, 0.05 / 0.60),
    "SOIC8_SN": LandPattern("SOIC8_SN", 1.27, 5.4, 1.55, 0.60, 3.9, 4.9, 8),
}
