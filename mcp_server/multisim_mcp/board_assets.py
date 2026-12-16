"""Reviewed source files needed to reproduce each routed board from an installed package."""
from shutil import copyfile


LIBRARIES = ("circuit-symbols.kicad_sym", "sym-lib-table", "fp-lib-table")
REGISTER_RUNNERS = ("verify_board.py", "simulate.py", "models.sv", "tb.sv")
REGISTER_DESIGNS = ("shift-register-bus.json", "shift-register-bus-16.json")


def project_files(stem, footprints):
    return (*LIBRARIES, *(stem + ext for ext in (".kicad_pro", ".kicad_sch", ".kicad_pcb")),
            *("circuit-footprints.pretty/" + name + ".kicad_mod" for name in footprints))


BRIDGE_FILES = project_files("bridge_sar", ("Chip_0805", "D0014A", "SOIC8_SN", "Host_1x08_P2.54", "Gauge_1x02_P2.54"))
DUAL_FILES = project_files("dual_sar", ("Chip_0805", "D0008A", "SOIC8_SN", "Host_1x08_P2.54", "Analog_1x02_P2.54"))
SIMULTANEOUS_FILES = project_files("simultaneous_sar", ("Chip_0805", "D0008A", "RU20", "Host_1x08_P2.54", "Analog_1x02_P2.54"))
PROTECTED_FILES = (*SIMULTANEOUS_FILES, *("circuit-footprints.pretty/" + name + ".kicad_mod"
                   for name in ("DBZ0003A", "DBV0005A", "Selector_1x03_P2.54")))
REGISTER_FILES = {
    8: project_files("registers", ("Chip_0805", "DB0016A", "DW0016A", "Host_1x09_P2.54")),
    16: (*project_files("registers16", ("Chip_0805", "DB0016A", "DW0016A", "Host_1x10_P2.54")),
         "registers16-1-WriteBank.kicad_sch", "registers16-2-ReadBank.kicad_sch"),
}


def copy_project(source, destination, files):
    destination.mkdir(parents=True)
    for name in files:
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        copyfile(source / name, target)


def packaged_references(examples):
    yield "plane_reference/rail-sar-robust.json", examples / "rail-sar-robust.json"
    yield "plane_reference/c5.json", examples / "plane-sar/c5/mesh.json"
    yield "plane_reference/c6.json", examples / "plane-sar/c6/mesh.json"
    yield "plane_reference/c7.json", examples / "plane-sar/c7/mesh.json"
    yield "plane_reference/c8.json", examples / "plane-sar/c8/mesh.json"
    yield "plane_reference/c9.json", examples / "plane-sar/c9/mesh.json"
    yield "plane_reference/c10.json", examples / "plane-sar/c10/mesh.json"
    yield "plane_reference/c11.json", examples / "plane-sar/c11/mesh.json"
    yield "plane_reference/c4.json", examples / "plane-sar/c4/mesh.json"
    yield "plane_reference/c3.json", examples / "plane-sar/c3.json"
    for bundle, folder, files in (("dual_reference", "dual-acquisition", DUAL_FILES),
                                  ("simultaneous_reference", "simultaneous-acquisition", SIMULTANEOUS_FILES),
                                  ("simultaneous_reference/protected", "simultaneous-acquisition/protected", PROTECTED_FILES)):
        yield bundle + "/design.json", examples / folder / "design.json"
        for name in files:
            yield bundle + "/project/" + name, examples / folder / "project" / name
    yield "board_reference/design.json", examples / "sensor-bridge/design.json"
    for name in BRIDGE_FILES:
        yield "board_reference/project/" + name, examples / "sensor-bridge/sar-board/project" / name
    for name in REGISTER_DESIGNS:
        yield "register_reference/" + name, examples / "kicad" / name
    projects = sorted(set(REGISTER_FILES[8]) | set(REGISTER_FILES[16]))
    for name in (*REGISTER_RUNNERS, *("project/" + file for file in projects)):
        yield "register_reference/shift-register-board/" + name, examples / "kicad/shift-register-board" / name
