"""Export inventory blocks and mappings from explicitly supplied private inputs.

Usage: python export_blocks.py <loop_results_<version>.xlsx> <version> <out dir> [--ref lci-itom_por.xlsx] [--yaml config_itom_por.yaml]
       [--inv invYYYY-MM-DD --variant itom-rebuild|partial-mtomta|sens-greenfeed (thesis for historical versions)]   (4 Nov: versioned design variant, normally called by make_model_inputs.py)
<version>: itom2026 (= the internal label "current") or greenfeed.
With --variant: files are named lci_<variant>_standalone.xlsx, lci_<variant>_merged.xlsx, config_<variant>.yaml; every own activity comment and the
YAML start with the stamp "Build <inv> · data <data version> · variant <variant>"; only the final YAML is written; partial-mtomta has no syngas pool.

Writes to <out dir>:
  lci-itom_stage_based_<version>.xlsx          our blocks only, in the format of the reference workbook lci-itom_por.xlsx
  lci-itom_por_plus_stage_based_<version>.xlsx reference workbook with our blocks appended (with --ref)
  config_itom_por_stage_based.yaml + yaml_changes.txt  YAML copy with our MTO/MTA/methanol blocks swapped in (with --yaml)
  export_check_<version>.csv                    pools, allocation factors and a comparison with the reference blocks

The default energy and economic sets allocate burdens over material and energy
co-products and link suppliers through the port markets. Historical mass and
decomposition variants remain explicit opt-ins. Factors, coefficients and prices
are read from private workbooks and factor extracts. Generated inventories and
checks are private and must not be committed with this transformation code.
"""
import sys, csv, difflib
from pathlib import Path
from collections import defaultdict
import openpyxl

opt = {a: sys.argv[i + 2] for i, a in enumerate(sys.argv[1:]) if a.startswith("--")}
args = [a for a in sys.argv[1:] if not a.startswith("--") and a not in opt.values()]
RES, VERSION, OUT = Path(args[0]), args[1], Path(args[2])
VERSION = {"itom2026": "current"}.get(VERSION, VERSION)  # internal label of the loop results
DATA = {"current": "itom2026"}.get(VERSION, VERSION)     # data labels decided 4 Nov: itom2026 / greenfeed
INV, VAR = opt.get("--inv"), opt.get("--variant")
ALLOC = opt.get("--alloc", "energy")  # 7 Nov (supervisor, 6 Nov; author D1-D13): energy or economic allocation, steam/heat/electricity as co-products, no credits
assert ALLOC in ("mass", "energy", "economic"), ALLOC
# 10 Nov (author): "mass" = the earlier method (inv2026-11-05a): mass allocation for MTO/MTA/ETICS, energy (LHV) for the syngas producers,
# single output for methanol synthesis and pyrolysis _1/7_1; steam, HT heat and electricity outputs credited (negative inputs). Same names as before.
MASS = ALLOC == "mass"
A = "mass" if MASS else ALLOC     # name token of MTO/MTA/ETICS
AS = "energy" if MASS else ALLOC  # name token of the syngas components and pyrolysis _2 oil
MESYN_NAME = "methanol production, from syngas, stage-based (por)" if MASS else f"methanol production, from syngas, stage-based, {ALLOC} allocation (por)"
assert (INV is None) == (VAR is None), "--inv and --variant go together"
STAMP = f"Build {INV} · data {DATA} · variant {VAR} · {ALLOC} allocation" if VAR else None
POOL = VAR != "partial-mtomta"  # partial-mtomta: our MTO/MTA/methanol blocks, syngas from the commodity proxies (no PoR syngas pool)
TAG = VAR or DATA
OUT.mkdir(parents=True, exist_ok=True)
EPS = 1e-6
from alloc_data import LHV, PRICE, ENERGY_OUT  # heating values and 2025 prices (7 Nov)
WEIGHT = {f: (1.0 if f in ENERGY_OUT else v) for f, v in LHV.items()} | {f: 1.0 for f in ENERGY_OUT} if ALLOC != "economic" else dict(PRICE)
HT_ZERO = opt.get("--ht-heat-weight", "normal") == "zero"  # 20 Nov (author): sensitivity, HT heat gets no share of the burden (treated like waste heat)
if HT_ZERO:
    WEIGHT["HT_heat"] = 0.0
def legacy_type(rec):  # allocation of the earlier method, per technology
    if rec.startswith(("MTO_", "MTA_")) or rec == "pyrolysis_ETICS": return "mass"
    if rec.startswith(("CRHFO_", "FB_")) or rec in ("pyrolysis_5_2", "pyrolysis_7_2", "pyrolysis_9_2", "pyrolysis_14_2"): return "energy"
    return "single"
def weights(rec):
    if not MASS: return WEIGHT
    lt = legacy_type(rec)
    return {f: (LHV[f] if lt == "energy" else 1.0) for f in LHV}
STEAM_LEVELS = ("steam", "steam_LP", "steam_MP", "steam_HP")  # merged into one steam flow (no pressure levels in the LCA)
UNIT = {"steam": ("megajoule", 1.0), "HT_heat": ("megajoule", 1.0), "electricity": ("kilowatt hour", 3.6)}  # co-product unit, factor per MJ-equivalent
from mapping import CONST, WASTE_STREAMS, REF_EXT, CCS_EMITTERS
from mapping import DS, SYN_PROXY, NG_DENSITY, KWH_PER_GJ_PER_T, O2_ACTIVITY, O2_KWH_PER_KG, O2_LIQUID, CO2_TOPUP_KWH_PER_KG, SHRED_KWH_PER_T, WASTE_KM, STEAM_MJ_PER_KG, STEAM_BUYERS, ADDITIONS
import json
O2 = opt.get("--o2", "onsite")  # sensitivity: --o2 liquid
# 17 Nov (author): switches for the M2 decomposition runs (defaults = full M2)
PRETREAT = opt.get("--pretreatment", "on") == "on"   # off: no shredding and waste transport (control state)
OUTSIDE_STEAM = opt.get("--outside-steam", "nl")  # 18 Nov (author): outside steam supplier: nl = existing port steam activity (base); rer = ecoinvent RER market (sensitivity)
assert OUTSIDE_STEAM in ("nl", "rer"), OUTSIDE_STEAM
TOL_H2_GENERIC = opt.get("--toluene-h2", "generic") == "generic"  # 19 Nov: toluene-extraction hydrogen from the generic market (free: burden-free, as before)
REF_EXT_ON = opt.get("--ref-ext", "on") == "on"  # 20 Nov (author): M3-type flows for reference-workbook blocks (list in lca_additions.xlsx, sheet ref_extension)
M3 = opt.get("--m3", "on") == "on"  # 19 Nov (author): M3 inventory upgrades (off: state of inv2026-11-18)
STEAM_ALL = opt.get("--steam-market", "all") == "all"  # own: steam market for our activities only, as in inv2026-11-11e/12 (control state)
assert opt.get("--pretreatment", "on") in ("on", "off") and opt.get("--steam-market", "all") in ("all", "own")
assert O2 in ("onsite", "liquid"), O2
if O2 == "liquid":
    DS["oxygen"] = O2_LIQUID
# 11 Nov (author): port hydrogen market, MTA methane link and port steam market (our activities only) in the energy/economic sets.
# Our consumers buy from own placeholders; premise replaces them in NL by the port markets (same mechanism as the syngas pool).
PORT = {"hydrogen": ("hydrogen, supply placeholder (por)", "hydrogen (por)", "kilogram", DS["hydrogen"][:4], 1.0),
        "methane": ("methane, supply placeholder (por)", "methane (por)", "kilogram", DS["methane"][:4], DS["methane"][4]),
        "steam": ("steam, supply placeholder (por)", "steam (por)", "megajoule", DS["steam"][:4], 1.0),
        "cracker_HFO": ("cracker heavy by-products, supply placeholder (por)", "cracker heavy by-products (por)", "kilogram", DS["cracker_HFO"][:4], 1.0)}  # 7 Dec: HFO from the rebuilt crackers
if not MASS:
    for _f, (_n, _rp, _u, _bg, _fac) in PORT.items():
        DS[_f] = (_n, "NL", _u, _rp, 1.0, "technosphere", f"Port {_f} market: placeholder replaced in NL by 'market for {_f} (por)'.")  # dataset mapping (shared with flow_names.xlsx)
STEAM_OUT = "steam, from outside the port, chemical-industry steam (por)"          # 17 Nov: outside supplier of the port steam market
STEAM_KG_IF = "steam, in chemical industry, kg interface to port steam market (por)"  # 17 Nov: kg interface (PET)
STEAM_A = ("steam production, as energy carrier, in chemical industry (por)", "NL", "heat, from steam, in chemical industry")
STEAM_K = ("market for steam, in chemical industry", "RER", "steam, in chemical industry")
# 17 Nov (author): approved buyer list (Draft A) - reference-workbook activities relinked to the port steam placeholder (amounts unchanged)
_SB = [r for r in STEAM_BUYERS]  # approved buyer list, from lca_additions.xlsx (sheet steam_buyers)
WB_BUYERS = {r["activity"]: (r["reference product"], r["ITOM technology"], (r["current steam input"], r["input location"], r["input reference product"]))
             for r in _SB if r["group"] == "workbook"}
assert all(v[2] in (STEAM_A, STEAM_K) for v in WB_BUYERS.values()), "workbook buyers must buy STEAM_A or STEAM_K"
YAML_BUYERS = [(r["activity"], r["reference product"], r["ITOM technology"]) for r in _SB if r["group"] == "yaml_purification"]
NATIVE_BUYERS = [(r["activity"], r["reference product"], r["ITOM technology"]) for r in _SB if r["group"] == "native_allowlist"]
M3_OUT = {"m3_bottom_ash", "m3_haz_residue", "m3_condensate"}  # 19 Nov: waste outputs to treatment (not products)
NOT_POOL = {"m3_bottom_ash", "m3_haz_residue", "m3_condensate", "flue_gas_CO2", "unavoidable_CO2", "stored_CO2", "oxygen", "water_reaction"}  # outputs that are not products (7 Nov: steam, HT heat and
# electricity outputs are co-products); methane and hydrogen are products when they leave (MTA), inputs otherwise

# ---------------------------------------------------------------- what to export
MTA_P = [("propylene", "propylene production, MTA retrofit, mode {m}, stage-based, {A} allocation (por)", "propylene"),
         ("raw_benzene", "raw benzene stream, MTA retrofit, mode {m}, stage-based, {A} allocation (por)", "benzene"),
         ("raw_toluene", "raw toluene stream, MTA retrofit, mode {m}, stage-based, {A} allocation (por)", "toluene, liquid"),
         ("raw_para_xylene", "raw p-xylene stream, MTA retrofit, mode {m}, stage-based, {A} allocation (por)", "p-xylene"),
         ("ethylene", "ethylene production, MTA retrofit, mode {m}, stage-based, {A} allocation (por)", "ethylene")]
# 11 Nov (author): MTA by-products get own activities (energy/economic sets) for the port hydrogen market and the methane link; butadiene stays unlinked
MTA_BY = [("cracker_H2", "hydrogen in cracker off-gas, MTA retrofit, mode {m}, stage-based, {A} allocation (por)", "cracker hydrogen (por)"),
          ("methane", "methane, MTA retrofit, mode {m}, stage-based, {A} allocation (por)", "methane (por)")]
MTO_P = [("ethylene", "ethylene production, MTO with loop, mode {m}, stage-based, {A} allocation (por)", "ethylene"),
         ("propylene", "propylene production, MTO with loop, mode {m}, stage-based, {A} allocation (por)", "propylene")]
SYN_P = [("syngas_CO", "syngas CO component, {t}, stage-based, {A} allocation (por)", "syngas, CO component (por)"),
         ("syngas_H2", "syngas H2 component, {t}, stage-based, {A} allocation (por)", "syngas, H2 component (por)"),
         ("syngas_CO2", "syngas CO2 component, {t}, stage-based, {A} allocation (por)", "syngas, CO2 component (por)")]
EXPORT = []
for m in (1, 2):
    EXPORT.append(dict(recipe=f"MTO_m{m}", alloc="mass", products=[(f, n.format(m=m, A="{A}"), rp) for f, n, rp in MTO_P],
                       desc=f"ITOM MTO_with_loop mode {m}, rebuilt from stage sheets (MTO reactor, MTO-HFO gasifier mode {m}, methanol-synthesis loop)."))
    EXPORT.append(dict(recipe=f"MTA_m{m}", alloc="mass", products=[(f, n.format(m=m, A="{A}"), rp) for f, n, rp in MTA_P + ([] if MASS else MTA_BY)],
                       desc=f"ITOM retrofit_MTA_with_loop mode {m}, rebuilt from stage sheets (MTA reactor, ethane and propane crackers, MTA-HFO and cracker-HFO gasifiers mode {m}, methanol-synthesis loop)."))
EXPORT.append(dict(recipe="MESYN", alloc="single", products=[("methanol", "methanol production, from syngas, stage-based, {A} allocation (por)", "methanol")],
                   desc="ITOM methanol_synthesis_from_syngas (Zang et al. 2021), stage sheet incl. the added fresh H2 of Zang's stream 2 (ITOM-confirmed, 26 Oct)."))
for m in (1, 2):
    t = f"from cracker HFO gasification, mode {m}"
    EXPORT.append(dict(recipe=f"CRHFO_m{m}", alloc="energy", products=[(f, n.format(t=t, A="{A}"), rp) for f, n, rp in SYN_P], unlinked=True,
                       desc=f"ITOM gasification_of_cracker_HFO mode {m} (stand-alone). Not linked: consumers wait for the syngas pool."))
FB = [("FB_1a_m1", "FB_1a, mode 1"), ("FB_1a_m2", "FB_1a, mode 2")] + [(f"FB_{c}", f"FB_{c}") for c in ("3a", "3b", "6a", "7a", "7b", "10a", "11a", "11b", "12a", "12b")]
for rec, lab in FB:
    t = f"from plastic waste gasification {lab}"
    EXPORT.append(dict(recipe=rec, alloc="energy", products=[(f, n.format(t=t, A="{A}"), rp) for f, n, rp in SYN_P], unlinked=True,
                       desc=f"ITOM gasification_of_plastic_waste_{lab.replace(', mode ', ' mode ')} (KIT data). Not linked: consumers wait for the syngas pool."))

# Pyrolysis (author, 3 Nov): _1 streams = one material product (pyrolysis oil); _2 streams = oil + syngas components, energy allocation (LHV);
# ETICS = mass allocation over styrene, benzene, toluene, ethylbenzene. All unlinked until consumers exist (syngas pool, pyrolysis-oil users).
PYL = ("pyl_oil", "pyrolysis oil, hydrogenated, from plastic waste pyrolysis {t}, stage-based, {A} allocation (por)", "pyrolysis oil, hydrogenated (por)")
for rec, lab in (("pyrolysis_1_m1", "1, mode 1"), ("pyrolysis_1_m2", "1, mode 2"), ("pyrolysis_7_1", "7_1")):
    EXPORT.append(dict(recipe=rec, alloc="single", products=[(PYL[0], PYL[1].format(t=lab, A="{A}"), PYL[2])], unlinked=True,
                       desc=f"ITOM plastic_waste_pyrolysis_{lab.replace(', mode ', ' mode ')} (KIT data). Pyrolysis gas burned on site; electricity and steam outputs credited."))
for code in ("5_2", "7_2", "9_2", "14_2"):
    t = f"from plastic waste pyrolysis {code}"
    EXPORT.append(dict(recipe=f"pyrolysis_{code}", alloc="energy", unlinked=True,
                       products=[(PYL[0], PYL[1].format(t=code, A="{A}"), PYL[2])] + [(f, n.format(t=t, A="{A}"), rp) for f, n, rp in SYN_P],
                       desc=f"ITOM plastic_waste_pyrolysis_{code} (KIT data). Solid pyrolysis residue gasified to syngas; pyrolysis gas burned for heat."))
ETX = [("styrene_monomer", "styrene", "styrene"), ("benzene", "benzene", "benzene"), ("toluene", "toluene", "toluene, liquid"), ("ethylbenzene", "ethylbenzene", "ethylbenzene")]
EXPORT.append(dict(recipe="pyrolysis_ETICS", alloc="mass", unlinked=True,
                   products=[(f, f"{n}, from ETICS insulation waste pyrolysis, stage-based, {A} allocation (por)", rp) for f, n, rp in ETX],
                   desc="ITOM plastic_waste_pyrolysis_ETICS (KIT data): styrene recovery from ETICS insulation waste."))

# 7 Nov: one allocation method for every technology (energy or economic); steam, HT heat and electricity outputs become co-products
TECH = {"MTO": "MTO with loop, mode {m}", "MTA": "MTA retrofit, mode {m}", "MESYN": "methanol synthesis from syngas", "CRHFO": "cracker HFO gasification, mode {m}"}
def tech_label(rec):
    if rec.startswith(("MTO_", "MTA_", "CRHFO_")): return TECH[rec.split("_")[0]].format(m=rec[-1])
    if rec == "MESYN": return TECH["MESYN"]
    if rec.startswith("BIO_"): return "biomass gasification, mode " + rec[-1]
    if rec.startswith("FB_"): return "plastic waste gasification " + rec.replace("_m", ", mode ")
    return "plastic waste pyrolysis " + rec.removeprefix("pyrolysis_").replace("_m", ", mode ")
COPROD = {"steam": ("steam, co-product of {t}, stage-based, {A} allocation (por)", "steam (por)"),
          "HT_heat": ("high-temperature heat, co-product of {t}, stage-based, {A} allocation (por)", "high-temperature heat, co-product (por)"),
          "electricity": ("electricity, co-product of {t}, stage-based, {A} allocation (por)", "electricity, co-product (por)")}
# 7 Dec (author; supervisor agreed 25 Nov): steam crackers rebuilt from ITOM's input/output factors (all products incl. ethylene; same allocation as our blocks)
from mapping import CRACKERS, PRIVATE_ROOT
_SF = json.load(open(PRIVATE_ROOT / "inventories/source/itom_scenario_factors/scenario_factors_rebuilt_2026-11-08.json"))
CRK_P = [("ethylene", "ethylene production, {L}, ITOM-based, {A} allocation (por)", "ethylene"),
         ("propylene", "propylene production, {L}, ITOM-based, {A} allocation (por)", "propylene"),
         ("butadiene", "butadiene, {L}, ITOM-based, {A} allocation (por)", "butadiene"),
         ("raw_benzene", "raw benzene stream, {L}, ITOM-based, {A} allocation (por)", "benzene"),
         ("raw_toluene", "raw toluene stream, {L}, ITOM-based, {A} allocation (por)", "toluene, liquid"),
         ("raw_para_xylene", "raw p-xylene stream, {L}, ITOM-based, {A} allocation (por)", "p-xylene"),
         ("cracker_H2", "hydrogen in cracker off-gas, {L}, ITOM-based, {A} allocation (por)", "cracker hydrogen (por)"),
         ("methane", "methane, {L}, ITOM-based, {A} allocation (por)", "methane (por)"),
         ("cracker_HFO", "cracker heavy by-products, {L}, ITOM-based, {A} allocation (por)", "cracker heavy by-products (por)")]
CRK_NET, CRK_LABEL = {}, {}
for _r in CRACKERS:
    _rec, _tech, _mode = _r["recipe"], _r["ITOM technology"], int(_r["mode"])
    _f = {(k.split("|")[2], k.split("|")[3]): v for k, v in _SF.items() if k.split("|")[0] == _tech and k.split("|")[1] == str(_mode)}
    _net = {}
    for (_d, _fl), _v in _f.items():
        if _fl == "CO2_allowance" or abs(_v) < EPS:
            continue  # pricing input, never an LCA flow
        if _d == "in":
            assert _fl == _r["feed flow (ITOM)"], (_rec, _fl)
            _net[_r["feed dataset key"].replace("{A}", ALLOC)] = ("in", _v, "t")  # 7 Dec: allocation-specific feed dataset (FT naphtha)
        else:
            _net[{"cracker_butadiene": "butadiene"}.get(_fl, _fl)] = ("out", _v, "t")
    CRK_NET[_rec], CRK_LABEL[_rec] = _net, _r["label"]
    EXPORT.append(dict(recipe=_rec, alloc="energy", products=[(fl, n.replace("{L}", _r["label"]), rp) for fl, n, rp in CRK_P if fl in _net],
                       desc=f"ITOM {_tech} mode {_mode}, rebuilt from ITOM's input/output factors."))

# 7 Dec (author): biomass gasification (ITOM gasification_of_biomass_pyro_EF), modes 1 and 4, from ITOM's factors per t dry biomass
BIO_MODES = {1: "agricultural_residue", 4: "lignocellulosic_residue"}
BIO_TECH = "gasification_of_biomass_pyro_EF"
BIO_O2, BIO_CUNC, BIO_NET = {}, {}, {}
for _m, _feed in BIO_MODES.items():
    _f = {k.split("|", 2)[2]: v for k, v in _SF.items() if k.startswith(f"{BIO_TECH}|{_m}|")}
    assert _f.get(f"in|{_feed}") == 1.0, (_m, _feed)
    _rec = f"BIO_m{_m}"
    _co, _h2, _sco2, _flue, _unc = (_f["out|syngas_CO"], _f["out|syngas_H2"], _f["out|syngas_CO2"], _f["out|flue_gas_CO2"], _f["out|uncompressed_CO2"])
    _C, _H, _O = CONST["BIO_C_WT"] / 100, CONST["BIO_H_WT"] / 100, CONST["BIO_O_WT"] / 100
    _c_gas = _co * 12 / 28 + (_sco2 + _unc) * 12 / 44  # carbon leaving the gasifier (syngas, separated CO2)
    _c_out = _c_gas + _flue * 12 / 44
    BIO_CUNC[_rec] = _C - _c_out  # unconverted carbon -> solid residue
    assert BIO_CUNC[_rec] >= 0, (_rec, "biomass carbon below ITOM carbon outputs")
    # element balance: oxygen needed for all carbon oxides and the water formed from the hydrogen not in syngas, minus biomass oxygen;
    # the gasifier's share (its carbon share) comes from air separation, the burner's share from combustion air
    _o_need = _co * 16 / 28 + (_sco2 + _flue + _unc) * 32 / 44 + (_H - _h2) * 8 - _O
    BIO_O2[_rec] = max(_o_need, 0.0) * _c_gas / _c_out * CONST["BIO_O2_FROM_ASU"]
    _net = {"syngas_CO": ("out", _co, "t"), "syngas_H2": ("out", _h2, "t"), "syngas_CO2": ("out", _sco2, "t"), "steam": ("out", _f["out|steam"], "GJ"),
            "electricity": ("in", _f["in|electricity"], "GJ"), "HT_heat": ("in", _f["in|HT_heat"], "GJ"), "flue_gas_CO2": ("out", _flue, "t"),
            "bio_transport": ("in", CONST["BIO_KM"], "t km")}
    if BIO_O2[_rec] > EPS:
        _net["oxygen"] = ("in", BIO_O2[_rec], "t")
    if CONST["BIO_CO2_UPTAKE"]:
        _net["bio_co2_uptake"] = ("in", _C * 44 / 12, "t")
    BIO_NET[_rec] = _net  # uncompressed CO2 (ITOM: to the syngas pool via additional_syngas_CO2) leaves without burden; not an output of this block
    EXPORT.append(dict(recipe=_rec, alloc="energy",
                       products=[(f, n.format(t=f"from biomass gasification, mode {_m}", A="{A}").replace("stage-based", "ITOM-based"), rp) for f, n, rp in SYN_P],
                       desc=f"ITOM {BIO_TECH} mode {_m} ({_feed.replace('_', ' ')})."))

for e in EXPORT:
    e["loop"] = e["recipe"].startswith(("MTO_", "MTA_"))
    e["alloc"] = legacy_type(e["recipe"]) if MASS else ALLOC
    tok = {"mass": "{A}", "energy": "{A}", "single": None}[e["alloc"]] if MASS else "{A}"
    e["products"] = [(f, (n.replace(", {A} allocation", "") if MASS and e["alloc"] == "single" else n.replace("{A}", e["alloc"] if MASS else ALLOC)), rp)
                     for f, n, rp in e["products"]]

# ---------------------------------------------------------------- read loop results
NET = defaultdict(dict)
ITOM_EXT = defaultdict(dict)  # ITOM's own value (extract target) per recipe and flow
TOPUP_H2 = "syngas H2 component, from additional hydrogen (por)"  # renamed 17 Nov (was "..., provisional proxy (por)"); buys from the port hydrogen market
wb = openpyxl.load_workbook(RES, data_only=True)
for r in wb["results"].iter_rows(min_row=2, values_only=True):
    rec, flow, d, unit, val = r[:5]
    if rec and d in ("in", "out") and isinstance(val, (int, float)) and abs(val) > EPS and "(sum of" not in str(flow):  # skip check rows
        NET[rec][flow] = (d, float(val), unit)
        ITOM_EXT[rec][(flow, d)] = r[6] if isinstance(r[6], (int, float)) else 0.0

for rec, net in NET.items():  # 7 Nov: merge steam levels into one net steam flow (GJ; out positive)
    lv = [f for f in STEAM_LEVELS if f in net]
    if lv:
        tot = sum(net[f][1] * (1 if net[f][0] == "out" else -1) for f in lv)
        for f in lv: del net[f]
        if abs(tot) > EPS: net["steam"] = ("out" if tot > 0 else "in", abs(tot), "GJ")
# 17 Nov (author): shredding of the waste feed and its transport to the port, per t waste (FB gasification and pyrolysis incl. ETICS).
# Added to the recipe before allocation, so they are allocated like the other inputs. Drying: sensitivity only (not added).
for rec, net in NET.items():
    if PRETREAT and rec.startswith(("FB_", "pyrolysis_")):
        w = sum(v for f, (d, v, u) in net.items() if f.endswith("_waste") and d == "in")
        assert w > EPS, (rec, "no waste feed found")
        net["elec_shredding"] = ("in", SHRED_KWH_PER_T * w, "kWh")
        net["waste_transport"] = ("in", WASTE_KM * w, "tkm")
CRK_MAIN = ("ethylene", "propylene", "butadiene", "raw_benzene", "raw_toluene", "raw_para_xylene")
for _rec, _net in CRK_NET.items():  # 7 Dec: utilities of ecoinvent steam cracking per kg main product (ITOM gives none for crackers)
    _main = sum(v for f, (d, v, u) in _net.items() if f in CRK_MAIN and d == "out")
    for _key, _c in (("crk_elec", "CRK_ELEC_KWH_PER_KG"), ("crk_air", "CRK_COMPRESSED_AIR_M3_PER_KG"), ("crk_n2", "CRK_NITROGEN_KG_PER_KG"),
                     ("crk_naoh", "CRK_NAOH_KG_PER_KG"), ("crk_water", "CRK_WATER_KG_PER_KG")):
        _net[_key] = ("in", CONST[_c] * _main, "per t basis")
    NET[_rec] = _net
NET.update(BIO_NET)  # 7 Dec: biomass gasification

# ---------------------------------------------------------------- 19 Nov (author): M3 inventory upgrades for other indicators
# All values from inventories/source/lca_additions.xlsx (constants, datasets m3_*, waste_streams); compositions from the verified stage workbooks.
# Net values are in 'dataset unit per t recipe basis' (factor 0.001 in the datasets sheet); outputs to waste treatment are 'out' (negative amounts).
if M3:
    K = CONST
    _stage_dir = PRIVATE_ROOT / "inventories/stage_workbooks" / ("itom2026" if DATA == "itom2026" else "greenfeed")
    _comp_cache = {}
    def _comp(ref):  # 'gasification:FB_1a' -> {element: t per t waste}
        if not ref:
            return {}
        if ref not in _comp_cache:
            book, sheet = ref.split(":")
            ws_ = openpyxl.load_workbook(_stage_dir / f"{book}.xlsx", data_only=True)[sheet]
            _comp_cache[ref] = {str(r[0])[5:]: float(r[3]) for r in ws_.iter_rows(values_only=True) if r[0] and str(r[0]).startswith("COMP_") and isinstance(r[3], (int, float))}
        return _comp_cache[ref]
    _lv = defaultdict(dict)  # stage levels of the loop recipes (reactor feed, internal methanol synthesis)
    for r_ in openpyxl.load_workbook(RES, data_only=True)["stage_levels"].iter_rows(min_row=2, values_only=True):
        if r_[0] and isinstance(r_[3], (int, float)):
            _lv[r_[0]][r_[1]] = float(r_[3])
    M3_LOG = []
    for rec, net in NET.items():
        mat = sum(v for f, (d, v, u) in net.items() if d == "out" and f not in NOT_POOL and f not in M3_OUT and not f.endswith("_waste")
                  and f not in ENERGY_OUT and f != "syngas_CO2" and not f.startswith("m3_"))
        waste = sum(v for f, (d, v, u) in net.items() if f.endswith("_waste") and d == "in")
        add = {}
        # infrastructure
        if rec == "MESYN":
            add["m3_infra_methanol"] = K["INFRA_METHANOL_UNIT_PER_KG"] * 1000 * mat
        elif rec.startswith(("MTO_", "MTA_", "CRK_")):  # 21 Nov (author): large plants get the ecoinvent steam-cracker value (crackers: 7 Dec)
            add["m3_infra_organics"] = K["INFRA_LARGE_UNIT_PER_KG"] * 1000 * mat
        else:
            add["m3_infra_organics"] = K["INFRA_ORGANICS_UNIT_PER_KG"] * 1000 * mat
        # methanol-synthesis catalyst (stand-alone synthesis and the internal synthesis of the MTO/MTA loops)
        meoh = mat if rec == "MESYN" else _lv.get(rec, {}).get("methanol_synthesis", 0.0)
        if meoh > 0:
            add["m3_cat_al2o3"] = K["MESYN_AL2O3_KG_PER_T"] * meoh
            add["m3_cat_cuo"] = K["MESYN_CUO_KG_PER_T"] * meoh
            add["m3_cat_zno"] = K["MESYN_ZNO_KG_PER_T"] * meoh
        # MTO / MTA zeolite, per t methanol fed to the reactor
        if rec.startswith(("MTO_", "MTA_")):
            fed = _lv[rec].get("MTO_reactor" if rec.startswith("MTO_") else "MTA_reactor")
            assert fed, (rec, "reactor feed not found in stage_levels")
            add["m3_cat_zeolite"] = K["ZEOLITE_KG_PER_T_MEOH_FED"] * fed
        # MTO caustic wash, per t ethylene + propylene
        if rec.startswith("MTO_"):
            olef = sum(net[f][1] for f in ("ethylene", "propylene") if f in net and net[f][0] == "out")
            add["m3_naoh"] = add.get("m3_naoh", 0.0) + K["MTO_NAOH_KG_PER_T_OLEFIN"] * olef
        # pyrolysis-oil hydrotreating catalyst
        if "pyl_oil" in net and net["pyl_oil"][0] == "out":
            cat = K["HYDROTREAT_CAT_KG_PER_T_OIL"] * net["pyl_oil"][1]
            add["m3_cat_al2o3"] = add.get("m3_cat_al2o3", 0.0) + cat * K["HYDROTREAT_SHARE_AL2O3"]
            add["m3_cat_moo3"] = cat * K["HYDROTREAT_SHARE_MOO3"]
            add["m3_cat_cobalt"] = cat * K["HYDROTREAT_SHARE_COBALT"]
        # water-gas-shift catalyst: FB b-variants and the cracker-HFO gasifier mode 2, per t syngas H2
        if (rec.startswith("FB_") and rec.endswith("b")) or rec == "CRHFO_m2":
            h2 = net["syngas_H2"][1] if "syngas_H2" in net and net["syngas_H2"][0] == "out" else 0.0
            add["m3_cat_fe2o3"] = K["WGS_FE2O3_KG_PER_T_H2"] * h2
            add["m3_cat_cr"] = K["WGS_CR_KG_PER_T_H2"] * h2
            add["m3_cat_cuo"] = add.get("m3_cat_cuo", 0.0) + K["WGS_CUO_KG_PER_T_H2"] * h2
        # waste-conversion recipes: bed sand, ash, chlorine removal, condensate
        if rec.startswith(("FB_", "pyrolysis_")):
            ws_row = WASTE_STREAMS[rec]
            comp = _comp(ws_row["composition from (stage-workbook sheet)"])
            if rec.startswith("FB_"):
                add["m3_bed_sand"] = K["BED_SAND_KG_PER_T_WASTE"] * waste
            add["m3_bottom_ash"] = 1000 * comp.get("ash", 0.0) * waste
            cl = 1000 * comp.get("Cl", 0.0) * waste
            if cl > 0:
                add["m3_quicklime"] = K["CL_QUICKLIME_KG_PER_KG_CL"] * cl
                add["m3_naoh"] = add.get("m3_naoh", 0.0) + K["CL_NAOH_KG_PER_KG_CL"] * cl
                add["m3_haz_residue"] = K["CL_RESIDUE_KG_PER_KG_CL"] * cl
            if ws_row["condensate (t per t waste)"]:
                add["m3_condensate"] = float(ws_row["condensate (t per t waste)"]) * waste
        if rec.startswith("BIO_"):  # 7 Dec: biomass ash plus unconverted carbon to bottom-ash treatment; chlorine removal as for the waste gasifiers
            add["m3_bottom_ash"] = 1000 * (K["BIO_ASH_WT"] / 100 + BIO_CUNC[rec])
            cl = 1000 * K["BIO_CL_WT"] / 100
            add["m3_quicklime"] = K["CL_QUICKLIME_KG_PER_KG_CL"] * cl
            add["m3_naoh"] = add.get("m3_naoh", 0.0) + K["CL_NAOH_KG_PER_KG_CL"] * cl
            add["m3_haz_residue"] = K["CL_RESIDUE_KG_PER_KG_CL"] * cl
        # non-CO2 emissions of burned process gas (flue-gas CO2 only)
        if "flue_gas_CO2" in net and net["flue_gas_CO2"][1] > EPS:
            nm3 = K["FLUE_NM3_PER_KG_CO2"] * 1000 * net["flue_gas_CO2"][1]
            add["m3_nox"] = K["NOX_MG_PER_NM3"] * nm3 / 1e6
            add["m3_co"] = K["CO_MG_PER_NM3"] * nm3 / 1e6
            add["m3_pm25"] = K["DUST_MG_PER_NM3"] * nm3 / 1e6
        for f, v in add.items():
            if v > 0:
                net[f] = ("out" if f in M3_OUT else "in", v, "per t basis")
        M3_LOG.append((rec, {f: round(v, 6) for f, v in add.items() if v > 0}))
for e in ([] if MASS else EXPORT):  # co-product activities for the energy outputs of each technology (not in the mass/credit method)
    net = NET.get(e["recipe"], {})
    for f in ENERGY_OUT:
        if f in net and net[f][0] == "out":
            n, rp = COPROD[f]
            e["products"].append((f, n.format(t=tech_label(e["recipe"]), A=ALLOC), rp))

HDR = ["name", "amount", "location", "unit", "categories", "type", "uncertainty type", "loc", "scale", "comment", "negative", "reference product"]


# Documentation only. Numerical exchanges and activity identities are unchanged.
DATA_DESCRIPTION = ("Data: ITOM process calculations, October 2026 version." if DATA == "itom2026"
                    else "Data: GreenFeed scenario-factor version.")
CONFIDENTIALITY = "Detailed ITOM process data are confidential within TRANSIENCE."
ITOM_CITATION = "ITOM Petchem Model Data (Zenodo 15773104)"
BRIDGE_CITATION = "EU-China BRIDGE Chemical Inventory (Zenodo 15342220)"
KIT_CITATION = "KIT (2025), Modelling of chemical recycling technologies, GreenFeed"


def public_sources(rec):
    waste = rec.startswith(("FB_", "pyrolysis_", "CRHFO_"))
    sources = [ITOM_CITATION, KIT_CITATION if waste else BRIDGE_CITATION]
    if rec.startswith("CRK_"):
        sources = [ITOM_CITATION, "ecoinvent 3.12 steam cracking (utilities)"]
    if rec.startswith("BIO_"):
        sources = [ITOM_CITATION, "Phyllis2 database (TNO), record #424 (biomass composition)"]
    if rec == "FB_11a" or rec.startswith("pyrolysis_1_m"):
        sources.append(BRIDGE_CITATION)
    return "; ".join(sources)


def process_description(rec):
    mode = rec.rsplit("_m", 1)[1] if "_m" in rec else "1"
    if rec.startswith("MTO_"):
        return (f"Methanol-to-olefins production with methanol recycling, operating mode {mode}. "
                "Built stage by stage from ITOM process calculations: MTO reactor, heavy-by-product gasification and the methanol-synthesis loop.")
    if rec.startswith("MTA_"):
        return (f"Retrofitted methanol-to-aromatics production with methanol recycling, operating mode {mode}. "
                "Built stage by stage from ITOM process calculations: MTA reactor, ethane and propane crackers, heavy-by-product gasification and the methanol-synthesis loop.")
    if rec == "MESYN":
        return "Methanol synthesis from syngas, operating mode 1. Built stage by stage from ITOM process calculations, including the additional fresh hydrogen requirement."
    if rec.startswith("BIO_"):
        return (f"Biomass gasification (pyrolysis and entrained-flow gasification), ITOM mode {mode}. From ITOM's input/output factors per t dry biomass. "
                "One generic residue composition (wheat straw) for the element balance; ITOM uses identical yields for all biomass modes.")
    if rec.startswith("CRK_"):
        return (f"Steam cracking, {CRK_LABEL[rec]}. One block from ITOM's input/output factors per t feed (ITOM technology data); the furnaces burn the cracker's own off-gas "
                "(flue CO2 from ITOM). Utilities (electricity, compressed air, nitrogen, NaOH, deionised water) from ecoinvent steam cracking per kg of main product.")
    if rec.startswith("CRHFO_"): technology = "Stand-alone gasification of heavy cracker by-products"
    elif rec.startswith("FB_"): technology = "Fluidised-bed plastic-waste gasification, technology " + rec.split("_m")[0]
    elif rec == "pyrolysis_ETICS": technology = "Pyrolysis of external thermal insulation composite system waste (ETICS), recovering aromatic products"
    else: technology = "Plastic-waste pyrolysis, technology " + rec.removeprefix("pyrolysis_").split("_m")[0]
    description = f"{technology}, operating mode {mode}. Built from KIT (2025) data supplied through ITOM, one block per technology."
    if rec in ("pyrolysis_5_2", "pyrolysis_7_2", "pyrolysis_9_2", "pyrolysis_14_2"):
        description += " The solid pyrolysis residue is gasified to syngas (KIT, Stapf 2025); the pyrolysis gas is burned for process heat."
    elif rec.startswith("pyrolysis_") and rec != "pyrolysis_ETICS":
        description += (" Pyrolysis gas is burned on site; exported electricity and steam receive avoided-production credits." if MASS else
                        " Pyrolysis gas is burned on site; exported electricity and steam are co-products.")
    return description


def public_exchange_comment(flow, rec):
    if flow.startswith(("m3_", "crk_", "bio_")):  # crk_, bio_: 7 Dec, cracker feeds and utilities, biomass flows
        return DS[flow][6]
    if flow == "flue_gas_CO2" and rec.startswith("BIO_"):
        return DS["bio_flue_CO2"][6]
    if flow == "oxygen" and rec.startswith("BIO_"):
        return ("Gasifier oxygen by element balance (wheat-straw composition, Phyllis2 #424): oxygen for all carbon oxides and for the water formed, minus the biomass oxygen; "
                "gasifier share by its share of the carbon (the rest comes from combustion air). Supplied as gaseous oxygen from on-site air separation (electricity only).")
    if not MASS and flow in PORT:
        return f"Supplied through a port supply placeholder; in NL it is replaced by 'market for {flow} (por)'. Without the port market the placeholder supplies the background dataset."
    if flow == "oxygen":
        basis = ("Oxygen estimated by element balance from the waste composition (KIT data, Stapf 2025; ITOM waste data)." if rec.startswith("FB_") else
                 "Oxygen for the gasification of the pyrolysis residue, provisional estimate: oxygen-blown gasification of the share of the waste carbon that ends in the syngas (no published oxygen value for this step)." if rec.startswith("pyrolysis_") else
                 "Gasifier oxygen estimated by element balance.")
        return basis + " Supplied as gaseous oxygen from on-site air separation (electricity only)."
    if flow in ("syngas_CO", "syngas_H2", "syngas_CO2"):
        component = {"syngas_CO": "CO", "syngas_H2": "H2", "syngas_CO2": "CO2"}[flow]
        return f"Syngas {component} input through a dedicated supply placeholder. In pool configurations, the placeholder is replaced in NL by the corresponding port syngas-component market; otherwise it supplies the commodity proxy."
    if flow in ("steam", "steam_LP", "steam_MP", "steam_HP"):
        return ("Net steam, general chemical-industry steam dataset; pressure levels are not distinguished. Positive input supplies steam; negative input credits avoided steam production." if MASS else
                "Net steam demand, supplied by the general chemical-industry steam dataset; pressure levels are not distinguished.")
    return {
        "methanol": "Methanol input; the selected port-market replacement and supplier-linking rules determine its supplier.",
        "electricity": "Net electricity demand, converted from GJ to kWh." + (" Negative input credits net electricity export on the same market." if MASS else ""),
        "HT_heat": ("Exported high-temperature heat credited by avoided natural-gas industrial heat production (negative input)." if MASS else "High-temperature heat demand, supplied by natural-gas industrial heat."),
        "stored_CO2": "Captured CO2 sent to compression, transport and storage. Treatment-service burdens are included; no separate storage credit is assigned.",
        "flue_gas_CO2": "Direct CO2 emission to air, labelled fossil. The carbon origin is not resolved in this inventory.",
        "unavoidable_CO2": "Residual CO2 emission from waste treatment with capture, labelled fossil. The carbon origin is not resolved in this inventory.",
        "cracker_HFO": "Heavy cracker by-products represented provisionally by a heavy-fuel-oil market; this proxy assigns an upstream burden to that input.",
        "water_reaction": "Reaction water sent to wastewater treatment; 1 tonne is represented by 1 cubic metre. The sign follows the wastewater-treatment dataset convention.",
        "hydrogen": "Hydrogen for pyrolysis-oil hydrogenation (mass set: generic low-pressure hydrogen market; energy and economic sets: port hydrogen market through the placeholder).",
        "elec_shredding": f"Electricity for shredding the waste feed before conversion: {SHRED_KWH_PER_T:g} kWh per t waste (JRC 2023, mean of granulator datasets). Feed particle size not documented; drying not included.",
        "waste_transport": f"Transport of the waste feed to the port: {WASTE_KM:g} km by lorry, per t waste (assumption; ITOM gives no distance).",
        "methane": f"Methane represented by high-pressure natural gas, using a density of {NG_DENSITY:g} kg per standard cubic metre. Combustion CO2 is included separately in the direct-emission flows.",
    }[flow]


def public_activity_comment(e, product, reference_product, net, allocation, extra):
    rec = e["recipe"]
    if rec == "MESYN": basis = "Calculation basis: 1 tonne of methanol produced."
    elif rec.startswith(("MTO_", "MTA_")): basis = "Calculation basis: 1 tonne of external methanol."
    elif rec.startswith("CRHFO_"): basis = "Calculation basis: 1 tonne of heavy cracker by-products."
    elif rec.startswith("BIO_"): basis = "Calculation basis: 1 tonne of dry biomass residue."
    elif rec.startswith("CRK_"): basis = "Calculation basis: 1 tonne of cracker feed."
    else: basis = "Calculation basis: 1 tonne of waste feed."
    labels = {"raw_para_xylene": "raw p-xylene", "raw_benzene": "raw benzene", "raw_toluene": "raw toluene", "cracker_H2": "hydrogen", "styrene_monomer": "styrene", "pyl_oil": "hydrogenated pyrolysis oil", "syngas_CO2": "syngas CO2", "syngas_CO": "syngas CO", "syngas_H2": "syngas H2"}
    allocation = allocation.replace("of the recipe", "of the process").replace("recipe flow", "process flow")
    for internal in sorted(labels, key=len, reverse=True): allocation = allocation.replace(internal, labels[internal])
    extra = extra.replace("stored_CO2", "captured CO2 sent to storage").replace("flue_gas_CO2", "direct CO2 emissions")
    unit = {"steam": "1 MJ of", "HT_heat": "1 MJ of", "electricity": "1 kWh of"}.get(product, "1 kg of")
    notes = [DATA_DESCRIPTION, process_description(rec), basis, f"Inventory normalized to {unit} {({'steam': 'steam', 'HT_heat': 'high-temperature heat', 'electricity': 'electricity'} | labels).get(product, reference_product)}.", allocation + extra,
             ("Exported steam and high-temperature heat receive avoided-production credits before allocation (negative inputs). Captured CO2 receives compression, transport and storage burdens, without a separate storage credit." if MASS else "Exported steam, high-temperature heat and electricity are co-products that share the burden; no avoided-production credits. Captured CO2 receives compression, transport and storage burdens, without a separate storage credit."),
             "Emissions-trading allowances are excluded as bookkeeping flows.",
             (("Included (rough proxies, see exchange comments): plant infrastructure, catalysts where relevant, NOx/CO/dust from burned process gas" +
               ("; for waste feeds also shredding, transport and, where applicable, bed material, chlorine removal, ash and condensate treatment" if rec.startswith(("pyrolysis_", "FB_")) else "") +
               ". Excluded: process water and cooling water.") if M3 else
              ("Excluded: catalysts, infrastructure, process water and cooling water" +
               (", ash disposal, condensate treatment and non-CO2 emissions from residue incineration. Residue-incineration CO2 is included in the direct-emission flows." if rec.startswith("pyrolysis_") else ".")))]
    if rec.startswith(("MTO_", "MTA_", "CRHFO_")): notes.append("Gasifier oxygen is estimated by element balance.")
    if rec.startswith("BIO_"):
        notes.append("Biomass residue enters without upstream burden (cut-off); transport to the port included. Biogenic carbon: uptake from air in the input, "
                     "direct CO2 labelled non-fossil. " + ("Gasifier oxygen by element balance (gasifier share by carbon). " if CONST["BIO_O2_FROM_ASU"] else
                     "Gasifier oxygen assumed to be included in ITOM's electricity (air separation and compression; to be confirmed). ") +
                     "The uncompressed CO2 sent to the syngas pool leaves without burden.")
    if rec.startswith("FB_"):
        notes.append("Waste feed enters without upstream burden under the cut-off approach.")
        notes.append("Oxygen estimated by element balance from the waste composition (KIT data, Stapf 2025; ITOM waste data); compositions derived from heating values are provisional.")
    if rec.startswith("pyrolysis_"):
        notes.append("Waste feed enters without upstream burden under the cut-off approach. Steam inputs and outputs are netted using the same supplier dataset.")
        if rec in ("pyrolysis_5_2", "pyrolysis_7_2", "pyrolysis_9_2", "pyrolysis_14_2"): notes.append("Oxygen for the syngas-production step is a provisional estimate.")
        notes.append("The aromatic products are not connected to downstream port demand in this configuration." if rec == "pyrolysis_ETICS" else "Pyrolysis oil is not connected to downstream port demand in this configuration.")
    if product.startswith("syngas_"): notes.append("This component supplies the port syngas markets where the selected scenario configuration includes this technology.")
    if product == "syngas_CO2": notes.append("No joint-process burden is allocated to the CO2 component (heating value and price set to zero).")
    if product in ("steam", "HT_heat", "electricity"): notes.append("Co-product not yet linked to port consumers.")
    return " ".join(notes + ["Sources: " + public_sources(rec) + ".", CONFIDENTIALITY])


def exch(flow, amount, rec):
    if flow == "flue_gas_CO2" and rec.startswith("BIO_"):
        flow = "bio_flue_CO2"  # 7 Dec: biogenic carbon
    ds = DS[flow]
    name, loc, unit, rp, fac, typ, cm = ds
    return [name, amount * fac, loc, unit, ("natural resource::in air" if flow == "bio_co2_uptake" else "air") if typ == "biosphere" else None, typ, None, None, None, public_exchange_comment(flow, rec), None, rp]


blocks, checks = [], []
CCS_ELIG = []  # 24 Nov: eligible flue CO2 for the flue-gas capture step (CL 2035-2050)
CCS_OWN = tuple(x.strip() for r in CCS_EMITTERS if r["activity"].startswith("stage-based") for x in r["recipes (own blocks)"].split(","))
LABEL = {"cracker_HFO": "cracker heavy by-products", "raw_para_xylene": "raw p-xylene", "raw_benzene": "raw benzene", "raw_toluene": "raw toluene", "cracker_H2": "hydrogen", "styrene_monomer": "styrene",
         "pyl_oil": "pyrolysis oil", "syngas_CO2": "syngas CO2", "syngas_CO": "syngas CO", "syngas_H2": "syngas H2", "HT_heat": "HT heat"}
for e in EXPORT:
    rec = e["recipe"]
    net = NET[rec]
    if not net:
        print("SKIP (no results):", rec)
        continue
    prods = {f for f, _, _ in e["products"]}
    extra = ""
    if e["loop"] and "syngas_CO2" in net and net["syngas_CO2"][0] == "out":
        # surplus syngas CO2 of the loop (CO limits methanol synthesis): tiny; sent with the captured CO2 (mode 2) or to air (AI choice, 28 Oct)
        d, v, u = net.pop("syngas_CO2")
        tgt = "stored_CO2" if "stored_CO2" in net else "flue_gas_CO2"
        net[tgt] = ("out", net.get(tgt, ("out", 0.0, "t"))[1] + v, "t")
        extra = f" Surplus syngas CO2 of the loop ({v:.2e} t per t methanol) added to {tgt}."
    pool = {f: v for f, (d, v, u) in net.items() if d == "out" and f not in NOT_POOL and not f.endswith("_waste") and not (MASS and f in ENERGY_OUT)}
    WEIGHT_R = weights(rec)
    if e["loop"]:
        unexpected = [f for f in pool if f.startswith("syngas")]
        assert not unexpected, (rec, unexpected)
    missing = [f for f in pool if f not in WEIGHT_R]
    assert not missing, (rec, missing)
    tot = sum(v * WEIGHT_R[f] for f, v in pool.items())
    share = {f: WEIGHT_R[f] / tot for f in pool}  # per t (material) or per GJ (energy) of output f
    basis = "t waste" if rec.startswith(("FB_", "pyrolysis_")) else ("t cracker by-products" if rec.startswith("CRHFO_") else ("t methanol" if rec == "MESYN" else ("t dry biomass" if rec.startswith("BIO_") else ("t cracker feed" if rec.startswith("CRK_") else "t external methanol"))))
    unit_w = "EUR" if ALLOC == "economic" else ("t" if MASS and e["alloc"] == "mass" else "GJ")
    parts = ", ".join(f"{LABEL.get(f, f)} {v:.4f} {'GJ' if f in ENERGY_OUT else 't'} x {WEIGHT_R[f]:.2f}" for f, v in sorted(pool.items()))
    if len(pool) == 1:
        alloc_txt = "Single output; no allocation."
    elif MASS:
        alloc_txt = ((f"Mass allocation over all material products. " if e["alloc"] == "mass" else "Energy allocation by lower heating value (GJ/t) over the products. ")
                     + f"Outputs per {basis} with their weights: {parts}; total {tot:.4f} {unit_w}. Share of output i = amount_i x weight_i / {tot:.4f}."
                     + (" Captured-CO2 component: weight zero, no burden." if "syngas_CO2" in pool else ""))
    else:
        alloc_txt = ((f"Energy allocation: materials by lower heating value (GJ/t), steam, heat and electricity by their energy (GJ). " if ALLOC == "energy" else
                      f"Economic allocation with 2025 prices (EUR/t for materials, EUR/GJ for steam, heat and electricity). ")
                     + f"Outputs per {basis} with their weights: {parts}; total {tot:.4f} {unit_w}. Share of output i = amount_i x weight_i / {tot:.4f}."
                     + (" Captured-CO2 component: weight zero, no burden." if "syngas_CO2" in pool else "")
                     + (" Sensitivity: high-temperature heat weight set to zero (no share of the burden)." if HT_ZERO and "HT_heat" in pool else ""))
    shares_out = {f: pool[f] * WEIGHT_R[f] / tot for f in pool}
    for f, name, rp in e["products"]:
        if f not in pool:
            print("WARN product missing:", rec, f)
            continue
        unit, uf = UNIT.get(f, ("kilogram", 1.0))
        rows = [[name, 1, "NL", unit, None, "production", None, None, None, "Reference product.", None, rp]]
        sf = share[f] * uf
        if sf > 0:
            for flow, (d, v, u) in sorted(net.items()):
                if flow in pool:
                    continue  # outputs of the pool are allocated, not exchanges
                if flow.endswith("_waste"):
                    continue  # waste feed: burden-free under cut-off
                sign = 1 if d == "in" else -1
                if flow in ("flue_gas_CO2", "unavoidable_CO2", "stored_CO2"):
                    sign = 1  # outputs to the environment or to the storage service
                if flow not in DS:
                    print("WARN unmapped flow:", rec, flow, d, v)
                    continue
                if flow == "syngas_H2" and d == "in":
                    # author, 3 Nov: H2 beyond ITOM's own value (fresh-H2 correction, Zang 2021) is not in ITOM's pool volumes -> from outside the pool
                    h2_pool = min(v, ITOM_EXT[rec].get((flow, d), 0.0))
                    if h2_pool > EPS:
                        rows.append(exch(flow, h2_pool * sf, rec))
                    if v - h2_pool > EPS:
                        rows.append([TOPUP_H2, (v - h2_pool) * sf, "NL", "kilogram", None, "technosphere", None, None, None,
                                     "Additional fresh hydrogen for methanol synthesis, beyond the hydrogen represented by ITOM syngas-pool volumes. Supplied separately from the pool through the additional-hydrogen commodity proxy.", None, "syngas, H2 component (por)"])
                    continue
                assert MASS or not (flow in ENERGY_OUT and d == "out"), (rec, flow)  # energy outputs are co-products, never credits (7 Nov)
                rows.append(exch(flow, sign * v * sf, rec))
                if flow == "flue_gas_CO2" and rec.startswith(CCS_OWN):
                    CCS_ELIG.append({"activity": name, "location": "NL", "reference_product": rp, "recipe": rec, "eligible_CO2_kg_per_unit": sign * v * sf,
                                     "flow": "all direct CO2 labels, captured in proportion (decision 7 Dec)", "label_in_inventory": DS["bio_flue_CO2" if rec.startswith("BIO_") else "flue_gas_CO2"][0],
                                     "basis": "flue_gas_CO2 exchange of the stage-based block (after allocation)"})
        meta = [["Activity", name], ["comment", public_activity_comment(e, f, rp, net, alloc_txt + f" Share of this output: {shares_out[f]:.2%}.", extra)],
                ["location", "NL"], ["production amount", 1], ["reference product", rp],
                ["source", public_sources(rec) + ". " + CONFIDENTIALITY],
                ["type", "process"], ["unit", unit], ["Exchanges"], HDR]
        blocks.append(meta + rows)
        checks.append(dict(recipe=rec, product=f, activity=name, alloc=e["alloc"], factor=sf, share=shares_out[f], **{x[0]: x[1] for x in rows[1:]}))

# ---------------------------------------------------------------- syngas pool helpers (author, 3 Nov: D2, D4a)
SRC = ["source", ITOM_CITATION + ". " + CONFIDENTIALITY]
def simple_block(name, rp, comment, inputs, interface=True, out_unit="kilogram"):
    rows = [[name, 1, "NL", out_unit, None, "production", None, None, None, "Reference product.", None, rp]]
    for nm, loc, unit, prod, *amt in inputs:
        rows.append([nm, amt[0] if amt else 1.0, loc, unit, None, "technosphere", None, None, None, amt[1] if amt else "1 kg per kg.", None, prod])
    return [["Activity", name], ["comment", DATA_DESCRIPTION + " " + comment +
            (" No physical operating mode: one-to-one supply interface, normalized to 1 unit of product; no allocation within the interface. "
             "The selected upstream supplier carries the production burden." if interface else " Normalized to 1 unit of product; no allocation.") + " Sources: " + ITOM_CITATION + ". " + CONFIDENTIALITY], ["location", "NL"], ["production amount", 1], ["reference product", rp], SRC,
            ["type", "process"], ["unit", out_unit], ["Exchanges"], HDR] + rows
COMP = {"syngas_CO": "CO", "syngas_H2": "H2", "syngas_CO2": "CO2"}
for f, c in COMP.items():
    blocks.append(simple_block(DS[f][0], DS[f][3],
        f"Placeholder bought by the stage-based consumers (methanol from syngas, MTO/MTA make-up). With the syngas pool, premise replaces it in NL by "
        f"'market for syngas, {c} component (por)'; without the pool it supplies the commodity proxy '{SYN_PROXY[f][0]}' ({SYN_PROXY[f][1]}).", [SYN_PROXY[f]]))
TOPUP = {"syngas_H2": (TOPUP_H2, "additional_syngas_H2", "hydrogen"),
         "syngas_CO2": ("syngas CO2 component, from additional biogenic CO2, provisional (por)", "additional_syngas_CO2", "CO2")}
ELEC = (DS["electricity"][0], DS["electricity"][1], DS["electricity"][2], DS["electricity"][3])
blocks.append(simple_block(TOPUP_H2, DS["syngas_H2"][3],
    "ITOM technology additional_syngas_H2: hydrogen added to the PoR syngas pool. PROVISIONAL: supplied by the commodity proxy "
    f"'{SYN_PROXY['syngas_H2'][0]}' ({SYN_PROXY['syngas_H2'][1]}). Matches the fossil-based hydrogen supply of the Carbon Looping scenario; in the Open Carbon Economy "
    "scenario the hydrogen is a by-product (limitation of a single supplier)." if MASS else
    "ITOM technology additional_syngas_H2: pure hydrogen from the port added to the syngas pool; also the additional fresh hydrogen of methanol synthesis. Supplied by the port hydrogen market.",
    [SYN_PROXY["syngas_H2"]] if MASS else [(PORT["hydrogen"][0], "NL", "kilogram", PORT["hydrogen"][1])]))
blocks.append(simple_block(TOPUP["syngas_CO2"][0], DS["syngas_CO2"][3],
    "ITOM technology additional_syngas_CO2: uncompressed CO2 of non-fossil origin added to the PoR syngas pool (biomass gasification in Carbon Looping, "
    "PLA fermentation in Open Carbon Economy). The CO2 is a by-product of those processes and enters without upstream burden; only its compression is included "
    f"(PROVISIONAL value {CO2_TOPUP_KWH_PER_KG} kWh per kg, to verify).",
    [ELEC + (CO2_TOPUP_KWH_PER_KG, "Electricity for CO2 compression (provisional value).")], interface=False))
CCS_ACT, CCS_RP = "carbon dioxide, captured from flue gas, port (por)", "carbon dioxide, captured from flue gas (por)"
if not MASS:  # 24 Nov (author; supervisor agreed option b): flue-gas capture service per kg CO2 captured; ITOM energy + MEA materials
    _K = CONST
    _ccs = [(PORT["steam"][0], "NL", "megajoule", PORT["steam"][1], _K["CCS_STEAM_GJ_PER_T"], "Steam for capture (solvent regeneration), from the port steam market (ITOM CCS_on_flue_gas)."),
            ELEC + (_K["CCS_ELEC_KWH_PER_T"] / 1000, "Electricity for capture and compression (ITOM CCS_on_flue_gas).")]
    for _key, _c in (("ccs_mea", "CCS_MEA_KG_PER_T"), ("ccs_activated_carbon", "CCS_ACTIVATED_CARBON_KG_PER_T"), ("m3_naoh", "CCS_NAOH_KG_PER_T"), ("ccs_water", "CCS_WATER_KG_PER_T")):
        _ccs.append(DS[_key][:4] + (_K[_c] / 1000, DS[_key][6] if _key != "m3_naoh" else "NaOH of flue-gas capture (MEA process)."))
    _ccs.append(DS["ccs_spent_solvent"][:4] + (-_K["CCS_SPENT_SOLVENT_KG_PER_T"] / 1000, DS["ccs_spent_solvent"][6]))
    _ccs.append(DS["stored_CO2"][:4] + (1.0, "Captured CO2 to compression, transport and storage, 1 kg per kg captured."))
    blocks.append(simple_block(CCS_ACT, CCS_RP,
        f"Flue-gas CO2 capture (amine/MEA) for port emitters, per kg CO2 captured and stored. Used only in the Carbon Looping scenario 2035-2050 (ITOM CCS_on_flue_gas), "
        f"where {_K['CCS_CAPTURE_RATE']:.0%} of each listed emitter's flue CO2 is captured; the rest stays emitted at the emitter. Energy from ITOM, materials from the MEA capture dataset of premise.",
        _ccs, interface=False))
H2_SUP, CH4_SUP = [], []  # (key, variable, activity name)
if not MASS:
    for _f, (_n, _rp, _u, _bg, _fac) in PORT.items():
        blocks.append(simple_block(_n, _rp, f"Placeholder bought by our port activities. With the port {_f} market, premise replaces it in NL by 'market for {_f} (por)'; "
                                   f"without it, it supplies '{_bg[0]}' ({_bg[1]}).", [(_bg[0], _bg[1], _bg[2], _bg[3], _fac, "Background supply (used only without the port market).")], out_unit=_u))
    # 17 Nov (author): port steam market for all port activities
    if STEAM_ALL: blocks.append(simple_block(STEAM_OUT, PORT["steam"][1],
        "Outside supplier of the port steam market: steam bought by the listed port activities beyond the steam co-produced by the stage-based technologies "
        "(share = buyer demand minus own production). " + ("Supplied by the port steam activity already used by the existing port inventories" if OUTSIDE_STEAM == "nl" else
        "Supplied by the general European chemical-industry steam market (sensitivity)") + "; not relinked to the port market.",
        [(DS["steam_outside"][:4] if OUTSIDE_STEAM == "nl" else PORT["steam"][3]) + (1.0, "1 MJ per MJ.")], out_unit="megajoule"))
    if STEAM_ALL: blocks.append(simple_block(STEAM_KG_IF, "steam, in chemical industry (por)",
        f"Interface for port activities that buy steam in kilograms (PET): {STEAM_MJ_PER_KG} MJ of port steam per kg steam, the conversion used by ecoinvent's "
        "'steam production, in chemical industry' (RER). Keeps the buyer's kg amount unchanged.",
        [(PORT["steam"][0], "NL", "megajoule", PORT["steam"][1], STEAM_MJ_PER_KG, f"{STEAM_MJ_PER_KG} MJ per kg steam (ecoinvent conversion).")]))
    H2RP, H2BG = PORT["hydrogen"][1], PORT["hydrogen"][3]
    def _h2(name, comment, inputs, key, var):
        blocks.append(simple_block(name, H2RP, comment, inputs, interface=False)); H2_SUP.append((key, var, name))
    _h2("hydrogen, by-product of chlor-alkali electrolysis (por)", "ITOM technology chlorine_production_BAT. Hydrogen co-product of the ecoinvent membrane-cell dataset, with ecoinvent's allocation as it is (not documented in the dataset description).",
        [("chlor-alkali electrolysis, membrane cell", "RER", "kilogram", "hydrogen, gaseous, low pressure", 1.0, "1 kg per kg.")], "hydrogen_chlorine", "Material Input|hydrogen|chlorine_production_BAT")
    _h2("hydrogen, by-product of styrene production (por)", "ITOM technology styrene_default. Hydrogen co-product of the ecoinvent ethylbenzene-dehydrogenation dataset, with ecoinvent's allocation as it is.",
        [("styrene production, from ethyl benzene dehydrogenation", "RER", "kilogram", "hydrogen, gaseous, low pressure", 1.0, "1 kg per kg.")], "hydrogen_styrene", "Material Input|hydrogen|styrene_default")
    _h2("hydrogen, from hydrogen supply, generic proxy (por)", "ITOM technology hydrogen_supply (origin not specified by ITOM). PROVISIONAL: generic European hydrogen market (mostly steam methane reforming).",
        [H2BG + (1.0, "1 kg per kg.")], "hydrogen_supply", "Material Input|hydrogen|hydrogen_supply")
    _h2("hydrogen, attributed to toluene extraction, generic market (por)", "ITOM technology toluene_extraction. ITOM (19 Nov): this hydrogen is refinery-reformer hydrogen bundled into the extraction step, not produced in the port; supplied by the generic European hydrogen market, like imported hydrogen (author, 19 Nov).",
        [H2BG + (1.0, "1 kg per kg.")] if TOL_H2_GENERIC else [], "hydrogen_toluene_extraction", "Material Input|hydrogen|toluene_extraction")
    _h2(f"hydrogen, from naphtha-cracker off-gas via membrane separation, {ALLOC} allocation (por)", "ITOM technology hydrogen_separation_membrane, share fed by the retrofitted naphtha cracker (mode 1). "
        "Cracker off-gas hydrogen from our rebuilt cracker block, 1 kg per kg (ITOM use/production ratio not checked for this cracker); membrane energy not included.",
        [(f"hydrogen in cracker off-gas, naphtha cracker retrofit, mode 1, ITOM-based, {ALLOC} allocation (por)", "NL", "kilogram", "cracker hydrogen (por)", 1.0, "1 kg cracker hydrogen per kg hydrogen.")], "hydrogen_membrane_naphtha_cracker", "Material Input|hydrogen|hydrogen_separation_membrane|from|retrofit_naphtha_cracker|mode1")
    for m in (1, 2):
        src = f"hydrogen in cracker off-gas, MTA retrofit, mode {m}, stage-based, {ALLOC} allocation (por)"
        _h2(f"hydrogen, from MTA off-gas via membrane separation, mode {m}, {ALLOC} allocation (por)", "ITOM technology hydrogen_separation_membrane, share fed by MTA (proportional to cracker-hydrogen production). "
            f"{CONST['MEMBRANE_H2_PER_KG']:g} kg off-gas hydrogen per kg pure hydrogen (ITOM use/production ratio); membrane energy not included.",
            [(src, "NL", "kilogram", "cracker hydrogen (por)", CONST["MEMBRANE_H2_PER_KG"], f"ITOM: {CONST['MEMBRANE_H2_PER_KG']:g} kg cracker hydrogen per kg hydrogen.")], f"hydrogen_membrane_mta_mode{m}",
            f"Material Input|hydrogen|hydrogen_separation_membrane|from|retrofit_MTA_with_loop|mode{m}")
        CH4_SUP.append((f"methane_mta_mode{m}", f"Intermediate Product_by_product|methane|retrofit_MTA_with_loop|mode{m}", f"methane, MTA retrofit, mode {m}, stage-based, {ALLOC} allocation (por)"))
    # 7 Dec: by-product methane of the retrofitted naphtha cracker from our rebuilt block (only mode 1 produces methane)
    CH4_SUP.append(("methane_naphtha_cracker", "Intermediate Product_by_product|methane|retrofit_naphtha_cracker", f"methane, naphtha cracker retrofit, mode 1, ITOM-based, {ALLOC} allocation (por)"))
blocks.append(simple_block(O2_ACTIVITY, "oxygen, gaseous (por)",
    f"Gaseous oxygen from on-site cryogenic air separation at the gasifier. Electricity only ({O2_KWH_PER_KG} kWh per kg O2); air separation plant not included.",
    [ELEC + (O2_KWH_PER_KG, "Electricity of air separation.")], interface=False))

# ---------------------------------------------------------------- version stamp (author, 4 Nov): first words of every own activity comment
if STAMP:
    for b in blocks:
        row = next(r for r in b if r[0] == "comment")
        row[1] = f"{STAMP}. {row[1]}"

# ---------------------------------------------------------------- write workbooks
def write(ws, start, blocks_):
    r = start
    for b in blocks_:
        for row in b:
            for c, v in enumerate(row):
                ws.cell(row=r, column=c + 1, value=v)
            r += 1
        r += 1
    return r


wb = openpyxl.Workbook()
ws = wb.active
ws.title = "Sheet1"
for c, v in enumerate(["database", "chemical", "cutoff", 12]):  # header row as in the reference lci-itom_por.xlsx
    ws.cell(row=1, column=c + 1, value=v)
write(ws, 3, blocks)
f_own = OUT / (f"lci_{VAR}_standalone.xlsx" if VAR else f"lci-itom_stage_based_{DATA}.xlsx")
wb.save(f_own)
print("wrote", f_own, len(blocks), "activities")

REFV = {}
REF = opt.get("--ref") or opt.get("--refa")  # reference workbook (lca_transience repository)
if REF:
    tw = openpyxl.load_workbook(REF, data_only=True)  # saved values: formulas would lose their results on save (smoke test 3 Nov)
    ts = tw.active
    last = max(r for r in range(1, ts.max_row + 1) if any(ts.cell(row=r, column=c).value is not None for c in range(1, 13)))
    RELINKED = {}  # 17 Nov: reference-workbook buyers of the port steam market (approved list); amounts unchanged
    if not MASS and STEAM_ALL:
        cur = rp_cur = hdr = None
        for r in range(1, last + 1):
            a, b = ts.cell(row=r, column=1).value, ts.cell(row=r, column=2).value
            if a == "Activity":
                cur, rp_cur, hdr = b, None, None
            elif a == "reference product" and hdr is None:
                rp_cur = b
            elif a == "name" and hdr is None:
                hdr = {ts.cell(row=r, column=c).value: c for c in range(1, 15) if ts.cell(row=r, column=c).value}
                assert cur not in WB_BUYERS or {"name", "amount", "location", "unit", "reference product"} <= set(hdr), (cur, hdr)
            elif hdr and cur in WB_BUYERS and a is not None:
                old = WB_BUYERS[cur][2]
                if a == old[0] and ts.cell(row=r, column=hdr["location"]).value == old[1]:
                    assert rp_cur == WB_BUYERS[cur][0], (cur, rp_cur)
                    assert cur not in RELINKED, ("steam input found twice", cur)
                    new = (PORT["steam"][0], "steam (por)", "megajoule") if old == STEAM_A else (STEAM_KG_IF, "steam, in chemical industry (por)", "kilogram")
                    ts.cell(row=r, column=hdr["name"]).value = new[0]
                    ts.cell(row=r, column=hdr["location"]).value = "NL"
                    ts.cell(row=r, column=hdr["reference product"]).value = new[1]
                    assert ts.cell(row=r, column=hdr["unit"]).value == new[2], (cur, ts.cell(row=r, column=hdr["unit"]).value)
                    if "comment" in hdr:
                        c0 = ts.cell(row=r, column=hdr["comment"]).value
                        ts.cell(row=r, column=hdr["comment"]).value = ((c0 + " ") if c0 else "") + f"Relinked to the port steam market (was {old[0]}, {old[1]}; amount unchanged)."
                    RELINKED[cur] = (ts.cell(row=r, column=hdr["amount"]).value, new[2])
        missing = sorted(set(WB_BUYERS) - set(RELINKED))
        assert not missing, ("listed steam buyers not found in the reference workbook", missing)
        print("relinked", len(RELINKED), "reference-workbook steam buyers")
    # 20 Nov (author; supervisor agreed 20 Nov): M3-type flows added to listed reference-workbook blocks, rules per technology in sheet ref_extension
    REF_EXT_LOG = []
    if REF_EXT_ON:
        KC = CONST
        rows_ = [[ts.cell(row=r, column=c).value for c in range(1, 15)] for r in range(1, last + 1)]
        segs, seg = [], []
        for row in rows_:
            if row[0] == "Activity" and seg:
                segs.append(seg); seg = []
            seg.append(row)
        segs.append(seg)
        found = set()
        for seg in segs:
            act = seg[0][1] if seg[0][0] == "Activity" else None
            if act not in REF_EXT:
                continue
            rule = REF_EXT[act]
            found.add(act)
            ih = next(i for i, row in enumerate(seg) if row[0] == "name")
            H = {v: c for c, v in enumerate(seg[ih]) if v}
            ex = [row for row in seg[ih + 1:] if row[0] is not None]
            prod = sum(row[H["amount"]] for row in ex if row[H["type"]] == "production")
            co2 = sum(row[H["amount"]] for row in ex if row[H["type"]] == "biosphere" and row[0] == "Carbon dioxide, fossil")
            assert rule["infrastructure"] != "yes" or not any(row[H["type"]] == "technosphere" and "factory" in str(row[0]) for row in ex), ("infrastructure already present", act)
            add = {}
            if rule["infrastructure"] == "yes":
                add["m3_infra_organics"] = KC[rule.get("infrastructure constant") or "INFRA_ORGANICS_UNIT_PER_KG"] * prod
            if rule["non-CO2 from CO2"] == "yes" and co2 > 0:
                nm3 = KC["FLUE_NM3_PER_KG_CO2"] * co2
                add["m3_nox"] = KC["NOX_MG_PER_NM3"] * nm3 / 1e6
                add["m3_co"] = KC["CO_MG_PER_NM3"] * nm3 / 1e6
                add["m3_pm25"] = KC["DUST_MG_PER_NM3"] * nm3 / 1e6
            if rule["catalyst key"]:
                feed = sum(row[H["amount"]] for row in ex if row[0] == rule["feed exchange"] and row[H["type"]] == "technosphere")
                assert feed > 0, ("feed exchange not found", act, rule["feed exchange"])
                add[rule["catalyst key"]] = KC[rule["catalyst constant"]] / 1000 * feed
            last_i = max(i for i, row in enumerate(seg) if any(v is not None for v in row))
            ins = []
            for f, kg in add.items():
                e_ = exch(f, kg * 1000, None)  # exch() applies the per-t factor 0.001
                e_[9] = DS[f][6] + " Added to the reference block by the LCA extension (20 Nov; rule: lca_additions.xlsx, ref_extension)."
                ins.append(e_ + [None, None])
                REF_EXT_LOG.append((act, rule["group"], f, e_[0], e_[1], e_[3]))
            seg[last_i + 1:last_i + 1] = ins
        missing = sorted(set(REF_EXT) - found)
        assert not missing, ("ref_extension activities not found in the reference workbook", missing)
        flat = [row for seg in segs for row in seg]
        for r in range(1, ts.max_row + 1):
            for c in range(1, 15):
                ts.cell(row=r, column=c).value = None
        for r, row in enumerate(flat, 1):
            for c, v in enumerate(row, 1):
                ts.cell(row=r, column=c).value = v
        last = len(flat)
        with open(OUT / f"ref_extension_{TAG}.csv", "w", newline="", encoding="utf-8") as fh:
            w_ = csv.writer(fh)
            w_.writerow(["activity", "group", "key", "exchange", "amount per unit product", "unit"])
            w_.writerows(REF_EXT_LOG)
        print("ref extension:", len(found), "reference blocks,", len(REF_EXT_LOG), "exchanges added")
    if not MASS:  # 24 Nov: eligible flue CO2 of the listed reference-workbook blocks and native activities
        _want = {r["activity"]: r for r in CCS_EMITTERS if not r["activity"].startswith("stage-based")}
        _found, cur, hdr = {}, None, None
        for r in range(1, last + 1):
            a_, b_ = ts.cell(row=r, column=1).value, ts.cell(row=r, column=2).value
            if a_ == "Activity":
                cur, hdr = b_, None
            elif a_ == "name" and hdr is None:
                hdr = {ts.cell(row=r, column=c).value: c for c in range(1, 15) if ts.cell(row=r, column=c).value}
            elif hdr and cur in _want and a_ == "Carbon dioxide, fossil" and ts.cell(row=r, column=hdr["type"]).value == "biosphere":
                _found[cur] = _found.get(cur, 0.0) + float(ts.cell(row=r, column=hdr["amount"]).value)
        for act, r in _want.items():
            if r["model class"].startswith("native"):
                CCS_ELIG.append({"activity": act, "location": r["location"], "itom_technology": r["ITOM technology"], "eligible_CO2_kg_per_unit": None,
                                 "rule": "all direct CO2 to air of this native activity (fossil and non-fossil labels)", "basis": r["eligible CO2"]})
            else:
                assert act in _found, ("ccs emitter not found in the reference workbook", act)
                CCS_ELIG.append({"activity": act, "location": r["location"], "itom_technology": r["ITOM technology"], "eligible_CO2_kg_per_unit": _found[act], "basis": r["eligible CO2"]})
        json.dump({"inventory_version": INV, "variant": VAR, "decided": "flue-gas capture option (b): agreed 24 Nov 2026; emitters, steam source and basis: author, 24 Nov 2026",
                   "scope": "Carbon Looping (CL), 2035-2050 only; off in OCE and in CL 2030",
                   "capture_rate": CONST["CCS_CAPTURE_RATE"], "capture_activity": {"name": CCS_ACT, "location": "NL", "reference_product": CCS_RP, "unit": "kilogram"},
                   "capture_steam_MJ_per_kg": CONST["CCS_STEAM_GJ_PER_T"],
                   "rule": "per listed activity: reduce its eligible direct CO2 by capture_rate x eligible amount (keep the carbon-origin split proportional) and add capture_rate x eligible amount (kg) of the capture activity",
                   "emitters": CCS_ELIG}, open(OUT / f"ccs_flue_gas_{TAG}.json", "w"), indent=1)
        print("ccs: capture block +", len(CCS_ELIG), "eligible emitters")
    write(ts, last + 2, blocks)
    f_m = OUT / (f"lci_{VAR}_merged.xlsx" if VAR else f"lci-itom_por_plus_stage_based_{DATA}.xlsx")
    tw.save(f_m)
    print("wrote", f_m)
    # reference per-kg exchanges for the comparison
    cur = None
    for r in range(1, last + 1):
        a, b = ts.cell(row=r, column=1).value, ts.cell(row=r, column=2).value
        if a == "Activity":
            cur = b
            REFV[cur] = {}
        elif cur and isinstance(b, (int, float)) and isinstance(a, str) and a not in ("production amount",):
            REFV[cur][a] = REFV[cur].get(a, 0) + b

# ---------------------------------------------------------------- check file: our per-kg exchanges vs the corresponding reference block
PAIR = {"propylene production, MTA retrofit, mode {m}, stage-based, {A} allocation (por)": "propylene production, MTA retrofit, mode {m}, allocated (por)",
        "raw benzene stream, MTA retrofit, mode {m}, stage-based, {A} allocation (por)": "raw benzene stream, MTA retrofit, mode {m}, allocated (por)",
        "propylene production, MTO with loop, mode {m}, stage-based, {A} allocation (por)": "propylene production, MTO with loop, mode {m}, allocated (por)",
        "ethylene production, MTO with loop, mode {m}, stage-based, {A} allocation (por)": "ethylene production, MTO with loop, mode {m}, allocated (por)"}
PAIRS = {k.format(m=m, A=A): v.format(m=m) for k, v in PAIR.items() for m in (1, 2)}
PAIRS[MESYN_NAME] = "methanol production, from syngas (por)"
keys = sorted({k for c in checks for k in c} - {"recipe", "product", "activity", "alloc", "factor", "share"})
with open(OUT / f"export_check_{TAG}.csv", "w", newline="", encoding="utf-8") as fh:
    w = csv.writer(fh)
    w.writerow(["recipe", "product", "activity", "allocation", "share of the burden", "factor (per unit product, per t or GJ recipe flow)", "exchange", "ours (per unit)", "reference block (per kg)", "reference block"])
    for c in checks:
        refa = PAIRS.get(c["activity"])
        for k in keys:
            if k in c or (refa in REFV and k in REFV[refa]):
                w.writerow([c["recipe"], c["product"], c["activity"], c["alloc"], c["share"], c["factor"], k, c.get(k), REFV.get(refa, {}).get(k), refa or ""])
print("wrote", OUT / f"export_check_{TAG}.csv")

# ---------------------------------------------------------------- 17 Nov (author): steam-market lists for the model folder (one list for relinking and shares)
if VAR and not MASS and STEAM_ALL:
    def _basis(rec):
        return "t waste" if rec.startswith(("FB_", "pyrolysis_")) else ("t cracker by-products" if rec.startswith("CRHFO_") else ("t methanol" if rec == "MESYN" else ("t dry biomass" if rec.startswith("BIO_") else ("t cracker feed" if rec.startswith("CRK_") else "t external methanol"))))
    rec_of = {c["activity"]: c["recipe"] for c in checks}
    own = []
    for blk in blocks:
        name, rp_b = blk[0][1], next(r[1] for r in blk if r[0] == "reference product")
        if name == STEAM_KG_IF:
            continue  # interface: its buyer (PET) is listed with the workbook buyers
        for row in blk[blk.index(HDR) + 2:]:
            if row[0] == PORT["steam"][0] and row[5] == "technosphere":
                own.append({"group": "own", "activity": name, "reference_product": rp_b, "location": "NL", "recipe": rec_of.get(name),
                            "steam_input": {"name": row[0], "location": "NL", "reference_product": row[11], "unit": row[3]}, "amount_per_unit": row[1]})
    wbl = [{"group": "workbook", "activity": k, "reference_product": v[0], "location": "NL", "itom_technology": v[1],
            "steam_input": ({"name": PORT["steam"][0], "location": "NL", "reference_product": "steam (por)", "unit": "megajoule"} if v[2] == STEAM_A else
                            {"name": STEAM_KG_IF, "location": "NL", "reference_product": "steam, in chemical industry (por)", "unit": "kilogram", "MJ_per_kg": STEAM_MJ_PER_KG}),
            "replaced_input": {"name": v[2][0], "location": v[2][1], "reference_product": v[2][2]},
            "amount_per_unit": RELINKED.get(k, (None,))[0]} for k, v in WB_BUYERS.items()]
    def reference_steam_amount(activity, reference_product):
        """Read the buyer's coefficient from the selected reference, never code."""
        import math
        import yaml
        reference = yaml.safe_load(Path(opt["--yaml"]).read_text(encoding="utf-8"))
        matches = [entry for market in reference["markets"]
                   if (market["name"], market["reference product"]) == (activity, reference_product)
                   for entry in market.get("add", [])
                   if (entry.get("name"), entry.get("reference product")) == (STEAM_A[0], STEAM_A[2])]
        if len(matches) != 1:
            raise ValueError(f"Expected one reference steam input for {activity!r}")
        amount = matches[0].get("amount")
        if (isinstance(amount, bool) or not isinstance(amount, (int, float))
                or not math.isfinite(amount) or amount < 0):
            raise ValueError(f"Invalid reference steam amount for {activity!r}")
        return float(amount)

    yml = [{"group": "yaml_purification", "activity": n, "reference_product": r, "location": "NL", "itom_technology": tech,
            "steam_input": {"name": PORT["steam"][0], "reference_product": "steam (por)", "unit": "megajoule"}, "amount_per_unit": reference_steam_amount(n, r),
            "note": "steam added by the YAML 'add' block of the upgrading market"} for n, r, tech in YAML_BUYERS]
    nat = [{"group": "native_allowlist", "activity": n, "reference_product": r, "location": "NL", "itom_technology": tech,
            "steam_input": "premise-merged heat input of entirely steam origin (model assistant, 17 Nov); relinked after the premise update; amount read there"}
           for n, r, tech in NATIVE_BUYERS]
    prod = [{"activity": c["activity"], "recipe": c["recipe"], "steam_yield_GJ": NET[c["recipe"]]["steam"][1], "per": _basis(c["recipe"]),
             "variable": None} for c in checks if c["product"] == "steam" and c["recipe"] != "FB_1a_m1"]  # FB_1a mode 1 never runs in the port (no market entry)
    doc = {"inventory_version": INV, "variant": VAR, "decided": "author, 17 Nov 2026 (buyer list Draft A; relink only; shares from inventory demand)",
           "placeholder": {"name": PORT["steam"][0], "reference_product": "steam (por)", "unit": "megajoule"},
           "market": "market for steam (por)", "outside_supplier": {"name": STEAM_OUT, "variable": "Energy Supply|steam|outside_port|inventory_basis"},
           "own_producer_variable_pattern": "Energy Output|steam|<ITOM technology>|mode<m>|inventory_basis = steam_yield_GJ x ITOM volume of 'per'",
           "rule_excess": "if own production > buyer demand: outside share 0, unassigned surplus reported, build continues",
           "rule_list": "a listed buyer missing or duplicated stops the build",
           "own_producers": prod, "buyers": own + wbl + yml + nat,
           "excluded": "section D (propylene oxide, styrene, succinic acid, chlor-alkali), CCS_on_flue_gas, ITOM technologies without a model activity, activities without a steam input"}
    (OUT / f"steam_market_{VAR}.json").write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf-8")
    print("wrote", OUT / f"steam_market_{VAR}.json", f"({len(own)} own, {len(wbl)} workbook, {len(yml)} YAML, {len(nat)} native buyers; {len(prod)} own producers)")

# ---------------------------------------------------------------- YAML copy: swap the reference MTO/MTA/methanol aliases for ours
if "--yaml" in opt:
    old = Path(opt["--yaml"]).read_text(encoding="utf-8")
    new = old
    swaps = [(f"name: propylene production, MTA retrofit, mode {m}, allocated (por)", f"name: propylene production, MTA retrofit, mode {m}, stage-based, {A} allocation (por)") for m in (1, 2)]
    swaps += [(f"name: raw {p} stream, MTA retrofit, mode {m}, allocated (por)", f"name: raw {p} stream, MTA retrofit, mode {m}, stage-based, {A} allocation (por)")
              for p in ("benzene", "toluene", "p-xylene") for m in (1, 2)]
    swaps += [(f"name: {p} production, MTO with loop, mode 2, allocated (por)", f"name: {p} production, MTO with loop, mode 2, stage-based, {A} allocation (por)")
              for p in ("ethylene", "propylene")]
    swaps += [("name: methanol production, from syngas (por)", f"name: {MESYN_NAME}")]
    # 7 Dec (author): reference cracker blocks and ethylene copies -> our rebuilt cracker blocks (asserted below)
    _CL = {r["recipe"]: r["label"] for r in CRACKERS}
    CRK_SWAPS = [(f"name: propylene production, {old}, allocated (por)\n", f"name: propylene production, {_CL[rec]}, ITOM-based, {A} allocation (por)\n")
                 for old, rec in (("naphtha cracker default", "CRK_naphtha_default"), ("naphtha cracker retrofit, fossil mode", "CRK_naphtha_retrofit_m1"),
                                  ("naphtha cracker retrofit, FT mode", "CRK_naphtha_retrofit_m2"), ("gasoil cracker retrofit, waste oil proxy", "CRK_gasoil_retrofit"))]
    CRK_SWAPS += [(f"name: raw {p} stream, naphtha cracker {old}, allocated (por)\n", f"name: raw {p} stream, {_CL[rec]}, ITOM-based, {A} allocation (por)\n")
                  for p, old, rec in (("benzene", "default, mode 1", "CRK_naphtha_default"), ("toluene", "default, mode 1", "CRK_naphtha_default"),
                                      ("p-xylene", "default, mode 1", "CRK_naphtha_default"), ("benzene", "retrofit, mode 1", "CRK_naphtha_retrofit_m1"),
                                      ("toluene", "retrofit, mode 1", "CRK_naphtha_retrofit_m1"), ("p-xylene", "retrofit, mode 1", "CRK_naphtha_retrofit_m1"),
                                      ("benzene", "retrofit, mode 2", "CRK_naphtha_retrofit_m2"))]
    _E = lambda m: (f"  ethylene_retrofit_naphtha_cracker_mode{m}:\n    production volume:\n      variable: Intermediate Product|ethylene|retrofit_naphtha_cracker|mode{m}\n"
                    f"    ecoinvent alias:\n      name: ethylene production, naphtha cracker retrofit, mode {m}, ITOM-based, {A} allocation (por)\n"
                    f"      reference product: ethylene\n      exists in original database: False\n")
    CRK_SWAPS += [("  ethylene_retrofit_naphtha_cracker:\n    production volume:\n      variable: Intermediate Product|ethylene|retrofit_naphtha_cracker\n"
                   "    ecoinvent alias:\n      name: unsaturated hydrocarbons production, steam cracking operation, average, retrofit 2\n"
                   "      reference product: ethylene\n      exists in original database: False\n",
                   "  # thesis (7 Dec): split by mode (mode 2 supplies all retrofit-naphtha ethylene in 2050)\n" + _E(1) + "\n" + _E(2)),
                  ("      - ethylene_retrofit_naphtha_cracker\n", "      - ethylene_retrofit_naphtha_cracker_mode1\n      - ethylene_retrofit_naphtha_cracker_mode2\n"),  # market includes
                  ("      name: unsaturated hydrocarbons production, steam cracking operation, average, retrofit\n",
                   f"      name: ethylene production, gasoil cracker retrofit, ITOM-based, {A} allocation (por)\n"),
                  ("    ecoinvent alias:\n      name: unsaturated hydrocarbons production, steam cracking operation, average\n      reference product: ethylene\n      exists in original database: True",
                   f"    ecoinvent alias:\n      name: ethylene production, naphtha cracker default, ITOM-based, {A} allocation (por)\n      reference product: ethylene\n      exists in original database: False")]
    # MTA ethylene: the ITOM variable has no mode suffix -> AI proposal: mode 1 (the only MTA mode active in both scenarios, 2050). To confirm.
    swaps += [("      name: light olefins production, from methanol-to-olefins conversion, ethylene-to-propylene ratio of 1.51, retrofit",
               None)]  # handled below: entry split by mode
    import re as _re
    from datetime import date

    def variant(split):
        new, log = old, []
        m_eth = _re.search(r"  ethylene_retrofit_mta_with_loop:\n(?:.*\n)*?      exists in original database: False\n", new)
        assert m_eth, "MTA ethylene entry not found"
        if split:  # author, 29 Oct: split by mode like propylene; needs |mode1 and |mode2 variables in the scenario CSV
            eth = "".join(f"""  ethylene_retrofit_mta_with_loop_mode{m}:
  # thesis: split by mode like propylene; needs the variable Intermediate Product|ethylene|retrofit_MTA_with_loop|mode{m} in the scenario data
    production volume:
      variable: Intermediate Product|ethylene|retrofit_MTA_with_loop|mode{m}
    ecoinvent alias:
      name: ethylene production, MTA retrofit, mode {m}, stage-based, {A} allocation (por)
      reference product: ethylene
      exists in original database: False
""" + ("\n" if m == 1 else "") for m in (1, 2))
            new = new[:m_eth.start()] + eth + new[m_eth.end():]
            inc = "      - ethylene_retrofit_mta_with_loop\n"
            assert new.count(inc) == 1, "market list entry for MTA ethylene not found once"
            new = new.replace(inc, "      - ethylene_retrofit_mta_with_loop_mode1\n      - ethylene_retrofit_mta_with_loop_mode2\n")
            log.append("1 x  ethylene_retrofit_mta_with_loop  ->  split into _mode1 and _mode2 entries (needs the |mode1/|mode2 variables in the scenario CSV)")
        else:  # temporary: aggregate variable kept, linked to the mode-1 block
            a = "      name: light olefins production, from methanol-to-olefins conversion, ethylene-to-propylene ratio of 1.51, retrofit"
            b = ("      # thesis (temporary): the scenario data hold only the aggregate MTA ethylene variable; linked to the mode-1 block\n"
                 "      # (MTA runs mode 1 in 2050 in CL and OCE; in OCE 2045 it runs mode 2, so ethylene would use the wrong mode there).\n"
                 f"      name: ethylene production, MTA retrofit, mode 1, stage-based, {A} allocation (por)")
            blk = m_eth.group(0)
            assert blk.count(a) == 1
            new = new[:m_eth.start()] + blk.replace(a, b) + new[m_eth.end():]
            log.append("1 x  MTA ethylene alias (aggregate variable kept)  ->  ethylene production, MTA retrofit, mode 1, stage-based (temporary)")
        for a, b in [x for x in swaps if x[1] is not None]:
            n = new.count(a)
            log.append(f"{n} x  {a.strip()}  ->  {b.strip().splitlines()[-1]}")
            new = new.replace(a, b)
        for a, b in CRK_SWAPS:
            n = new.count(a)
            assert n >= 1, ("cracker YAML entry not found", a)
            log.append(f"{n} x  {a.strip().splitlines()[-1]}  ->  {b.strip().splitlines()[-1]}")
            new = new.replace(a, b)
        if POOL:
            new, n_p, n_m = add_syngas_pool(new)
            log.append(f"syngas pool: {n_p} pathway entries and {n_m} markets added")
            if not MASS:
                new, n_p, n_m = add_port_markets(new)
                log.append(f"port hydrogen, methane and steam markets: {n_p} pathway entries and {n_m} markets added (need the converter option --port-market-flows)")
                pat = ("      - name: steam production, as energy carrier, in chemical industry (por)\n"
                       "        reference product: heat, from steam, in chemical industry\n")
                assert new.count(pat) == 2 or not STEAM_ALL, ("purification steam add blocks", new.count(pat))
                if not STEAM_ALL: pat = "\x00 no replacement \x00"
                new = new.replace(pat, f"      - name: {PORT['steam'][0]}\n        reference product: {PORT['steam'][1]}\n")
                if STEAM_ALL: log.append("2 x  purification add block (benzene, toluene upgrading): steam -> port steam placeholder (17 Nov)")
        else:
            log.append("no syngas pool (partial-mtomta): the placeholders supply the commodity proxies")
        return new, log

    def add_port_markets(text):
        """Port hydrogen market, MTA methane link and port steam market for our activities (author, 11 Nov)."""
        names = {b[0][1] for b in blocks}
        def steam_var(rec):
            m = rec[-1] if "_m" in rec else "1"
            if rec.startswith("MTO_"): t = "MTO_with_loop"
            elif rec.startswith("MTA_"): t = "retrofit_MTA_with_loop"
            elif rec.startswith("CRHFO_"): t = "gasification_of_cracker_HFO"
            elif rec.startswith("BIO_"): t = BIO_TECH
            elif rec.startswith("FB_"): t = "gasification_of_plastic_waste_" + rec.split("_m")[0]
            else: t = "plastic_waste_" + rec.split("_m")[0]
            return f"Energy Output|steam|{t}|mode{m}" + ("|inventory_basis" if STEAM_ALL else "")  # 17 Nov: inventory steam yield x ITOM activity volume (computed in the model folder)
        steam = []
        for e in EXPORT:
            rec = e["recipe"]; n = COPROD["steam"][0].format(t=tech_label(rec), A=ALLOC)
            if n in names and rec != "FB_1a_m1":  # FB_1a: only mode 2 runs in the port
                steam.append(("steam_" + rec.lower(), steam_var(rec), n))
        if STEAM_ALL: steam.append(("steam_outside_port", "Energy Supply|steam|outside_port|inventory_basis", STEAM_OUT))  # 17 Nov: buyer demand minus own production
        # 7 Dec (author): port market for the heavy cracker by-products (suppliers = our rebuilt crackers; buyer = our CRHFO gasifier).
        # Variable names follow ITOM's by-product pattern; to be confirmed in the model folder (converter option --port-market-flows).
        hfo = [("cracker_hfo_" + r["recipe"].lower(), f"Intermediate Product_by_product|cracker_HFO|{r['ITOM technology']}|mode{int(r['mode'])}",
                f"cracker heavy by-products, {r['label']}, ITOM-based, {ALLOC} allocation (por)") for r in CRACKERS]
        groups = [("hydrogen", H2_SUP), ("methane", CH4_SUP), ("steam", steam), ("cracker_HFO", hfo)]
        missing = [x[2] for _, g in groups for x in g if x[2] not in names]
        assert not missing, missing
        pw = "\n  # 11 Nov: port hydrogen, methane and steam markets – suppliers (volumes from the converter option --port-market-flows)\n" + "".join(
            f"""  {k}:
    production volume:
      variable: {v}
    ecoinvent alias:
      name: {a}
      reference product: {PORT[f][1]}
      exists in original database: False

""" for f, g in groups for k, v, a in g)
        mk = "".join(f"""
  - name: market for {PORT[f][1].replace(" (por)", "")} (por)
    reference product: {PORT[f][1]}
    unit: {PORT[f][2]}

    includes:
""" + "".join(f"      - {k}\n" for k, v, a in g) + f"""
    replaces:
      - name: {PORT[f][0]}
        product: {PORT[f][1]}

    replaces in:
      - location: NL
""" for f, g in groups)
        assert text.count("\nmarkets:\n") == 1
        text = text.replace("\nmarkets:\n", pw + "markets:\n", 1)
        return text.rstrip("\n") + "\n" + mk, sum(len(g) for _, g in groups), 3

    def add_syngas_pool(text):
        """Pathway entries per supplier and component, and three PoR markets replacing our placeholders in NL (design note, 3 Nov)."""
        sup = []  # (key, variable, activity name, component)
        for f, c in COMP.items():
            rp = DS[f][3]
            nm = lambda t: f"syngas {c} component, {t}, stage-based, {AS} allocation (por)"
            for code in ("1a", "3a", "3b", "6a", "7a", "7b", "10a", "11a", "11b", "12a", "12b"):
                t = "from plastic waste gasification FB_1a, mode 2" if code == "1a" else f"from plastic waste gasification FB_{code}"  # FB_1a: identical modes; mode 2 active in PoR
                sup.append((f"syngas_{c.lower()}_fb_{code}", f"Intermediate Product_by_product|syngas_{c}|gasification_of_plastic_waste_FB_{code}", nm(t), c, rp))
            for code in ("5_2", "7_2", "9_2", "14_2"):
                sup.append((f"syngas_{c.lower()}_pyrolysis_{code}", f"Intermediate Product_by_product|syngas_{c}|plastic_waste_pyrolysis_{code}",
                            nm(f"from plastic waste pyrolysis {code}"), c, rp))
            for m in (1, 2):
                sup.append((f"syngas_{c.lower()}_cracker_hfo_mode{m}", f"Intermediate Product_by_product|syngas_{c}|gasification_of_cracker_HFO|mode{m}",
                            nm(f"from cracker HFO gasification, mode {m}"), c, rp))
            for m in BIO_MODES:  # 7 Dec: biomass gasification joins the pool (was left out, D4b)
                sup.append((f"syngas_{c.lower()}_biomass_mode{m}", f"Intermediate Product_by_product|syngas_{c}|{BIO_TECH}|mode{m}",
                            f"syngas {c} component, from biomass gasification, mode {m}, ITOM-based, {AS} allocation (por)", c, rp))
            if f in TOPUP:
                sup.append((f"syngas_{c.lower()}_additional", f"Intermediate Product_by_product|syngas_{c}|{TOPUP[f][1]}", TOPUP[f][0], c, rp))
        names = {b[0][1] for b in blocks}
        missing = [x[2] for x in sup if x[2] not in names]
        assert not missing, missing
        pw = "\n  # Thesis 3 Nov: PoR syngas pool – suppliers per component (biomass gasification included 7 Dec)\n" + "".join(
            f"""  {k}:
    production volume:
      variable: {v}
    ecoinvent alias:
      name: {a}
      reference product: {rp}
      exists in original database: False

""" for k, v, a, c, rp in sup)
        mk = "".join(f"""
  - name: market for syngas, {c} component (por)
    reference product: syngas, {c} component (por)
    unit: kilogram

    includes:
""" + "".join(f"      - {k}\n" for k, v, a, cc, rp in sup if cc == c) + f"""
    replaces:
      - name: syngas, {c} component, supply placeholder (por)
        product: syngas, {c} component (por)

    replaces in:
      - location: NL
""" for c in COMP.values())
        assert text.count("\nmarkets:\n") == 1
        text = text.replace("\nmarkets:\n", pw + "markets:\n", 1)
        text = text.rstrip("\n") + "\n" + mk
        return text, len(sup), 3

    parts = [f"YAML changes against {Path(opt['--yaml']).name} (built {date.today().isoformat()}, data version '{DATA}'" + (f", variant '{VAR}'" if VAR else "") + ").\n"]
    todo = ((True, f"config_{VAR}.yaml", "FINAL (MTA ethylene split by mode)"),) if VAR else \
           ((True, "config_itom_por_stage_based.yaml", "FINAL (MTA ethylene split by mode; needs the converter to write the mode variables)"),
            (False, "config_itom_por_stage_based_aggregate-ethylene.yaml", "TEMPORARY (runs with the current scenario CSV)"))
    for split, fname, label in todo:
        new, log = variant(split)
        if STAMP:  # YAML header comment (premise ignores comments)
            new = (f"# {STAMP}\n# Thesis inventories (stage-based rebuild of ITOM data), generated by export_blocks.py; do not edit by hand.\n"
                   f"# Base: {Path(opt['--yaml']).name}; workbook: lci_{VAR}_merged.xlsx. Derived from unpublished ITOM data: do not commit, push or upload.\n\n") + new
        import yaml as _yaml  # 7 Dec: every market include must name an existing pathway entry
        _d = _yaml.safe_load(new)
        _bad = [k for m in _d["markets"] for k in m.get("includes", []) if k not in _d["production pathways"]]
        assert not _bad, ("market includes without a pathway entry", _bad)
        (OUT / fname).write_text(new, encoding="utf-8")
        diff = difflib.unified_diff(old.splitlines(), new.splitlines(), "config_itom_por.yaml", fname, lineterm="", n=2)
        parts.append(f"\n===== {fname}: {label}\nReplacements (count found):\n" + "\n".join(log) + "\n\nDiff:\n" + "\n".join(diff) + "\n")
        print("wrote", OUT / fname)
        print("\n".join(log))
    (OUT / (f"yaml_changes_{VAR}.txt" if VAR else "yaml_changes.txt")).write_text("".join(parts), encoding="utf-8")

# ---------------------------------------------------------------- README of the output folder
from datetime import date as _d
if VAR:
    sys.exit(0)  # versioned folders get one README from make_model_inputs.py
(OUT / "README.txt").write_text(f"""Model input files for lca_transience – stage-based ITOM inventories (data version '{DATA}', built {_d.today().isoformat()}).
Derived from unpublished ITOM process data: do NOT commit, push or upload (no public repository).

lci-itom_stage_based_{DATA}.xlsx
    Our {len(blocks)} activities only (Brightway Excel format). The editable source of the new inventories.
    Includes the PoR syngas pool (3 Nov): 3 supply placeholders bought by our consumers (replaced by the PoR syngas markets in NL)
    and 2 provisional top-up suppliers (additional hydrogen and CO2 on commodity proxies).
lci-itom_por_plus_stage_based_{DATA}.xlsx
    Reference lci-itom_por.xlsx + our activities, ready to import. The reference part holds its saved cell values, not its formulas
    (formula results would be lost on saving with openpyxl). Generated file: do not edit by hand.
config_itom_por_stage_based.yaml
    FINAL mapping: our activity names swapped in; MTA ethylene split into mode 1 and mode 2 like propylene;
    syngas pool: supplier entries per component and three markets 'market for syngas, CO/H2/CO2 component (por)'.
    Needs the converter to write the cracker-HFO syngas variables by mode (|mode1, |mode2) and zero rows for pathways absent in one scenario.
    Needs the scenario CSV to contain Intermediate Product|ethylene|retrofit_MTA_with_loop|mode1 and |mode2.
config_itom_por_stage_based_aggregate-ethylene.yaml
    TEMPORARY mapping for runs with the current scenario CSV: the aggregate MTA ethylene variable is linked to the mode-1 block
    (correct for 2050 in CL and OCE; wrong mode in OCE 2045).
yaml_changes.txt
    All changes of both YAML files against the reference config_itom_por.yaml.
export_check_{DATA}.csv
    Our per-kg exchanges next to the corresponding reference blocks (check only).
""", encoding="utf-8")
print("wrote", OUT / "README.txt")
