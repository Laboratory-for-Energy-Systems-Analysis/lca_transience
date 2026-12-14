"""Allocation data: lower heating values and 2025 prices, READ from inventories/source/lca_additions.xlsx (sheets heating_values, prices).
Edit values in the Excel file. Decisions D1-D9 of 7 Nov 2026; alternatives in docs/verification_2026-11-07.xlsx.
Units: materials GJ/t and EUR/t; energy outputs (steam, HT_heat, electricity) weight 1 per GJ (energy) and EUR/GJ (economic)."""
import openpyxl
from mapping import ADDITIONS, CONST

_wb = openpyxl.load_workbook(ADDITIONS, data_only=True)
def _rows(sheet):
    it = _wb[sheet].iter_rows(values_only=True)
    hdr = next(it)
    return [dict(zip(hdr, r)) for r in it if r[0] is not None]

LHV = {r["flow"]: float(r["LHV (GJ/t)"]) for r in _rows("heating_values")}
_P = _rows("prices")
PIN = {r["flow"]: float(r["price"]) for r in _P if r["basis"] == "input"}  # price inputs (24 Nov: moved from sheet constants)
GAS_GCV = (PIN["GAS_GCV_S1"] + PIN["GAS_GCV_S2"]) / 2   # EUR/GJ GCV
GCV_TO_LHV, BOILER_EFF, H2 = PIN["GCV_TO_LHV"], PIN["BOILER_EFF"], PIN["H2_PRICE"]
GAS = GAS_GCV / GCV_TO_LHV                                  # EUR/GJ LHV
ELEC = (PIN["ELEC_S1"] + PIN["ELEC_S2"]) / 2 / 3.6      # EUR/GJ
_BASIS = {"value": lambda r: float(r["price"]), "fuel_value": lambda r: LHV[r["flow"]] * GAS, "hydrogen": lambda r: H2,
          "gas_boiler": lambda r: GAS / BOILER_EFF, "electricity": lambda r: ELEC}
PRICE = {r["flow"]: _BASIS[r["basis"]](r) for r in _P if r["basis"] != "input"}
for _r in _P:  # the value shown in the sheet must match the recomputed one
    if _r["basis"] not in ("input", "value") and abs(float(_r["price"]) - PRICE[_r["flow"]]) > 1e-3 * max(1.0, PRICE[_r["flow"]]):
        print(f"WARN prices sheet: {_r['flow']} shows {_r['price']}, recomputed {PRICE[_r['flow']]:.4f}")
ENERGY_OUT = ("steam", "HT_heat", "electricity")  # co-products in GJ per t basis (no credits, supervisor 6 Nov)
