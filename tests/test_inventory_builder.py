"""Synthetic reference-input checks; never import the private-data builder CLI."""
import ast
from pathlib import Path
import tempfile
import unittest

import yaml


class ReferenceSteamTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.reference = Path(self.tmp.name) / "reference.yaml"
        source = Path(__file__).resolve().parents[1] / "inventory_builder/export_blocks.py"
        function = next(node for node in ast.walk(ast.parse(source.read_text()))
                        if isinstance(node, ast.FunctionDef) and node.name == "reference_steam_amount")
        namespace = {"Path": Path, "opt": {"--yaml": str(self.reference)},
                     "STEAM_A": ("reference steam supplier", "NL", "reference heat")}
        exec(compile(ast.Module(body=[function], type_ignores=[]), str(source), "exec"), namespace)
        self.read_amount = namespace["reference_steam_amount"]

    def write(self, amount, *, duplicate=False):
        entry = {"name": "reference steam supplier", "reference product": "reference heat", "amount": amount}
        market = {"name": "synthetic buyer", "reference product": "synthetic product",
                  "add": [entry, entry] if duplicate else [entry]}
        self.reference.write_text(yaml.safe_dump({"markets": [market]}))

    def test_coefficient_follows_selected_private_reference(self):
        self.write(3.25)
        self.assertEqual(self.read_amount("synthetic buyer", "synthetic product"), 3.25)
        self.write(1.75)
        self.assertEqual(self.read_amount("synthetic buyer", "synthetic product"), 1.75)

    def test_missing_duplicate_and_invalid_amounts_fail(self):
        self.write(3.25)
        with self.assertRaisesRegex(ValueError, "Expected one reference steam input"):
            self.read_amount("missing buyer", "synthetic product")
        self.write(3.25, duplicate=True)
        with self.assertRaisesRegex(ValueError, "Expected one reference steam input"):
            self.read_amount("synthetic buyer", "synthetic product")
        for amount in (-1, True, None, "3.25", float("nan"), float("inf")):
            with self.subTest(amount=amount):
                self.write(amount)
                with self.assertRaisesRegex(ValueError, "Invalid reference steam amount"):
                    self.read_amount("synthetic buyer", "synthetic product")


if __name__ == "__main__":
    unittest.main()
