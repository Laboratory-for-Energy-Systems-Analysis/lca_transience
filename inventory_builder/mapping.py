"""Dataset mapping and LCA-side constants: READ from inventories/source/lca_additions.xlsx (author, 17 Nov 2026: data in Excel, scripts only transform).
Used by export_blocks.py and build_templates.py (documentation in flow_names.xlsx). Edit values in the Excel file, not here.
Each dataset: (name, location, unit, reference product or None, factor from 't or GJ per t product' to 'unit per kg product', type, comment)."""
import os
from pathlib import Path
import openpyxl

# Private inputs (verified Excels, ITOM factor extracts, stage workbooks, loop results). Not part of the public repository.
# Default: the Workspace layout (scripts/ next to inventories/); otherwise set POR_PRIVATE_INPUTS to a folder with the same layout.
PRIVATE_ROOT = Path(os.environ.get("POR_PRIVATE_INPUTS") or Path(__file__).resolve().parent.parent)

ADDITIONS = PRIVATE_ROOT / "inventories/source/lca_additions.xlsx"
KWH_PER_GJ_PER_T = 1000 / 3.6 / 1000  # unit conversion: GJ per t product -> kWh per kg product (code, not data)
O2_ACTIVITY = "oxygen, gaseous, from on-site air separation, provisional (por)"  # name of our own activity (identifier)

_wb = openpyxl.load_workbook(ADDITIONS, data_only=True)
def _rows(sheet):
    it = _wb[sheet].iter_rows(values_only=True)
    hdr = next(it)
    return [dict(zip(hdr, r)) for r in it if r[0] is not None]

CONST = {r["key"]: float(r["value"]) for r in _rows("constants")}
SHRED_KWH_PER_T, WASTE_KM, STEAM_MJ_PER_KG = CONST["SHRED_KWH_PER_T"], CONST["WASTE_KM"], CONST["STEAM_MJ_PER_KG"]
O2_KWH_PER_KG, CO2_TOPUP_KWH_PER_KG, NG_DENSITY = CONST["O2_KWH_PER_KG"], CONST["CO2_TOPUP_KWH_PER_KG"], CONST["NG_DENSITY"]

def _factor(f):
    if isinstance(f, (int, float)):
        return float(f)
    env = {"KWH_PER_GJ_PER_T": KWH_PER_GJ_PER_T, **CONST}
    return float(eval(str(f), {"__builtins__": {}}, env))  # simple expressions of constants only, e.g. 1/NG_DENSITY

_ds = {r["key"]: r for r in _rows("datasets")}
def _tuple(r):
    return (r["name"], r["location"], r["unit"], r["reference product"], _factor(r["factor"]), r["type"], r["comment"] or "")

DS = {k: _tuple(r) for k, r in _ds.items() if not k.startswith("proxy_") and k != "oxygen_liquid"}
for _lvl, _txt in (("steam_LP", "low-pressure steam"), ("steam_MP", "medium-pressure steam"), ("steam_HP", "high-pressure steam")):
    DS[_lvl] = DS["steam"][:6] + (f"{_txt.capitalize()}, linked to the general steam dataset (no pressure-specific steam in ecoinvent). " + DS["steam"][6],)
SYN_PROXY = {k[len("proxy_"):]: _tuple(r)[:4] for k, r in _ds.items() if k.startswith("proxy_syngas_") and not k.endswith("_mesyn")}
SYN_CO2_MESYN = _tuple(_ds["proxy_syngas_CO2_mesyn"])
O2_LIQUID = _tuple(_ds["oxygen_liquid"])
LINK_STATUS = {k: r["link status"] for k, r in _ds.items() if r["link status"]}
for _lvl in ("steam_LP", "steam_MP", "steam_HP"):
    LINK_STATUS[_lvl] = LINK_STATUS.get("steam", "")

WASTE_STREAMS = {r['recipe']: r for r in _rows('waste_streams')}  # M3 (19 Nov): composition source and condensate share per waste-conversion recipe
CRACKERS = _rows('crackers')  # 7 Dec (author): steam crackers rebuilt from ITOM factors
CCS_EMITTERS = _rows('ccs_emitters')  # 24 Nov (author): flue-gas capture, CL 2035-2050
REF_EXT = {r['activity']: r for r in _rows('ref_extension') if r['activity'] and not str(r['activity']).startswith('#')}  # 20 Nov (author): M3-type flows added to reference-workbook blocks
STEAM_BUYERS = _rows("steam_buyers")  # approved port steam-market buyers outside our own activities (author, 17 Nov)
