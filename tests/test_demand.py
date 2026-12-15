"""Check physical quantities passed to both Pathways workflows."""
from types import SimpleNamespace
import unittest
import xarray as xr

from lca_transience.analysis.demand import register_mass_units, steel_market_demand


class AnnualDemandTests(unittest.TestCase):
    def test_port_demand_and_invalid_units(self):
        p = SimpleNamespace(units={}, mapping={"PET": {"dataset": [{"unit": "kilogram"}]}},
                            scenarios=xr.DataArray([410.], attrs={"units": {"PET": "kt/yr"}}))
        register_mass_units(p, ["PET"])
        self.assertEqual(p.scenarios.item() * p.units["kt/yr"]["kilogram"], 410_000_000)
        p.scenarios.attrs["units"]["PET"] = "megajoule"
        with self.assertRaises(ValueError):
            register_mass_units(p, ["PET"])

    def test_mixed_route_units_preserve_country_totals(self):
        series = xr.DataArray([[2., 4.], [500., 800.]], dims=["variables", "region"],
                              coords={"variables": ["primary", "scrap"], "region": ["DE", "RER"]},
                              attrs={"units": {"primary": "Mt/yr", "scrap": "kt/yr"}})
        p = SimpleNamespace(scenarios=series, mapping={}, units={})
        market, = steel_market_demand(p, ["primary", "scrap"], {"market": "regional steel"})
        self.assertEqual(p.scenarios.sel(variables=market).values.tolist(), [2.5e9, 4.8e9])
        self.assertEqual(register_mass_units(p, [market]), {market: 1.})
