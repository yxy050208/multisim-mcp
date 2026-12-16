"""Power, timing and frozen-code gates for rail-sar-v3."""
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from multisim_mcp import opamp_substitution, power_reliability as power
from multisim_mcp.rail_sar_metrics import Trace


EXAMPLE = Path(__file__).resolve().parents[2]/"examples/rail-sar-v3.json"


def startup(config):
    # Piecewise linear 0 -> 3.3 V in 100 us. Set the capacitor current so
    # trapezoidal integration over these sparse test knots conserves charge.
    slope = config["cout_uf"]*3.3/100
    return [[0, 0, 0, 0, 0], [1, 0, 0, 0, 0],
            [51, 2.46, 1.65, .0055+2*slope, -.2],
            [101, 4.9978, 3.3, .011, -.011], [2000, 4.9978, 3.3, .011, -.011]]


def running():
    rows = []
    for t in (0, 2, 2.01, 2.25, 9, 10.02, 10.04, 10.27, 30):
        active = 2 < t <= 10.02
        current = .11 if active else .01
        rows.append([t, 3.3, 2, 2, .01 if active else 3.3, .1 if active else 0,
                     3 if active else 0, 0, 5-.2*current, current, -current])
    return Trace(rows)


class PowerTests(unittest.TestCase):
    def setUp(self):
        self.project = json.loads(EXAMPLE.read_bytes())
        self.config = dict(self.project, source_v=5.)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)/"out"
        guard = patch.dict(os.environ, MULTISIM_MCP_ARTIFACT_EXPORT_DIR=tmp.name)
        guard.start()
        self.addCleanup(guard.stop)

    def test_charge_sign_ramp_and_time_origin(self):
        rows = startup(self.config)
        metrics = power.startup_metrics(self.config, rows)
        self.assertAlmostEqual(metrics["inrush_ma"], 200)
        self.assertAlmostEqual(metrics["charge_uc"], 15.51)
        self.assertAlmostEqual(metrics["ready_us"], 100)
        rows[2][4] *= -1
        with self.assertRaisesRegex(power.Unverified, "wrong_startup_source"):
            power.startup_metrics(self.config, rows)
        rows = startup(self.config)
        rows[2][3] = 0
        with self.assertRaisesRegex(power.Unverified, "charge_balance"):
            power.startup_metrics(self.config, rows)

    def test_full_cycle_energy_and_headroom(self):
        wave = running()
        row = power.stress(self.config, wave)
        self.assertAlmostEqual(row["headroom_mv"], 1408)
        self.assertAlmostEqual(row["plateau_nj"], 7.77)
        self.assertAlmostEqual(row["drain_nj"], 8.025)
        self.assertAlmostEqual(row["fet_mw"], 8.025/37.5)
        self.assertAlmostEqual(row["fet_tj_c"], 60+8.025/37.5*.255)
        self.assertAlmostEqual(row["ldo_tj_c"], 60+(.11*(4.978-3.3)+.0001*4.978)*228.4)
        wave.rows[0][8] = 4.9
        with self.assertRaisesRegex(power.Unverified, "running_source"):
            power.stress(self.config, wave)

    def test_frozen_input_and_bounded_choices(self):
        power.validate(self.project)
        for key, value in (("supply_v", [5.2, 4.9]), ("source_ohm", True), ("extra", True),
                           ("supply_v", [3.9, float("nan")]), ("ramp_options_us", [100]),
                           ("cout_options_uf", [0]), ("ambient_c", 105), ("ramp_us", "1u")):
            with self.assertRaises(ValueError):
                power.validate(dict(self.project, power=dict(self.project["power"], **{key: value})))
        with self.assertRaises(ValueError):
            power.validate(dict(self.project, regulator="TLV75533PDBVR"))
        self.project["calibration"].pop("correction")
        with self.assertRaises(ValueError):
            power.validate(self.project)

    def verify(self, *, drift=False, hot=False, fail=False):
        def start(config, *args, fine=False):
            if fail:
                raise power.Unverified("timeout")
            peak = 400 if config["cout_uf"] > 1 else 200
            if fine and drift:
                peak += 50
            return dict(ramp_us=config["power"]["ramp_us"], cout_uf=config["cout_uf"],
                        starts=[dict(inrush_ma=peak)], ready_us=config["power"]["ramp_us"],
                        inrush_ma=peak, failed=["inrush_ma"] if peak > 300 else [])

        def loaded(row, config, *args, fine=False):
            row["corners"] = []
            if hot:
                row["failed"].append("ldo_tj_c")
        with patch.object(power.rail.ti, "solver", return_value=("mock", "47")), \
                patch.object(power, "_start", start), patch.object(power, "_loaded", loaded):
            return opamp_substitution.verify(self.project, str(self.out))

    def test_search_locks_all_values_except_power_choices(self):
        initial = deepcopy(self.project)
        result = self.verify()
        self.assertTrue(result["success"])
        self.assertEqual(initial, self.project)
        self.assertEqual(result["selected"]["ramp_us"], 100)
        self.assertEqual(result["selected"]["cout_uf"], 1)
        self.assertFalse(result["purchase_approved"])
        copy = json.loads(Path(result["project"]).read_bytes())
        self.assertEqual(copy["calibration"], initial["calibration"])
        self.assertEqual(copy["power"]["ramp_options_us"], [])
        self.assertEqual(copy["power"]["cout_options_uf"], [])
        power.validate(copy)
        with self.assertRaises(FileExistsError):
            self.verify()

    def test_drift_prevents_export(self):
        self.assertEqual(self.verify(drift=True)["reason"], "replay_disagreement")
        self.assertFalse((self.out/"verified-project.json").exists())

    def test_overheating_is_rejected(self):
        self.assertEqual(self.verify(hot=True)["verdict"], "rejected")
        self.assertFalse((self.out/"verified-project.json").exists())

    def test_timeout_is_unverified(self):
        self.assertEqual(self.verify(fail=True)["verdict"], "unverified")
        self.assertFalse((self.out/"verified-project.json").exists())

    def test_each_supply_corner_can_veto(self):
        def qualify(config, run):
            stress = dict(peak_ldo_ma=110, ldo_tj_c=111 if config["source_v"] > 5 else 90,
                          fet_tj_c=61, headroom_mv=99 if config["source_v"] < 5 else 200)
            return dict(failed=[], points=[dict(runs={"low": dict(power=stress)})])
        row = dict(failed=[])
        with patch.object(power.cal, "qualify", qualify):
            power._loaded(row, self.project, None, None, None, None)
        self.assertEqual(row["failed"], ["headroom_mv", "ldo_tj_c"])

    @unittest.skipUnless(all(os.getenv("MULTISIM_MCP_"+key) for key in
                             ("POWER_MODELS", "TI_MODELS", "NGSPICE")), "optional pinned TI models + ngspice")
    def test_real_startup_and_loaded_rail(self):
        limit = time.monotonic()+120
        exe, _ = power.rail.ti.solver(limit, None)
        roots = (os.environ["MULTISIM_MCP_POWER_MODELS"], os.environ["MULTISIM_MCP_TI_MODELS"])
        model = power.solver.library(self.project["regulator"], roots[0])
        config = dict(self.config, source_v=4.75, cout_uf=1)
        for cap, above in ((4.7, True), (1, False)):
            check = dict(config, cout_uf=cap)
            rows = power.solver.startup(exe, limit, check, model)
            self.assertEqual(power.startup_metrics(check, rows)["inrush_ma"] > 300, above)
        with tempfile.TemporaryFile(mode="w+t") as stream:
            result, = power.rail.evaluate(config, exe, limit, roots, stream)
        self.assertFalse(result["failed"])
        for sample in result["runs"].values():
            self.assertGreater(sample["power"]["headroom_mv"], 1000)
            self.assertLess(sample["power"]["ldo_tj_c"], 110)
