# Running the LCA notebooks

Open the repository root in Jupyter or VS Code. Select the environment described in the [installation instructions](../README.md#installation-and-access). Start with a fresh kernel after updating the code or switching packages. Use the notebook outline to jump to a numbered step.

## A first run with the Rotterdam basket

1. **Build the ZIP in [notebook 1](../1_export_packages.ipynb).** Choose `por_polymers`, enable `create_db_package` and disable `create_dbs` if you only need Pathways. Choose two available years for a first comparison, for example 2025 and 2050. Brightway inspection years are independent. Building Brightway databases replaces the selected names after the update and preflight succeed.
2. **Check the inputs.** For the shared workbook, set `POR_INPUT_MODE = "shared"` and inspect the staged file and checksum. The active mapping comes from the config resource in [the PoR descriptor](../datapackages/datapackage_itom_por.json). For separate inventory variants, follow the [versioned input instructions](port_inventory_runtime.md). Keep the workbook, allocation mapping and scenario volumes together.
3. **Read the scenario table.** For the Rotterdam cases, check the REMIND background, FORECAST scenario and ITOM case in order. Use the baseline metals policy and leave lifetime and material efficiency at `None` for the reference run. The [lifetime](lifetime_extension.md) and [design](material_efficiency.md) options change different parts of the inventory.
4. **Follow the export branch.** Each branch constructs its own premise object, attaches the selected changes, runs the update and displays the audits. Brightway calls `ndb.update()` explicitly. Pathways updates inside `create_datapackage()`. After a failed update, reconstruct the object before retrying. Record the ZIP path printed at the end.
5. **Calculate in [notebook 2](../2_calc_impacts.ipynb).** Choose the same scope and set `PACKAGE_FILE` to the exact ZIP for a sensitivity run. Review the selected product names, method versions and annual kilograms before running `p.calculate()`. Inspect the saved result path and step 7 figures. For a product subset, set `RUN_POR_FIGURES = False` if it does not represent the poster basket.
6. **Choose any further analysis.** Step 8 shows product trends. Step 9 produces the standard, biogenic and combined poster figures. Step 10 follows physical product carbon separately and requires [additional input tables](carbon_workflows.md). It is off by default.

## Switching to steel

Choose `european_steel` for ITOM or `forecast_steel` for FORECAST-sites in each notebook you use. Confirm the country or regional selection against the package. Steel runs skip staging the shared Rotterdam inventory.

For `STEEL_VIEW = "market"`, the demand is the sum of route outputs within each region, scenario and year. The RER market already draws from country markets. Adding its output to national outputs would count the same production twice. Choose `"routes"` to inspect individual production technologies or a subset of routes.

## Three independent questions

With `PACKAGE_FILE = None`, notebooks 2–4 select the most recently modified ZIP for the chosen scope, including sensitivity runs. Notebook 3 opens the newest notebook 2 result whose recorded ZIP checksum matches. For older exports without a checksum, set `RESULTS_FILE` directly. Notebook 4 uses the ZIP for a new calculation. In saved-result mode it can reopen an EDGES result without the ZIP.

| Analysis | Input | What the result means |
|---|---|---|
| [3 · Geographic contributions](../3_regionalization_impacts.ipynb) | An ordinary result from step 6 of notebook 2 | The location of the contributing inventory activity. Choose one demand region if the result contains several. |
| [4 · Regionalized LCIA](../4_edges_regionalized_impacts.ipynb) | A ZIP from 1 or a saved EDGES result | Location-sensitive characterization of flows. The factors stay fixed while production and background inventories change. |
| [5 · Cluster balance](../5_cluster_balance.ipynb) | Original ITOM workbooks | Annual physical inputs, outputs and residuals. Review trade, utility and CO₂ balances before enabling the optional background calculation. |

For a matched EDGES comparison, use the same ZIP, region, scenario, years and basket as in notebook 2. Check the displayed factors. One kt/year corresponds to 1,000,000 kg/year. Both notebooks register the factor before calculation. Older PoR EDGES files may lack this conversion. Recalculate them before using annual values. Opening a saved file does not rescale it.

To reopen results, specify `RESULTS_FILE` in notebook 3 or 4. Set `RUN_CALCULATION = False` in notebook 4 and select methods and a focus year present in the file. A broad geography such as RoW can receive an average factor. An exact location label alone does not establish that every flow was characterized.

## Where to edit the code

Run commands from the root. The notebooks, converters and shared `config.py` stay there. Existing scripts that imported helpers directly need the new paths. For example, use `from lca_transience.circularity import lifetime_extension` or `from lca_transience.cases.por import por_supplier_linking`.

| Change | Implementation |
|---|---|
| Select products, convert annual mass or sum steel routes | [Demand](../lca_transience/analysis/demand.py) |
| Select LCIA releases and check units | [LCIA configuration](../lca_transience/core/lcia_configuration.py) |
| Change the European steel market recipe | [Steel markets](../lca_transience/cases/steel/markets.py) |
| Review port suppliers, carbon origins, steam and capture | [PoR case](../lca_transience/cases/por/) |
| Change supplier matching or compatibility | [Suppliers](../lca_transience/suppliers/) and [integration](../lca_transience/integration/) |
| Change CE policies | [Circularity](../lca_transience/circularity/) |
| Review EDGES selection and reconciliation | [Regional checks](../lca_transience/analysis/edges.py) |
| Edit panels, labels and exports | [Plotting functions](../lca_transience/plotting/) and [poster data preparation](../scripts/por_poster_figures.py) |

Run `python -m unittest discover -s tests` from the root. The tests include synthetic examples and checks against local inventory and scenario files. When comparing model versions, use identical inputs and compare annual demand, supplier shares, signed impact totals and figure source tables.
