"""Synthetic reference-input checks; never import the private-data builder CLI."""
import ast
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]


def builder_function(filename, name):
    """Load a pure helper without opening the builder's private workbooks."""
    source = ROOT / "inventory_builder" / filename
    function = next(node for node in ast.parse(source.read_text()).body
                    if isinstance(node, ast.FunctionDef) and node.name == name)
    namespace = dict(ast=ast, os=os, Path=Path, hashlib=hashlib, shutil=shutil)
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(source), "exec"), namespace)
    return namespace[name]


class PrivateInputLocationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name).resolve() / "repo"
        self.repo.mkdir()
        self.private = Path(self.tmp.name).resolve() / "private"
        (self.private / "inventories/source").mkdir(parents=True)
        (self.private / "inventories/source/lca_additions.xlsx").write_bytes(b"synthetic fixture")
        self.resolve = builder_function("mapping.py", "resolve_private_inputs")

    def test_environment_wins_without_parsing_private_keys(self):
        (self.repo / "private_keys.py").write_text("this is deliberately not valid Python !")
        self.assertEqual(self.resolve(self.repo, {"POR_PRIVATE_INPUTS": str(self.private)}), self.private)

    def test_only_literal_path_is_read_and_file_is_never_executed(self):
        marker = self.repo / "must-not-exist"
        (self.repo / "private_keys.py").write_text(
            f"from pathlib import Path\nPath({str(marker)!r}).touch()\n"
            "KEY_PREMISE = unavailable_function()\n"
            f"POR_PRIVATE_INPUTS: str = {str(self.private)!r}\n")
        self.assertEqual(self.resolve(self.repo, {}), self.private)
        self.assertFalse(marker.exists())

    def test_relative_literal_is_relative_to_repository(self):
        (self.repo / "private_keys.py").write_text("POR_PRIVATE_INPUTS = '../private'\n")
        self.assertEqual(self.resolve(self.repo, {}), self.private)

    def test_invalid_literal_duplicate_and_shared_assignment_fail_clearly(self):
        for setting in ["POR_PRIVATE_INPUTS = Path('private')", "POR_PRIVATE_INPUTS = None",
                        "POR_PRIVATE_INPUTS = ''", "POR_PRIVATE_INPUTS = 'a'\nPOR_PRIVATE_INPUTS = 'b'",
                        "KEY_PREMISE = POR_PRIVATE_INPUTS = 'invented-sensitive-marker'", "not valid Python !"]:
            with self.subTest(setting=setting):
                (self.repo / "private_keys.py").write_text(setting)
                with self.assertRaises(ValueError) as raised:
                    self.resolve(self.repo, {})
                self.assertIn("POR_PRIVATE_INPUTS", str(raised.exception))
                self.assertNotIn("invented-sensitive-marker", str(raised.exception))

    def test_missing_location_and_invalid_explicit_location_do_not_guess(self):
        with self.assertRaisesRegex(ValueError, "Set POR_PRIVATE_INPUTS"):
            self.resolve(self.repo, {})
        adjacent = self.repo / "inventories/source/lca_additions.xlsx"
        adjacent.parent.mkdir(parents=True)
        adjacent.write_bytes(b"invented adjacent workbook")
        self.assertEqual(self.resolve(self.repo, {}), self.repo)
        with self.assertRaisesRegex(FileNotFoundError, "POR_PRIVATE_INPUTS"):
            self.resolve(self.repo, {"POR_PRIVATE_INPUTS": str(self.repo / "missing")})


class BuilderDefaultsTests(unittest.TestCase):
    def test_defaults_and_explicit_relative_overrides_are_absolute(self):
        resolve = builder_function("make_model_inputs.py", "reference_paths")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            for name in ["inventories/lci-itom_por.xlsx", "configuration_file/config_itom_por.yaml"]:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"invented reference")
            paths = resolve({}, root)
            self.assertEqual(paths["--ref"], str(root / "inventories/lci-itom_por.xlsx"))
            self.assertEqual(paths["--yaml"], str(root / "configuration_file/config_itom_por.yaml"))
            relative = os.path.relpath(root / "configuration_file/config_itom_por.yaml")
            self.assertEqual(resolve({"--yaml": relative}, root)["--yaml"], paths["--yaml"])

    def test_steam_copy_is_unchanged_and_never_reuses_a_directory(self):
        copy = builder_function("make_model_inputs.py", "copy_steam_reference")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "output"
            with self.assertRaisesRegex(FileNotFoundError, "Missing native-steam reference"):
                copy(root, output)
            self.assertFalse(output.exists())
            source = root / "inventories/reference_inputs/steam_native_reference.json"
            source.parent.mkdir(parents=True)
            source.write_bytes(b'{"valid_run_years": [2040]}\n')
            target = copy(root, output)
            self.assertEqual(source.read_bytes(), target.read_bytes())
            with self.assertRaises(FileExistsError):
                copy(root, output)
            self.assertEqual(source.read_bytes(), target.read_bytes())

    def test_cli_defaults_bundle_reference_and_record_actual_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory) / "repo"
            builder = repo / "inventory_builder"
            builder.mkdir(parents=True)
            shutil.copyfile(ROOT / "inventory_builder/make_model_inputs.py", builder / "make_model_inputs.py")
            # Use the real resolver with synthetic source files; do not load private mapping data.
            tree = ast.parse((ROOT / "inventory_builder/mapping.py").read_text())
            resolver = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                            and node.name == "resolve_private_inputs")
            (builder / "mapping.py").write_text("import ast, os\nfrom pathlib import Path\n" +
                ast.unparse(resolver) + "\nPRIVATE_ROOT = resolve_private_inputs()\n")
            private = Path(directory) / "private"
            files = {"inventories/source/lca_additions.xlsx": b"invented additions",
                     "inventories/reference_inputs/steam_native_reference.json": b'{"valid_run_years":[2040]}\n',
                     "inventories/loop_results/loop_results_current.xlsx": b"invented loop",
                     "inventories/loop_results/loop_results_greenfeed.xlsx": b"invented alternate loop"}
            for name, value in files.items():
                path = private / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(value)
            (repo / "private_keys.py").write_text(f"POR_PRIVATE_INPUTS = {str(private)!r}\nraise RuntimeError('must not execute')\n")
            for name in ["inventories/lci-itom_por.xlsx", "configuration_file/config_itom_por.yaml"]:
                path = repo / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"invented reference")
            (builder / "export_blocks.py").write_text(
                "import sys,json\nfrom pathlib import Path\n"
                "out=Path(sys.argv[3]);opts=dict(zip(sys.argv[4::2],sys.argv[5::2]))\n"
                "(out/('arguments_'+opts['--variant']+'.json')).write_text(json.dumps(opts))\n")
            environment = dict(os.environ)
            environment.pop("POR_PRIVATE_INPUTS", None)
            environment["PYTHONDONTWRITEBYTECODE"] = "1"
            result = subprocess.run([sys.executable, str(builder / "make_model_inputs.py"),
                                     "inv2030-01-01", str(Path(directory) / "outputs")],
                                    cwd=repo, env=environment, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            output = Path(directory) / "outputs/inv2030-01-01"
            manifest = json.loads((output / "manifest.json").read_text())
            self.assertEqual(manifest["native_steam_reference"], "steam_native_reference.json")
            native = output / manifest["native_steam_reference"]
            self.assertEqual(native.read_bytes(), files["inventories/reference_inputs/steam_native_reference.json"])
            self.assertEqual(manifest["checksums"][native.name], hashlib.sha256(native.read_bytes()).hexdigest())
            for option, source_key, hash_key in [("--ref", "reference_workbook", "reference_workbook_sha256"),
                                                  ("--yaml", "reference_yaml", "reference_yaml_sha256")]:
                source = Path(manifest["sources"][source_key])
                self.assertTrue(source.is_absolute())
                self.assertEqual(manifest[hash_key], hashlib.sha256(source.read_bytes()).hexdigest())
                for argument_file in output.glob("arguments_*.json"):
                    self.assertEqual(json.loads(argument_file.read_text())[option], str(source))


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
