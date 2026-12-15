# Inventory builder (Port of Rotterdam, stage-based ITOM inventories)

These scripts build the model inputs for the Port of Rotterdam case from **private input files**: the inventory workbooks of the rebuilt ITOM technologies, the YAML mapping and the companion files used by the [optional port runtime](../docs/port_inventory_runtime.md).

The scripts contain no data. All numbers come from the private inputs, which are derived from unpublished ITOM data and licensed ecoinvent data. **Do not commit the private inputs or the generated files.**

## Private inputs
Set `POR_PRIVATE_INPUTS` to a folder with this layout (shared privately):

```
inventories/source/lca_additions.xlsx                      constants, dataset mapping, prices, heating values, waste streams,
                                                           cracker and capture settings (with sources and comments)
inventories/source/itom_scenario_factors/*.json            ITOM input/output factors per technology and mode
inventories/stage_workbooks/<data version>/*.xlsx          verified stage workbooks (compositions)
inventories/loop_results/loop_results_current.xlsx         solved stage-based recipes
```

The reference inventory workbook and YAML of the repository configuration are passed with `--ref` and `--yaml`.

## Use
```sh
export POR_PRIVATE_INPUTS=/path/to/private_inputs
python inventory_builder/make_model_inputs.py <inventory version> <private output root> \
  --ref /path/to/reference_inventory.xlsx --yaml /path/to/config_itom_por.yaml
```

Default variants: `itom-rebuild-economic` (default model) and `itom-rebuild-energy` (allocation sensitivity).

Run this command from the repository root. Choose a fresh output root outside
the repository. Existing inventory-version folders are never overwritten.
All generated workbooks, factors, manifests and checks stay private.

## Outputs (per variant, in `<output root>/<inventory version>/`)
- `lci_<variant>_merged.xlsx`: reference workbook plus the rebuilt blocks (private).
- `config_<variant>.yaml`: YAML mapping with the rebuilt blocks, port markets and syngas pool.
- `steam_market_<variant>.json`, `ccs_flue_gas_<variant>.json`: companion files for the port steam market and flue-gas capture.
- `export_check_<variant>.csv`, `yaml_changes_<variant>.txt`, `ref_extension_<variant>.csv`: checks.
- `manifest.json`: versions and SHA-256 hashes of all inputs and outputs; input to `lca_transience/cases/por/por_inventory_inputs.py`.

`combine_sets.py` merges the two allocation sets of one version into one workbook for the shared drive.

## Scripts
| Script | Role |
|---|---|
| `make_model_inputs.py` | Builds one versioned model-input folder with its variants and manifest. |
| `export_blocks.py` | Builds the inventory blocks, port markets, syngas pool and YAML changes from the private inputs. |
| `mapping.py` | Reads datasets, constants and settings from the Excel of LCA additions. |
| `alloc_data.py` | Reads heating values and prices for energy and economic allocation. |
| `combine_sets.py` | Combines the energy and economic sets for the shared drive. |

Requirements: Python 3.9+, `openpyxl`, `pyyaml`.
