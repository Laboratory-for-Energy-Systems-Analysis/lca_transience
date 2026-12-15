# Additional carbon-accounting workflows

Notebook 1 also has a separate, enabled post-import adapter for scenario-specific
syngas methanol, MTO/MTA and ethylene oxide CO2 origins. It changes the **exported production inventories**, while the
additional analyses described below remain read-only. See
[MTO/MTA CO2-origin adapter](por_carbon_emissions.md) for its scope, carbon-balance
gaps, conservative unresolved-origin treatment and export reports.

These workflows help examine what happens to the carbon used in the PoR
production scenarios. They run after the existing package/LCA calculation and
produce their own tables, figures and review report. They do not edit the LCI
workbook, scenario CSV, premise mapping, supplier links, package matrices,
characterization factors or earlier results. There is no switch that applies
inventory corrections: preflight rejects `apply_inventory_corrections: true`.

The shared implementation is `lca_transience/analysis/carbon_accounting.py`. Inputs are connected in
`configuration_file/carbon_workflows.yaml`; the small, versioned assumption
tables must be supplied under `carbon_workflows/`. They may be absent from a checkout. No additional notebook is required.

## Start a run

1. Run the ordinary workflow in notebook 1. Its final optional carbon preflight
   reads the connected files and reports hashes; it does not run a database
   update. Set `RUN_ADDITIONAL_CARBON_PREFLIGHT = True` to use it.
2. In notebook 2, load/calculate the desired package as usual. The final
   **Optional physical carbon accounts** section uses the same live `p.scenarios`
   production volumes and respects `selected_variables`, including PBR exclusion.
3. Set `RUN_ADDITIONAL_CARBON_WORKFLOWS = True` in step 2 after verifying the tables. The default is off. It does not require the poster metals figures to succeed.
4. Read the coverage, volume-pairing and physical-balance tables before
   interpreting carbon origins or product stocks. Inspect `correction_review.md`.
5. Select the application and end-of-life profiles to preview in the visible
   plotting cell. All configured combinations are exported, even when only one
   combination is previewed.

Each run receives a unique directory under `results/carbon_accounting/`.
Previous runs and baseline outputs are not replaced. The manifest records
configuration, source hashes, interpretation and whether production came from a
live package or directly from ITOM. Hashes establish file identity, not scientific
validity. The runner checks that its input files were unchanged during the run.

For an input-only physical screening outside a notebook:

```python
from lca_transience.analysis.carbon_accounting import run_additional_carbon_workflows

run = run_additional_carbon_workflows(run_name="itom_physical_screening")
print(run["manifest"])
```

Without `pathways=p`, the outputs are explicitly ITOM-only physical accounts and
are not paired to calculated LCA impacts. The module uses pandas/numpy and
openpyxl/PyYAML already used in the repository; it does not import premise or
Brightway on import, install dependencies or patch a package. This keeps these
analyses independent of the premise 2.3.8 versus 2.5.x inventory-store interfaces.

## What is connected

| Input | Purpose | Default interpretation |
|---|---|---|
| `carbon_content.csv` | Carbon mass fraction by ITOM product | Ideal molecular/repeat-unit contents; unresolved mixtures stay blank |
| `external_origin_rules.csv` | Narrowly declared external source origins | DAC methanol, explicitly fossil refinery supply and named biomass sources |
| `product_mapping.csv` | Pathways FE variable to ITOM technology/product | Mode-specific source outputs are combined only where the FE variable is an aggregate |
| `applications_screening.csv` | Application shares and lifetime distributions | Explicit illustrative short/long lifetime contrasts |
| `end_of_life_screening.csv` | Treatment shares, yields, oxidation, methane and rejects | Illustrative incineration/recycling/retention sensitivities |
| `captured_destinations.csv` | Captured CO2 destination fractions | MTO retains the existing provisional geological-storage assumption; other destinations remain unknown |
| `treatment_lcia_factors.csv` | Optional residual treatment-process impacts per kg treated | Missing values remain missing; no complete cradle-to-grave score is invented |
| `applications_to_complete.csv` | Starter rows for evidence-based application data | Not active until complete and explicitly selected |

The active tables are read every run. Editing an unselected starter table has no
effect. Paths are resolved from the repository rather than the kernel's current
directory. This configuration is a companion-analysis contract; do not add these
keys to premise's external-scenario YAML.

## Physical units and source handling

The raw ITOM workbook `INFO` sheet describes production, use and transport
volumes per five-year period. This adapter reads production/use volumes and
explicit European import/export transport volumes for the material balance:

- material: `kt/period × 1,000,000 / 5 = kg/year`;
- electricity, steam and high-temperature heat: `TJ/period × 1,000,000 / 5 = MJ/year`;
- carbon: material mass multiplied by kg C/kg material.

The existing converted IAMC CSV is already annual; it is not divided by five
again. `CO2_allowance` and `avoided_incineration_CO2` are economic bookkeeping
streams and never become physical emissions or removals. Energy has no material
carbon in the product-flow network. No transport burden is inferred from ONSITE
movements, which are already represented in material production/use flows.

`stored_CO2`, `flue_gas_CO2`, `uncompressed_CO2` and `unavoidable_CO2` are retained
as process-specific CO2 streams. Keep their stage identities: summing capture,
reuse and later storage as if they were independent removed quantities can count
the same carbon more than once. The reader uses technology/mode workbook rows,
not an aggregate-plus-components sum from the converted CSV.

## Carbon origins and honest coverage

The origin classes are fossil, biogenic, DAC and unknown. Recycled content is
not a new origin: fossil carbon remains fossil through recycling. Captured
fossil point-source CO2 is not atmospheric removal.

Quantified physical carbon transfers connect technologies to product markets
and product markets to consumers. The origin solver applies proportional mixing
to each quantified pool. This is a screening assumption, especially when a
process selectively sends different feedstock carbon into products, syngas,
residues and emissions. Fuel/feedstock separation and atom-level partitioning
need additional evidence before using the inferred shares to correct inventory
emission labels.

Unknown mixture concentrations are never assigned zero or a generic 50% carbon
fraction. Naphtha, pyrolysis oil, mixed wastes, biomass moisture, lignin, sugar
composition and polyol formulations need supporting composition data. Missing
composition appears in coverage tables. Where quantified outputs exceed
quantified inputs, an explicitly labelled unknown source makes origin lineage
solvable. This is not a measured import. The original physical flow/balance
table is retained **before** that padding, so the analysis cannot manufacture
an apparently closed physical balance.

Closed loops without an external origin anchor remain unknown. Negative flows,
invalid shares, nonfinite values, ambiguous rules and origin-inconsistent
balances are rejected or explicitly flagged. Balance checks use the physical
technology boundary before allocation; an allocated product recipe is not proof
of a physical process balance.

The live package's production volume is compared with the corresponding ITOM
technology/year volume. Mode-specific carbon shares are production-weighted
when the mapping requests a technology aggregate. A mismatch keeps the affected
gate origin unknown and adds a review item. Matching volumes alone do not prove
that every source inventory or assumption in a package is identical to the
current workbook; this remains a source-model origin screening.

## Factory-gate carbon

The gate table contains production, carbon content, carbon by origin, physical
CO2-equivalent carbon content and coverage status. Formula-based entries describe
neat compounds/resins and exclude fillers, additives and moisture. Raw-aromatic
contents use ITOM's 1:1 target-equivalent extraction assumption and are labelled
as proxies rather than measured purity.

MDI and polyols can be useful gate outputs, but they are intermediates. They are
excluded from in-use polymer stocks until conversion yields and final article
applications are defined. This avoids counting both monomer/intermediate carbon
and the final polymer as separate stocks. Polyol carbon content remains
unresolved rather than being inferred from its name.

Gate carbon is an output quantity, not an additional negative biosphere exchange.
The uptake-inclusive IPCC method already characterizes matching uptake present
in the inventory. Adding the ledger's biogenic/DAC carbon as another credit
would duplicate that accounting. Carbon content is also not evidence that
temporary retention is permanent removal.

## Lifetimes, cohorts and recycling

The ready-to-run lifetime profiles are deliberate diagnostic contrasts:

- `short_lived_screening`: one unspecified application per resin, deterministic
  retirement after one year;
- `long_lived_screening`: one unspecified application per resin, Weibull mean
  lifetime 20 years and shape 2 (scale approximately 22.57 years).

These are analyst assumptions, not published Rotterdam application shares or
calibrated forecasts. Replace them with documented shares/lifetimes in a selected
table when evidence is available. The engine supports multiple applications and
initial age-specific stocks. Shares must sum to one. To supply an initial stock,
set `initial_stock` to a CSV with `scenario, product, application, origin,
amount_kgC, age_years`; set `assume_zero_initial_stock: false`. The optional file
is then read, hashed and used rather than the zero-stock screening assumption.

By default the analysis starts in 2025, follows new cohorts through 2100 and
explicitly assumes zero initial historical stock. This only describes the
cohorts introduced by the supplied production window. It does not describe all
products in society, actual Rotterdam waste generation or total territorial
emissions. Products made in Rotterdam may be used globally; destination
geographies are not invented.

Annual production and carbon amounts interpolate linearly only between supplied
years. No new production is extrapolated after the final supplied year. Carbon
in surviving products at 2100 is reported as terminal stock, without assuming
its emissions vanish thereafter. Exported carbon, retained residues, unknown
fates and secondary feedstock remain explicit separate destinations.

Default treatment sensitivities:

| Profile | Treatment assumptions | Meaning |
|---|---|---|
| `incineration_screening` | 100% incineration; complete carbon oxidation to CO2 | Diagnostic release case; no energy recovery benefit is assumed |
| `recycling_screening` | 50% mechanical-recycling input, 85% recovery yield; remaining input/rejects incinerated | 42.5% recovered carbon, with origin preserved |
| `retention_screening` | 100% landfill destination, zero release within the horizon | Retention sensitivity only; not a permanent-storage claim |

The default `separate_pool` mode reports recovered carbon as a secondary-feedstock
pool. It does not add new polymer production, displace virgin supply or count
another uptake. ITOM already supplies a production trajectory that can contain
recycled feedstock; adding recycling output on top would risk double counting.
Demand-cleared matching of recovered feedstock to future production is a later
modelling correction, not an assumption hidden in this workflow.

The pure engine also supports `mechanical_recycling`, `chemical_recycling`,
incineration, landfill, export and unknown fates with explicit yields, rejects,
carbon-to-CO2 oxidation and carbon-to-CH4 fractions. Chemical conversion requires
its own supported partition/yield data; the mechanical screening profile must
not be relabelled as gasification or pyrolysis. Optional explicit-loop cohort
sensitivities require `allow_additive_recycling=True` when applied to gross
production cohorts and remain labelled `demand_cleared=False`.

Every year is checked against carbon conservation. The same carbon is not taken
up from the atmosphere again when it enters a recycled product. CO2 releases use
44/12 kg CO2 per kg carbon oxidized; CH4 uses 16/12. Calendar-year releases and
cohort lifetime totals are separate attribution views, never additive scores.
Treatment rows include parent recycling and subsequent reject-processing stages.
Sum `stage="direct"` when asking how much retired material was allocated to a
fate; include the relevant distinct stages when calculating process burdens or
their emissions. Summing parent and reject input masses as retired throughput
would count some material twice.

## Linking end-of-life inventories

`treatment_lcia_factors.csv` is connected and validated, but its default
coefficients are deliberately missing. The runner still exports physical
releases and treatment demand. It joins supplied residual process impacts and
flags missing coefficients rather than filling them with zero.

To complete this input later:

1. Select the relevant prospective waste-treatment activity and compatible
   LCIA method/version, with the correct reference-product/demand sign.
2. Calculate its treatment impact per kg. Separate product-carbon CO2/CH4 from
   auxiliary-fuel emissions, energy/material inputs and other burdens. Do not
   remove all direct fossil CO2 indiscriminately.
3. Use the residual process impact as `value_per_kg_treated`, recording the
   source activity, year, method, allocation and energy-recovery treatment.
4. Set `direct_carbon_excluded=true` only after this decomposition is verified.
   Product-carbon emissions are already reported in the physical timeline.
5. Check coverage and carbon balances before combining production impacts,
   treatment process burdens and characterized releases on one consistent
   cohort/functional-unit basis. Do not sum a calendar total into a cohort total.

Until those steps are complete, `total_cradle_to_grave_impact` remains unresolved.
The present workflow is not a complete downstream LCA, an endogenous recycling
optimizer, or a dynamic radiative-forcing model. It adds no discount for delayed
emissions. Optional future Temporalis integration would require independent
dependency and method validation.

## Captured CO2 and the correction review

Captured/compressed CO2, reused CO2, atmospheric release and geological retention
are separate quantities. ITOM's old `stored_CO2` label means captured/compressed
CO2 ready for downstream handling. MTO's current positive transport/storage
service provisionally assumes all captured CO2 is geologically stored; this
assumption remains marked unverified. Other destinations default to unknown.
Zero leakage is an explicit screening assumption, not verified storage evidence.
No captured quantity is subtracted again from actual flue-gas emissions.

The read-only correction queue gives workbook rows, evidence and proposed next
steps. Highest-priority candidates currently include:

1. **Origin-aware process emissions:** distinguish feedstock-derived fossil,
   biogenic and DAC carbon from auxiliary-fuel combustion before changing fixed
   `Carbon dioxide, fossil` exchanges in MTO or related routes.
2. **Lignin-polyol recipe:** reconcile the comment's lignin input with the
   workbook's actual exchanges, carbon content, allocation and mass balance.
3. **Legacy capture credits:** review gasification/pyrolysis negative fossil-CO2
   exchanges against gross versus actual emitted CO2 and downstream destination;
   confirm whether the activities are active before proposing changes.
4. **Missing compositions and selective partitioning:** resolve dominant
   naphtha/oil/waste/biomass/polyol gaps and raw-aromatic assumptions before
   interpreting source-derived origin shares as measured facts.
5. **Applications, initial stocks and waste inventories:** replace screening
   inputs before making actual regional-stock or complete lifecycle claims.
6. **Method/version consistency:** retain visible inventory/LCIA version
   differences until a separately validated recalculation is approved.

DAC atmospheric uptake is already present in the current inventories; the audit
records this to prevent an additional manual credit. Finding a mismatch produces
a proposal, not an automatic change. All queue rows have `applied=False`, and
the run manifest records `corrections_applied=False` and `LCIA_recalculated=False`.

## Verification and references

Run the targeted tests with the chosen environment:

```powershell
python -m unittest tests.test_carbon_accounting tests.test_por_poster_figures
```

The checks cover units, dummy-flow exclusion, origin mixing and unknown loops,
physical balance, mode/aggregate pairing, signed scenario source handling,
cohort conservation, yields/rejects, no repeated uptake, unresolved treatment
coefficients, read-only input hashes and isolated outputs.

- [Ecoinvent guidance on IPCC methods](https://support.ecoinvent.org/guidance-on-ipcc-methods): uptake/release characterization, complementary reporting and allocation risks.
- [IPCC waste-incineration accounting worksheet](https://www.ipcc-nggip.iges.or.jp/public/2006gl/cor6a2.pdf): carbon content, fossil fraction, oxidation and 44/12 conversion. The physical workflow reports all origins separately rather than applying national-inventory scope conventions to every LCA score.
- [CCU LCA guideline](https://www.frontiersin.org/journals/energy-research/articles/10.3389/fenrg.2020.00015/full): system boundaries, temporary storage and separate timing information.
- [Brightway Temporalis documentation](https://docs.brightway.dev/projects/bw-temporalis/en/stable/content/api/bw_temporalis/lca/): possible future exchange-level temporal modelling; not activated here.

The active ITOM workbook `INFO` sheets provide the five-year volume contract and
economic-dummy warnings. Ideal formula contents are transparent stoichiometric
calculations. Lifetime, fate and recovery screening values are assumptions and
are not attributed to these references as observed Rotterdam parameters.
