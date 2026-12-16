# Optional manifest-selected port inventories

This option connects a privately supplied inventory manifest to the existing
`1_export_packages.ipynb` workflow. It preserves the upstream lifetime,
material-efficiency, metal-supply and FORECAST geography controls. Check the
[workflow diagram and mode selection](../README.md#por-inventories-in-notebook-1)
before running a saved notebook. LCIA catalogue selection uses
`config.LCIA_ECOINVENT_VERSION`: the default is `"3.12"`, with `"3.11"` selectable.
`config.LCIA_SUPPLEMENTARY_METHODS` explicitly selects the eight RELICS metals
methods from the 3.11 catalogue. See [LCIA release](#lcia-release) for provenance.

The [inventory builder](../inventory_builder/README.md) creates the private
versioned inputs consumed by this option.

## Inputs and preparation

In notebook 1, step 3 selects how the port inventory is obtained. Steel runs skip this step.

- **shared** uses the existing workbook without building inventories.
- **build** reads the raw folder specified by `POR_PRIVATE_INPUTS` in
  `private_keys.py` or the environment. Choose a fresh `POR_INVENTORY_VERSION`
  such as `inv2026-12-16a`. Step 4 builds both allocation variants under
  `POR_OUTPUT_ROOT`, outside the repository. The default `POR_BUILD_REFERENCE`
  points to the clean November workbook in the private bundle. Set it to
  `None` only if the repository workbook has no rebuilt activities.
- **reuse** opens the same version without rebuilding. Keep the output root and
  version unchanged or set `POR_INPUT_MANIFEST` to an existing manifest path.
  Select `itom-rebuild-economic` or `itom-rebuild-energy` in `POR_INPUT_VARIANT`.

Run steps 3 and 4 again to change allocation. Both versioned modes use the
converter's CL and OCE workbooks unless you set `POR_SCENARIO_INPUTS` to a
dictionary with both paths. Pathways defaults to verified years within the
scope. Explicit `PACKAGE_YEARS_OVERRIDE` and Brightway years must be covered.

The native-steam reference records verified steam use by native background
activities and the years covered by that check. The builder copies it unchanged
from `inventories/reference_inputs/steam_native_reference.json` under the
private-input root into the build, and records its SHA-256 in the manifest.

With no explicit steam-reference override, preparation requires that
manifest-listed copy and verifies its hash. Older builds without it require
an explicit `POR_NATIVE_STEAM_REFERENCE`. Notebook 1 defaults to a short path
under `ROOT.parent / "por_runs"` for Windows checkpoint writes. The standalone
CLI defaults to `<manifest folder>/prepared/<variant>_<UTC timestamp>`.
Both require a fresh destination. Select years within the reference's `valid_run_years`.

For the December 2026 build, a local `inventories/steam_native_reference_2025_2050.json`
extends coverage to 2025. All four Dutch buyers' heat inputs matched the archived
CL and OCE 2025 matrices exactly. The extension records the original reference
checksum and is rejected if that reference changes. Keep the extension private.
Without this file, set `POR_NATIVE_STEAM_REFERENCE = None` to use only the
years verified in the build itself.

The manifest selects the merged workbook and YAML and records their SHA-256
hashes. Steam and capture sidecars must also be checksummed. Preparation reads
sources unchanged; it never fills missing quantities, changes the outside-steam
route or overwrites a prior run. `PreparedInputs.verify()` detects changed
frozen files, and `require_years()` checks coverage. The FORECAST descriptor and
module order stay as selected in the notebook. `POR_ENABLE_CAPTURE=False`
remains the capture-off control. Preparation does not build databases.

The same three-setting preparation is available without importing Brightway:

```sh
python -m lca_transience.cases.por.por_inventory_inputs \
  --manifest /path/to/private_outputs/inv2030-01-01/manifest.json \
  --variant itom-rebuild-economic \
  --scenario-cl /path/to/CL.xlsx \
  --scenario-oce /path/to/OCE.xlsx
```

Paths and the version/date above are examples. Optional CLI overrides are
`--native-steam-reference` and `--output-dir`. Keep all private inputs and
outputs outside the public source contribution. Generated descriptors use
relative resource paths; source paths stay in private provenance.

## Transformation order

1. Native premise updates and the selected upstream metal policy.
2. Supplier linking, including the exact inventory-basis steam buyer list.
3. Carbon-origin adaptation for the linked inventory.
4. Optional flue-gas capture, using the declared sidecar and activity volumes.
5. Existing optional lifetime/material-efficiency transforms, then export guards.

The rebuilt FT-naphtha cracker mode has explicitly non-fossil flue CO2; other
rebuilt crackers are explicitly fossil. Biomass already labelled non-fossil is
retained. Existing supplier-share tracing handles HFO and syngas pools. Uptake
is not added or removed by origin relabelling or capture.

Steam uses the inventory's declared physical feed basis. Capture steam enters
buyer demand before calculating outside supply:
`outside = max(buyer_demand + capture_steam - own_production, 0)`.
Exactly one declared outside supplier remains, including at zero share.
Capture-on years and eligible flows follow the existing reviewed rules and
private sidecar. Total CO2 and its fossil/non-fossil proportions are checked.

## Publication boundary and verification

Keep source ITOM workbooks, inventory coefficients, manifests/sidecars, native
reference evidence, prepared inputs, run IDs, matrices, inventory stores,
packages, credentials and real-data regression tests private. The research
runner and historical analyses under `local_workflows/` and `results/` are not
part of this optional runtime release. Runtime reports are private outputs;
selected scientific results require a separate publication decision.

The public tests use invented activities, amounts and temporary directories.
They cover annualisation, physical recipe modes, carbon origins, capture
conservation, steam demand and zero shares, immutable snapshots, unchanged
sources and native-store persistence. They require no real inventories or
credential values. Run them in a disposable Brightway data directory if an
installed premise import initialises Brightway metadata. Never execute the
export notebook against a main project merely to test source changes.

## LCIA release

`config.LCIA_ECOINVENT_VERSION` selects the main factor catalogue (default
`"3.12"`; `"3.11"` remains selectable), independently of the inventory release.
`config.LCIA_SUPPLEMENTARY_METHODS` maps exact supplementary method names to
their catalogue. Its default is the eight RELICS extraction methods for Copper,
Lithium, Nickel, Cobalt, Iridium, Dysprosium, Palladium and Titanium, from 3.11.
All other selected methods use the main catalogue. Units come from each method's
declared catalogue. A method missing from its declared source raises an error;
there is no name-based substitution or fallback to another release.

Notebook 2 passes the main version explicitly to Pathways, then binds the
selection with `lcia_catalogue.configure_pathways(p)`. Native characterisation
uses the selected JSON entries in memory; installed files and factor values are
unchanged. Mixed native calculations require `multiprocessing=False` and
`postprocess_multiprocessing=False`; unsupported parallel calls fail explicitly.
The catalogue loader is restored when the calculation ends, including on errors.

Run metadata and the notebook `.lcia.json` sidecar record the main release,
supplementary method declarations, both catalogue paths and SHA-256 hashes,
a combined selection fingerprint, and the selected method-to-catalogue mapping.
The research runner and independent matrix reader use the same recorded
selection. Old records without a supplementary declaration keep their original
single catalogue. Conflicting declarations or changed hashes fail validation.
Cached factors cannot be reused across different selections. No saved result
is relabelled. An explicit empty supplementary mapping selects no extra methods.
