# Local thesis workflow

This layer calls the public inventory builder and runtime without changing their
recipes, capture rules, carbon origins, LCIA factors or circular-economy modules.
Importing it does not select a Brightway project or start a calculation.

Set `THESIS_RUNTIME_PROFILE` to the external runtime JSON. Do not put that file,
credentials, private inventories, packages or matrices in this package.

The profile declares the repository, private-input and reference-workbook paths;
both scenario workbooks; FORECAST resource overrides; the dedicated Brightway
root and project; cache, scratch, inventory, package and run roots; results root;
external credential-module path; exact methods and products; IAM pathway; and
read-only history roots. Heavy outputs must stay outside Dropbox. Tables and
small run receipts may use the repository's ignored results folder. This is a
local workflow: nothing automatically commits, pushes, cleans files or overwrites
an inventory version or completed run.

## Explicit actions

Build a new inventory through the actual upstream notebook preparation cell:

```sh
python -m thesis_workflows --profile "$THESIS_RUNTIME_PROFILE" build-inventory inv2030-01-01
```

The date above is an example. The profile's reference workbook is passed explicitly;
source workbooks remain unchanged. Compare generated inventory content using
`inventory_compare.compare_builds` before using the new manifest.

Run one explicitly selected case, with the new runner or unchanged notebook route:

```sh
python -m thesis_workflows --profile "$THESIS_RUNTIME_PROFILE" run example \
  --manifest "$PINNED_MANIFEST" --scenario CL --year 2050 --route runner
```

Use `--route notebook` for the independent execution-path control. Both routes
read the same current public modules, frozen input resources and policy settings.
New run IDs include a UTC timestamp. Each record contains source/package/result
hashes, software versions, the local code fingerprint, stage states, exact unit
definitions and both LCIA catalogue hashes. Completed runs are immutable.
`records.reopen` verifies retained artifacts before reuse without rewriting the
record. `records.catalogue` rebuilds the small `RUNS.md` index from owned records.

Native calculations use one kg for every selected product, also when the
scenario's actual production is zero. Such rows are explicitly hypothetical;
their artificial demand is never used to scale a cluster total. Both fossil and
biogenic signs are retained. Mixed-catalogue native calculations run serially.

## Verification and analysis

Reusable matrix solvers, sensitivities, comparisons and verification now live in
`lca_transience.analysis.sensitivity`, used by `6_sensitivity_analysis.ipynb`.
The local `matrices` and `analysis` modules are compatibility imports for saved
research scripts. This layer retains only machine-profile handling, native run
orchestration, records and private evidence/output management; no duplicate
sensitivity definitions or matrix algorithms remain here.

`matrices.load_case` independently reads signed A/B coordinates and builds Q from
each method's declared catalogue. `reconcile` compares every product/method to
native results and checks primal/adjoint and contribution sums. The numerical
solver retains the earlier structural-zero and residual-refinement checks.

`Change` and `override` apply declared A/B changes to copies. Each change needs
the exact baseline coefficient and a reason; source matrices and ZIPs remain
unchanged. Reconcile the baseline before interpreting any counterfactual.
`endpoint_decomposition` provides an exact additive comparison between two saved
systems. These tools do not supply missing scientific values or choose a feed.

`analysis` provides matched comparisons, additive grouped contributions and
direct on-site coefficients times activity levels. `history` reads retained
records without updating their catalogues or files. `outputs.publish` writes
selected tables/reports only after supplied checks pass. Figures can be made with
the existing public plotting modules; the old plot gallery is not duplicated.

## Tests

```sh
python -m unittest discover -s thesis_workflows/tests -v
```

Fixtures are synthetic. They require no private inputs or existing project.
The upstream suite is separate; retain its recorded baseline rather than
changing unrelated upstream tests in this local layer.
