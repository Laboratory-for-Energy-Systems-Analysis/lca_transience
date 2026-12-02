# Product lifetime extension

This optional circular-economy sensitivity changes the amount of an asset
needed per unit of service. In notebook 1 set `LIFETIME_CHANGE_2050 = None`
to disable it, `0.20` for a 20% increase, or `-0.10` for a 10% decrease, in
both Brightway and Pathways exports. The change is zero through
2025, increases linearly to its 2050 target and is held there afterwards:
for a 20% target, the change is 4% in 2030 and 12% in 2040. Enabled exports
get a lifetime-specific name suffix. Each relationship's cap applies to the
2050 target before interpolation; a ±10% cap makes a requested 20% increase
reach 2% in 2030, 6% in 2040 and 10% in 2050.
Notebook 2 does not select that suffix automatically: set its `PACKAGE_FILE`
to the lifetime-suffixed ZIP printed by notebook 1.

The TRAILS extract `data/trails_asset_lifetimes.csv` contains the name,
reference product, lifetime, ISIC and confidence for the 965 `stock_asset`
rows with `timing_reference=new_asset` in the supplied
`temporal_distributions (4).csv` (source SHA-256
`9ed9884376c4a40936128c5982dc6003246f775ad4a06c1186eb912186840a0c`).
It does not include or modify TRAILS temporal distributions. A TRAILS
lifetime identifies an asset; it does not prove that a particular exchange is
amortized over that lifetime.

Only the **reviewed relationship patterns** in
`configuration_file/lifetime_extension.yaml` are enabled. These include:

- Passenger cars, buses, lorries, trains, trams, ships and aircraft used in
  specified transport services: ±30%.
- Photovoltaic installations and the two specified home battery systems:
  ±30%. Wind turbines and moving parts: ±25%; wind foundations and network
  connections are excluded.
- Selected heat pumps, boilers, furnaces, pollution-control equipment and
  combined heat-and-power components: ±25%.
- Hydropower, concentrated solar and selected fossil and nuclear power plants,
  electricity transmission and distribution networks, cement and selected
  chemical factories, wastewater treatment facilities, airports and ports:
  ±10%. Selected steel furnaces are capped at ±25%.

Each entry constrains the consumer name and output unit as well as the asset
product and input unit. For example, electricity markets may use a network
asset per kWh, but asset markets and plant construction activities themselves
are not scaled. The wastewater and chemical-process patterns are deliberately
limited to the specifically reviewed services in the configuration.

The caps, 3–100-year bounds and inverse-lifetime scaling are analyst
sensitivity assumptions, not empirically demonstrated maximum lifetimes.
The method assumes that cumulative use increases in proportion to calendar
life, with the same annual use and operating performance. At an applied +20%,
a reviewed asset input is multiplied by `1/1.2`. The baseline ecoinvent
coefficient is scaled; the TRAILS lifetime is not substituted into it.
Associated asset production, fuel, operation, maintenance, replacements,
fleet turnover and end-of-life inventories are not otherwise changed. If an
asset inventory already includes component replacements, scaling the whole
asset also scales those embedded burdens; individual component lives are not
modelled. For batteries, this assumes lifetime extension also increases total
usable throughput, not just calendar life. For fossil plants, it changes only
the construction burden per unit of output, not phase-out dates or operational
emissions. Impacts can therefore be over- or underestimated, and this is not a
dynamic stock model or a prediction of achievable lifetime extension.

Unreviewed relationships and technologies stay unchanged. In particular,
road, rail and canal inputs in `meter-year` represent infrastructure occupation,
not asset purchases per transport service, and are not scaled. Hydropower
reservoir assets with 150-year TRAILS lifetimes fall outside the configured
3–100-year bounds and are reported as skipped. Adding further relationships
requires checking the actual consumer, asset supplier, units, allocation and
lifetime dependence, not merely matching a TRAILS product. Market inputs are
accepted only when all TRAILS assets for the product have the same lifetime and every actual
same-product market supplier resolves to a matching TRAILS producer, with
supplier shares summing to one. Otherwise the exchange is reported as skipped.
This intentionally does not implement blanket product matching.
The inspected direct-drive wind markets are also accepted when their product's
TRAILS lifetimes agree.

After each updated scenario, a CSV and JSON are written to
`export/lifetime_extension/`. The CSV lists changed, already-applied and
skipped reviewed exchanges, with identities, lifetimes, factors and amounts;
the JSON records scenario, year, hashes, counts and schedule. A changed
configuration or incompatible prior adjustment requires a fresh build.
