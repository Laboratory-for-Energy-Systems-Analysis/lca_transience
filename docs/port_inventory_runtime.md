# Optional manifest-selected port inventories

This option connects a privately supplied inventory manifest to the existing
`1_export_packages.ipynb` workflow. It preserves the upstream lifetime,
material-efficiency, metal-supply and FORECAST geography controls. The option
is disabled by default. LCIA catalogue selection uses
`config.LCIA_ECOINVENT_VERSION`: the default is `"3.12"`, with `"3.11"` selectable.
`config.LCIA_SUPPLEMENTARY_METHODS` explicitly selects the eight RELICS metals
methods from the 3.11 catalogue. See [LCIA release](#lcia-release) for provenance.

The [inventory builder](../inventory_builder/README.md) creates the private
versioned inputs consumed by this option.

## Inputs and preparation

Supply the manifest path, an exact variant name, the CL/OCE source workbooks,
and a fresh private output directory. No Workspace layout, username, operating
system cache directory or latest inventory is inferred. Steam variants also
require the explicitly selected native-steam reference and its verified years.
Do not include these private files in a source-code contribution.

The manifest selects the merged workbook and YAML and records their SHA-256
hashes. Sidecars named `steam_market_<variant>.json` and
`ccs_flue_gas_<variant>.json` must also be checksummed. The prep function uses
the supplied files as found. It never edits a source workbook, fills a missing
quantity, changes the declared outside-steam route or replaces an existing run.

In the export notebook set `POR_INPUT_MANIFEST`, `POR_INPUT_VARIANT`,
`POR_SCENARIO_INPUTS` (`CL` and `OCE` paths), `POR_NATIVE_STEAM_REFERENCE` and
`POR_PREPARED_INPUTS_DIR`. All default to `None`. Select export years within
the reference's `valid_run_years`. Prepared inputs replace only the selected
port descriptor and workbook; the FORECAST descriptor and module order stay
as defined by the notebook. `POR_ENABLE_CAPTURE=False` is the explicit
capture-off control. No new build or database export runs during preparation.

The same preparation is available without importing Brightway:

```sh
python -m lca_transience.cases.por.por_inventory_inputs \
  --manifest private_inputs/manifest.json \
  --variant example \
  --scenario-cl private_inputs/CL.xlsx \
  --scenario-oce private_inputs/OCE.xlsx \
  --native-steam-reference private_inputs/native_steam_reference.json \
  --output-dir prepared_port_inputs/example
```

The paths and variant in this example are placeholders. Existing output
directories are rejected. `PreparedInputs.verify()` detects modified frozen
files; `require_years()` rejects years without verified input coverage.
Generated descriptors use resource paths relative to the new directory.
Source locations are retained only in private generated provenance.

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
