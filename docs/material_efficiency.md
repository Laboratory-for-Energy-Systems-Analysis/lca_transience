# Material-efficient equipment design

This is an optional background-inventory sensitivity. It represents equipment
that provides the same service with less material. It does not establish that
a lighter design meets engineering requirements. Base exports do not attach
the adapter or change their names.

## Run it

In the settings cell of `1_export_packages.ipynb`, leave the new setting at:

```python
MATERIAL_EFFICIENCY_2050 = None
```

To request a 10% reduction in the reviewed equipment materials, set:

```python
MATERIAL_EFFICIENCY_2050 = 0.10
```

Rebuild the Brightway databases and/or Pathways package. The change is zero
through 2025, increases linearly to 2050, and stays constant afterwards.
For a 10% target, the reduction is 2% in 2030 and 6% in 2040. Each material's
configured cap applies before interpolation. The initial 20% caps are analyst
sensitivity bounds, not demonstrated engineering potentials.

The YAML's per-material `reduction_2050: null` uses the notebook's target.
To test different design assumptions, for example 10% less aluminium and 5%
less copper, keep the notebook at `0.10` and set the copper group's
`reduction_2050: 0.05`. The per-material cap still applies. `None` in the
notebook disables the adapter entirely, including these overrides; a numeric
zero also requests a no-op. Receipts record both the notebook default and
each material's requested/applied reduction. The name suffix describes the
notebook default, so use the receipt and YAML hash for the full specification.

Enabled exports receive `_material_efficiency_minus10pct_2050` in their names.
Select that printed package path in notebook 2, and in notebooks 3 and 4 if
using those analyses. Figures and saved results do not update automatically.
The main premise and Pathways calls remain visible in notebook 1. The adapter
runs after the native transformations, supplier linking, carbon corrections
and any selected lifetime sensitivity, before final validation and export.

## Initial coverage

The pilot changes **aluminium and copper** in the GLO activity
`wind turbine construction, 2MW, onshore`, with reference product
`wind turbine, 2MW, onshore` and output unit `unit`. The exact activity identity,
supplier names, products and units are in
`configuration_file/material_efficiency.yaml`.

The public YAML contains **matching rules and analyst assumptions only**.
It contains no absolute ecoinvent exchange amounts and no material-composition
shares calculated from them. The reduction fractions and caps express the
chosen sensitivity; they do not reproduce the source inventory's recipe.

When the adapter attaches, it reads the matching quantities from the user's
local licensed source inventory, before premise updates. The resulting local
reference anchors the checks on each updated scenario. A proportional change
to both an input and its end-of-life output cannot bypass this source check
merely because their balance still closes. The reference includes processing
quantities as well as material and waste flows.

The native source store is used without materialising the full database.
Legacy source lists and explicit `reference_database` arguments are also
supported. If no unadjusted local source is available, the adapter stops
rather than downloading, embedding or inventing a replacement. Pure
`plan_activity()` calls without `reference_totals` perform physical checks
only; the build/export workflow always supplies the local quantity reference.

Steel, plastics, foundations, assembly electricity, other equipment components,
transport, land occupation and all direct biosphere exchanges stay unchanged.
Steel scrap in this turbine combines materials, so it needs a separate review
before a steel-design sensitivity can be enabled. Other turbine sizes, regional
copies, photovoltaic structures and vehicles are not silently included. If the
pilot is absent from a scenario, the report identifies its rule as unmodified.

## Physical checks and their boundary

For each reviewed material, the adapter checks the following accounts before
and after the edit:

```text
Purchased material = manufacturing scrap + material incorporated in equipment
Material incorporated in equipment = embedded end-of-life material output
```

The second equality preserves the initial pilot inventory's complete post-use
material accounting. It is not a claim of 100% effective recycling. Scrap
suppliers and waste-treatment inventories determine the downstream burdens.

The retained material quantity is inferred from the reviewed recipe. It is not
an independent measurement of the redesigned turbine. Scaling the matched
inputs and outputs preserves this accounting identity; it does not validate
the proposed design's strength, electrical performance, price or lifetime.

The pilot accepts only reviewed dry, carbon-free material accounts. Where
exchange properties are present, nonzero carbon or water content stops the
transformation. Every unselected exchange remains unchanged, including all
direct water inputs/releases, carbon inputs/emissions, operating-energy and
reference-production exchanges. Therefore this adapter adds no direct carbon
or water imbalance to the reviewed process. Upstream water consumption and
carbon emissions can decrease because less material is purchased.

**This is not a whole-database elemental-balance certification.** Existing
inventories are allocated, partly aggregated and do not all disclose a full
physical balance. The adapter verifies the edited material accounts and
preserves other direct flows. Carbon-bearing plastics, wet materials, drying
or chemical conversions need explicit carbon/water ledgers and new reviewed
rules before they can be supported. Do not extend the zero-carbon/zero-water
assumption to them.

These checks use nominal exchange amounts. Rescaling retains supported
uncertainty distributions, but does not introduce correlations that would
force independently sampled input and waste flows to close in every draw.

The adapter stops on missing required flows, altered reviewed quantities,
wrong signs, unsupported suppliers/units, extra production outputs, conflicting
composition or failed balances. It does not invent a balancing exchange.
Kilogram-output equipment is excluded because retaining 1 kg of output while
removing its constituents would require a different model of the service unit.

## Combination with other CE options

Material efficiency changes the equipment **manufacturing recipe**. Lifetime
extension changes the **equipment input per unit of service**. With a 10%
material reduction and a 20% increase in lifetime service:

```text
Material requirement per service = 0.90 / 1.20 = 0.75 of the baseline
```

This is a 25% reduction for those eligible construction materials, assuming
unchanged service performance, utilisation and maintenance. It does not mean
that the full life-cycle footprint falls by 25%. Metal-recycling sensitivities
can additionally change the suppliers of the remaining metal input. Keep these
mechanisms separate when interpreting results, and do not also apply a second
lightweighting factor to downstream turbine purchases.

## Audit and extension

Each scenario writes CSV/JSON receipts under `export/material_efficiency/`.
They record requested and applied reductions, affected exchanges, material
accounts, unchanged direct carbon/water scope, unmodified rules, input hashes
and storage type. Pathways archives also include `material_efficiency.json`.
Repeated application of the same policy does not reduce the recipe again.
A changed policy or edited adapted inventory requires a fresh build.

Local reference files, detailed before/after audits and inventory checkpoints
under `export/material_efficiency/` contain licensed quantities. They are
excluded from Git and must not be treated as public documentation. Package
summaries contain configuration/reference hashes and counts, not those
quantity tables. The exported database or matrix package itself still
contains inventory data and is not made freely redistributable by this change.
Tests use explicitly fabricated quantities, unrelated to the ecoinvent recipe.

This separation reduces disclosure from the CE configuration. It does not
certify the licensing of every repository file or historical export. Consult
the applicable licence terms before sharing licensed data or derived inventories.
Ecoinvent's [EULA guidance](https://support.ecoinvent.org/eula) distinguishes
calculated results from licensed inventory data; converting a recipe to
percentages is not, by itself, a permission to publish it.

To add equipment, first inspect its actual manufacturing recipe. Identify
material purchases, processing services, manufacturing scrap and embedded
end-of-life flows separately. For component-based inventories, work on the
component manufacture rather than reducing an entire tower or battery purchase.
Document service equivalence and composition, use exact identities and units,
add the rule and a balance test, then inspect the applied audit in a rebuilt
scenario. The adapter changes source coefficients without overwriting the
original ecoinvent database or its inventories.
