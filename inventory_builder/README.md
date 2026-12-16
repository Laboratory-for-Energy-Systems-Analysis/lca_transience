# Port of Rotterdam inventory builder

The builder reads private inputs and combines the reference workbook with our
rebuilt activities into one merged workbook for the model. No input data or
generated inventories belong in this repository.

Use [notebook 1 steps 3 and 4](../docs/port_inventory_runtime.md) to build and
reuse inventories directly. The command-line alternative below requires a
clean reference workbook. Use `--ref` if the local workbook already contains
rebuilt activities.

## Command-line alternative

1. In the repository-root `private_keys.py`, add a **literal string**:

   ```python
   POR_PRIVATE_INPUTS = "/path/to/private_inputs"
   ```

   The builder reads only this assignment using Python's syntax tree; it does
   not execute the file or read credential values. An environment variable
   `POR_PRIVATE_INPUTS` takes precedence. Relative paths in `private_keys.py`
   are relative to the repository root. The old adjacent layout is accepted
   only if `inventories/source/lca_additions.xlsx` actually exists there.

2. From the repository root, run the builder. This is an example version/date;
   replace it and the output path with your own:

   ```sh
   python inventory_builder/make_model_inputs.py inv2030-01-01 /path/to/private_outputs
   ```

   `--ref` defaults to `inventories/lci-itom_por.xlsx`, the reference workbook;
   `--yaml` defaults to `configuration_file/config_itom_por.yaml`. Both are
   resolved to absolute paths before the child exporter starts. Explicit
   `--ref` and `--yaml` arguments override these defaults. Choose a fresh output
   root outside the repository; existing version folders are never overwritten.

3. In `1_export_packages.ipynb`, set only:

   ```python
   POR_INPUT_MODE = "reuse"
   POR_INPUT_MANIFEST = "/path/to/private_outputs/inv2030-01-01/manifest.json"
   POR_INPUT_VARIANT = "itom-rebuild-economic"
   POR_SCENARIO_INPUTS = {"CL": "/path/to/CL.xlsx", "OCE": "/path/to/OCE.xlsx"}
   ```

   Leave `POR_NATIVE_STEAM_REFERENCE` and `POR_PREPARED_INPUTS_DIR` as `None`
   unless you want explicit overrides. Preparation uses the checksummed steam
   reference in the build. Notebook 1 prepares a fresh folder under
   `ROOT.parent / "por_runs"` to keep Windows checkpoint paths short.

## Private input layout

```text
inventories/source/lca_additions.xlsx
inventories/source/itom_scenario_factors/*.json
inventories/stage_workbooks/<data version>/*.xlsx
inventories/loop_results/loop_results_current.xlsx
inventories/loop_results/loop_results_greenfeed.xlsx
inventories/reference_inputs/steam_native_reference.json
```

The native-steam reference records verified steam use by native background
activities and the years covered by that check. The builder copies it unchanged
into the version folder and records its SHA-256 so preparation can verify it.

The inputs contain unpublished ITOM and licensed ecoinvent information. Keep
`private_keys.py`, source workbooks, generated inventories, manifests and
results private; never stage or publish them.

## Outputs

The default variants are `itom-rebuild-economic` and `itom-rebuild-energy`.
Each version contains:

- `lci_<variant>_merged.xlsx`: reference workbook plus rebuilt activities.
- `lci_<variant>_standalone.xlsx`: rebuilt activities only.
- `config_<variant>.yaml`: the corresponding model mapping.
- `steam_market_<variant>.json` and `ccs_flue_gas_<variant>.json`: runtime inputs.
- `export_check_<variant>.csv`, `ref_extension_<variant>.csv` and
  `yaml_changes_<variant>.txt`: build checks.
- `steam_native_reference.json`: unchanged verification reference.
- `manifest.json`: selected files, actual reference paths and SHA-256 hashes.

See [port runtime](../docs/port_inventory_runtime.md) for preparation and LCIA.
`combine_sets.py` combines allocation sets into a shared-drive workbook.
Requirements: Python 3.9+, `openpyxl`, `pyyaml`.
