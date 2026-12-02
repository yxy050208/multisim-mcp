"""Electrical and serialization contracts shared by CI and licensed-host runs."""

from dataclasses import replace
import unittest
from unittest.mock import Mock

from multisim_mcp.eda_backend import BackendCompatibilityRequest, SimulationRequest
from multisim_mcp.eda_core import CircuitComponent, CircuitDesign, CircuitModule
from multisim_mcp.eda_service import EdaApplicationService
from multisim_mcp.multisim_backend import MultisimBackend
from multisim_mcp.ngspice_backend import NgspiceBackend
from multisim_mcp.spice_adapter import circuit_design_to_spice


def ladder() -> CircuitDesign:
    # Two independent 17-section ladders. Local middle nets and R1/R2 recur in every section.
    c = CircuitComponent
    cell = CircuitModule("cell", ("a", "b"), (
        c("R1", "R", ("a", "middle"), value="1k"),
        c("R2", "R", ("middle", "b"), value="1k"),
    ))
    pins = tuple(f"p{i}" for i in range(18))
    bank = CircuitModule("bank", pins, tuple(
        c(f"X{i}", "X", pins[i:i + 2], model="cell") for i in range(17)
    ))
    nodes = ("vin", *(f"n{i}" for i in range(1, 34)), "0")
    return CircuitDesign(
        "ladder", "Nested resistor ladder", schema_version=2, modules=(bank, cell),
        components=(c("V1", "V", ("vin", "0"), value="10"),
                    c("XA", "X", nodes[:18], model="bank"),
                    c("XB", "X", nodes[17:], model="BANK")),
    )


class HierarchicalDesignTest(unittest.TestCase):
    def test_nested_scopes_preserve_pin_order_and_shared_deck(self):
        design = ladder()
        self.assertEqual(CircuitDesign.from_dict(design.to_dict()), design)
        deck = circuit_design_to_spice(design)
        self.assertEqual(deck.casefold().count(".subckt"), 2)
        self.assertIn("XA vin n1 n2", deck)
        self.assertIn("XB n17 n18", deck)
        simulate = Mock(return_value={"success": True})
        ms = MultisimBackend(Mock(), simulate)
        service = EdaApplicationService([NgspiceBackend(), ms])
        for name in ("multisim", "ngspice"):
            self.assertEqual(service.validate_design(name, design), ())
        service.simulate("multisim", SimulationRequest(design, "op"))
        self.assertEqual(simulate.call_args.args, (deck, "op"))

    def test_flattened_references_survive_multisim_number_normalization(self):
        from multisim_mcp.schematic_builder import parse_netlist
        parsed = parse_netlist(circuit_design_to_spice(ladder()))
        self.assertEqual(parsed.unsupported, [])
        flattened = [c.refdes for c in parsed.components]
        self.assertEqual(len(set(flattened)), 69)
        for instance in ("XA", "XB"):
            members = [ref for ref, group in parsed.instance_by_refdes.items() if group == instance]
            self.assertEqual(len(members), 34)
            self.assertTrue(set(members).issubset(flattened))
        self.assertNotIn("V1", parsed.instance_by_refdes)
        for name in flattened:
            self.assertNotRegex(name, r"[A-Za-z]0[0-9]+$")

    def test_reject_unresolved_references_bad_arity_and_cycles(self):
        design = ladder()
        x = design.components[-1]
        for changes, message in (({"model": "absent"}, "undefined"), ({"nodes": ("0",)}, "port count")):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, message):
                replace(design, components=(replace(x, **changes),))
        bank, cell = design.modules
        cyclic = replace(cell, components=(CircuitComponent("Xback", "X", bank.ports, model="bank"),))
        with self.assertRaisesRegex(ValueError, "recursive"):
            replace(design, modules=(bank, cyclic))
        with self.assertRaisesRegex(ValueError, "duplicate module ports"):
            replace(cell, ports=("a", "A"))
        with self.assertRaisesRegex(ValueError, "schema_version"):
            replace(design, schema_version=1)

    def test_public_simulation_rejects_a_different_installed_multisim(self):
        from unittest.mock import patch
        from multisim_mcp import server
        with patch.object(server, "client") as client, patch.object(server, "_run_spice_netlist_impl") as run:
            client.connect.return_value = {"version": "Multisim 14.0"}
            with self.assertRaisesRegex(ValueError, "installed Multisim version"):
                server.run_spice_netlist(ladder().to_dict(), "op", engine_version="14.3")
            run.assert_not_called()

    def test_real_profiles_do_not_borrow_version_evidence(self):
        service = EdaApplicationService([NgspiceBackend(), MultisimBackend(Mock(), Mock())])
        def select(**kwargs):
            return tuple(c.backend_id for c in service.compatible_backends(BackendCompatibilityRequest(**kwargs)))
        self.assertEqual(select(operation="simulate", design_schema_version=2), ("multisim", "ngspice"))
        self.assertEqual(select(required_platform="linux", required_features=("batch",)), ("ngspice",))
        self.assertEqual(select(backend_id="multisim", engine_version="14.0", operation="simulate"), ("multisim",))
        self.assertEqual(select(backend_id="multisim", engine_version="14.0", operation="schematic"), ())
        self.assertEqual(select(backend_id="multisim", engine_version="14.3.1", operation="simulate"), ())


if __name__ == "__main__":
    unittest.main()
